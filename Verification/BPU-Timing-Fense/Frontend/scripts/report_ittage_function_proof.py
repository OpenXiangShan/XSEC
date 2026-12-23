#!/usr/bin/env python3
"""Evidence inventory. Static checks, skips and partial scope never mean PASS."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

FRONTEND = Path(__file__).resolve().parents[1]
DOC = FRONTEND.parents[4] / 'XiangShan-BPU/function-list/ittage.md'
REQUIRED_BOUNDARY_EVIDENCE = {
    'ITTAGE-03': {'distinct_nonzero_boundaries'},
    'ITTAGE-10': {'writebuffer_context_invalidation'},
    'ITTAGE-11': {'writebuffer_context_invalidation'},
    'ITTAGE-25': {'outstanding_response_drained'},
    'ITTAGE-26': {'s3_stalled_release'},
    'ITTAGE-27': {'real_meta_valid'},
    'ITTAGE-33': {'useful_reset_saturated', 'useful_reset_registered'},
    'ITTAGE-35': {'active_training_no_allocation'},
}


def inventory(document, cases):
    rows = []
    for point, title in re.findall(r'^\|\s*(ITTAGE-\d+)\s+([^|]+)\|', document, re.M):
        related = []
        for case in cases:
            properties = case.findall('./properties/property')
            points = {p for prop in properties if prop.get('name') == 'function_points'
                      for p in (prop.get('value') or '').split(',')}
            if point not in points:
                continue
            props = {p.get('name'): p.get('value') for p in properties}
            result = ('FAIL' if case.find('failure') is not None or case.find('error') is not None else
                      'SKIP' if case.find('skipped') is not None else
                      'BLOCKED' if props.get('rtl_block_status') else 'PASS')
            related.append({'test': case.get('name'), 'result': result,
                            'kind': props.get('coverage_kind', 'unknown'),
                            'scope': props.get('coverage_scope', 'directed_assertions'),
                            'verified_clauses': props.get('ittage_verified_clauses', '').split(','),
                            'scenario_evidence': json.loads(props['scenario_evidence']) if props.get('scenario_evidence') else None})
        dynamic = [c for c in related if c['kind'] in {'rtl_simulation', 'frontend_simulation'}]
        complete = [c for c in dynamic if c['scope'] == 'directed_assertions']
        verified = {clause for c in complete if c['result'] == 'PASS' for clause in c['verified_clauses']}
        missing = sorted(REQUIRED_BOUNDARY_EVIDENCE.get(point, set()) - verified)
        status = ('FAIL' if any(c['result'] == 'FAIL' for c in related) else
                  'INCOMPLETE' if missing or not complete or any(c['result'] != 'PASS' for c in dynamic) else
                  'DYNAMIC_CHECKS_PASS')
        rows.append({'point': point, 'title': title.strip(), 'status': status,
                     'dynamic_cases': len(dynamic),
                     'source_cases': sum(c['kind'] == 'source_only' for c in related),
                     'missing_boundary_evidence': missing, 'cases': related})
    return rows


def record(directory, args):
    from env.bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, SOURCE_ROOT_PROVENANCE
    files = [FRONTEND / name for name in (
        'tests/test_ittage_functions.py', 'tests/test_ittage_scenarios_unit.py',
        'tests/conftest.py', 'env/fixtures.py', 'env/bpu_ittage_directed.py',
        'env/bpu_signal_access.py', 'env/bpu_ittage_meta.py',
        'env/bpu_rtl_dut.py', 'env/bpu_sram_scenarios.py', 'env/bpu_flush_scenarios.py',
        'env/bpu_predictor_flush_whitebox.py', 'env/bpu_source_contracts.py',
        'env/sequences/trace_sequences.py', 'env/sequences/redirect_sequences.py',
        'env/sequences/program_sequences.py',
        'scripts/run_ittage_function_proof.sh', 'scripts/report_ittage_function_proof.py')]
    contracts = [DOC.parents[1] / 'XiangShan-BPU' / name for name in (
        'BPUFlush/RTL-SPEC-v3/10-ITTAGE设计分析与刷新方案.md',
        'CheckList/BPUFlush-kmh-v3/10-ITTAGECheckList.md')]
    source_files = [SOURCE_ROOT / 'src/main/scala/xiangshan/frontend/bpu' / name
                    for name in ('ittage/Ittage.scala', 'ittage/IttageTable.scala',
                                 'ittage/RegionWays.scala', 'ittage/Parameters.scala', 'WriteBuffer.scala')]
    hashes = {}
    for source in files + [DOC] + contracts + source_files:
        hashes[str(source)] = hashlib.sha256(source.read_bytes()).hexdigest()
        if source.is_relative_to(FRONTEND):
            dest = directory / 'proof/test_sources' / source.relative_to(FRONTEND)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        elif source in contracts + source_files:
            dest = directory / 'proof/contract_sources' / source.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
    shutil.copyfile(DOC, directory / 'proof/ittage.md')
    data = {'schema': 'ittage-run/v1', 'source': SOURCE_ROOT_PROVENANCE,
            'pytest_arguments': args, 'sha256': hashes,
            'environment': {k: os.getenv(k) for k in (
                'TB_BPU_RTL_BUILD_ROOT', 'TB_DUT_BUILD_ROOT',
                'TB_ENABLE_FST_DUMP', 'TB_ENABLE_DUT_COVERAGE')},
            'rtl_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in (BUILD_ROOT / 'rtl').glob('*.sv')},
            'firrtl_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in (BUILD_ROOT / 'rtl').glob('*.fir')},
            'frontend_library_sha256': {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in (Path(os.getenv('TB_DUT_BUILD_ROOT', str(BUILD_ROOT))) / 'pylib').rglob('*.so')}}
    (directory / 'command.json').write_text(json.dumps(data, indent=2) + '\n')


def report(directory):
    cases = ET.parse(directory / 'junit/ittage.xml').findall('.//testcase')
    document = directory / 'proof/ittage.md'
    rows = inventory((document if document.is_file() else DOC).read_text(), cases)
    errors = any(c.find('failure') is not None or c.find('error') is not None for c in cases)
    # This is an evidence inventory, not a formal proof of every phrase in a
    # requirement. Static checks cannot substitute for dynamic assertions.
    incomplete = [r['point'] for r in rows if r['status'] != 'DYNAMIC_CHECKS_PASS']
    data = {'schema': 'ittage-evidence-inventory/v1', 'test_count': len(cases),
            'status': 'FAIL' if errors else 'INCOMPLETE' if incomplete else 'DYNAMIC_CHECKS_PASS',
            'all_function_points_proven': False,
            'limit': 'Passing mapped assertions is not exhaustive verification; review per-case scope.',
            'open_points': incomplete, 'points': rows}
    (directory / 'ittage_evidence.json').write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
    lines = ['# ITTAGE 测试证据', '', f"运行状态：{data['status']}；用例数：{len(cases)}。",
             '', '源码检查、lint、skip 和部分覆盖均不能证明完整功能点通过。', '',
             '| 功能点 | 状态 | 动态记录 | 源码记录 |', '| --- | --- | ---: | ---: |']
    lines += [f"| {r['point']} {r['title']} | {r['status']} | {r['dynamic_cases']} | {r['source_cases']} |" for r in rows]
    (directory / 'ittage_evidence.md').write_text('\n'.join(lines) + '\n')
    print(f"ITTAGE: {data['status']}; open points: {', '.join(incomplete) or 'none'}")
    return 1 if errors else 2 if incomplete else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--record-command', action='store_true')
    args, extra = parser.parse_known_args()
    if args.record_command:
        record(args.directory, extra)
    else:
        if extra:
            parser.error('unexpected report arguments: ' + ' '.join(extra))
        raise SystemExit(report(args.directory))
