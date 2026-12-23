from types import SimpleNamespace

import pytest

from env import bpu_flush_scenarios
from env.transactions import GoldenTraceSource
from env.bpu_tage_directed_scenarios import TOP_PC, top_lookup, top_train
from env.bpu_tage_frontend_scenarios import prove_frontend_completion
from env.bpu_tage_proof import PreconditionBlocked, ProofRecorder


def test_training_and_prediction_preserve_every_policy_index():
    dut = SimpleNamespace(inputs={
        'io_train_branches_0_bits_cfiPosition': 5,
        'io_fromMainBtb_result_0_valid': 1,
        'io_fromMainBtb_result_0_bits_cfiPosition': 5,
    })
    indices = set()
    for offset in range(128):
        pc = TOP_PC + offset
        train = top_train(dut, pc)
        lookup = top_lookup(dut, pc)
        reconstructed = (pc & ~15) + train['io_train_branches_0_bits_cfiPosition']
        assert reconstructed == pc
        assert lookup['io_fromMainBtb_result_0_bits_cfiPosition'] == pc & 15
        assert lookup['io_fromMainBtb_s1_positions_0'] == pc & 15
        assert train['io_train_meta_mbtb_entries_0_0_position'] == pc & 15
        indices.add(reconstructed & 127)
    assert indices == set(range(128))


def test_training_trace_attaches_after_arm_and_before_redirect(monkeypatch):
    calls = []
    env = SimpleNamespace(bpu_flush_observer=SimpleNamespace(transactions=[]),
                          backend_model=SimpleNamespace(
                              _latest_non_stale_redirect_drive_context=lambda: {'ftq_value': 1}))
    source = GoldenTraceSource(path='training.json')

    def arm(target_env, **options):
        assert target_env is env
        assert all(options[name] == 0 for name in options if name.endswith('_flush_enable'))
        calls.append('arm')

    class LoadTrace:
        def __init__(self, trace_source):
            assert trace_source is source

        def run(self, target_env):
            assert target_env is env
            assert calls == ['arm']
            calls.append('trace')

    class Redirect:
        def __init__(self, transaction):
            assert transaction.target_pc == 0x81000000

        def run(self, target_env):
            assert target_env is env
            assert calls == ['arm', 'trace']
            calls.append('redirect')
            return True

    def wait(target_env, previous_count):
        assert target_env is env and previous_count == 0
        assert calls == ['arm', 'trace', 'redirect']
        calls.append('completion')

    monkeypatch.setattr(bpu_flush_scenarios, 'api_Frontend_arm_bpu_context_flush', arm)
    monkeypatch.setattr(bpu_flush_scenarios, 'LoadGoldenTraceSequence', LoadTrace)
    monkeypatch.setattr(bpu_flush_scenarios, 'InjectRedirectSequence', Redirect)
    monkeypatch.setattr(bpu_flush_scenarios, '_wait_for_transaction', wait)

    bpu_flush_scenarios._resync_to_training_entry(
        env, 'training', context_rebase=True, target_pc=0x81000000, golden_source=source)

    assert calls == ['arm', 'trace', 'redirect', 'completion']


def test_trained_entries_include_zero_tag_and_not_taken_counter():
    from env.bpu_tage_frontend_scenarios import _trained_tables
    table = SimpleNamespace(path='tables_0', tag_width=13, entry_counter_width=3)
    memory = SimpleNamespace(path='entry', bank=0, way=1)
    topology = SimpleNamespace(tables=[table], storage=lambda *args: [memory])
    valid_bit = 1 << (table.tag_width + table.entry_counter_width)
    # Valid tag=0/counter=0 is occupied; nonzero data without valid is not.
    words = {'entry': [valid_bit, valid_bit | 7, 7, 0]}
    assert _trained_tables(topology, words) == {'tables_0': [[0, 0, 1], [0, 1, 1]]}


def test_multisite_training_trace_matches_encoded_control_flow():
    base = 0x81001004
    outcomes = [bool((i // 16) & 1) for i in range(64)]
    image, trace = bpu_flush_scenarios._utage_training_program(base, outcomes, branch_sites=16)
    branch_pcs = {int(item['pc'], 16) for item in trace if item['kind'] == 'branch'}
    assert len(branch_pcs) == 16
    assert {(pc >> 1) & 3 for pc in branch_pcs} == {0, 1, 2, 3}
    for index, item in enumerate(trace):
        pc, instr, target = (int(item[key], 16) for key in ('pc', 'instr', 'target_pc'))
        assert int.from_bytes(image.payload[pc - base:pc - base + 4], 'little') == instr
        if item['kind'] == 'branch':
            imm = (((instr >> 31) & 1) << 12 | ((instr >> 7) & 1) << 11
                   | ((instr >> 25) & 63) << 5 | ((instr >> 8) & 15) << 1)
            offset = imm - (1 << 13) if imm & (1 << 12) else imm
            assert target == pc + (offset if item['taken'] else 4)
        else:
            imm = (((instr >> 31) & 1) << 20 | ((instr >> 12) & 255) << 12
                   | ((instr >> 20) & 1) << 11 | ((instr >> 21) & 1023) << 1)
            offset = imm - (1 << 21) if imm & (1 << 20) else imm
            assert target == pc + offset
        if index + 1 < len(trace):
            assert target == int(trace[index + 1]['pc'], 16)
    assert int.from_bytes(image.payload[2048:2052], 'little') == bpu_flush_scenarios._NOP
    assert int.from_bytes(image.payload[-4:], 'little') == bpu_flush_scenarios._WFI


@pytest.mark.parametrize('compact', [False, True])
def test_module_sample_decoder_preserves_all_edges(tmp_path, compact):
    import gzip
    import json
    from env.bpu_rtl_dut import read_session_samples
    records = [{'cycle': 0, 'before': {'a': 0, 'b': 1 << 100}, 'after': {'a': 1, 'b': 0}},
               {'cycle': 1, 'before': {'a': 1, 'b': 0}, 'after': {'a': 0, 'b': 3}}]
    path = tmp_path / 'samples.jsonl.gz'
    with gzip.open(path, 'wt') as stream:
        if compact:
            stream.write(json.dumps({'schema': 'bpu-module-samples/v2', 'outputs': ['a', 'b']}) + '\n')
        for record in records:
            value = ([record['cycle'], list(record['before'].values()), list(record['after'].values())]
                     if compact else record)
            stream.write(json.dumps(value) + '\n')
    assert list(read_session_samples(path)) == records


def completion_case(tmp_path, *, early_done=False, missing_cycle=False):
    topology = SimpleNamespace(completion_offset=513,
                               tables=[SimpleNamespace(path=f'tables_{index}') for index in range(8)])
    samples = []
    for offset in range(514):
        if missing_cycle and offset == 256:
            continue
        entries_done = int(offset == 0 or offset >= 513)
        tables = {table.path + '.' + pin: entries_done if pin == 'io_entryResetDone' else int(0 < offset < 513)
                  for table in topology.tables for pin in ('io_entryResetDone', 'io_usefulResetInFlight')}
        samples.append({'cycle': 100 + offset, 'context': int(offset == 0), 'flushing': 1,
                        'done': int(offset >= (512 if early_done else 513)), 'tables': tables})
    transaction = {'expected_mask': 0x59, 'predictor_completion': {
        'tage': {'low_seen': True, 'high_after_low': True, 'completion_cycle': 613}}}
    recorder = ProofRecorder('frontend_completion_unit', tmp_path, run_id='unit')
    recorder.build_id = 'unit'
    return recorder, topology, samples, transaction


def test_frontend_completion_requires_exact_all_table_handshake(tmp_path):
    recorder, topology, samples, transaction = completion_case(tmp_path)
    samples[-1]['flushing'] = 0
    prove_frontend_completion(recorder, topology, samples, transaction)
    assert recorder.records[0]['status'] == 'PROVED'


def test_frontend_completion_rejects_early_done(tmp_path):
    recorder, topology, samples, transaction = completion_case(tmp_path, early_done=True)
    with pytest.raises(AssertionError, match='frontend_done_equals_all_tables_512'):
        prove_frontend_completion(recorder, topology, samples, transaction)
    assert recorder.records[0]['status'] == 'FAIL'


def test_frontend_completion_rejects_incomplete_sampling(tmp_path):
    recorder, topology, samples, transaction = completion_case(tmp_path, missing_cycle=True)
    with pytest.raises(PreconditionBlocked, match='complete_frontend_scan_window_observed'):
        prove_frontend_completion(recorder, topology, samples, transaction)
    assert recorder.records[0]['status'] == 'PRECONDITION_BLOCKED'


def _payload_topology(monkeypatch):
    import re
    from env import bpu_tage_observations
    from env.bpu_tage_directed_scenarios import TRAINING_PAYLOAD_FIELDS
    # Represent every source group as one retained leaf. RTL text also retains
    # debug groups, so their accidentally missing probes must block validation.
    leaves = {f't{stage}_{field}': 0 for stage, fields in TRAINING_PAYLOAD_FIELDS.items() for field in fields}
    monkeypatch.setattr(bpu_tage_observations, 'rtl_text', lambda *args: ' '.join(leaves))

    def paths(pattern):
        found = [name for name in leaves if re.fullmatch(pattern, name)]
        if not found:
            raise bpu_tage_observations.ObservabilityBlocked(pattern)
        return found

    return SimpleNamespace(module='Tage', build_root='unused', paths=paths,
                           read=lambda sample, name: sample[name]), leaves


def test_training_payload_clear_checker_rejects_one_residual_field(tmp_path, monkeypatch):
    from env.bpu_tage_directed_scenarios import assert_training_payload_cleared
    topology, sample = _payload_topology(monkeypatch)
    sample['t2_rawTag'] = 1
    recorder = ProofRecorder('payload_residual', tmp_path, run_id='unit')
    recorder.build_id = 'unit'
    with pytest.raises(AssertionError, match='t2_rawTag_cleared_at_T_edge'):
        with recorder.case(19, 'payload', 'tage_module') as evidence:
            evidence.precondition('inflight', True)
            evidence.event('flush')
            assert_training_payload_cleared(topology, sample, evidence)
    assert recorder.records[0]['status'] == 'FAIL'


def test_retained_payload_without_observation_cannot_pass(monkeypatch):
    from env.bpu_tage_directed_scenarios import training_payload_paths
    from env.bpu_tage_observations import ObservabilityBlocked
    topology, sample = _payload_topology(monkeypatch)
    # Keep t3_startPc in RTL, but lose its probe.
    import re
    old_paths = topology.paths
    topology.paths = lambda pattern: ([] if re.fullmatch(pattern, 't3_startPc') else old_paths(pattern))
    # Model the real topology's fail-closed paths() behavior.
    def paths(pattern):
        found = topology.paths(pattern)
        if not found:
            raise ObservabilityBlocked(pattern)
        return found
    checked = SimpleNamespace(module='Tage', build_root='unused', paths=paths)
    with pytest.raises(ObservabilityBlocked, match='t3_startPc'):
        training_payload_paths(checked)


@pytest.mark.parametrize('has_s2', [False, True])
def test_external_input_stimulus_uses_actual_stage_ports(has_s2):
    from env.bpu_tage_directed_scenarios import external_stage_activity
    pins = {'io_enable': 1, 'io_stageCtrl_s0_fire': 1, 'io_stageCtrl_s1_fire': 1}
    if has_s2:
        pins['io_stageCtrl_s2_fire'] = 1
    dut = SimpleNamespace(inputs=pins)
    events = [external_stage_activity(dut, tick) for tick in range(6)]
    assert all(event.keys() <= pins.keys() for event in events)
    assert {event['io_stageCtrl_s1_fire'] for event in events} == {0, 1}
    assert all(event['io_stageCtrl_s0_fire'] == 0 for event in events)
    if has_s2:
        assert {event['io_stageCtrl_s2_fire'] for event in events} == {0, 1}


@pytest.mark.parametrize('invalid', [None, 'failed', 'disabled', 'wrong_source', 'wrong_commit', 'missing'])
def test_tage_build_info_identity_validates_generation_receipt(tmp_path, monkeypatch, invalid):
    import hashlib
    import json
    from env import bpu_tage_observations as observations
    source = tmp_path / 'source'
    build = source / 'build-bpu-flush'
    build.mkdir(parents=True)
    monkeypatch.setattr(observations, 'SOURCE_ROOT', source)
    monkeypatch.setattr(observations, 'SOURCE_ROOT_PROVENANCE', {'source_head': 'test-commit'})
    receipt = build / 'build-info.json'
    info = {'status': 'success', 'exit_status': 0, 'config': 'BPUFlushDefaultOnConfig', 'commit': 'test-commit'}
    if invalid == 'failed':
        info['status'] = 'failed'
    elif invalid == 'disabled':
        info['config'] = 'DefaultConfig'
    elif invalid == 'wrong_source':
        monkeypatch.setattr(observations, 'SOURCE_ROOT', tmp_path / 'other')
    elif invalid == 'wrong_commit':
        info['commit'] = 'stale-commit'
    if invalid != 'missing':
        receipt.write_text(json.dumps(info))
    if invalid is None:
        assert observations.build_manifest_identity(build) == hashlib.sha256(receipt.read_bytes()).hexdigest()
    else:
        with pytest.raises(observations.ObservabilityBlocked):
            observations.build_manifest_identity(build)



def test_tage_signal_group_cache_preserves_members_and_invalidates_on_export():
    import re
    from env.bpu_tage_observations import TageTopology, ObservabilityBlocked
    topology = TageTopology.__new__(TageTopology)
    topology.module = 'Tage'
    topology.signals = {}
    topology.observations = {}
    topology.widths = {}
    topology._path_cache = {}
    topology._export('t0_fire', 1)
    topology._export('t1_fire', 1)
    topology._export('s0_fire', 1)
    pattern = r't[0-3]_fire'
    expected = [name for name in topology.signals if re.fullmatch(pattern, name)]
    assert topology.paths(pattern) == expected
    cached = topology._path_cache[pattern]
    returned = topology.paths(pattern)
    returned.clear()
    assert topology.paths(pattern) == expected
    assert topology._path_cache[pattern] is cached
    topology._export('t2_fire', 1)
    assert topology.paths(pattern) == ['t0_fire', 't1_fire', 't2_fire']
    with pytest.raises(ObservabilityBlocked, match='required group missing'):
        topology.paths('missing_group')
