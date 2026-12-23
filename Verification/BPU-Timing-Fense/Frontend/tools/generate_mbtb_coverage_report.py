#!/usr/bin/env python3
"""Render actual mBTB JUnit evidence without treating mapping as acceptance."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import html
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[5]
WORKSPACE = REPO.parent
DEFAULT_DOC = WORKSPACE / 'XiangShan-BPU/function-list/mbtb.md'
V3 = WORKSPACE / 'XiangShan-BPU/XiangShan-BPU'
REFERENCES = (
    V3 / 'BPUFlush/RTL-SPEC-v3/04-mBTB设计分析与刷新方案.md',
    V3 / 'CheckList/BPUFlush-kmh-v3/04-mBTBCheckList.md',
)


def esc(value):
    return html.escape(str(value), quote=True)


def parse_points(document):
    rows = re.findall(r'^\|\s*(MBTB-\d+)\s+([^|]+)\|', document.read_text(), re.M)
    assert rows and len({point for point, _ in rows}) == len(rows), document
    return [(point, title.strip()) for point, title in rows]


def parse_junit(path):
    cases = []
    for case in ET.parse(path).getroot().iter('testcase'):
        status = next((tag for tag in ('failure', 'error', 'skipped') if case.find(tag) is not None), 'passed')
        props = {prop.get('name'): prop.get('value', '') for prop in case.findall('properties/property')}
        # Never infer a DUT execution from a node name or a source-only PASS.
        cases.append({'name': case.get('name', ''), 'status': status, 'props': props})
    by_point = defaultdict(list)
    for case in cases:
        for point in filter(None, case['props'].get('function_points', '').split(',')):
            by_point[point].append(case)
    return {'cases': cases, 'by_point': by_point, 'counts': Counter(case['status'] for case in cases)}


def point_result(point, cases):
    if not cases:
        return 'NOT_RUN', '无本次执行证据'
    if any(case['status'] in ('failure', 'error') for case in cases):
        return 'FAIL', '存在失败或错误'
    expected = 'dut'
    passed = [case for case in cases if case['status'] == 'passed' and case['props'].get('coverage_kind') == expected]
    if not passed:
        return 'INCOMPLETE', '只有源码检查或跳过记录，缺少所需执行证据'
    if any(case['status'] == 'skipped' for case in cases):
        return 'PARTIAL', '部分节点通过，仍有跳过'
    return 'EXECUTED_PASS', '已执行节点通过；不据此推断未收集或未执行的场景'


def generate(run, document, output):
    points = parse_points(document)
    junit = parse_junit(run / 'junit/mbtb.xml')
    rows, results = [], {}
    for point, title in points:
        linked = junit['by_point'].get(point, [])
        state, note = point_result(point, linked)
        results[point] = {'status': state, 'note': note, 'cases': linked}
        nodes = '<br>'.join(esc(f"{case['name']}: {case['status']} ({case['props'].get('coverage_kind', 'unclassified')})") for case in linked)
        rows.append(f'<tr><td>{esc(point)}</td><td>{esc(title)}</td><td>{esc(state)}</td><td>{nodes}</td><td>{esc(note)}</td></tr>')
    funcov = run / 'funcov/merged.funcov.summary.csv'
    coverage = None
    if funcov.exists():
        with funcov.open() as stream:
            bins = list(csv.DictReader(stream))
        coverage = {'hit': sum(int(row['Hit_Bins']) for row in bins),
                    'total': sum(int(row['Total_Bins']) for row in bins)}
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    verified = None
    if (run / 'module_report.json').is_file():
        # The original runner checks live-source provenance before writing its
        # report. An archived display verifies its frozen evidence, without
        # rejudging unrelated workspace edits made after that run completed.
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from env.module_run_evidence import digest as file_digest
        verified = json.loads((run / 'module_report.json').read_text())
        assert verified['module'] == 'mbtb' and verified['run_id'] == run.name
        assert verified.get('artifact_sha256'), 'missing verified artifact identities'
        for name, expected in verified['artifact_sha256'].items():
            path = Path(name).resolve()
            assert path.is_relative_to(run) and file_digest(path) == expected, path
        if verified['status'] == 'PASS':
            assert not verified['errors'] and verified['hit'] == verified['total']
            assert all(test['status'] == 'PASS' for test in verified['tests'].values())
            assert all(any(test['dynamic_evidence'] for test in point['tests'])
                       for point in verified['points'])
    status = ('FAIL' if any(row['status'] == 'FAIL' for row in results.values()) else
              'PASS' if verified and verified['status'] == 'PASS'
              and {row['point'] for row in verified['points']} == set(results)
              else 'INCOMPLETE')
    payload = {
        'status': status,
        'note': '本次仅验收HasBpuFlush=true、MBTB-01～40；PASS需要完整计划及真实动态证据校验。HasBpuFlush=false不在本次范围。',
        'verified_runner_status': verified['status'] if verified else None,
        'run': str(run), 'counts': dict(junit['counts']), 'points': results,
        'document_sha256': {str(path): digest(path) for path in (document, *REFERENCES)},
        'frontend_funcov': coverage,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.with_suffix('.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
    output.write_text(f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>mBTB v3 执行证据</title><style>body{{font:14px/1.6 sans-serif;margin:24px}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:8px;text-align:left;vertical-align:top}}td{{overflow-wrap:anywhere}}</style>
<h1>mBTB v3 执行证据：{esc(payload['status'])}</h1>
<p>{esc(payload['note'])}</p><p>运行目录：{esc(run)}</p>
<p>本次JUnit：{esc(dict(junit['counts']))}；计划{len(points)}项；有属性映射{len(set(results) & set(junit['by_point']))}项。映射不表示执行通过。</p>
<p>只报告当前配置；未执行PLRU配置不声称PLRU动态覆盖。mBTB单元测试不证明BPU/FTQ redirect集成。</p>
<p>Frontend funcov：{esc(coverage)}；不等于模块功能点覆盖率。</p>
<table><thead><tr><th>功能点</th><th>场景</th><th>状态</th><th>本次节点</th><th>证据边界</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<p>各依据文档SHA256与完整节点状态见同名JSON。历史运行配合当前功能表只能显示证据缺口，不能补认新要求。</p></html>''')
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--document', type=Path, default=DEFAULT_DOC)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    run = args.run.resolve()
    print(generate(run, args.document.resolve(), args.output.resolve() if args.output else run / 'mbtb_coverage_report.html'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
