"""Proof bookkeeping regressions. These do not construct a compiled DUT."""
import pytest
from types import SimpleNamespace
from env import bpu_tage_proof as proof
from env.bpu_tage_directed_scenarios import TOP_PC, policy_setup_pc


def recorder(tmp_path, name, *, campaign='module', instances=('tables_0', 'tables_1')):
    result = proof.ProofRecorder(name, tmp_path, run_id='unit', campaign=campaign)
    result.build_id = 'build'
    result.instances = list(instances)
    return result


def prove(rec, point, subcase, scope, *, instance=None):
    with rec.case(point, subcase, scope, instance=instance) as evidence:
        evidence.precondition('nonempty_initial_state', True)
        evidence.event('real_stimulus')
        evidence.check('expected_result', True)


def test_frontend_failure_does_not_downgrade_module_proof(tmp_path):
    module = recorder(tmp_path, 'module')
    for instance in module.instances:
        prove(module, 1, 'full_storage', 'tage_table', instance=instance)
    frontend = recorder(tmp_path, 'frontend', campaign='frontend')
    with pytest.raises(proof.PreconditionBlocked):
        with frontend.case(1, 'trained_all_tables', 'frontend') as evidence:
            evidence.precondition('natural_training_reachable', False)
    outcomes = [{'testcase': 'test_frontend_tage_integration.py::training',
                 'proof_campaign': 'frontend', 'points': ['TAGE-01'], 'phase': 'call',
                 'outcome': 'failed', 'reason': 'PRECONDITION_BLOCKED: training'}]
    result = proof.summarize(tmp_path, 'unit', outcomes)
    assert result['points'][0]['status'] == 'PROVED'
    assert result['campaigns']['module']['total_points'] == 29
    assert result['campaigns']['frontend']['proved_points'] == 0
    assert result['points'][-1]['point'] == 'TAGE-30'
    assert result['points'][-1]['status'] != 'PROVED'
    assert result['points'][-1]['missing']


def test_table_proof_requires_every_actual_instance(tmp_path):
    module = recorder(tmp_path, 'module')
    prove(module, 1, 'full_storage', 'tage_table', instance='tables_0')
    point = proof.summarize(tmp_path, 'unit')['points'][0]
    assert point['status'] != 'PROVED'
    assert point['missing'] == [{'scope': 'tage_table', 'subcase': 'full_storage', 'instance': 'tables_1'}]


def test_shared_scan_records_checks_and_transaction_for_each_point(tmp_path):
    module = recorder(tmp_path, 'shared', instances=('tables_0',))
    with module.cases([(1, 'full_storage'), (4, 'exact_scan')], 'tage_table', instance='tables_0') as evidence:
        evidence.precondition('all_rows_nonzero', True)
        evidence.event('one_physical_scan')
        evidence.check('all_rows_zero', True)
        evidence.record.setdefault('flush_transactions', []).append({'trigger_cycle': 10, 'completion_cycle': 523})
    first, second = module.records
    assert first['point'] != second['point']
    assert first['transaction_id'] == second['transaction_id']
    assert first['flush_transactions'] == second['flush_transactions']
    assert all(r['status'] == 'PROVED' and r['assertions'] for r in module.records)


def test_shared_scan_failure_cannot_create_passed_point(tmp_path):
    module = recorder(tmp_path, 'shared_failure')
    with pytest.raises(AssertionError):
        with module.cases([(1, 'full_storage'), (4, 'exact_scan')], 'tage_table', instance='tables_0') as evidence:
            evidence.precondition('all_rows_nonzero', True)
            evidence.event('one_physical_scan')
            evidence.check('all_rows_zero', False)
    assert all(r['status'] == 'FAIL' for r in module.records)


def test_bpu_evidence_cannot_be_replaced_by_frontend_quiet_pass(tmp_path):
    frontend = recorder(tmp_path, 'old_mask', campaign='frontend')
    prove(frontend, 29, 'quiet', 'frontend')
    result = proof.summarize(tmp_path, 'unit')
    assert result['points'][-1]['point'] == 'TAGE-30'
    assert result['points'][-1]['status'] != 'PROVED'
    bpu = recorder(tmp_path, 'bpu', campaign='bpu')
    for subcase in ('quiet', 'active', 'selected_dispatch'):
        prove(bpu, 29, subcase, 'bpu_top')
    result = proof.summarize(tmp_path, 'unit')
    assert result['points'][-1]['point'] == 'TAGE-30'
    assert result['points'][-1]['status'] != 'PROVED'
    assert result['campaigns']['bpu']['proved_points'] == 1
    assert result['campaigns']['module']['proved_points'] == 0


def test_policy_setup_cannot_leave_alternate_at_policy_sets():
    topology = SimpleNamespace(tables=[SimpleNamespace(banks=4, sets=512),
                                       SimpleNamespace(banks=2, sets=256)])
    policy_pcs = [TOP_PC + index for index in range(128)]
    allocation_pc = policy_setup_pc(topology, policy_pcs)
    assert allocation_pc is not None
    for table in topology.tables:
        bank_bits = (table.banks - 1).bit_length()
        policy_sets = {(pc >> bank_bits) & (table.sets - 1) for pc in policy_pcs}
        assert (allocation_pc >> bank_bits) & (table.sets - 1) not in policy_sets


def test_external_isolation_requires_both_consumed_input_paths(tmp_path):
    module = recorder(tmp_path, 'external')
    prove(module, 30, 'external_result', 'tage_module')
    point = next(p for p in proof.summarize(tmp_path, 'unit')['points'] if p['point'] == 'TAGE-30')
    assert point['status'] == 'PARTIAL'
    assert point['missing'] == [{'scope': 'tage_module', 'subcase': 'external_positions', 'instance': None}]
    prove(module, 30, 'external_positions', 'tage_module')
    point = next(p for p in proof.summarize(tmp_path, 'unit')['points'] if p['point'] == 'TAGE-30')
    assert point['status'] == 'PROVED'


def test_changed_design_or_checklist_invalidates_old_proof(tmp_path, monkeypatch):
    module = recorder(tmp_path, 'before_design_update')
    for instance in module.instances:
        prove(module, 1, 'full_storage', 'tage_table', instance=instance)
    assert proof.summarize(tmp_path, 'unit')['points'][0]['status'] == 'PROVED'
    original = proof.contract_hashes()
    monkeypatch.setattr(proof, 'contract_hashes', lambda: {**original, 'design': 'changed'})
    assert proof.summarize(tmp_path, 'unit')['points'][0]['status'] == 'NOT_RUN'
