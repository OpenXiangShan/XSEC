"""Integrity checks for the generic module runner's evidence acceptance boundary."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from env import module_run_evidence as evidence
from ucagent_delta import module_campaign as campaign


def load(path):
    return json.loads(path.read_text())


@pytest.fixture
def saved_run(tmp_path, monkeypatch):
    run = tmp_path / 'run'
    source = tmp_path / 'source'
    source.mkdir()
    run.mkdir()
    monkeypatch.setenv('TB_MODULE_RUN_ROOT', str(run))
    monkeypatch.setattr(evidence, '_CURRENT_TEST', None)
    point = {'point': 'UBTB-01', 'title': 'clear entries', 'trigger': 'flush',
             'expectation': 'zero', 'document_line': 1}
    monkeypatch.setattr(campaign, 'definitions', lambda module: [point])
    evidence.write_json(run / 'source_snapshot.json', {'files': {}})
    evidence.write_json(run / 'run_manifest.json', {'run_id': run.name})
    evidence.write_json(run / 'dut_binding.json', {'source_root': str(source)})
    tests = [{'nodeid': f'test_ubtb_functions.py::test_clear[{cfg}]', 'test': f'test_clear[{cfg}]',
              'points': ['UBTB-01'], 'requires_dynamic': True} for cfg in ('fast', 'normal')]
    evidence.write_json(run / 'function_point_plan.json', {'module': 'ubtb', 'points': [point], 'tests': tests})
    for i, test in enumerate(tests):
        rtl = tmp_path / f'build_{i}/rtl'
        rtl.mkdir(parents=True)
        (rtl / 'Counter.sv').write_text(f'module Counter; /* configuration {i} */ endmodule\n')
        directory = run / f'proof/dut_{i}'
        directory.mkdir(parents=True)
        evidence.write_json(directory / 'interface.json', {'module': 'Counter', 'rtl_root': str(rtl),
                                                          'source_root': str(source)})
        dut = SimpleNamespace(module='Counter', build_root=rtl.parent, directory=directory)
        coverage = run / f'coverage/Counter_{i}.dat'
        coverage.parent.mkdir(exist_ok=True)
        coverage.write_text(f"C '\x01f\x02{rtl / 'Counter.sv'}\x01t\x02line\x01l\x021' {i}\n")
        waveform = run / f'waveforms/Counter_{i}.fst'
        waveform.parent.mkdir(exist_ok=True)
        waveform.write_bytes(b'fixture-waveform')
        evidence.set_current_test(test['nodeid'])
        prefix = directory / 'run_0001'
        evidence.write_json(directory / 'stimulus_0001.json', {'cycles': [{'reset': 1}]})
        (directory / 'samples_0001.jsonl').write_text('{"cycle":0,"after":{"count":0}}\n')
        evidence.write_json(prefix.with_suffix('.artifacts.json'), {'coverage': str(coverage), 'waveform': str(waveform)})
        evidence.write_json(prefix.with_suffix('.exit.json'), {'returncode': 0, 'timed_out': False})
        evidence.start_simulation(dut, prefix, coverage, waveform)
        evidence.finish_simulation(dut)
        evidence.write_json(run / f'proof/outcomes/{i}.json', {'testcase': test['nodeid'], 'phase': 'call',
                           'outcome': 'passed', 'points': test['points'], 'properties': {}})
    junit = run / 'junit/ubtb.xml'
    junit.parent.mkdir()
    junit.write_text('<testsuite>' + ''.join(f'<testcase name="{t["test"]}" />' for t in tests) + '</testsuite>')
    return run


def test_valid_variants_are_separate_builds(saved_run):
    report = campaign.build_report(saved_run, 'ubtb')
    assert report['status'] == 'PASS' and report['hit'] == report['total'] == 1
    assert len(report['builds']) == len(report['native_code_coverage']) == 2
    assert sorted(row['metrics']['line']['hit'] for row in report['native_code_coverage']) == [0, 1]
    assert all(row['metrics']['line']['total'] == 1 for row in report['native_code_coverage'])
    assert report['frontend_event_bins'] == 'NOT_APPLICABLE_NO_FRONTEND_RECORDER'
    assert report['formal_signoff'] is False


@pytest.mark.parametrize('problem', ['missing_sample', 'changed_rtl', 'wrong_source', 'missing_case',
                                    'junit_failure', 'junit_skip', 'simulator_failure', 'missing_wave',
                                    'unmapped_missing_case', 'changed_proof'])
def test_incomplete_or_failed_evidence_never_passes(saved_run, problem):
    if problem == 'missing_sample':
        next(saved_run.glob('proof/dut_*/samples*')).unlink()
    elif problem == 'missing_wave':
        next(saved_run.glob('waveforms/*')).unlink()
    elif problem == 'changed_rtl':
        identity = load(next(saved_run.glob('proof/builds/*.json')))
        (Path(identity['rtl_root']) / 'Counter.sv').write_text('changed RTL')
    elif problem == 'wrong_source':
        evidence.write_json(saved_run / 'dut_binding.json', {'source_root': '/foreign/source'})
    elif problem in ('missing_case', 'unmapped_missing_case'):
        (saved_run / 'proof/outcomes/0.json').unlink()
        if problem == 'unmapped_missing_case':
            plan = load(saved_run / 'function_point_plan.json')
            plan['tests'][0]['points'] = []
            evidence.write_json(saved_run / 'function_point_plan.json', plan)
    elif problem in ('junit_failure', 'junit_skip'):
        path = saved_run / 'junit/ubtb.xml'
        path.write_text(path.read_text().replace(' />', '><failure /></testcase>' if problem == 'junit_failure'
                                                else '><skipped /></testcase>', 1))
    elif problem == 'simulator_failure':
        # Even a ledger claiming PASS cannot conceal a failing process exit.
        ledger = next(saved_run.glob('proof/simulations/*.json'))
        record = load(ledger)
        path = Path(record['files']['exit']['path'])
        evidence.write_json(path, {'returncode': 1, 'timed_out': False})
        record['files']['exit']['sha256'] = evidence.digest(path)
        evidence.write_json(ledger, record)
    elif problem == 'changed_proof':
        outcome = saved_run / 'proof/outcomes/0.json'
        data = load(outcome)
        data['properties']['scenario_proof'] = str(saved_run / 'proof/missing.json')
        evidence.write_json(outcome, data)
    report = campaign.build_report(saved_run, 'ubtb')
    assert report['status'] != 'PASS'
    assert report['points'][0]['status'] != 'PASS' or problem == 'unmapped_missing_case'


def test_unregistered_dat_cannot_inflate_coverage(saved_run):
    dat = next(saved_run.glob('coverage/*.dat'))
    (saved_run / 'coverage/foreign.dat').write_text(dat.read_text().replace("' 0", "' 999"))
    report = campaign.build_report(saved_run, 'ubtb')
    assert len(report['unbound_coverage']) == 1
    assert len(report['native_code_coverage']) == 2
    assert sorted(row['metrics']['line']['hit'] for row in report['native_code_coverage']) == [0, 1]


def test_frontend_evidence_has_distinct_observations(saved_run, monkeypatch):
    plan = load(saved_run / 'function_point_plan.json')
    test = plan['tests'][0]
    build = saved_run.parent / 'frontend-build'
    rtl = build / 'rtl'
    rtl.mkdir(parents=True)
    (rtl / 'Frontend.sv').write_text('module Frontend; endmodule')
    package = build / 'pylib/Frontend/__init__.py'
    package.parent.mkdir(parents=True)
    package.write_text('# fixture package')
    (package.parent / 'libUTFrontend.so').write_bytes(b'fixture-library')
    wrapper = package.parent / 'Frontend_top.sv'
    wrapper.write_text('module Frontend_top; Frontend subject(); endmodule')
    source = load(saved_run / 'dut_binding.json')['source_root']
    evidence.write_json(build / 'bpu_function_build.json', {'source_root': source})
    coverage = saved_run / 'coverage/frontend.dat'
    coverage.write_text(f"C '\x01f\x02{rtl / 'Frontend.sv'}\x01t\x02line\x01l\x021' 1\n"
                        f"C '\x01f\x02{wrapper}\x01t\x02line\x01l\x021' 1\n")
    waveform = saved_run / 'waveforms/frontend.fst'
    waveform.write_bytes(b'fixture-waveform')
    observations = saved_run / 'funcov/frontend.funcov.json'
    evidence.write_json(observations, {'checker_status': 'PASS', 'testcase_name': test['test'],
                                     'run_binding': {'run_id': saved_run.name}})
    ledger = evidence.start_frontend(SimpleNamespace(_frontend_module_path=str(package)), build,
                                    coverage=coverage, waveform=waveform, testcase=test['nodeid'])
    evidence.finish_frontend(ledger, observations=observations)
    report = campaign.build_report(saved_run, 'ubtb')
    assert report['status'] == 'PASS'
    assert len(report['builds']) == 3
    assert [r['source_role'] for r in report['native_code_coverage']].count('VERIFICATION_WRAPPER') == 1
    assert 'frontend_observations' in load(ledger)['files']
    assert 'samples' not in load(ledger)['files']
    observations.write_text('{}')
    assert campaign.build_report(saved_run, 'ubtb')['status'] != 'PASS'


@pytest.mark.parametrize('module', campaign.MODULES)
def test_catalog_reads_actual_function_document(module):
    test, spec = campaign.catalog(module)
    assert test.is_file() and spec.is_file()
    assert all(path.is_file() for path in campaign.test_files(module))
    points = campaign.definitions(module)
    assert points and len({p['point'] for p in points}) == len(points)
    assert all(p['point'].startswith(campaign.PREFIX[module] + '-') for p in points)


def test_fencetime_campaign_includes_source_checks_and_execution_inputs():
    files = campaign.test_files('fencetime')
    assert [path.name for path in files] == [
        'test_fencetime_functions.py', 'test_fencetime_source_contracts.py', 'test_fencetime_system.py']
    assert len(campaign.definitions('fencetime')) == 40
    assert all(point['point'].startswith('FTIME-') for point in campaign.definitions('fencetime'))
    assert all(campaign.source_role(path, 'fencetime') == 'EXECUTION_INPUT' for path in files)
    dynamic = SimpleNamespace(path=files[0], fixturenames=['ftime_decode'])
    source_only = SimpleNamespace(path=files[1], fixturenames=['source_evidence'])
    assert campaign.requires_dynamic(dynamic, 'fencetime')
    assert not campaign.requires_dynamic(source_only, 'fencetime')


def test_undocumented_module_rejected():
    with pytest.raises(ValueError, match='Unsupported ONLY_MODULE'):
        campaign.catalog('unknown')


@pytest.mark.parametrize('shared', [True, False])
def test_shared_proof_requires_exact_fixture_instance(saved_run, shared):
    ledgers = sorted(saved_run.glob('proof/simulations/*.json'))
    first = load(ledgers[0])
    first['fixture_id'] = 'shared-proof-instance'
    evidence.write_json(ledgers[0], first)
    other = load(ledgers[1])['testcase']
    ledgers[1].unlink()
    for path in saved_run.glob('proof/outcomes/*.json'):
        outcome = load(path)
        if outcome['testcase'] == other:
            outcome['fixture_ids'] = ['shared-proof-instance' if shared else 'unrelated-fixture']
            evidence.write_json(path, outcome)
    report = campaign.build_report(saved_run, 'ubtb')
    assert (report['status'] == 'PASS') == shared


def test_missing_inputs_cli_still_produces_incomplete_report(tmp_path):
    import subprocess
    import sys
    result = subprocess.run([sys.executable, str(campaign.FRONTEND / 'scripts/report_module_function_coverage.py'),
                             '--run', str(tmp_path), '--module', 'ubtb'], capture_output=True, text=True)
    assert result.returncode == 2
    report = load(tmp_path / 'module_report.json')
    assert report['status'] == 'INCOMPLETE' and report['errors']
    assert (tmp_path / 'module_report.html').is_file()


@pytest.mark.parametrize('execution_input', [True, False])
def test_only_executed_inputs_are_invalidated_by_concurrent_edits(saved_run, monkeypatch, execution_input):
    path = saved_run.parent / 'concurrently_changed.py'
    path.write_text('# before')
    frozen = saved_run / 'sources/concurrently_changed.py'
    frozen.parent.mkdir()
    frozen.write_bytes(path.read_bytes())
    evidence.write_json(saved_run / 'source_snapshot.json', {'files': {str(path): {
        'snapshot': str(frozen), 'sha256': evidence.digest(path)}}})
    monkeypatch.setattr(campaign, 'source_role', lambda path, module:
                        'EXECUTION_INPUT' if execution_input else 'REFERENCE_ONLY')
    path.write_text('# after')
    report = campaign.build_report(saved_run, 'ubtb')
    assert (report['status'] == 'PASS') != execution_input
    if not execution_input:
        assert report['non_execution_source_changes'][0]['path'] == str(path)
    # Archived snapshots are immutable even when the original was reference-only.
    frozen.write_text('# altered snapshot')
    assert campaign.build_report(saved_run, 'ubtb')['status'] != 'PASS'


def test_disabled_configuration_cannot_be_credited_as_refresh(saved_run):
    """标注HasBpuFlush=false不能把任意disabled运行算成刷新验证。"""
    for path in (saved_run / 'proof/builds').glob('*.json'):
        data = load(path)
        data['build_manifest'] = {'parameters': {'HasBpuFlush': False}}
        evidence.write_json(path, data)
    for ledger in (saved_run / 'proof/simulations').glob('*.json'):
        record = load(ledger)
        record['build']['sha256'] = evidence.digest(Path(record['build']['path']))
        evidence.write_json(ledger, record)
    report = campaign.build_report(saved_run, 'ubtb')
    assert report['status'] != 'PASS'
    assert report['hit'] == 0
    assert any('requires HasBpuFlush=true' in error for error in report['errors'])


def test_aggregate_explicit_exclusion_changes_only_requested_scope(tmp_path):
    import importlib.util
    script = campaign.FRONTEND / 'scripts/run_all_function_delta_coverage.py'
    spec = importlib.util.spec_from_file_location('campaign_aggregate', script)
    aggregate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aggregate)
    selected = [m for m in campaign.MODULES if m != 'commonhr']
    index = {'started_at': '2026-11-06', 'module_order': selected,
             'excluded_modules': ['commonhr'], 'modules': {}}
    report = aggregate.gather(tmp_path, index)
    assert len(report['modules']) == len(campaign.MODULES) - 1
    assert report['functional_coverage']['total'] == sum(len(campaign.definitions(m)) for m in selected)
    # Counts follow the current user-selected catalogs; PHR disabled-mode
    # requirements were removed from the enabled-only campaign.
    phr_ids = {point['point'] for point in campaign.definitions('phr')}
    assert len(phr_ids) == 22 and not {'PHR-22', 'PHR-23'} & phr_ids
    assert report['excluded_modules'] == ['commonhr']
    assert all(m['module'] != 'commonhr' for m in report['modules'])
    assert report['status'] == 'INCOMPLETE'
    # Replacement runs retain their original absolute artifact identities;
    # HTML must also link to a sibling run directory without relocating it.
    sibling = tmp_path.parent / (tmp_path.name + '_rerun')
    sibling.mkdir()
    (sibling / 'module_report.html').write_text('retained report')
    report['modules'][0]['run_dir'] = str(sibling)
    assert '../' + sibling.name + '/module_report.html' in aggregate.render(tmp_path, report)


def test_registered_symlink_dependency_keeps_exact_source_identity(saved_run):
    ledger = next((saved_run / 'proof/simulations').glob('*.json'))
    record = load(ledger)
    build_path = Path(record['build']['path'])
    identity = load(build_path)
    generated = Path(identity['rtl_root']) / 'Counter.sv'
    dependency = saved_run.parent / 'registered_dependency/Counter.sv'
    dependency.parent.mkdir()
    generated.rename(dependency)
    generated.symlink_to(dependency)
    coverage = Path(record['files']['coverage']['path'])
    coverage.write_text(coverage.read_text().replace(str(generated), str(dependency)))
    record['files']['coverage']['sha256'] = evidence.digest(coverage)
    evidence.write_json(ledger, record)
    report = campaign.build_report(saved_run, 'ubtb')
    assert report['status'] == 'PASS', report['errors']
    assert any(row['source'] == str(dependency) for row in report['native_code_coverage'])
    # A foreign file with the same basename is still rejected.
    coverage.write_text(coverage.read_text().replace(str(dependency), '/foreign/Counter.sv'))
    record['files']['coverage']['sha256'] = evidence.digest(coverage)
    evidence.write_json(ledger, record)
    assert campaign.build_report(saved_run, 'ubtb')['status'] != 'PASS'


@pytest.mark.parametrize('condition', ['missing_bin', 'all_bins', 'changed_sample', 'wrong_run', 'oracle_failure', 'unproven_constraint'])
def test_commonhr_semantic_bins_gate_point_status(saved_run, monkeypatch, condition):
    from env import bpu_commonhr_coverage as bins
    plan = load(saved_run / 'function_point_plan.json')
    plan['module'] = 'commonhr'
    plan['points'][0]['point'] = 'CHR-20'
    for test in plan['tests']:
        test['points'] = ['CHR-20']
    evidence.write_json(saved_run / 'function_point_plan.json', plan)
    monkeypatch.setattr(campaign, 'definitions', lambda module: plan['points'])
    (saved_run / 'junit/commonhr.xml').write_bytes((saved_run / 'junit/ubtb.xml').read_bytes())
    for path in (saved_run / 'proof/outcomes').glob('*.json'):
        outcome = load(path)
        outcome['points'] = ['CHR-20']
        evidence.write_json(path, outcome)
    for path in (saved_run / 'proof/simulations').glob('*.json'):
        record = load(path)
        build_path = Path(record['build']['path'])
        build = load(build_path)
        build['module'] = 'CommonHR'
        evidence.write_json(build_path, build)
        record['build']['sha256'] = evidence.digest(build_path)
        interface_path = Path(record['interface']['path'])
        interface = load(interface_path)
        interface['module'] = 'CommonHR'
        evidence.write_json(interface_path, interface)
        record['interface']['sha256'] = evidence.digest(interface_path)
        record['module'] = 'CommonHR'
        sample = Path(record['files']['samples']['path'])
        sample.write_text('{"before":{},"after":{}}\n')
        record['files']['samples']['sha256'] = evidence.digest(sample)
        if condition == 'changed_sample':
            sample.write_text('{"before":{},"after":{"tampered":1}}\n')
        if condition == 'wrong_run':
            record['run_id'] = 'foreign'
        evidence.write_json(path, record)
    monkeypatch.setattr(bins, 'required_commonhr_bins', lambda point: {'necessary'})
    monkeypatch.setattr(bins, 'unreachable_r1_s3', lambda root: None if condition == 'unproven_constraint' else {'bin': 'r1_s3', 'classification': 'UNIT_FIXTURE_ONLY'})
    def collect(cycles, samples):
        if condition == 'oracle_failure':
            raise AssertionError('DUT mismatch')
        return {} if condition == 'missing_bin' else {'necessary': [{'cycle': 0, 'phase': 'after'}]}
    monkeypatch.setattr(bins, 'collect_commonhr_bins', collect)
    report = campaign.build_report(saved_run, 'commonhr')
    assert (report['status'] == 'PASS') == (condition == 'all_bins')
    point = report['points'][0]
    assert 'necessary' in point['required_bins']
    if condition == 'missing_bin':
        assert point['status'] == 'INCOMPLETE' and point['missing_bins'] == ['necessary']
        assert all(case['status'] == 'PASS' for case in point['tests'])



def test_phr_tagged_pass_without_required_semantic_bins_stays_incomplete(saved_run, monkeypatch):
    """Real dynamic evidence and passing tags cannot bypass PHR semantic bins."""
    plan = load(saved_run / 'function_point_plan.json')
    point = dict(plan['points'][0], point='PHR-01')
    plan.update(module='phr', points=[point])
    for case in plan['tests']:
        case['points'] = ['PHR-01']
    evidence.write_json(saved_run / 'function_point_plan.json', plan)
    monkeypatch.setattr(campaign, 'definitions', lambda module: [point])
    for path in (saved_run / 'proof/outcomes').glob('*.json'):
        row = load(path)
        row['points'] = ['PHR-01']
        evidence.write_json(path, row)
    (saved_run / 'junit/phr.xml').write_text((saved_run / 'junit/ubtb.xml').read_text())
    report = campaign.build_report(saved_run, 'phr')
    assert report['test_counts'] == {'PASS': 2}
    assert report['status'] == 'INCOMPLETE'
    assert report['points'][0]['missing_bins'] == ['physical:all_bits_dirty_clear:52', 'physical:all_bits_dirty_clear:532']
    assert report['hit'] == 0 and report['total'] == 1


@pytest.mark.parametrize('module,accepted', [('ittage', True), ('sc', False), ('tage', False)])
def test_ittage_accepts_only_unexecuted_sc_parking_body(tmp_path, monkeypatch, module, accepted):
    monkeypatch.setattr(campaign, 'FRONTEND', tmp_path)
    current = tmp_path / 'env/bpu_flush_scenarios.py'
    current.parent.mkdir()
    frozen = tmp_path / 'frozen.py'
    source = ('CONST = 1\n'
              'def _park_sc_training(env):\n    return 1\n'
              'def _train_sc_provider(env):\n    return _park_sc_training(env)\n'
              'def _train_ittage(env):\n    return 7\n')
    frozen.write_text(source)
    current.write_text(source.replace('    return 1', '    return 2'))
    assert bool(campaign.unrelated_shared_source_edit(current, frozen, module)) == accepted


@pytest.mark.parametrize('change', ['ittage', 'constant', 'signature', 'decorator', 'other_caller', 'import'])
def test_sc_parking_exception_never_accepts_executed_source_change(tmp_path, monkeypatch, change):
    monkeypatch.setattr(campaign, 'FRONTEND', tmp_path)
    current = tmp_path / 'env/bpu_flush_scenarios.py'
    current.parent.mkdir()
    frozen = tmp_path / 'frozen.py'
    source = ('CONST = 1\n'
              'def _park_sc_training(env):\n    return 1\n'
              'def _train_sc_provider(env):\n    return _park_sc_training(env)\n'
              'def _train_ittage(env):\n    return 7\n')
    frozen.write_text(source)
    changed = source.replace('    return 1', '    return 2')
    if change == 'ittage': changed = changed.replace('return 7', 'return 8')
    if change == 'constant': changed = changed.replace('CONST = 1', 'CONST = 2')
    if change == 'signature': changed = changed.replace('_park_sc_training(env):', '_park_sc_training(env, extra=1):')
    if change == 'decorator': changed = changed.replace('def _park_sc_training', '@decorate\ndef _park_sc_training')
    if change == 'other_caller': changed = changed.replace('return 7', 'return _park_sc_training(env)')
    if change == 'import': changed = 'import other\n' + changed
    current.write_text(changed)
    assert campaign.unrelated_shared_source_edit(current, frozen, 'ittage') is None


def test_sc_directed_sources_are_reference_only_for_ittage():
    for name in ('bpu_sc_proof.py', 'bpu_sc_scenarios.py'):
        path = campaign.FRONTEND / 'env' / name
        assert campaign.source_role(path, 'ittage') == 'REFERENCE_ONLY'
        assert campaign.source_role(path, 'sc') == 'EXECUTION_INPUT'


def test_vcs_native_database_retained_without_verilator_point_mapping(saved_run):
    ledger = next(saved_run.glob('proof/simulations/*.json'))
    record = load(ledger)
    old_path = Path(record['files']['coverage']['path'])
    database = old_path.with_suffix('.vdb')
    database.mkdir()
    (database / 'coverage.xml').write_text('<native-vcs-counters/>')
    old_path.unlink()
    record['coverage'] = str(database)
    record['files']['coverage'] = evidence._reference(database)
    evidence.write_json(ledger, record)
    report = campaign.build_report(saved_run, 'ubtb')
    assert report['status'] == 'PASS', report['errors']
    assert len(report['native_vcs_coverage']) == 1
    assert report['native_vcs_coverage'][0]['status'] == 'RETAINED_NOT_QUANTIFIED'
    assert len(report['native_code_coverage']) == 1
    assert 'VCS_VDB' in campaign.render_html(report)
    (database / 'coverage.xml').write_text('<changed/>')
    assert campaign.build_report(saved_run, 'ubtb')['status'] != 'PASS'


def test_fencetime_version_point_needs_verified_static_proof():
    cases = [{'dynamic_evidence': False, 'verified_static_points': ['FTIME-44']}]
    assert campaign.point_has_required_evidence('fencetime', 'FTIME-44', cases)
    assert not campaign.point_has_required_evidence('fencetime', 'FTIME-13', cases)
    assert not campaign.point_has_required_evidence('fencetime', 'FTIME-34', cases)
    assert not campaign.point_has_required_evidence('fencetime', 'FTIME-44',
                                                   [{'dynamic_evidence': True}])
