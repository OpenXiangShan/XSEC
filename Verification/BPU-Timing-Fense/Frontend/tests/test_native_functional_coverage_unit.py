"""Acceptance guards: native bins must never be credited for invalid verdicts."""
from copy import deepcopy

import pytest

from env.native_functional_coverage import accepted_points, generate_sv


def verdict(tmp_path):
    record = tmp_path / 'simulation.json'
    record.write_text('{}')
    case = dict(status='PASS', dynamic_evidence=True,
                simulations=[dict(record=str(record), errors=[])])
    point = dict(point='BPU-01', status='PASS', expected_test_count=1, tests=[case])
    return dict(module='bpu', run_id=tmp_path.name, run_directory=str(tmp_path),
                run_binding=dict(state='FINISHED', pytest_rc=0,
                                 frontend_simulator='vcs', module_simulator='vcs'),
                status='PASS', errors=[], tests={'case': case},
                executed_tests=1, planned_tests=1, hit=1, total=1, points=[point])


def test_verified_verdict_can_sample(tmp_path):
    data = verdict(tmp_path)
    assert accepted_points(data, 'bpu', tmp_path, [{'point': 'BPU-01'}]) == data['points']


@pytest.mark.parametrize('kind', ['foreign_run', 'failed_process', 'non_vcs', 'report_errors',
                                  'skipped_test', 'no_dynamic', 'missing_semantic_bin',
                                  'foreign_evidence', 'missing_test', 'wrong_plan', 'incomplete_point'])
def test_invalid_verdict_cannot_sample(tmp_path, kind):
    data = deepcopy(verdict(tmp_path))
    if kind == 'foreign_run': data['run_id'] = 'old_run'
    if kind == 'failed_process': data['run_binding']['pytest_rc'] = 1
    if kind == 'non_vcs': data['run_binding']['module_simulator'] = 'verilator'
    if kind == 'report_errors': data['errors'] = ['missing evidence']
    if kind == 'skipped_test': data['tests']['case']['status'] = 'SKIP'
    if kind == 'no_dynamic': data['points'][0]['tests'][0]['dynamic_evidence'] = False
    if kind == 'missing_semantic_bin': data['points'][0]['missing_bins'] = ['flush']
    if kind == 'foreign_evidence': data['points'][0]['tests'][0]['simulations'][0]['record'] = '/tmp/old.json'
    if kind == 'missing_test': data['planned_tests'] = 2
    if kind == 'wrong_plan': data['points'][0]['point'] = 'BPU-99'
    if kind == 'incomplete_point': data['points'][0]['status'] = 'INCOMPLETE'
    with pytest.raises(ValueError):
        accepted_points(data, 'bpu', tmp_path, [{'point': 'BPU-01'}])


def test_sv_bins_are_explicit_and_no_startup_sampling():
    sv = generate_sv({'bpu': [{'point': 'BPU-01'}, {'point': 'BPU-02'}],
                      'ras': [{'point': 'RAS-01'}]})
    assert sv.count('covergroup ') == 2
    assert 'bins BPU_01 = {1};' in sv
    assert 'bins BPU_02 = {2};' in sv
    assert 'bins RAS_01 = {1};' in sv
    assert sv.count('.sample(point_id)') == 2
    assert sv.index('rc = $fscanf') < sv.index('.sample(point_id)')
