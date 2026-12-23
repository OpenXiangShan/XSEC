"""Regressions for the observed SC training endpoint race."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from env import bpu_flush_scenarios as scenarios


@pytest.mark.parametrize('missing_at', ['before_park', 'after_park'])
def test_correction_requires_current_sram_state_after_final_park(monkeypatch, tmp_path, missing_at):
    calls = []
    backend = SimpleNamespace(set_golden_trace=lambda trace: None)
    env = SimpleNamespace(dut=object(), backend_model=backend, step=lambda count: None)

    class Access:
        PREFIX = 'bpu'

        def __init__(self, dut):
            pass

        def GetInternalSignalList(self, prefix):
            return ['bpu.sc.metaUseScPredReg_0']

        def GetInternalSignal(self, name):
            return SimpleNamespace(value=0 if 'metaTagePredReg_' in name else 1)

    class Load:
        def __init__(self, **kwargs):
            pass

        def run(self, env):
            pass

    def resync(env, reason, **kwargs):
        calls.append('resync')
        backend.golden_trace = SimpleNamespace(entries=json.loads(Path(kwargs['golden_source'].path).read_text()))

    class Run:
        def __init__(self, target_cursor, cycle_observer, **kwargs):
            self.cursor, self.observe = target_cursor, cycle_observer

        def run(self, env):
            calls.append('train')
            self.observe(env, 1)
            return SimpleNamespace(ok=True, cursor=self.cursor)

    all_tables = {'pathTable_0': 1, 'pathTable_1': 1, 'globalTable_0': 1,
                  'globalTable_1': 1, 'bwTable_0': 1, 'bwTable_1': 1,
                  'imliTable': 1, 'biasTable': 1}
    missing = {**all_tables, 'imliTable': 0}
    snapshots = iter([missing, all_tables, all_tables] if missing_at == 'before_park'
                     else [all_tables, missing, all_tables, all_tables])
    from env import bpu_signal_access
    monkeypatch.setattr(bpu_signal_access, 'BpuObservationAccess', Access)
    monkeypatch.setattr(scenarios, '_bind_sc_training_arrays', lambda access: {})
    monkeypatch.setattr(scenarios, '_sc_training_nonzero_rows', lambda arrays: next(snapshots))
    monkeypatch.setattr(scenarios, 'LoadProgramSequence', Load)
    monkeypatch.setattr(scenarios, '_resync_to_training_entry', resync)
    monkeypatch.setattr(scenarios, 'RunUntilGoldenTraceCompleteSequence', Run)
    monkeypatch.setattr(scenarios, '_drain_sc_training_writes', lambda env: None)
    monkeypatch.setattr(scenarios, '_park_sc_training', lambda env, **kw: calls.append('park'))
    scenarios._train_sc_provider(env, tmp_path, 2, base_addr=0x81000000)
    assert calls.count('train') == 2  # A prior correction cannot satisfy a missing SRAM precondition.
    assert calls.count('resync') == (2 if missing_at == 'after_park' else 1)
    evidence = json.loads((tmp_path / 'sc_provider_events_2.json').read_text())
    assert evidence['endpoints'][-1]['parked_nonzero_rows'] == all_tables


@pytest.mark.parametrize('pending_redirect', [False, True])
@pytest.mark.parametrize('drain_fails', [False, True])
def test_parking_drains_late_updates_before_restoring_sc(monkeypatch, drain_fails, pending_redirect):
    calls = []
    env = SimpleNamespace(bp_ctrl_sc_enable=1,
        backend_model=SimpleNamespace(set_golden_trace=lambda trace: None,
            pending_events=[], _has_active_wrong_path_episode=lambda: False),
        monitor=SimpleNamespace(_recovery_target_pc=0x81000004 if pending_redirect else None))
    env.backend_model.pending_events = [object()] if pending_redirect else []
    env.backend_model._has_active_wrong_path_episode = lambda: bool(env.backend_model.pending_events)

    def step(count):
        calls.append(('step', count))
        if env.backend_model.pending_events:
            assert env.bp_ctrl_sc_enable == 0
            env.backend_model.pending_events.clear()
            env.monitor._recovery_target_pc = None
            calls.append(('old_redirect_recovered', 0))

    env.step = step

    def enable(**kwargs):
        env.bp_ctrl_sc_enable = kwargs['sc_enable']
        calls.append(('enable', env.bp_ctrl_sc_enable))

    env.set_bp_ctrl_enable = enable

    class Redirect:
        def __init__(self, transaction, **kwargs):
            assert transaction.target_pc == scenarios._training_idle_pc(0x81000000)
            assert kwargs['delay_cycles'] == 0
            assert not env.backend_model.pending_events
            assert env.monitor._recovery_target_pc is None

        def run(self, env):
            assert env.bp_ctrl_sc_enable == 0
            calls.append(('park', 0))
            return True

    def drain(env):
        assert env.bp_ctrl_sc_enable == 0
        assert calls.count(('step', 1)) == 32 + int(pending_redirect)
        calls.append(('drain', 0))
        if drain_fails:
            raise AssertionError('late write failed')

    monkeypatch.setattr(scenarios, 'InjectRedirectSequence', Redirect)
    monkeypatch.setattr(scenarios, '_drain_sc_training_writes', drain)
    if drain_fails:
        with pytest.raises(AssertionError, match='late write failed'):
            scenarios._park_sc_training(env, base_addr=0x81000000)
    else:
        scenarios._park_sc_training(env, base_addr=0x81000000)
        assert calls[-3:] == [('drain', 0), ('enable', 1), ('step', 8)]
    assert env.bp_ctrl_sc_enable == 1


def test_sc_skips_the_shared_tage_tail_after_verified_endpoint(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(scenarios, '_train_utage', lambda *a, **kw: calls.append('seed'))
    monkeypatch.setattr(scenarios, '_train_sc_provider', lambda *a, **kw: calls.append('sc_endpoint'))
    assert scenarios._train_sc(SimpleNamespace(), tmp_path, 1, base_addr=0x81000000) == 0x81000000
    assert calls == ['seed', 'sc_endpoint']
