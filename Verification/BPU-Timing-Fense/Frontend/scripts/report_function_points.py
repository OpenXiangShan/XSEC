#!/usr/bin/env python3
"""Connect documented ABTB points and run evidence to the coverage dashboard."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

FRONTEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRONTEND))
from ucagent_delta.function_points import build_report, collect_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--refresh-report', action='store_true',
                        help='refresh existing delta report metadata/HTML and merged bins; no RTL rerun')
    args = parser.parse_args()
    run = args.run.resolve()
    # Archived report refresh can use the same build as the recorded DUT.
    interface = run / 'proof/abtb_remaining_rtl/interface.json'
    if interface.is_file():
        metadata = json.loads(interface.read_text())
        for key in ('TB_BPU_RTL_BUILD_ROOT', 'TB_BPU_SOURCE_ROOT'):
            value = metadata.get('artifact_environment', {}).get(key)
            if value:
                os.environ.setdefault(key, value)
    test = FRONTEND / 'tests/test_abtb_functions.py'
    spec = FRONTEND.parents[4] / 'XiangShan-BPU/function-list/abtb.md'
    plan_path = args.plan or run / 'function_point_plan.json'
    plan = collect_plan(test, spec)
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n')
    report = build_report(run, plan)
    output = args.output or run / 'funcov/function_points.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    if args.refresh_report:
        from env.functional_coverage import FunctionalCoverageRecorder
        from ucagent_delta.coverage import _functional_summary, _pytest_run_summary, _write_html
        from ucagent_delta.function_points import load_report
        raw = [p for p in (run / 'funcov').glob('*.funcov.json') if p.name != 'merged.funcov.json']
        if raw:
            merged = FunctionalCoverageRecorder.merge_raw_files(raw, artifact_tag='merged', output_dir=run / 'funcov')
            merged_path = run / 'funcov/merged.funcov.json'
            if merged_path.is_file():
                # Preserve session outcomes and previously archived transaction
                # metadata; only repair the common binding lost by the merger.
                merged_payload = json.loads(merged_path.read_text())
                merged_payload['run_binding'] = merged.run_binding
                merged_path.write_text(json.dumps(merged_payload, ensure_ascii=False, indent=2) + '\n')
            else:
                merged.write_artifacts()
        path = run / 'delta_coverage.json'
        payload = json.loads(path.read_text())
        payload['function_point_coverage'] = load_report(output, pair_id=payload['pair_id'],
            modified_build_id=payload['modified_build_id'], run_id=run.name)
        payload['functional_coverage'] = _functional_summary(run / 'funcov', expected_pair_id=payload['pair_id'],
            expected_modified_build_id=payload['modified_build_id'])
        payload['test_run_summary'] = _pytest_run_summary(run / 'run_manifest.json')
        payload['presentation_refresh'] = {'script': str(Path(__file__).resolve()),
            'source': 'existing JUnit, proof and coverage artifacts; no RTL rerun; formal signoff unchanged'}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
        _write_html(run / 'delta_coverage.html', payload)
    print(f"{report['status']}: ABTB function points {report['hit']}/{report['total']}; {output}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
