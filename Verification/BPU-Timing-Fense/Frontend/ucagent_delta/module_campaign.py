"""Generic module functional campaigns; independent of single-build RTL deltas.

A PASS means all mapped planned tests passed with retained dynamic evidence.
It is scenario coverage, never a formal proof or an implicit all-code 100%.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import ast
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

from env.module_run_evidence import digest, write_json

MODULES = ('bpu', 'abtb', 'ubtb', 'mbtb', 'ras', 'uras', 'tage', 'utage',
           'ittage', 'phr', 'commonhr', 'sc', 'fencetime')
PREFIX = {m: m.upper() for m in MODULES} | {'commonhr': 'CHR', 'fencetime': 'FTIME'}
FRONTEND = Path(__file__).resolve().parents[1]
WORKSPACE = FRONTEND.parents[4]
POINT = re.compile(r'(?<![A-Z])(?:BPU|ABTB|UBTB|MBTB|RAS|URAS|TAGE|UTAGE|ITTAGE|PHR|CHR|SC|FTIME)-\d+(?!\d)')
FIELDS = re.compile(r'\x01([^\x02]+)\x02([^\x01]*)')
ADDITIONAL_TESTS = {'fencetime': ('test_fencetime_source_contracts.py', 'test_fencetime_system.py')}
UBTB_DESIGN_INPUTS = tuple(WORKSPACE / relative for relative in (
    'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/02-uBTB设计分析与刷新方案.md',
    'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/02-uBTBCheckList.md',
))


def catalog(module):
    if module not in MODULES:
        raise ValueError(f'Unsupported ONLY_MODULE={module}; choose from {", ".join(MODULES)}')
    test = FRONTEND / f'tests/test_{module}_functions.py'
    document = WORKSPACE / f'XiangShan-BPU/function-list/{module}.md'
    return test, document


def test_files(module):
    """Return every pytest file executed as part of a module campaign."""
    test, _ = catalog(module)
    extra = (FRONTEND / 'tests' / name for name in ADDITIONAL_TESTS.get(module, ()))
    return (test, *extra)


def definitions(module):
    _, spec = catalog(module)
    result = []
    for number, line in enumerate(spec.read_text().splitlines(), 1):
        cells = line.split('|')
        if len(cells) < 5:
            continue
        match = re.match(r'\s*(' + PREFIX[module] + r'-\d+)\s+(.+)', cells[1])
        if match:
            result.append({'point': match[1], 'title': match[2].strip(),
                           'trigger': cells[2].strip(), 'expectation': cells[3].strip(),
                           'document_line': number})
    ids = [r['point'] for r in result]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError(f'Empty or duplicate function points: {spec}')
    return result


def point_has_required_evidence(module, point, cases):
    """Respect explicit static-only requirements without relaxing behavior points."""
    if module == 'fencetime' and point == 'FTIME-44':
        return any(point in case.get('verified_static_points', []) for case in cases)
    return any(case['dynamic_evidence'] for case in cases)


def item_points(item):
    """Prefer explicit declarations; never map every integration test to all rows."""
    props = dict(item.user_properties)
    marker = item.get_closest_marker('function_points')
    params = getattr(getattr(item, 'callspec', None), 'params', {})
    raw = props.get('function_points')
    if raw is None and marker:
        raw = marker.args
    if raw is None:
        raw = params.get('cases', params.get('points', params.get('point')))
    if raw is None:
        raw = item.name
    ids = set(POINT.findall(str(raw)))
    # SC declares integer points. Convert only when supplied explicitly in the
    # actual point(s) parameter, never arbitrary numeric stimulus parameters.
    match = re.match(r'test_([a-z]+)_functions\.py$', Path(str(item.path)).name)
    module = match[1] if match else None
    if not ids and module in PREFIX and ('point' in params or 'points' in params):
        value = params.get('points', params.get('point'))
        values = value if isinstance(value, (list, tuple, set)) else [value]
        ids.update(f'{PREFIX[module]}-{int(n):02}' for n in values if isinstance(n, int))
    # Supplementary uBTB functions deliberately carry a semantic numeric ID.
    match = re.match(r'test_ubtb_(\d{2})_', item.originalname or item.name)
    if match:
        ids.add('UBTB-' + match[1])
    return sorted(ids)


def requires_dynamic(item, module):
    if any(name == 'env' or 'dut' in name for name in item.fixturenames):
        return True
    # FENCE.TIME component fixtures have descriptive names (ftime_decode,
    # ftime_fence, ...) rather than a generic *_dut fixture.
    return module == 'fencetime' and Path(str(item.path)).name in ('test_fencetime_functions.py', 'test_fencetime_system.py')


def collect_items(config, items):
    for item in items:
        ids = item_points(item)
        if ids and not dict(item.user_properties).get('function_points'):
            item.user_properties.append(('function_points', ','.join(ids)))
    run = os.getenv('TB_MODULE_RUN_ROOT')
    module = os.getenv('TB_MODULE_NAME')
    if not run or module not in MODULES:
        return
    root = Path(run).resolve()
    rows = [{'nodeid': item.nodeid, 'test': item.name, 'points': item_points(item),
             'requires_dynamic': requires_dynamic(item, module)}
            for item in items]
    path = root / ('function_point_plan.json' if os.getenv('TB_MODULE_PLAN_ONLY') == '1'
                   else 'selected_test_plan.json')
    write_json(path, {'schema': 'module-functional-plan/v1', 'module': module,
                     'points': definitions(module), 'tests': rows})


def source_role(path, module):
    """Separate executed stimulus/assertions from other modules and report tools."""
    path = Path(path).resolve()
    tests = {path.resolve() for path in test_files(module)}
    _, spec = catalog(module)
    if module == 'ubtb' and path in UBTB_DESIGN_INPUTS:
        return 'EXECUTION_INPUT'
    if path in tests | {spec.resolve(), (FRONTEND / 'tests/conftest.py').resolve(),
                FRONTEND / 'conftest.py', FRONTEND / 'Frontend_api.py', FRONTEND / 'Frontend_env.py',
                FRONTEND / 'frontend_sim.py', FRONTEND / 'frontend_sim_pytest.py',
                FRONTEND / 'scripts/run_vcs_pytest.py'}:
        return 'EXECUTION_INPUT'
    # ITTAGE never imports/runs the SC-only proof or directed scenarios.
    # These are archived reference inputs, not this campaign's execution.
    if module == 'ittage' and path.parent == FRONTEND / 'env' and path.name in {
            'bpu_sc_proof.py', 'bpu_sc_scenarios.py'}:
        return 'REFERENCE_ONLY'
    if path.parent == FRONTEND / 'env' or path.suffix == '.scala':
        return 'EXECUTION_INPUT'
    if path.parent == FRONTEND / 'scripts' and path.name.startswith('build_'):
        return 'EXECUTION_INPUT'
    if path.parent == FRONTEND / 'ucagent_delta' or path.name in {
            'run_function_delta_coverage.sh', 'run_pytest_with_log.sh',
            'report_module_function_coverage.py', 'report_function_points.py', 'ucagent_delta.py'}:
        return 'REPORTING_OR_ORCHESTRATION'
    return 'REFERENCE_ONLY'



def unrelated_shared_source_edit(path, frozen, module):
    """Recognize only the reviewed SC parking body outside an ITTAGE run.

    Keep all imports, constants, dispatch, signatures, decorators, ITTAGE
    routines and other function bodies identical. Any broader change still
    fails provenance validation. Snapshot bytes are verified by the caller.
    """
    path = Path(path).resolve()
    if (module != 'ittage' or path != FRONTEND / 'env/bpu_flush_scenarios.py'):
        return None
    try:
        trees = [ast.parse(Path(p).read_text()) for p in (frozen, path)]
        for tree in trees:
            matches = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == '_park_sc_training']
            if len(matches) != 1:
                return None
            # This helper is called only by the unchanged SC provider trainer.
            callers = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                       and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                               and call.func.id == '_park_sc_training' for call in ast.walk(node))}
            if callers != {'_train_sc_provider'}:
                return None
            matches[0].body = []
        if ast.dump(trees[0], include_attributes=False) == ast.dump(trees[1], include_attributes=False):
            return 'SC_ONLY_PARKING_BODY; ITTAGE dispatch and execution AST unchanged'
    except (OSError, SyntaxError):
        return None
    return None


def snapshot_sources(run, module):
    tests = test_files(module)
    _, spec = catalog(module)
    paths = {*tests, spec, FRONTEND.parent.parent / 'scala/xiangshan/frontend/bpu/MicroBtbFlushVerification.scala',
             FRONTEND.parent.parent / 'scala/xiangshan/frontend/bpu/PhrConfigurationMain.scala'}
    for directory in ('env', 'tests', 'scripts', 'ucagent_delta'):
        paths.update((FRONTEND / directory).glob('*.py'))
    if module == 'ubtb':
        paths.update(UBTB_DESIGN_INPUTS)
        if os.getenv('TB_UBTB_SOURCE_ROOT'):
            production = Path(os.environ['TB_UBTB_SOURCE_ROOT']).resolve()
            paths.update((production / 'src/main/scala/xiangshan/frontend/bpu/ubtb').glob('*.scala'))
    if module == 'utage':
        paths.update(WORKSPACE / relative for relative in (
            'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/05-uTAGE设计分析与刷新方案.md',
            'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/05-uTAGECheckList.md'))
        if os.getenv('TB_BPU_SOURCE_ROOT'):
            production = Path(os.environ['TB_BPU_SOURCE_ROOT']).resolve()
            paths.update((production / 'src/main/scala/xiangshan/frontend/bpu/utage').glob('*.scala'))
            paths.add(production / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala')
    if module == 'commonhr':
        # Freeze the design basis and the exact top-level constraints used for
        # the unreachable-combination classification in this campaign.
        paths.update(WORKSPACE / relative for relative in (
            'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/12-CommonHR设计分析与刷新方案.md',
            'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/12-CommonHRCheckList.md'))
        if os.getenv('TB_BPU_SOURCE_ROOT'):
            production = Path(os.environ['TB_BPU_SOURCE_ROOT']).resolve()
            paths.update(production / relative for relative in (
                'src/main/scala/xiangshan/frontend/bpu/Bpu.scala',
                'src/main/scala/xiangshan/frontend/bpu/history/commonhr/CommonHR.scala'))
    if module == 'phr':
        paths.update(WORKSPACE / relative for relative in (
            'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/11-PHR设计分析与刷新方案.md',
            'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/11-PHRCheckList.md'))
        if os.getenv('TB_BPU_SOURCE_ROOT'):
            production = Path(os.environ['TB_BPU_SOURCE_ROOT']).resolve()
            paths.update(production / relative for relative in (
                'src/main/scala/xiangshan/frontend/bpu/Bpu.scala',
                'src/main/scala/xiangshan/frontend/bpu/history/phr/Phr.scala',
                'src/main/scala/xiangshan/frontend/bpu/history/phr/Helpers.scala',
                'src/main/scala/xiangshan/frontend/bpu/history/phr/Bundles.scala',
                'src/main/scala/xiangshan/frontend/bpu/Parameters.scala'))
    if module == 'fencetime':
        paths.update(WORKSPACE / relative for relative in (
            'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/13-FENCE.TIME指令实现方案.md',
            'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/13-FENCE.TIMECheckList.md'))
        selected_source = Path(os.getenv('TB_FENCETIME_SOURCE_ROOT',
                                        os.getenv('TB_BPU_SOURCE_ROOT', str(WORKSPACE / 'XiangShan-rtl-refresh')))).resolve()
        paths.update(selected_source / relative for relative in (
            'src/main/scala/xiangshan/backend/decode/DecodeUnit.scala',
            'src/main/scala/xiangshan/backend/fu/Fence.scala',
            'src/main/scala/xiangshan/backend/fu/FuConfig.scala',
            'src/main/scala/xiangshan/backend/rename/Rename.scala',
            'src/main/scala/xiangshan/backend/dispatch/Dispatch.scala',
            'src/main/scala/xiangshan/backend/rob/Rob.scala',
            'src/main/scala/xiangshan/XSCore.scala',
            'src/main/scala/xiangshan/frontend/Frontend.scala',
            'src/main/scala/xiangshan/package.scala',
            'rocket-chip/src/main/scala/rocket/Instructions.scala'))
    paths.update(FRONTEND / name for name in ('conftest.py', 'Frontend_api.py', 'Frontend_env.py',
                 'frontend_sim.py', 'frontend_sim_pytest.py'))
    paths.add(FRONTEND / 'tools/export_vcs_signal_inventory.py')
    paths.update(FRONTEND / 'scripts' / name for name in
                 ('run_function_delta_coverage.sh', 'run_pytest_with_log.sh', 'run_vcs_pytest.py'))
    snapshots = {}
    for path in sorted(paths):
        if not path.is_file():
            continue
        target = run / 'sources' / path.relative_to(WORKSPACE)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        snapshots[str(path.resolve())] = {'sha256': digest(path), 'snapshot': str(target),
                                        'role': source_role(path, module)}
    write_json(run / 'source_snapshot.json', {'module': module, 'files': snapshots})


def _verify_ref(ref, run):
    path = Path(ref['path']).resolve()
    if not path.is_relative_to(run) or not path.exists() or digest(path) != ref['sha256']:
        raise ValueError(f'changed, missing or foreign run artifact: {path}')
    return path


def _metrics(points):
    return {kind: {'hit': sum(count > 0 for key, count in points.items() if key[0] == kind),
                   'total': sum(key[0] == kind for key in points)}
            for kind in ('line', 'branch', 'expr', 'toggle')}


def build_report(run, module):
    run = Path(run).resolve()
    catalog(module)
    plan = json.loads((run / 'function_point_plan.json').read_text())
    manifest = json.loads((run / 'run_manifest.json').read_text())
    if plan['module'] != module or manifest['run_id'] != run.name:
        raise ValueError('plan/run identity mismatch')
    snapshot = json.loads((run / 'source_snapshot.json').read_text())
    errors = []
    if manifest.get('pytest_rc', 0) != 0:
        errors.append('pytest process did not complete successfully')
    if plan['points'] != definitions(module):
        errors.append('plan function points differ from documented definitions')
    non_execution_changes = []
    for name, ref in snapshot['files'].items():
        try:
            _verify_ref({'path': ref['snapshot'], 'sha256': ref['sha256']}, run)
            current = digest(Path(name)) if Path(name).is_file() else None
            if current != ref['sha256']:
                scope = unrelated_shared_source_edit(name, ref['snapshot'], module)
                if source_role(name, module) == 'EXECUTION_INPUT' and not scope:
                    raise ValueError('current execution input differs from snapshot')
                non_execution_changes.append({'path': name, 'frozen_sha256': ref['sha256'],
                                              'current_sha256': current, 'role': source_role(name, module),
                                              'reviewed_scope': scope})
        except (OSError, ValueError) as exc:
            errors.append(f'source changed during run: {name}: {exc}')
    outcome_files = sorted((run / 'proof/outcomes').glob('*.json'))
    outcomes = ([json.loads(p.read_text()) for p in outcome_files] if outcome_files else
                json.loads((run / 'funcov/pytest_outcomes.json').read_text()))
    phases = defaultdict(list)
    for row in outcomes:
        phases[row['testcase']].append(row)
    junit = list(ET.parse(run / f'junit/{module}.xml').iter('testcase'))
    junit_by_name = {c.get('name'): c for c in junit}
    if len(junit_by_name) != len(junit):
        errors.append('duplicate JUnit names')
    planned = {t['nodeid']: t for t in plan['tests']}
    if len(planned) != len(plan['tests']) or not planned:
        errors.append('empty or duplicate planned tests')
    unexpected = set(phases) - set(planned)
    if unexpected:
        errors.append(f'unplanned test outcomes: {sorted(unexpected)}')
    known_points = {p['point'] for p in plan['points']}
    by_test = defaultdict(list)
    builds = {}
    inputs = [run / name for name in ('function_point_plan.json', 'run_manifest.json',
              'source_snapshot.json', 'dut_binding.json', f'junit/{module}.xml')] + outcome_files
    archive_hashes = {str(p): digest(p) for p in inputs}
    archive_hashes.update({ref['snapshot']: ref['sha256'] for ref in snapshot['files'].values()})
    registered_coverage = {}
    dut_binding = json.loads((run / 'dut_binding.json').read_text())
    selected_source = Path(dut_binding['source_root']).resolve()
    for name, expected in dut_binding.get('dut_artifact_sha256', {}).items():
        try:
            if digest(Path(name)) != expected:
                raise ValueError('DUT binding hash mismatch')
        except (OSError, ValueError) as exc:
            errors.append(f'selected DUT artifact changed: {name}: {exc}')
    for path in sorted((run / 'proof/simulations').glob('*.json')):
        record = json.loads(path.read_text())
        problems = []
        try:
            if record['run_id'] != run.name or record['testcase'] not in planned:
                raise ValueError('simulation belongs to another test/run')
            build_path = _verify_ref(record['build'], run)
            interface_path = _verify_ref(record['interface'], run)
            identity = json.loads(build_path.read_text())
            interface = json.loads(interface_path.read_text())
            if record['module'] != identity['module'] or interface.get('module') != record['module']:
                raise ValueError('simulation/interface/build module mismatch')
            if not identity.get('source_root') or Path(identity['source_root']).resolve() != selected_source:
                raise ValueError('simulation source root differs from selected source')
            rtl_root = Path(identity['rtl_root']).resolve()
            if not identity['rtl_sha256']:
                raise ValueError('empty RTL identity')
            if build_path.stem not in builds:
                for filename, expected in identity['rtl_sha256'].items():
                    if digest(rtl_root / filename) != expected:
                        raise ValueError(f'RTL changed: {rtl_root / filename}')
                for filename, expected in (identity.get('binary_sha256', {}) | identity.get('runtime_sha256', {}) | identity.get('frontend_wrapper_sha256', {})).items():
                    if digest(Path(filename)) != expected:
                        raise ValueError(f'simulator executable or verification input changed: {filename}')
                    if Path(filename).resolve().is_relative_to(run):
                        archive_hashes[filename] = expected
                parameters = identity.get('build_manifest', {}).get('parameters', {})
                if 'HasBpuFlush' in parameters and parameters['HasBpuFlush'] is not True:
                    raise ValueError('module refresh campaign requires HasBpuFlush=true')
                if identity.get('build_manifest', {}).get('evidence_scope') == 'commonhr_pc_observation':
                    from scripts.build_commonhr_pc_observe import verification_source, RELATIVE_SOURCE
                    production = selected_source / RELATIVE_SOURCE
                    receipt = identity['build_manifest']
                    expected = hashlib.sha256(verification_source(production.read_text()).encode()).hexdigest()
                    if (digest(production) != receipt.get('production_source_sha256')
                            or expected != receipt.get('verification_source_sha256')
                            or receipt.get('parameters', {}).get('HasBpuFlush') is not True):
                        raise ValueError('CommonHR PC verification source differs from the read-only production transform')
                if identity['module'] == 'MicroBtbFlushVerification':
                    from scripts.build_ubtb_flush_verification import fingerprint
                    manifest_identity = identity['build_manifest'].get('identity')
                    if fingerprint(selected_source, parameters['UseFastTrain'], parameters['EnableTargetFix']) != manifest_identity:
                        raise ValueError('uBTB production source/harness/configuration fingerprint changed')
            if record['status'] != 'PASS':
                raise ValueError('simulation not complete: ' + str(record.get('errors', [])))
            required = (('frontend_observations', 'exit') if record.get('kind') == 'frontend'
                        else ('stimulus', 'samples', 'exit', 'artifacts'))
            for key in (*required, 'coverage', 'waveform'):
                if key not in record.get('files', {}):
                    raise ValueError('missing ' + key)
            for kind, ref in record['files'].items():
                actual = _verify_ref(ref, run)
                archive_hashes[str(actual)] = ref['sha256']
            if record.get('kind') == 'frontend':
                observations = json.loads(Path(record['files']['frontend_observations']['path']).read_text())
                expected_name = planned[record['testcase']]['test']
                if (observations.get('checker_status') != 'PASS'
                        or observations.get('testcase_name') != expected_name
                        or (observations.get('run_binding') or {}).get('run_id') != run.name):
                    raise ValueError('Frontend observation checker/test/run binding mismatch')
            exit_data = json.loads(Path(record['files']['exit']['path']).read_text())
            if exit_data.get('returncode') != 0 or exit_data.get('timed_out'):
                raise ValueError('simulator failed or timed out')
            builds[build_path.stem] = identity
            registered_coverage[str(Path(record['files']['coverage']['path']).resolve())] = build_path.stem
            for ref in (record['build'], record['interface']):
                archive_hashes[ref['path']] = ref['sha256']
        except (OSError, KeyError, ValueError) as exc:
            problems.append(str(exc))
        archive_hashes[str(path)] = digest(path)
        entry = {'record': str(path), 'errors': problems}
        by_test[record.get('testcase')].append(entry)
        fixture_id = record.get('fixture_id')
        if fixture_id:
            for nodeid, rows in phases.items():
                if nodeid != record.get('testcase') and any(fixture_id in row.get('fixture_ids', []) for row in rows):
                    by_test[nodeid].append(entry | {'shared_fixture_id': fixture_id})
        errors.extend(problems)
    test_results = {}
    for nodeid, definition in planned.items():
        observed = phases.get(nodeid, [])
        call = [p for p in observed if p['phase'] == 'call']
        problems = [p for p in observed if p['outcome'] in ('failed', 'error')]
        result = ('FAIL' if problems else 'PASS' if len(call) == 1 and call[0]['outcome'] == 'passed'
                  else 'INCOMPLETE')
        case = junit_by_name.get(definition['test'])
        if case is None:
            result = 'INCOMPLETE'
        elif case.find('failure') is not None or case.find('error') is not None:
            result = 'FAIL'
        elif case.find('skipped') is not None:
            result = 'INCOMPLETE'
        # Runtime function-point properties can enrich declared collection IDs.
        ids = sorted(set(definition['points']) | {p for row in observed for p in row['points']})
        if set(ids) - known_points:
            errors.append(f'undocumented function points: {nodeid}: {sorted(set(ids) - known_points)}')
        sims = by_test.get(nodeid, [])
        dynamic = bool(sims) and all(not entry['errors'] for entry in sims)
        requires_dynamic = definition.get('requires_dynamic', False) or any(
            row.get('properties', {}).get('coverage_kind') in ('dut', 'dut_boundary') for row in observed)
        if requires_dynamic and not dynamic and result == 'PASS':
            result = 'INCOMPLETE'
        attached_errors = []
        verified_static_points = set()
        for phase in observed:
            for key, value in phase.get('properties', {}).items():
                if not key.endswith('_proof'):
                    continue
                try:
                    proof_path = Path(str(value)).resolve()
                    if not proof_path.is_relative_to(run):
                        raise ValueError('proof outside this run')
                    proof = json.loads(proof_path.read_text())
                    if proof.get('status') not in ('PASS', 'PROVED'):
                        raise ValueError('attached proof did not pass')
                    archive_hashes[str(proof_path)] = digest(proof_path)
                    if (module == 'fencetime' and key == 'fencetime_static_proof'
                            and proof.get('schema') == 'fencetime-source-version-proof/v1'
                            and proof.get('point') == 'FTIME-44'
                            and phase.get('properties', {}).get('coverage_kind') == 'source_only'):
                        verified_static_points.add('FTIME-44')
                    for field in ('stimulus', 'samples', 'source_binding', 'control_stimulus',
                                  'control_samples', 'assertion_binding'):
                        if proof.get(field):
                            path = (proof_path.parent / proof[field]).resolve()
                            if not path.is_relative_to(run) or not path.is_file():
                                raise ValueError(f'missing attached proof artifact: {path}')
                            archive_hashes[str(path)] = digest(path)
                except (OSError, ValueError) as exc:
                    attached_errors.append(f'{key}: {exc}')
        if attached_errors:
            result = 'INCOMPLETE'
            errors.extend(attached_errors)
        test_results[nodeid] = {'test': definition['test'], 'points': ids, 'status': result,
                                'dynamic_evidence': dynamic,
                                'verified_static_points': sorted(verified_static_points) if not attached_errors else [],
                                'simulations': sims}
    semantic_bins = {}
    semantic_unreachable = []
    if module == 'commonhr':
        from env.bpu_commonhr_coverage import collect_commonhr_bins, frontend_commonhr_bins, unreachable_r1_s3
        # Only traces whose test passed and whose existing artifact/build/run
        # binding was verified above can contribute semantic coverage.
        replayed = {}
        for nodeid, result in test_results.items():
            if result['status'] != 'PASS' or not result['dynamic_evidence']:
                continue
            for entry in result['simulations']:
                if entry['errors']:
                    continue
                path = entry['record']
                record = json.loads(Path(path).read_text())
                try:
                    if record.get('kind') == 'frontend':
                        observations = json.loads(Path(record['files']['frontend_observations']['path']).read_text())
                        for point in result['points']:
                            bins = frontend_commonhr_bins(observations, point)
                            for name, hits in bins.items():
                                semantic_bins.setdefault(point, {}).setdefault(name, []).extend(
                                    h | {'record': path} for h in hits)
                    elif record['module'] == 'CommonHR':
                        if path not in replayed:
                            cycles = json.loads(Path(record['files']['stimulus']['path']).read_text())['cycles']
                            rows = [json.loads(line) for line in Path(record['files']['samples']['path']).read_text().splitlines()]
                            samples = [(row['before'], row['after']) for row in rows]
                            replayed[path] = collect_commonhr_bins(cycles, samples)
                        for point in result['points']:
                            for name, hits in replayed[path].items():
                                semantic_bins.setdefault(point, {}).setdefault(name, []).extend(
                                    h | {'record': path} for h in hits[:4])
                except (OSError, KeyError, ValueError, AssertionError) as exc:
                    errors.append(f'CommonHR semantic replay rejected {nodeid}: {exc}')
                    result['status'] = 'INCOMPLETE'
        unreachable = unreachable_r1_s3(selected_source)
        if unreachable:
            semantic_unreachable.append(unreachable)
    if module == 'phr':
        from env.bpu_phr_coverage import collect_phr_bins, frontend_phr_bins
        replayed = {}
        for nodeid, result in test_results.items():
            if result['status'] != 'PASS' or not result['dynamic_evidence']:
                continue
            for entry in result['simulations']:
                if entry['errors']:
                    continue
                path = entry['record']
                record = json.loads(Path(path).read_text())
                try:
                    if path not in replayed:
                        if record.get('kind') == 'frontend':
                            observations = json.loads(Path(record['files']['frontend_observations']['path']).read_text())
                            replayed[path] = frontend_phr_bins(observations)
                        elif record['module'] == 'Phr':
                            identity = json.loads(Path(record['build']['path']).read_text())
                            replayed[path] = collect_phr_bins(record, identity)
                        else:
                            replayed[path] = {}
                    for point in result['points']:
                        for name, hits in replayed[path].items():
                            semantic_bins.setdefault(point, {}).setdefault(name, []).extend(
                                hit | {'record': path} for hit in hits)
                except (OSError, KeyError, ValueError, AssertionError) as exc:
                    errors.append(f'PHR semantic replay rejected {nodeid}: {exc}')
                    result['status'] = 'INCOMPLETE'
    point_rows = []
    for definition in plan['points']:
        cases = [c for c in test_results.values() if definition['point'] in c['points']]
        status = ('FAIL' if any(c['status'] == 'FAIL' for c in cases) else
                  'PASS' if cases and all(c['status'] == 'PASS' for c in cases)
                  and point_has_required_evidence(module, definition['point'], cases) else 'INCOMPLETE')
        extra = {}
        if module == 'commonhr':
            from env.bpu_commonhr_coverage import required_commonhr_bins
            required = required_commonhr_bins(definition['point'])
            if definition['point'] == 'CHR-20' and not semantic_unreachable:
                required.add('constraint:r1_s3_disjoint')
            actual = semantic_bins.get(definition['point'], {})
            missing = sorted(required - actual.keys())
            if status == 'PASS' and missing:
                status = 'INCOMPLETE'
            extra = {'required_bins': sorted(required), 'verified_hit_bins': sorted(required & actual.keys()),
                     'missing_bins': missing, 'bin_evidence': {k: actual[k] for k in sorted(required & actual.keys())},
                     'unreachable_bins': semantic_unreachable if definition['point'] == 'CHR-20' else []}
        if module == 'phr':
            from env.bpu_phr_coverage import required_phr_bins
            required = required_phr_bins(definition['point'])
            actual = semantic_bins.get(definition['point'], {})
            missing = sorted(required - actual.keys())
            if status == 'PASS' and missing:
                status = 'INCOMPLETE'
            extra = {'required_bins': sorted(required), 'verified_hit_bins': sorted(required & actual.keys()),
                     'missing_bins': missing, 'bin_evidence': {key: actual[key] for key in sorted(required & actual.keys())}}
        point_rows.append(definition | {'status': status, 'expected_test_count': len(cases), 'tests': cases} | extra)
    # Raw code coverage is grouped by verified build AND concrete source file.
    # No suffix/module-name/line-number remapping to a different generated file.
    native = defaultdict(dict)
    # Resolve the exact hash-registered files, including declared symlinked
    # dependencies of derived builds; never accept files by basename alone.
    registered_sources = {build_id: {(Path(identity['rtl_root']) / name).resolve()
                                    for name in identity['rtl_sha256']}
                          for build_id, identity in builds.items()}
    source_paths = {}
    unbound = []
    for path in sorted((run / 'coverage').rglob('*.dat')):
        build_id = registered_coverage.get(str(path.resolve()))
        if build_id is None:
            unbound.append(str(path))
            continue
        identity = builds[build_id]
        for line in path.read_text(errors='replace').splitlines():
            if not line.startswith('C '):
                continue
            raw, count = line.rsplit(' ', 1)
            fields = dict(FIELDS.findall(raw.rstrip("'")))
            raw_source = fields.get('f', '')
            if raw_source not in source_paths:
                source_paths[raw_source] = Path(raw_source).resolve()
            source = source_paths[raw_source]
            filename = source.name
            generated = source in registered_sources[build_id]
            wrapper = str(source) in (identity.get('runtime_sha256', {}) | identity.get('frontend_wrapper_sha256', {})) and source.suffix == '.sv'
            if not generated and not wrapper:
                errors.append(f'unregistered coverage RTL file: {source}')
                continue
            key = (fields.get('t'), raw)
            group = (build_id, str(source))
            native[group][key] = native[group].get(key, 0) + int(count)
    vcs_rows = []
    for name, build_id in sorted(registered_coverage.items()):
        path = Path(name)
        if path.suffix == '.vdb':
            vcs_rows.append({'build': build_id, 'path': name, 'sha256': digest(path),
                             'format': 'VCS_VDB', 'scope': 'SESSION',
                             'status': 'RETAINED_NOT_QUANTIFIED',
                             'note': 'Native VCS database retained; no Verilator point counts or delta line mapping inferred.'})
    code_rows = []
    for (build_id, source), values in sorted(native.items()):
        metrics = _metrics(values)
        for value in metrics.values():
            value['pct'] = 100 * value['hit'] / value['total'] if value['total'] else None
        role = ('VERIFICATION_WRAPPER' if source in (builds[build_id].get('runtime_sha256', {}) | builds[build_id].get('frontend_wrapper_sha256', {})) else
                'GENERATED_VERIFICATION_TOP' if Path(source).name == 'MicroBtbFlushVerification.sv'
                else 'GENERATED_MODULE')
        code_rows.append({'build_id': build_id, 'source': source, 'source_role': role, 'metrics': metrics})
    counts = Counter(p['status'] for p in point_rows)
    dynamic_count = sum(c['dynamic_evidence'] for c in test_results.values())
    report = {'schema': 'frontend-module-functional-report/v1', 'module': module,
              'run_id': run.name, 'run_directory': str(run), 'run_binding': manifest, 'formal_signoff': False,
              'definition': ('ALL_CASES_PASS_WITH_RETAINED_DYNAMIC_EVIDENCE_AND_REQUIRED_SEMANTIC_BINS' if module == 'phr' else 'ALL_PLANNED_ASSOCIATED_CASES_PASS_WITH_RETAINED_DYNAMIC_EVIDENCE'),
              'status': ('FAIL' if any(c['status'] == 'FAIL' for c in test_results.values()) else
                         'PASS' if counts['PASS'] == len(point_rows) and not errors
                         and all(c['status'] == 'PASS' for c in test_results.values()) else 'INCOMPLETE'),
              'hit': counts['PASS'], 'total': len(point_rows), 'points': point_rows,
              'planned_tests': len(planned), 'executed_tests': len(junit), 'dynamic_tests': dynamic_count,
              'test_counts': dict(Counter(c['status'] for c in test_results.values())),
              'tests': test_results, 'unmapped_tests': [n for n,c in test_results.items() if not c['points']],
              'builds': builds, 'native_code_coverage': code_rows, 'native_vcs_coverage': vcs_rows, 'unbound_coverage': unbound,
              'coverage_scope': 'VERIFIED_BUILD_AND_EXACT_GENERATED_SOURCE; NO CROSS_BUILD_MERGE',
              'frontend_event_bins': 'PRESENT' if list((run / 'funcov').glob('*.funcov.json')) else 'NOT_APPLICABLE_NO_FRONTEND_RECORDER',
              'errors': sorted(set(errors)), 'artifact_sha256': archive_hashes,
              'non_execution_source_changes': non_execution_changes,
              'reporter_sha256': {str(p): digest(p) for p in (Path(__file__).resolve(),
                                  FRONTEND / 'scripts/report_module_function_coverage.py')},
              'limitations': ['Scenario simulation, not exhaustive formal proof.',
                              'Unmapped tests/points and missing samples do not count as proved.',
                              'Code coverage is separate from documented function-point coverage.']}
    return report


def render_html(report):
    esc = lambda x: html.escape(str(x))
    def cases(point):
        rows = []
        for case in point['tests']:
            refs = []
            for sim in case['simulations']:
                relative = Path(sim['record']).relative_to(report['run_directory'])
                refs.append(f'<a href="{esc(relative)}">仿真索引</a>')
            rows.append(f"<li>{esc(case['test'])}: {esc(case['status'])}；动态证据 {case['dynamic_evidence']} {' '.join(refs)}</li>")
        return '<details><summary>关联用例及证据</summary><ul>' + ''.join(rows) + '</ul></details>'
    point_rows = ''.join(f"<tr><td>{esc(p['point'])}</td><td>{esc(p['title'])}{cases(p)}</td>"
                         f"<td>{esc(p['status'])}</td><td>{p['expected_test_count']}</td><td>{len(p.get('verified_hit_bins', []))}/{len(p.get('required_bins', []))}<details><summary>缺失语义场景</summary>{esc(', '.join(p.get('missing_bins', [])))}</details></td></tr>" for p in report['points'])
    code = ''.join('<tr><td>' + esc(row['build_id'][:12]) + '</td><td>' + esc(row['source']) + '</td><td>' + esc(row['source_role']) + '</td>' +
                   ''.join(f"<td>{v['hit']}/{v['total']}</td>" for v in row['metrics'].values()) + '</tr>'
                   for row in report['native_code_coverage'])
    return f'''<!doctype html><html lang="zh"><meta charset="utf-8"><title>{esc(report['module'])} 模块功能报告</title>
<style>body{{font:16px sans-serif;margin:32px}}table{{border-collapse:collapse}}td,th{{border:1px solid #bbb;padding:7px}}code{{word-break:break-all}}</style>
<h1>{esc(report['module'])} 模块功能报告</h1><p>状态 {esc(report['status'])}；场景功能点 {report['hit']}/{report['total']}；测试 {esc(report['test_counts'])}</p>
<p><a href="module_report.json">完整JSON</a> · <a href="function_point_plan.json">完整执行计划</a> · <a href="source_snapshot.json">源码快照绑定</a></p>
<p>仅对本轮计划、参数和留存动态证据给出结论，不代表形式证明。不同构建代码覆盖率分别统计。</p>
<p>归档后变化的报告工具/无关参考文件：{len(report.get('non_execution_source_changes', []))}（完整JSON保留前后哈希）；执行输入变化仍拒绝通过。</p>
<p>Frontend事件bin：{esc(report['frontend_event_bins'])}；未绑定覆盖文件：{len(report['unbound_coverage'])}</p>
<pre>{esc(chr(10).join(report['errors']))}</pre><h2>功能点</h2><table><tr><th>编号</th><th>要求</th><th>状态</th><th>计划关联测试</th><th>语义覆盖</th></tr>{point_rows}</table>
<h2>VCS 原生覆盖率数据库</h2><pre>{esc(json.dumps(report.get('native_vcs_coverage', []), ensure_ascii=False, indent=2))}</pre>
<h2>原生插桩点（含只读验证输出，不与生产差分行号混合）</h2><table><tr><th>构建</th><th>实际RTL</th><th>范围</th><th>line</th><th>branch</th><th>expr</th><th>toggle</th></tr>{code}</table></html>'''
