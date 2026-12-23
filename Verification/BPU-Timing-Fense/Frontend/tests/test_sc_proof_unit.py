"""Prevent missing SC stimulus or stale artifacts from becoming coverage."""
from types import SimpleNamespace
from pathlib import Path

import pytest

from env import bpu_sc_proof as proof
from env import funcov
from env.bpu_sc_observations import table_instances
from env.bpu_predictor_flush_whitebox import FullFrontendPredictorFlushProbe, PROFILES


@pytest.fixture
def proof_dir(monkeypatch, tmp_path):
    monkeypatch.setenv('TB_SC_PROOF_DIR', str(tmp_path))
    return tmp_path


def record(point, scenario, scope, *, instance=None, run='unit', build='build'):
    rec = proof.ScProof(f'{scope}:{scenario}:{instance}', run)
    with rec.case(point, scenario, scope, topology=SimpleNamespace(build_id=build),
                  directory=rec.directory, instance=instance) as evidence:
        evidence.precondition('state_seeded', True)
        evidence.event('real_transaction')
        evidence.check('expected_state', True)
    return rec


def point(number, outcomes=()):
    return proof.summarize('unit', outcomes)['points'][number - 1]


@pytest.mark.parametrize('kind', ['static', 'old_run', 'old_spec', 'missing_instance', 'different_build', 'failed_outcome'])
def test_incomplete_evidence_cannot_prove_all_table_instances(proof_dir, kind):
    import json
    instances = [p for _, p in table_instances()]
    for i, instance in enumerate(instances):
        if kind == 'missing_instance' and i == len(instances) - 1:
            continue
        rec = record(2, 'distinct_boundaries', 'source_only' if kind == 'static' else 'sc_table',
                     instance=instance, run='old' if kind == 'old_run' else 'unit',
                     build='other' if kind == 'different_build' and i == 0 else 'build')
        if kind == 'old_spec':
            data = json.loads(rec.file.read_text())
            data['spec_sha256'] = 'old'
            rec.file.write_text(json.dumps(data))
    outcomes = [{'points': ['SC-02'], 'outcome': 'failed'}] if kind == 'failed_outcome' else []
    assert point(2, outcomes)['status'] != 'PROVED'


def test_all_instances_prove_and_missing_events_block(proof_dir):
    for _, instance in table_instances():
        record(2, 'distinct_boundaries', 'sc_table', instance=instance)
    assert point(2)['status'] == 'PROVED'
    rec = proof.ScProof('empty_evidence', 'unit')
    with pytest.raises(proof.PreconditionBlocked, match='no checked runtime evidence'):
        with rec.case(9, 'all_thresholds', 'sc_module', topology=SimpleNamespace(build_id='build'),
                      directory=proof_dir) as evidence:
            evidence.check('zero_at_reset_without_training', True)
    assert point(9)['status'] == 'BLOCKED'


def test_training_matrix_alone_does_not_prove_bank_conflict(proof_dir):
    record(21, 'training_matrix', 'sc_module')
    assert point(21)['status'] == 'PARTIAL'
    for i in range(2):
        record(21, f'train_block_conflict{i}', 'sc_module')
    assert point(21)['status'] == 'PROVED'


@pytest.mark.parametrize('cycle', [1, 128])
def test_one_cycle_SC_selection_is_sampled_once_at_any_stride(monkeypatch, cycle):
    prefix = 'Frontend_top.Frontend.inner_bpu.'
    values = {prefix + 's3_valid': 1, prefix + 's3_scUsed_7': 1,
              prefix + 's3_scTakenMask_7': 1}
    marks = []
    monkeypatch.setenv('TB_FUNCOV_SUBPRED_STRIDE', '32')
    monkeypatch.setattr(funcov, 'sample_ubtb_subpredictor_coverage', lambda *args: None)
    recorder = SimpleNamespace(env=SimpleNamespace(dut=object()),
                               _read_first_dut_signal=lambda dut, names: next((values[n] for n in names if n in values), None),
                               mark=lambda *args: marks.append(args))
    funcov.sample_bpu_subpredictor_coverage(recorder, recorder.env, cycle)
    assert [(m[0], m[1]) for m in marks] == [
        ('bpu_subpred_sc_used', 'yes'), ('bpu_subpred_sc_used_count', 'single'),
        ('bpu_subpred_sc_taken', 'taken'), ('bpu_subpred_sc_taken_count', 'single')]
    values[prefix + 's3_valid'] = 0
    funcov.sample_bpu_subpredictor_coverage(recorder, recorder.env, cycle + 1)
    assert len(marks) == 4


def test_SC_full_array_clear_checks_untrained_rows():
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = PROFILES['sc']
    probe._core_arrays = {'Memory': [SimpleNamespace(value=v) for v in (0, 0, 17)]}
    probe._auxiliary = probe._pipeline = {}
    probe._active = {'trained': {'core_points': [
        {'signal': 'Memory', 'index': 0, 'value': 9, 'reset_value': 0}]}}
    state = probe.capture_post_flush_state()
    assert state['core_values'] == [0]
    assert state['full_array_residual'][0]['index'] == 2
    with pytest.raises(AssertionError, match='full-array residual'):
        probe.finish_flush({'expected_mask': PROFILES['sc'].expected_mask}, state, {})


@pytest.mark.parametrize('status,config,accepted', [
    ('success', 'BPUFlushDefaultOnConfig', True),
    ('failed', 'BPUFlushDefaultOnConfig', False),
    ('success', 'DefaultConfig', False),
])
def test_sc_generation_receipt_requires_successful_enabled_build(tmp_path, status, config, accepted):
    import json
    from env.bpu_sc_observations import build_identity, ObservabilityBlocked
    rtl = tmp_path / 'rtl'
    rtl.mkdir()
    (rtl / 'Sc.sv').write_text('module Sc(input clock); endmodule\n')
    (tmp_path / 'build-info.json').write_text(json.dumps({'status': status, 'config': config}))
    if accepted:
        assert len(build_identity(tmp_path)) == 64
    else:
        with pytest.raises(ObservabilityBlocked, match='successful HasBpuFlush=true'):
            build_identity(tmp_path)


@pytest.mark.parametrize('layout', ['copied_verilator', 'selected_vcs'])
@pytest.mark.parametrize('tamper', [None, 'library', 'reachable_rtl', 'compile_receipt'])
def test_sc_current_frontend_receipt_rejects_mixed_artifacts(monkeypatch, tmp_path, tamper, layout):
    import hashlib
    import json
    from env import bpu_rtl_dut, bpu_tage_config_scenarios
    from env.bpu_sc_frontend_scenarios import validate_sc_frontend_build
    from env.bpu_sc_proof import PreconditionBlocked

    root = tmp_path / 'observation'
    selected = tmp_path / 'selected'
    source = tmp_path / 'source'
    for path in (root / 'rtl', selected / 'rtl', root / 'pylib/Frontend', source):
        path.mkdir(parents=True)
    (selected / 'rtl/Frontend.sv').write_text('module Frontend; endmodule\n')
    (root / 'rtl/Frontend.sv').write_text('module Frontend; endmodule\n')
    config = root / 'observation.yaml'
    config.write_text('Frontend: {}\n')
    module = root / 'pylib/Frontend/__init__.py'
    module.write_text('')
    library = module.parent / 'libUTFrontend.so'
    library.write_bytes(b'compiled-current-build')
    (module.parent / 'signals.json').write_text('{}')
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    metadata = {'source_root': str(source), 'source_commit': 'current',
                'rtl_root': str(root / 'rtl'), 'parameters': {'HasBpuFlush': True},
                'observation_config': str(config), 'observation_config_sha256': digest(config),
                'dut_library_sha256': digest(library),
                'rtl_sha256': {'Frontend.sv': digest(root / 'rtl/Frontend.sv')}}
    if layout == 'selected_vcs':
        metadata.update(simulator='vcs', rtl_root=str(selected / 'rtl'),
                        rtl_build_info={'commit': metadata.pop('source_commit')},
                        observation_sha256=metadata.pop('observation_config_sha256'),
                        rtl_file_sha256=metadata.pop('rtl_sha256'),
                        input_file_sha256={str(selected / 'rtl/Frontend.sv'): digest(selected / 'rtl/Frontend.sv')})
    if tamper == 'compile_receipt':
        key = 'rtl_file_sha256' if layout == 'selected_vcs' else 'rtl_sha256'
        metadata[key]['Frontend.sv'] = 'tampered'
    (root / 'bpu_function_build.json').write_text(json.dumps(metadata))
    monkeypatch.setattr(bpu_rtl_dut, 'SOURCE_ROOT', source)
    monkeypatch.setitem(bpu_rtl_dut.SOURCE_ROOT_PROVENANCE, 'source_head', 'current')
    monkeypatch.setattr(bpu_tage_config_scenarios, 'rtl_hashes',
                        lambda directory, top: {top + '.sv': digest(Path(directory) / 'rtl' / (top + '.sv'))})
    if tamper == 'library':
        library.write_bytes(b'another-build')
    elif tamper == 'reachable_rtl':
        (selected / 'rtl/Frontend.sv').write_text('module Frontend; wire changed; endmodule\n')
    topology = SimpleNamespace(build_root=selected, build_id='current-build')
    if tamper:
        with pytest.raises(PreconditionBlocked, match='provenance mismatch'):
            validate_sc_frontend_build(root, module, topology)
    else:
        result = validate_sc_frontend_build(root, module, topology)
        assert result['top'] == 'Frontend' and all(result['checks'].values())


def test_SC_external_receiver_evidence_requires_all_real_source_masks(proof_dir):
    for family in ('mbtb', 'provider'):
        record(28, 'external_' + family, 'sc_module')
    assert point(28)['status'] == 'PARTIAL'
    for m, t in ((0, 0), (1, 0), (0, 1)):
        record(28, f'external_sources_mbtb{m}_tage{t}', 'bpu')
    assert point(28)['status'] == 'PARTIAL'
    record(28, 'external_sources_mbtb1_tage1', 'bpu')
    assert point(28)['status'] == 'PROVED'
