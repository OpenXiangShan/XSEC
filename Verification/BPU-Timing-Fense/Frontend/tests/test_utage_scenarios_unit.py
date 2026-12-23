"""Regressions for oracle attachment and cross-DUT boundary evidence integrity."""
from copy import deepcopy
import hashlib
from types import SimpleNamespace

import pytest

from env import bpu_flush_scenarios as scenarios
from env.bpu_predictor_flush_whitebox import FullFrontendPredictorFlushProbe, PROFILES
from env.bpu_rtl_dut import BUILD_ROOT


def test_json_build_manifest_prevents_stale_source_fallback(monkeypatch, tmp_path):
    import json
    from env import bpu_rtl_dut
    build = tmp_path / 'observed_build'
    correct = tmp_path / 'frozen_source'
    stale = tmp_path / 'stale_source'
    build.mkdir()
    for root in (correct, stale):
        source = root / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala'
        source.parent.mkdir(parents=True)
        source.write_text('// source layout marker\n')
    (build / 'bpu_function_build.json').write_text(json.dumps({'source_root': str(correct)}))
    monkeypatch.setattr(bpu_rtl_dut, 'BUILD_ROOT', build)
    monkeypatch.setenv('TB_BPU_SOURCE_ROOT', str(stale))
    monkeypatch.setattr(bpu_rtl_dut, '_git_head', lambda path: None)
    assert bpu_rtl_dut._resolve_source_root() == correct


@pytest.mark.parametrize('phase', [1, 2])
def test_training_oracle_is_attached_only_at_redirect_entry(monkeypatch, tmp_path, phase):
    calls = []
    backend = SimpleNamespace(set_golden_trace=lambda trace: calls.append(('detach', trace)),
                              current_golden_pc=lambda: 0x82000000)
    env = SimpleNamespace(backend_model=backend)

    class Load:
        def __init__(self, **options):
            assert options['step_cycles'] == 1

        def run(self, target):
            assert target is env and calls == [('detach', None)]
            calls.append(('image', None))

    def resync(target, reason, **options):
        assert target is env and calls == [('detach', None), ('image', None)]
        assert options['target_pc'] == 0x82000000
        assert options['immediate_redirect'] and options['flush_on_drive']
        assert not options['context_rebase']
        import json
        from pathlib import Path
        backend.golden_trace = SimpleNamespace(entries=json.loads(Path(options['golden_source'].path).read_text()))
        calls.append(('redirect', reason))

    class Run:
        def __init__(self, **options):
            self.target = options['target_cursor']

        def run(self, target):
            assert calls[-1][0] == 'redirect'
            return SimpleNamespace(ok=True, cursor=self.target)

    monkeypatch.setattr(scenarios, 'LoadProgramSequence', Load)
    monkeypatch.setattr(scenarios, '_resync_to_training_entry', resync)
    monkeypatch.setattr(scenarios, 'RunUntilGoldenTraceCompleteSequence', Run)
    assert scenarios._train_utage(env, tmp_path, phase, base_addr=0x82000000) == 0x82000000


@pytest.mark.parametrize('corruption', ['status', 'hash', 'missing_round', 'no_pending'])
def test_pending_boundary_cannot_use_invalid_companion_evidence(corruption):
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = PROFILES['utage']
    probe.records = [{'context_boundary_activity': {'pipeline_pending': 0, 'write': 1}} for _ in range(2)]
    evidence = {'status': 'PASS', 'rtl_module_sha256': hashlib.sha256(
        (BUILD_ROOT / 'rtl/MicroTage.sv').read_bytes()).hexdigest(),
        'transactions': [{'pending_training_tokens_at_T': 2} for _ in range(2)]}
    valid = deepcopy(evidence)
    if corruption == 'status':
        evidence['status'] = 'FAIL'
    elif corruption == 'hash':
        evidence['rtl_module_sha256'] = 'different RTL'
    elif corruption == 'missing_round':
        evidence['transactions'].pop()
    else:
        evidence['transactions'][1]['pending_training_tokens_at_T'] = 0
    with pytest.raises(AssertionError):
        probe.assert_boundary_coverage(boundary_evidence=evidence)
    # The full Frontend's missing token must also fail without a companion.
    with pytest.raises(AssertionError, match='boundary coverage is incomplete'):
        probe.assert_boundary_coverage()
    assert probe.assert_boundary_coverage(boundary_evidence=valid)['pending_train_pipeline']
    assert all(r['context_boundary_activity']['pipeline_pending'] == 0 for r in probe.records)


def _external_sample():
    return {f'io_meta_bits_abtbResult_{lane}_{field}': 0
            for lane in range(4) for field in ('valid', 'baseTaken', 'hit', 'cfiPosition')}


@pytest.mark.parametrize('field', ['valid', 'baseTaken', 'hit', 'cfiPosition'])
def test_external_input_checker_rejects_leaked_consumers(field):
    from env.bpu_utage_directed import assert_external_sample
    sample = _external_sample()
    sample[f'io_meta_bits_abtbResult_2_{field}'] = 1
    with pytest.raises(AssertionError, match='leaked'):
        assert_external_sample(sample, after_edge=True)


def test_external_input_checker_distinguishes_old_t_boundary_position():
    from env.bpu_utage_directed import assert_external_sample
    sample = _external_sample()
    sample['io_meta_bits_abtbResult_0_cfiPosition'] = 17
    assert_external_sample(sample, after_edge=False)
    with pytest.raises(AssertionError, match='position leaked'):
        assert_external_sample(sample, after_edge=True)


def test_external_input_checker_requires_all_metadata_lanes():
    from env.bpu_utage_directed import assert_external_sample
    with pytest.raises(AssertionError, match='missing four-lane'):
        assert_external_sample({}, after_edge=False)


@pytest.mark.parametrize('point,testcase,expected_kind', [
    ('UTAGE-28', 'test_utage_enabled_generated_rtl', 'compile_cases'),
    ('UTAGE-29', 'test_utage_disabled_rtl_structure', 'configuration_cases'),
    ('UTAGE-30', 'test_utage_disabled_dynamic_equivalence', 'configuration_cases'),
])
def test_configuration_report_never_counts_compile_or_structure_as_dynamic(point, testcase, expected_kind):
    from scripts.report_utage_function_proof import point_evidence
    row = point_evidence(point, [{'points': [point], 'testcase': testcase, 'outcome': 'passed'}])
    assert row['status'] == 'PASS'
    assert row['dynamic_cases'] == 0 and row[expected_kind] == 1


def test_source_only_or_skipped_isolation_cannot_complete_dynamic_point():
    from scripts.report_utage_function_proof import point_evidence
    outcomes = [{'points': ['UTAGE-31'], 'testcase': 'test_utage_external_input_source_contract', 'outcome': 'passed'}]
    assert point_evidence('UTAGE-31', outcomes)['status'] == 'INCOMPLETE'
    outcomes.append({'points': ['UTAGE-31'], 'testcase': 'test_utage_external_input_isolation', 'outcome': 'skipped'})
    assert point_evidence('UTAGE-31', outcomes)['status'] == 'INCOMPLETE'
