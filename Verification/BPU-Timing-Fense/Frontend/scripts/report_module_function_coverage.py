#!/usr/bin/env python3
"""Prepare and report any supported BPU module functional campaign."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

FRONTEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRONTEND))
from env.module_run_evidence import write_json
from ucagent_delta.module_campaign import MODULES, build_report, render_html, snapshot_sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--module', required=True, choices=MODULES)
    parser.add_argument('--snapshot-sources', action='store_true')
    parser.add_argument('--split-delta-inputs', action='store_true')
    args = parser.parse_args()
    run = args.run.resolve()
    if args.snapshot_sources:
        snapshot_sources(run, args.module)
        return 0
    try:
        report = build_report(run, args.module)
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        # Missing or malformed input must still leave an inspectable failed
        # report, rather than leaving only a traceback or a prior PASS file.
        report = {'schema': 'frontend-module-functional-report/v1', 'module': args.module,
                  'run_id': run.name, 'run_directory': str(run), 'status': 'INCOMPLETE',
                  'formal_signoff': False, 'hit': 0, 'total': 0, 'points': [],
                  'tests': {}, 'test_counts': {}, 'planned_tests': None, 'executed_tests': None,
                  'native_code_coverage': [], 'builds': {}, 'unbound_coverage': [],
                  'frontend_event_bins': 'UNKNOWN_MISSING_INPUT', 'errors': [str(exc)]}
    write_json(run / 'module_report.json', report)
    write_json(run / 'funcov/module_function_points.json', {
        key: value for key, value in report.items() if key not in ('native_code_coverage', 'builds')})
    (run / 'module_report.html').write_text(render_html(report))
    if args.split_delta_inputs and (run / 'dut_binding.json').is_file():
        binding = json.loads((run / 'dut_binding.json').read_text())
        expected = Path(binding['static_rtl_root']).resolve()
        exact = run / 'coverage-delta-inputs'
        exact.mkdir(exist_ok=True)
        # Only exact-root files enter the legacy single-build delta collector.
        # Variant files remain in the module report; no path/line rewriting.
        excluded = []
        resolved_roots = {}
        bound_paths = {Path(name).resolve() for name in report.get('artifact_sha256', {})}
        for path in sorted((run / 'coverage').rglob('*.dat')):
            roots = set()
            from ucagent_delta.module_campaign import FIELDS
            for line in path.read_text(errors='replace').splitlines():
                if line.startswith('C '):
                    f = dict(FIELDS.findall(line)).get('f', '')
                    if '/rtl/' in f:
                        prefix = f.split('/rtl/', 1)[0] + '/rtl'
                        if prefix not in resolved_roots:
                            resolved_roots[prefix] = Path(prefix).resolve()
                        roots.add(resolved_roots[prefix])
            if roots == {expected} and path.resolve() in bound_paths:
                import hashlib
                target = exact / (hashlib.sha256(str(path).encode()).hexdigest()[:12] + '_' + path.name)
                if not target.exists():
                    target.symlink_to(path.resolve())
            else:
                excluded.append({'coverage': str(path), 'rtl_roots': sorted(map(str, roots)),
                                 'reason': 'independent module build or unverified input; see module_report'})
        write_json(run / 'delta_input_scope.json', {'expected_rtl_root': str(expected),
            'exact_input_directory': str(exact), 'independent_module_inputs': excluded,
            'note': 'Delta metrics cover exact selected build only; module functional status is separate.'})
    print(f"{args.module}: {report['status']}; functional points {report['hit']}/{report['total']}; "
          f"tests {report['test_counts']}; {run / 'module_report.html'}")
    return 0 if report['status'] == 'PASS' else 2


if __name__ == '__main__':
    raise SystemExit(main())
