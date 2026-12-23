"""Report documented function points from a complete test plan and run artifacts.

This is test/check coverage, separate from reviewed incremental feature signoff.
A point passes only when every planned associated case passes, with a DUT case,
and any attached proof passes and retains its samples and source binding.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import xml.etree.ElementTree as ET

SCHEMA = 'frontend-function-point-coverage/v1'


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def documented_points(spec: Path) -> list[dict[str, str]]:
    group = ''
    points = []
    for number, line in enumerate(spec.read_text().splitlines(), 1):
        if line.startswith('## '):
            group = line[3:].strip()
        match = re.match(r'\|\s*(ABTB-\d+)\s+([^|]+)\|([^|]+)\|([^|]+)\|', line)
        if match:
            points.append({'point': match[1], 'title': match[2].strip(), 'group': group,
                           'trigger': match[3].strip(), 'expectation': match[4].strip(),
                           'spec_section': f'{spec}:{number}'})
    if len(points) != 39 or len({p['point'] for p in points}) != 39:
        raise ValueError('ABTB function document must contain exactly 39 unique points')
    return points


def collect_plan(test_file: Path, spec: Path) -> dict[str, Any]:
    """Collect all variants, without -k/-m filters or running RTL fixtures."""
    frontend = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('PYTEST_ADDOPTS', None)
    result = subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q', '-o', 'addopts=', str(test_file)],
                            cwd=frontend.parents[3], text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=120, env=environment)
    if result.returncode:
        raise ValueError('cannot collect function point test plan:\n' + result.stdout[-4000:])
    names = [line.strip().split('::')[-1] for line in result.stdout.splitlines()
             if re.match(r'^\S+::test_\w+', line)]
    if not names or len(names) != len(set(names)):
        raise ValueError('test collection is empty or contains duplicate names')
    tests = [{'test': name, 'points': sorted(set(re.findall(r'ABTB-\d+', name)))} for name in names]
    points = documented_points(spec)
    if {p for t in tests for p in t['points']} != {p['point'] for p in points}:
        raise ValueError('collected test plan does not map all documented ABTB points')
    return {'schema': 'frontend-function-point-plan/v1', 'module': 'abtb', 'tests': tests,
            'points': points, 'source_sha256': {str(p.resolve()): digest(p) for p in (spec, test_file)}}


def build_report(run: Path, plan: dict[str, Any]) -> dict[str, Any]:
    run = run.resolve()
    manifest = json.loads((run / 'run_manifest.json').read_text())
    junit = run / 'junit/abtb.xml'
    if manifest['run_id'] != run.name or manifest['baseline_dynamic_run'] is not False:
        raise ValueError('run manifest does not bind this modified-only run')
    if manifest.get('schema') == 'module-coverage-run/v1':
        if manifest.get('static_delta') != 'EXCLUDED_OPTIONAL_DIAGNOSTIC':
            raise ValueError('module-only manifest must explicitly exclude static delta')
        binding = {k: manifest[k] for k in ('schema', 'run_id', 'baseline_dynamic_run', 'static_delta')}
    else:
        binding = {k: manifest[k] for k in ('pair_id', 'modified_build_id', 'run_id', 'baseline_dynamic_run')}
    artifacts: dict[str, str] = {}

    def retain(path: Path) -> Path:
        path = path.resolve()
        if not path.is_relative_to(run) or not path.is_file():
            raise ValueError(f'run artifact missing or outside run: {path}')
        artifacts[str(path)] = digest(path)
        return path

    retain(junit)
    for name, expected in plan['source_sha256'].items():
        if digest(Path(name)) != expected:
            raise ValueError(f'plan source changed: {name}')
    # Bind the plan to the test/spec actually executed, not only today's files.
    executed = {}
    for pattern in ('*/source_binding.json', '*/multihit_source_binding.json', '*/touch_source_binding.json'):
        for path in (run / 'proof').glob(pattern):
            payload = json.loads(retain(path).read_text())
            for name, expected in plan['source_sha256'].items():
                recorded = payload.get('source_sha256', {}).get(name)
                if recorded is not None:
                    if recorded != expected:
                        raise ValueError(f'test/spec differs from executed source binding: {path}: {name}')
                    executed[name] = expected
    if executed != plan['source_sha256']:
        raise ValueError('run lacks executed test/spec source binding')

    cases = {}
    for node in ET.parse(junit).iter('testcase'):
        name = node.get('name', '')
        if name in cases:
            raise ValueError(f'duplicate JUnit case: {name}')
        props = {p.get('name'): p.get('value') for p in node.findall('properties/property')}
        status = next((s.upper() for s in ('failure', 'error', 'skipped') if node.find(s) is not None), 'PASS')
        proofs = []
        errors = []
        for key, value in props.items():
            if not key.endswith('_proof'):
                continue
            try:
                path = retain(Path(value)); proof = json.loads(path.read_text())
                if proof['status'] != 'PASS' or proof['point'] not in props.get('function_points', '').split(','):
                    raise ValueError('proof is not PASS or has an unrelated point')
                for field in ('stimulus', 'samples', 'source_binding'):
                    retain(path.parent / proof[field])
                for field in ('control_stimulus', 'control_samples', 'assertion_binding'):
                    if proof.get(field):
                        retain(path.parent / proof[field])
                proofs.append(str(path.relative_to(run)))
            except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
                errors.append(f'{key}: {exc}')
        proof_cases = ('test_abtb_top_level_sram_scan[', 'test_abtb_replacer_recovery[',
                       'test_abtb_payload_clear[', 'test_abtb_remaining_boundary[')
        requires_proof = (name.startswith(proof_cases) or
                          name in ('test_abtb_top_level_flush_pipeline_closure[ABTB-13]',
                                   'test_abtb_top_level_flush_pipeline_closure[ABTB-17]',
                                   'test_abtb_top_level_flush_pipeline_closure[ABTB-18]') or
                          props.get('coverage_kind') == 'dut_boundary')
        if requires_proof and not proofs:
            errors.append('dedicated case has no valid proof')
        cases[name] = {'test': name, 'status': status, 'kind': props.get('coverage_kind', ''),
                       'points': props.get('function_points', '').split(','),
                       'proofs': proofs, 'errors': errors}
    planned = {p['test'] for p in plan['tests']}
    if set(cases) - planned:
        raise ValueError('JUnit contains cases outside the collected plan')
    points = []
    for definition in plan['points']:
        point = definition['point']
        expected = [t['test'] for t in plan['tests'] if point in t['points']]
        observed = [cases[name] for name in expected if name in cases]
        missing = sorted(set(expected) - set(cases))
        failures = [c['test'] for c in observed if c['status'] in ('FAILURE', 'ERROR')]
        problems = [f"{c['test']}: {reason}" for c in observed for reason in c['errors']]
        problems += [f"{c['test']}: JUnit point association missing" for c in observed if point not in c['points']]
        dynamic = [c for c in observed if c['kind'] in ('dut', 'dut_boundary') and c['status'] == 'PASS']
        status = ('FAIL' if failures or problems else 'INCOMPLETE' if missing or not dynamic
                  or any(c['status'] != 'PASS' for c in observed) else 'PASS')
        points.append(definition | {'status': status, 'expected_test_count': len(expected),
                                   'passed_test_count': sum(c['status'] == 'PASS' for c in observed),
                                   'tests': observed, 'missing_tests': missing, 'errors': problems})
    counts = Counter(p['status'] for p in points)
    return {'schema': SCHEMA, 'module': 'abtb', 'run_binding': binding,
            'definition': 'ALL_PLANNED_ASSOCIATED_TESTS_PASS_WITH_DUT_AND_ATTACHED_PROOFS',
            'status': 'PASS' if counts['PASS'] == len(points) else 'INCOMPLETE',
            'hit': counts['PASS'], 'total': len(points), 'pct': 100.0 * counts['PASS'] / len(points),
            'counts': dict(counts), 'points': points, 'source_sha256': plan['source_sha256'],
            'artifact_sha256': artifacts, 'planned_test_count': len(planned), 'executed_test_count': len(cases),
            'formal_signoff': False,
            'note': '功能点测试覆盖：全部计划关联测试及其附带证明通过；不代替增量功能职责人工审核、形式化穷尽证明或代码覆盖率签核。'}


def load_report(path: Path, *, pair_id: str, modified_build_id: str,
                run_id: str | None = None) -> dict[str, Any]:
    report = json.loads(path.read_text())
    if report.get('schema') != SCHEMA or report.get('formal_signoff') is not False:
        raise ValueError('invalid function point report schema/scope')
    binding = report['run_binding']
    if binding.get('schema') == 'module-coverage-run/v1':
        raise ValueError('module-only report cannot be used for static delta signoff')
    if (binding['pair_id'] != pair_id or binding['modified_build_id'] != modified_build_id
            or binding['baseline_dynamic_run'] is not False
            or (run_id is not None and binding['run_id'] != run_id)):
        raise ValueError('function point report belongs to another build/run')
    run = path.resolve().parents[1]
    for name, expected in report['artifact_sha256'].items():
        p = Path(name).resolve()
        if not p.is_relative_to(run) or not p.is_file() or digest(p) != expected:
            raise ValueError(f'function point evidence changed or missing: {name}')
    rows = report['points']
    if len(rows) != report['total'] or len({p['point'] for p in rows}) != len(rows):
        raise ValueError('invalid function point denominator')
    hits = sum(p['status'] == 'PASS' for p in rows)
    if hits != report['hit'] or abs(report['pct'] - 100.0 * hits / len(rows)) > 1e-9:
        raise ValueError('function point counts do not match rows')
    return report


def display_model(report: dict[str, Any]) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for point in report['points']:
        tests = point['tests']
        groups.setdefault(point['group'], []).append({
            'fc_id': point['point'], 'title': point['title'], 'final_status': point['status'],
            'occurrence_count': sum(t['kind'] in ('dut', 'dut_boundary') and t['status'] == 'PASS' for t in tests),
            'tests': [t['test'] for t in tests], 'spec_section': point['spec_section'],
            'expectation': point['expectation'], 'missing_tests': point['missing_tests'],
            'proofs': sorted({p for t in tests for p in t['proofs']}),
            'block_status': 'INCOMPLETE' if point['missing_tests'] else None,
            'blocker_reasons': point['errors'] + point['missing_tests'],
            'checkers': [{'checker_id': t['test'], 'status': 'FAIL' if t['errors'] else t['status'], 'attempts': 1,
                          'passes': int(t['status'] == 'PASS' and not t['errors']),
                          'failures': int(t['status'] in ('FAILURE', 'ERROR') or bool(t['errors'])),
                          'pass_condition': point['expectation']} for t in tests],
        })
    return {'groups': [{'title': name, 'features': rows} for name, rows in groups.items()],
            'verified': report['hit'], 'total': report['total'], 'pct': report['pct'],
            'summary': report['counts'], 'basis': 'DOCUMENTED_FUNCTION_POINT_TESTS',
            'note': report['note'], 'run_id': report['run_binding']['run_id']}
