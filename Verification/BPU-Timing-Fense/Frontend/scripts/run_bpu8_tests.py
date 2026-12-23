#!/usr/bin/env python3
"""Run the thirteen current module suites without legacy Frontend plugins."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

# EDA setup scripts may also override libexpat used by Python's XML parser.
# Restart this standalone Verilator/source runner with system shared libraries.
if __name__ == '__main__' and os.getenv('TB_MODULE_SIM', 'verilator') == 'verilator' and (
        os.getenv('LD_LIBRARY_PATH') or os.getenv('LD_PRELOAD')):
    clean = dict(os.environ)
    clean.pop('LD_LIBRARY_PATH', None)
    clean.pop('LD_PRELOAD', None)
    os.execve(sys.executable, [sys.executable, *sys.argv], clean)

import xml.etree.ElementTree as ET

FRONTEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRONTEND))
from bpu8.contracts import MODULES, PLAN_ROOT, SOURCE_ROOT, rows, plan_hash
from bpu8.artifacts import DEFAULT_OFF_BUILD, selected_module_build, inspect_build


def artifact_roots(root):
    root = Path(root).resolve()
    if any((root / name).is_file() for name in ('bpu8-build.json', 'build-info.json')):
        return [root]
    return sorted(path.parent for path in root.glob('*/bpu8-build.json'))


def receipt_hashes(root):
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in ('bpu8-build.json', 'build-info.json', 'source-sha256.json', 'SHA256SUMS')
            if (root / name).is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--module', choices=MODULES, nargs='+', default=list(MODULES))
    parser.add_argument('--rtl', action='store_true', help='also run actual RTL cases; missing builds fail')
    parser.add_argument('--build-root', type=Path)
    parser.add_argument('--baseline-source-root', type=Path,
                        default=Path(os.environ['TB_BPU8_BASELINE_SOURCE_ROOT'])
                        if os.getenv('TB_BPU8_BASELINE_SOURCE_ROOT') else
                        SOURCE_ROOT.parent / 'XiangShan-kunminghu-v3-6053167')
    parser.add_argument('--output', type=Path, required=True)
    args, extra = parser.parse_known_args()
    baseline = args.baseline_source_root.resolve()
    baseline_frontend = (baseline if baseline.name == 'frontend' else
                         baseline / 'src/main/scala/xiangshan/frontend')
    assert baseline_frontend.is_dir(), f'Missing baseline frontend: {baseline_frontend}'
    baseline_hashes = {str(p.relative_to(baseline_frontend)): hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted(baseline_frontend.rglob('*.scala'))}
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    input_files = [FRONTEND / f'tests/test_{mod}_functions.py' for mod in args.module]
    input_files += sorted((FRONTEND / 'bpu8').glob('*.py'))
    input_files += [FRONTEND / 'env/bpu_rtl_dut.py', Path(__file__).resolve()]
    test_hashes = {str(path.relative_to(FRONTEND)): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in input_files}
    env = dict(os.environ)
    env['PYTHONPATH'] = str(FRONTEND) + os.pathsep + env.get('PYTHONPATH', '')
    env['TB_ENABLE_DUT_TESTS'] = '1' if args.rtl else '0'
    selected_build = args.build_root.resolve() if args.build_root else selected_module_build()
    env['TB_BPU8_BUILD_ROOT'] = str(selected_build)
    if not env.get('TB_BPU8_OFF_BUILD_ROOT') and DEFAULT_OFF_BUILD.is_dir():
        env['TB_BPU8_OFF_BUILD_ROOT'] = str(DEFAULT_OFF_BUILD)
    if args.rtl and os.getenv('TB_MODULE_SIM', 'verilator') == 'verilator':
        # EDA library paths can override the system libstdc++ used by ccache/g++.
        env.pop('LD_LIBRARY_PATH', None)
        env.pop('LD_PRELOAD', None)
    build_specs = []
    if args.rtl:
        build_specs += [(root, SOURCE_ROOT, True) for root in artifact_roots(selected_build)]
        if env.get('TB_BPU8_OFF_BUILD_ROOT'):
            build_specs += [(root, SOURCE_ROOT, False)
                            for root in artifact_roots(env['TB_BPU8_OFF_BUILD_ROOT'])]
        baseline_repo = next(p for p in baseline_frontend.parents if (p / '.git').exists())
        build_specs += [(root, baseline_repo, False) for root in artifact_roots(baseline_repo / 'build')]
    pinned_receipts = {str(root): receipt_hashes(root) for root, _, _ in build_specs}
    command = [sys.executable, '-m', 'pytest', '--noconftest', '-q',
               '-o', 'junit_family=legacy', f'--junitxml={output / "junit.xml"}',
               f'--basetemp={output / ("pytest-" + uuid.uuid4().hex[:10])}',
               *[str(FRONTEND / f'tests/test_{mod}_functions.py') for mod in args.module], *extra]
    (output / 'command.json').write_text(json.dumps(command, indent=2) + '\n')
    result = subprocess.run(command, env=env)
    build_integrity = {}
    for root, source, enabled in build_specs:
        try:
            assert receipt_hashes(root) == pinned_receipts[str(root)], 'Build receipt changed during regression'
            info = inspect_build(root, source_root=source, enabled=enabled)
            build_integrity[str(root)] = {'status': 'PASS', 'source_head': info['source_head'],
                                         'pinned_receipt_sha256': pinned_receipts[str(root)]}
        except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as exc:
            build_integrity[str(root)] = {'status': 'FAIL', 'error': str(exc),
                                         'pinned_receipt_sha256': pinned_receipts[str(root)]}
    integrity_ok = all(info['status'] == 'PASS' for info in build_integrity.values())
    inputs_unchanged = all(hashlib.sha256((FRONTEND / name).read_bytes()).hexdigest() == digest
                           for name, digest in test_hashes.items())
    points = {p: {'module': mod, 'source_contract': 'NOT_RUN', 'rtl_evidence': [], 'structure_evidence': [], 'model_evidence': [],
                  'functional_status': 'NOT_VERIFIED'} for mod in args.module for p in rows(mod)}
    if (output / 'junit.xml').exists():
        for case in ET.parse(output / 'junit.xml').getroot().iter('testcase'):
            properties = {p.attrib['name']: p.attrib['value'] for p in case.findall('./properties/property')}
            status = ('SKIPPED' if case.find('skipped') is not None else 'FAIL'
                      if case.find('failure') is not None or case.find('error') is not None else 'PASS')
            for point in properties.get('function_points', '').split(','):
                if point not in points:
                    continue
                record = points[point]
                if properties.get('coverage_kind') == 'source_only':
                    record['source_contract'] = status
                elif properties.get('coverage_kind') == 'generated_structure':
                    record['structure_evidence'].append({'test': case.attrib['name'], 'status': status})
                elif properties.get('coverage_kind') == 'protocol_model':
                    record['model_evidence'].append({'test': case.attrib['name'], 'status': status})
                else:
                    complete_points = set(properties.get('complete_function_points', '').split(',')) - {''}
                    assert complete_points <= set(properties.get('function_points', '').split(',')), case.attrib
                    complete = properties.get('requirement_complete') == 'true' or point in complete_points
                    record['rtl_evidence'].append({'test': case.attrib['name'], 'status': status,
                                                   'requirement_complete': complete,
                                                   'coverage_group': properties.get('coverage_group'),
                                                   'coverage_bin': properties.get('coverage_bin'),
                                                   'required_bins': properties.get('required_bins', '').split(',')})
    for record in points.values():
        evidence = record['rtl_evidence']
        complete = any(e['status'] == 'PASS' and e['requirement_complete'] and not e['coverage_group']
                       for e in evidence)
        groups = {e['coverage_group'] for e in evidence if e['requirement_complete'] and e['coverage_group']}
        for group in groups:
            grouped = [e for e in evidence if e['coverage_group'] == group and e['requirement_complete']]
            required = set().union(*(set(e['required_bins']) - {''} for e in grouped))
            passed = {e['coverage_bin'] for e in grouped if e['status'] == 'PASS'}
            complete |= bool(required) and required <= passed
        if any(e['status'] == 'FAIL' for e in evidence):
            record['functional_status'] = 'EXECUTION_FAILED'
        elif complete and record['source_contract'] == 'PASS':
            record['functional_status'] = 'VERIFIED'
        elif any(e['status'] == 'PASS' for e in evidence):
            record['functional_status'] = 'PARTIAL_RTL'
        if not integrity_ok and evidence:
            record['functional_status'] = 'EVIDENCE_INVALID'
    report = {'source_root': str(SOURCE_ROOT), 'function_list': str(PLAN_ROOT),
              'baseline_frontend': str(baseline_frontend), 'baseline_frontend_sha256': baseline_hashes,
              'baseline_role': 'Comparison reference; source contracts and DUT identity stay bound to target.',
              'rtl_build_root': str(selected_build), 'off_build_root': env.get('TB_BPU8_OFF_BUILD_ROOT'),
              'python_version': sys.version, 'test_file_sha256': test_hashes,
              'test_inputs_unchanged': inputs_unchanged,
              'build_integrity': build_integrity,
              'plan_sha256': {m: plan_hash(m) for m in args.module},
              'returncode': result.returncode, 'points': points,
              'note': 'Source PASS and RTL smoke/partial evidence do not close full checklist requirements. '
                      'EXECUTION_FAILED requires cause analysis; it does not automatically mean an RTL defect.'}
    (output / 'alignment.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return result.returncode if inputs_unchanged and integrity_ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
