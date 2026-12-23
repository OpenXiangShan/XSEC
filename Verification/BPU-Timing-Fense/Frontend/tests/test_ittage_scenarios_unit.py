"""Regressions for completion timing, clear diagnostics and evidence grading."""
from types import SimpleNamespace
import importlib.util
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from env.bpu_flush_scenarios import _wait_ittage_power_on
from env.bpu_predictor_flush_whitebox import FullFrontendPredictorFlushProbe, PROFILES


@pytest.mark.parametrize('phase', [1, 2])
def test_ittage_training_uses_a_separate_idle_area_and_attaches_oracle_at_entry(monkeypatch, tmp_path, phase):
    import json
    from env import bpu_flush_scenarios as scenarios
    base = 0x80000000
    calls, images, cursors = [], [], []
    backend = SimpleNamespace(set_golden_trace=lambda trace: calls.append('detach'),
                              current_golden_pc=lambda: base)
    env = SimpleNamespace(backend_model=backend)

    class Load:
        def __init__(self, image, step_cycles):
            images.append(image)

        def run(self, target):
            calls.append('image')

    class Golden:
        def __init__(self, source):
            self.source = source

        def run(self, target):
            backend.golden_trace = SimpleNamespace(entries=json.loads(Path(self.source.path).read_text()))
            calls.append('oracle')
            return len(backend.golden_trace.entries)

    def redirect(target, reason, **options):
        assert calls == ['detach', 'image']
        assert options['target_pc'] == base and options['immediate_redirect'] and options['flush_on_drive']
        Golden(options['golden_source']).run(target)
        calls.append('redirect')

    class Run:
        def __init__(self, **options):
            cursors.append(options['target_cursor'])

        def run(self, target):
            assert calls[-1] == ('redirect' if phase == 2 else 'oracle')
            return SimpleNamespace(ok=True)

    monkeypatch.setattr(scenarios, 'LoadProgramSequence', Load)
    monkeypatch.setattr(scenarios, 'LoadGoldenTraceSequence', Golden)
    monkeypatch.setattr(scenarios, '_resync_to_training_entry', redirect)
    monkeypatch.setattr(scenarios, 'RunUntilGoldenTraceCompleteSequence', Run)
    drains = []
    monkeypatch.setattr(scenarios, '_drain_ittage_training_writes', lambda env: drains.append(True))
    assert scenarios._train_ittage(env, tmp_path, phase, base_addr=base) == base
    assert len(drains) == 24 and len(cursors) == 24
    assert all(a < b for a, b in zip(cursors, cursors[1:]))
    assert cursors[-1] == len(backend.golden_trace.entries) - 24
    idle = scenarios._ittage_idle_pc(base)
    assert idle > max(int(entry['pc'], 0) for entry in backend.golden_trace.entries)
    offset = idle - base
    assert images[0].payload[offset:offset + 64] == (0x13).to_bytes(4, 'little') * 16


@pytest.mark.parametrize('completion,enabled', [(6, 1), (6, 0), (None, 1)])
def test_ittage_writeback_drain_waits_for_dirty_and_restores_control(completion, enabled):
    from env.bpu_flush_scenarios import _drain_ittage_training_writes
    from env.bpu_signal_access import BpuObservationAccess
    name = BpuObservationAccess.PREFIX + '.ittage.tables_0.ittage_write_buffer_bank0.dirty_0_0'
    dirty, controls, elapsed = SimpleNamespace(value=1), [], 0

    def step(cycles):
        nonlocal elapsed
        assert controls[-1] == 0
        elapsed += cycles
        if completion is not None and elapsed >= completion:
            dirty.value = 0

    env = SimpleNamespace(bp_ctrl_ittage_enable=enabled, step=step,
                          set_bp_ctrl_enable=lambda **cfg: controls.append(cfg['ittage_enable']),
                          dut=SimpleNamespace(GetInternalSignalList=lambda prefix: [name],
                                              GetInternalSignal=lambda path: dirty))
    if completion is None:
        with pytest.raises(AssertionError, match='writeback drain timed out'):
            _drain_ittage_training_writes(env, max_cycles=4)
    else:
        assert _drain_ittage_training_writes(env, max_cycles=4) == completion
    assert controls == [0, enabled]


@pytest.mark.parametrize('completion', [0, 3, None])
def test_power_on_wait_uses_completion_not_initial_memory(completion):
    done = SimpleNamespace(value=int(completion == 0))
    count = 0

    def step(cycles):
        nonlocal count
        count += cycles
        if completion is not None and count >= completion:
            done.value = 1

    env = SimpleNamespace(dut=SimpleNamespace(GetInternalSignal=lambda path: done), step=step)
    if completion is None:
        with pytest.raises(pytest.fail.Exception, match='initialization did not complete'):
            _wait_ittage_power_on(env, max_cycles=5)
        assert count == 5
    else:
        _wait_ittage_power_on(env, max_cycles=5)
        assert count == completion + 2


def probe_with_rows(values, trained_index=0):
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = PROFILES['ittage']
    probe._core_arrays = {'Memory': [SimpleNamespace(value=v) for v in values]}
    probe._auxiliary = probe._pipeline = {}
    probe._active = {'trained': {'core_points': [
        {'signal': 'Memory', 'index': trained_index, 'value': 9, 'reset_value': 0}]}}
    return probe


def test_full_array_clear_checks_rows_not_touched_by_training():
    probe = probe_with_rows([0, 0, 17])
    state = probe.capture_post_flush_state()
    assert state['core_values'] == [0]
    assert state['full_array_residual'] == [{'signal': 'Memory', 'index': 2, 'actual': 17, 'expected': 0}]
    with pytest.raises(AssertionError, match='full-array residual'):
        probe.finish_flush({'expected_mask': PROFILES['ittage'].expected_mask}, state, {})


def test_failure_message_reports_actual_post_flush_value():
    probe = probe_with_rows([23])
    with pytest.raises(AssertionError, match="'actual': 23, 'expected': 0"):
        probe.finish_flush({'expected_mask': PROFILES['ittage'].expected_mask}, probe.capture_post_flush_state(), {})


def test_post_flush_snapshot_is_not_polluted_by_later_lookup():
    probe = probe_with_rows([0, 0])
    state = probe.capture_post_flush_state()
    probe._core_arrays['Memory'][1].value = 5
    assert state['core_values'] == [0] and state['full_array_residual'] == []


@pytest.mark.parametrize('corruption', ['hash', 'pending', 'stage', 'protected_tail', 'none'])
def test_directed_boundary_evidence_requires_same_build_and_real_preconditions(corruption):
    import hashlib
    from env.bpu_rtl_dut import BUILD_ROOT
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = PROFILES['ittage']
    probe.records = [{'context_boundary_activity': {}, 'flushing_activity': {'read': 0}} for _ in range(2)]
    evidence = {'status': 'PASS', 'rtl_module_sha256': hashlib.sha256((BUILD_ROOT / 'rtl/Ittage.sv').read_bytes()).hexdigest(),
                'transactions': [{'status': 'PASS', 'pending_stage': stage, 'pending_training_tokens_at_T': 1,
                                  'read_input_valid_at_T': 1, 'blocked_endpoints': 10,
                                  'protected_tail_cycles': 8} for stage in (1, 2)]}
    if corruption == 'hash':
        evidence['rtl_module_sha256'] = 'wrong build'
    elif corruption == 'pending':
        evidence['transactions'][0]['pending_training_tokens_at_T'] = 0
    elif corruption == 'stage':
        evidence['transactions'][1]['pending_stage'] = 1
    elif corruption == 'protected_tail':
        evidence['transactions'][1]['protected_tail_cycles'] = 0
    if corruption == 'none':
        assert probe.assert_boundary_coverage(boundary_evidence=evidence)['directed_read_and_train_boundary']
    else:
        with pytest.raises(AssertionError):
            probe.assert_boundary_coverage(boundary_evidence=evidence)
    with pytest.raises(AssertionError, match='boundary coverage is incomplete'):
        probe.assert_boundary_coverage()


def reporter():
    path = Path(__file__).resolve().parents[1] / 'scripts/report_ittage_function_proof.py'
    spec = importlib.util.spec_from_file_location('ittage_report', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('kind,result,scope,expected', [
    ('source_only', '', '', 'INCOMPLETE'),
    ('lint_only', '', '', 'INCOMPLETE'),
    ('unknown', '', '', 'INCOMPLETE'),
    ('rtl_simulation', '<skipped/>', '', 'INCOMPLETE'),
    ('rtl_simulation', '', 'partial_assertions', 'INCOMPLETE'),
    ('rtl_simulation', '<failure/>', '', 'FAIL'),
    ('rtl_simulation', '', '', 'DYNAMIC_CHECKS_PASS'),
])
def test_inventory_does_not_promote_static_skipped_or_partial_records(kind, result, scope, expected):
    scope_prop = f'<property name="coverage_scope" value="{scope}"/>' if scope else ''
    case = ET.fromstring(f'<testcase name="example"><properties>'
                         f'<property name="function_points" value="ITTAGE-01"/>'
                         f'<property name="coverage_kind" value="{kind}"/>{scope_prop}'
                         f'</properties>{result}</testcase>')
    assert reporter().inventory('| ITTAGE-01 Clear | trigger | result |', [case])[0]['status'] == expected


@pytest.mark.parametrize('point,clauses', [
    ('ITTAGE-03', ['distinct_nonzero_boundaries']),
    ('ITTAGE-10', ['writebuffer_context_invalidation']),
    ('ITTAGE-11', ['writebuffer_context_invalidation']),
    ('ITTAGE-25', ['outstanding_response_drained']),
    ('ITTAGE-26', ['s3_stalled_release']),
    ('ITTAGE-27', ['real_meta_valid']),
    ('ITTAGE-33', ['useful_reset_saturated', 'useful_reset_registered']),
    ('ITTAGE-35', ['active_training_no_allocation']),
])
@pytest.mark.parametrize('evidence', ['missing', 'source_only', 'dynamic'])
def test_inventory_requires_real_boundary_evidence(point, clauses, evidence):
    def case(kind, verified):
        return ET.fromstring(f'<testcase name="boundary"><properties>'
                             f'<property name="function_points" value="{point}"/>'
                             f'<property name="coverage_kind" value="{kind}"/>'
                             f'<property name="ittage_verified_clauses" value="{verified}"/>'
                             f'</properties></testcase>')

    # A broad mapped PASS must not hide absent boundary stimuli/observations.
    cases = [case('rtl_simulation', '')]
    if evidence != 'missing':
        cases += [case('source_only' if evidence == 'source_only' else 'rtl_simulation', clause)
                  for clause in clauses]
    row = reporter().inventory(f'| {point} Boundary | trigger | result |', cases)[0]
    assert row['status'] == ('DYNAMIC_CHECKS_PASS' if evidence == 'dynamic' else 'INCOMPLETE')
    if len(clauses) > 1 and evidence == 'dynamic':
        assert reporter().inventory(f'| {point} Boundary | trigger | result |', cases[:-1])[0]['status'] == 'INCOMPLETE'
