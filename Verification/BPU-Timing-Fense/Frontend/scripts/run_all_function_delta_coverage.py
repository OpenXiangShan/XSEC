#!/usr/bin/env python3
"""Run all documented BPU and FENCE.TIME campaigns and publish one HTML index."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import html
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

FRONTEND = Path(__file__).resolve().parents[1]
XIANGSHAN = FRONTEND.parents[3]
WORKSPACE = XIANGSHAN.parent
sys.path.insert(0, str(FRONTEND))
from ucagent_delta.module_campaign import MODULES, definitions  # noqa: E402

KINDS = ('line', 'branch', 'expr', 'toggle')


def save_json(path: Path, value: dict) -> None:
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temp.replace(path)


def percent(hit: int, total: int) -> str:
    return f'{hit / total * 100:.1f}%' if total else '—'


def gather(root: Path, index: dict) -> dict:
    modules = []
    missing_tests = []
    code_by_build_role = defaultdict(lambda: {k: {'hit': 0, 'total': 0} for k in KINDS})
    code_files = []
    hit_total = total_total = 0
    for module in index.get("module_order", MODULES):
        entry = index.get('modules', {}).get(module, {})
        run = Path(entry['run_dir']) if entry.get('run_dir') else None
        report_file = run / 'module_report.json' if run else None
        try:
            report = json.loads(report_file.read_text()) if report_file and report_file.is_file() else None
        except (OSError, json.JSONDecodeError):
            report = None
        documented = len(definitions(module))
        hit = report.get('hit', 0) if report else 0
        total = report.get('total', 0) if report else 0
        if total == 0:
            total = documented
        hit_total += hit
        total_total += total
        rows = report.get('native_code_coverage', []) if report else []
        for row in rows:
            role = row['source_role']
            build = row['build_id']
            key = (module, build, role)
            metrics = row['metrics']
            for kind in KINDS:
                value = metrics.get(kind, {})
                code_by_build_role[key][kind]['hit'] += value.get('hit', 0)
                code_by_build_role[key][kind]['total'] += value.get('total', 0)
            code_files.append({'module': module, 'build_id': build,
                               'source_role': role, 'source': row['source'], 'metrics': metrics})
        for point in report.get('points', []) if report else []:
            if point.get('expected_test_count', 0) == 0:
                missing_tests.append({'module': module, 'point': point['point'],
                                      'title': point['title'], 'reason': '无关联测试'})
        state = entry.get('state', 'PENDING')
        rc = entry.get('exit_code')
        status = report['status'] if report else ('RUNNING' if state == 'RUNNING' else 'NO_REPORT')
        errors = report.get('errors', []) if report else []
        delta_file = run / 'delta_coverage.json' if run else None
        delta = json.loads(delta_file.read_text()) if delta_file and delta_file.is_file() else {}
        if entry.get('launcher_error'):
            errors = [entry['launcher_error'], *errors]
        if state == 'FINISHED' and rc != 0 and not errors:
            errors = [f'单模块运行退出码 {rc}；参见运行日志']
        modules.append({'module': module, 'state': state, 'status': status,
                        'run_dir': str(run) if run else None, 'launcher_log': entry.get('launcher_log'),
                        'exit_code': rc,
                        'hit': hit, 'total': total, 'documented_total': documented,
                        'planned_tests': report.get('planned_tests') if report else None,
                        'executed_tests': report.get('executed_tests') if report else None,
                        'test_counts': report.get('test_counts', {}) if report else {},
                        'unmapped_tests': report.get('unmapped_tests', []) if report else [],
                        'code_rows': len(rows), 'unbound_coverage': report.get('unbound_coverage', []) if report else [],
                        'errors': errors, 'vcs_delta_line': delta.get('line'),
                        'vcs_delta_status': delta.get('status')})
    code_groups = [{'module': m, 'build_id': b, 'source_role': r, 'metrics': vals}
                   for (m, b, r), vals in sorted(code_by_build_role.items())]
    complete = all(row['state'] == 'FINISHED' for row in modules)
    passed = complete and all(row['exit_code'] == 0 and row['status'] == 'PASS' for row in modules)
    return {'schema': 'bpu-all-module-coverage/v1', 'run_root': str(root),
            'started_at': index['started_at'], 'status': 'PASS' if passed else 'FAIL' if complete else 'INCOMPLETE',
            'definition': 'Documented function points passed only with the single-module dynamic-evidence rules',
            'functional_coverage': {'hit': hit_total, 'total': total_total,
                                    'percent': hit_total / total_total * 100 if total_total else None},
            'modules': modules, 'excluded_modules': index.get('excluded_modules', []), 'missing_tests': missing_tests,
            'code_coverage': {'scope': 'verified exact generated source grouped by module, build and role; no cross-build merge',
                              'groups': code_groups, 'files': code_files}}


def render(root: Path, result: dict) -> str:
    esc = lambda value: html.escape(str(value), quote=True)
    def metrics_cells(metrics: dict) -> str:
        return ''.join(f"<td>{v.get('hit', 0)}/{v.get('total', 0)} ({percent(v.get('hit', 0), v.get('total', 0))})</td>"
                       for kind in KINDS for v in [metrics.get(kind, {})])
    module_rows = []
    for row in result['modules']:
        run = Path(row['run_dir']) if row['run_dir'] else None
        report = run / 'module_report.html' if run else None
        log = run / 'launcher.log' if run else None
        if (not log or not log.is_file()) and row.get('launcher_log'):
            log = Path(row['launcher_log'])
        links = []
        if report and report.is_file():
            links.append(f'<a href="{esc(os.path.relpath(report, root))}">模块报告</a>')
        if run and (run / 'delta_coverage.html').is_file():
            links.append(f'<a href="{esc(os.path.relpath(run / "delta_coverage.html", root))}">增量行覆盖率</a>')
        if log and log.is_file():
            links.append(f'<a href="{esc(os.path.relpath(log, root))}">运行日志</a>')
        problems = '<br>'.join(esc(x) for x in row['errors'][:3])
        if len(row['errors']) > 3:
            problems += f'<br>另有 {len(row["errors"]) - 3} 项，详见模块报告'
        delta = row.get('vcs_delta_line') or {}
        delta_text = f"{delta.get('hit', 0)}/{delta.get('total', 0)} ({percent(delta.get('hit', 0), delta.get('total', 0))})" if delta else '—'
        module_rows.append(f"<tr><td>{esc(row['module'])}</td><td>{esc(row['status'])}</td>"
                           f"<td>{row['hit']}/{row['total']} ({percent(row['hit'], row['total'])})</td>"
                           f"<td>{delta_text}</td>"
                           f"<td>{esc(row['planned_tests'])}/{esc(row['executed_tests'])}</td>"
                           f"<td>{esc(row['test_counts'])}</td><td>{esc(row['code_rows'])}</td>"
                           f"<td>{' · '.join(links)}</td><td>{problems}</td></tr>")
    missing_rows = ''.join(f"<tr><td>{esc(x['module'])}</td><td>{esc(x['point'])}</td>"
                           f"<td>{esc(x['title'])}</td><td>{esc(x['reason'])}</td></tr>"
                           for x in result['missing_tests'])
    group_rows = ''.join(f"<tr><td>{esc(x['module'])}</td><td><code>{esc(x['build_id'][:16])}</code></td>"
                         f"<td>{esc(x['source_role'])}</td>{metrics_cells(x['metrics'])}</tr>"
                         for x in result['code_coverage']['groups'])
    file_rows = ''.join(f"<tr><td>{esc(x['module'])}</td><td><code>{esc(x['build_id'][:16])}</code></td>"
                        f"<td>{esc(x['source_role'])}</td><td><code>{esc(x['source'])}</code></td>"
                        f"{metrics_cells(x['metrics'])}</tr>" for x in result['code_coverage']['files'])
    function = result['functional_coverage']
    return f'''<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>BPU 前端全模块覆盖率报告</title>
<style>body{{font:15px system-ui,sans-serif;margin:32px;line-height:1.45;color:#18202b}}h1,h2{{color:#172b4d}}table{{border-collapse:collapse;width:100%;margin:12px 0 28px}}th,td{{border:1px solid #d0d7de;padding:7px;vertical-align:top}}th{{background:#e8eef6;position:sticky;top:0}}tr:nth-child(even){{background:#f8fafc}}code{{overflow-wrap:anywhere}}.note{{background:#fff5d6;padding:12px;border-left:4px solid #c98700}}</style></head><body>
<h1>BPU 前端全模块覆盖率报告</h1><p>状态：<strong>{esc(result['status'])}</strong>；功能点：<strong>{function['hit']}/{function['total']} ({percent(function['hit'], function['total'])})</strong>；模块：{len(result['modules'])}。<a href="all_modules_report.json">完整 JSON</a></p>
<p class="note">功能覆盖率按本轮选定模块功能清单及原单模块脚本的证据规则统计。代码覆盖率保留实际 RTL 构建和源文件的原生 line/branch/expr/toggle 插桩分母；不同构建不合并为虚假的总体百分比。验证顶层和 wrapper 与生成模块分列。未执行或无报告的模块功能点计入未覆盖。</p>
<h2>模块功能覆盖率</h2><table><tr><th>模块</th><th>状态</th><th>功能点</th><th>VCS 增量行</th><th>计划/执行测试</th><th>测试状态</th><th>代码文件数</th><th>证据</th><th>问题</th></tr>{''.join(module_rows)}</table>
<h2>缺少关联测试的功能点</h2><p>仅列出已生成模块报告且功能点在完整计划中无关联测试的条目；其余未通过/缺证据项见各模块报告。</p><table><tr><th>模块</th><th>编号</th><th>功能</th><th>原因</th></tr>{missing_rows or '<tr><td colspan="4">当前报告未发现无关联测试的功能点。</td></tr>'}</table>
<h2>代码覆盖率：同构建、同来源类别汇总</h2><table><tr><th>模块</th><th>构建 ID</th><th>来源类别</th><th>line</th><th>branch</th><th>expr</th><th>toggle</th></tr>{group_rows or '<tr><td colspan="7">尚无已验证代码覆盖数据。</td></tr>'}</table>
<details><summary>查看逐文件代码覆盖率</summary><table><tr><th>模块</th><th>构建 ID</th><th>来源类别</th><th>实际 RTL 源文件</th><th>line</th><th>branch</th><th>expr</th><th>toggle</th></tr>{file_rows}</table></details></body></html>'''


def publish(root: Path, index: dict) -> dict:
    result = gather(root, index)
    save_json(root / 'all_modules_report.json', result)
    (root / 'all_modules_report.html').write_text(render(root, result))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root', type=Path, help='New campaign directory; default is frontend_runs/bpu_all_<Shanghai time>')
    parser.add_argument('--report-only', action='store_true', help='Regenerate the aggregate from an existing campaign')
    parser.add_argument('--exclude', nargs="+", choices=MODULES, default=[], help="Explicitly excluded modules")
    parser.add_argument("--skip-static-delta", action="store_true", help="Collect functionality and native coverage without optional static-delta diagnostics")
    parser.add_argument('--jobs', type=int, default=3, help='Maximum parallel module campaigns (default: 3)')
    parser.add_argument('--native-functional-coverage', action='store_true',
                        help='Run native SV covergroups for fresh verified function-point verdicts; requires VCS and --exclude fencetime')
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs must be positive')
    stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d_%H%M%S')
    root = (args.run_root or WORKSPACE / 'frontend_runs' / f'bpu_all_{stamp}').resolve()
    if args.report_only:
        if not args.run_root:
            parser.error('--report-only requires --run-root')
        index = json.loads((root / 'run_index.json').read_text())
        result = publish(root, index)
        print(f"{result['status']}: {root / 'all_modules_report.html'}", flush=True)
        return 0 if result['status'] == 'PASS' else 2
    selected_modules = tuple(m for m in MODULES if m not in args.exclude)
    if not selected_modules:
        parser.error("At least one module must be selected")
    if args.native_functional_coverage:
        if 'fencetime' in selected_modules:
            parser.error('--native-functional-coverage requires --exclude fencetime')
        if os.getenv('TB_FRONTEND_SIM') != 'vcs' or os.getenv('TB_MODULE_SIM', 'vcs') != 'vcs':
            parser.error('--native-functional-coverage requires TB_FRONTEND_SIM=vcs TB_MODULE_SIM=vcs')
    root.mkdir(parents=True, exist_ok=False)
    index = {'schema': 'bpu-all-module-run/v1', 'started_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
             'module_order': selected_modules, 'excluded_modules': args.exclude,
             'modules': {m: {'state': 'PENDING', 'run_dir': str(root / f'{m}_{stamp}'),
                             'launcher_log': str(root / f'{m}_{stamp}.launcher.log')} for m in selected_modules}}
    save_json(root / 'run_index.json', index)
    publish(root, index)
    script = FRONTEND / 'scripts/run_function_delta_coverage.sh'
    native = None
    if args.native_functional_coverage:
        from env.native_functional_coverage import NativeFunctionalCoverage
        native = NativeFunctionalCoverage(root, selected_modules)

    def run_one(module: str, entry: dict) -> tuple[int, str | None]:
        env = os.environ.copy()
        env.update(ONLY_MODULE=module, RUN=entry['run_dir'])
        if args.skip_static_delta:
            env['SKIP_STATIC_DELTA'] = '1'
        try:
            with Path(entry['launcher_log']).open('w') as log:
                completed = subprocess.run(['bash', str(script)], cwd=XIANGSHAN, env=env,
                                           stdout=log, stderr=subprocess.STDOUT, check=False)
            return completed.returncode, None
        except OSError as exc:
            return 127, str(exc)

    remaining = iter(enumerate(selected_modules, 1))
    active = {}

    def launch_next(pool: ThreadPoolExecutor) -> None:
        try:
            n, module = next(remaining)
        except StopIteration:
            return
        entry = index['modules'][module]
        entry['state'] = 'RUNNING'
        save_json(root / 'run_index.json', index)
        publish(root, index)
        print(f'[{n}/{len(selected_modules)}] 开始 {module}: {entry["run_dir"]}', flush=True)
        active[pool.submit(run_one, module, entry)] = (n, module)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for _ in range(min(args.jobs, len(selected_modules))):
            launch_next(pool)
        while active:
            future = next(as_completed(active))
            n, module = active.pop(future)
            entry = index['modules'][module]
            try:
                entry['exit_code'], error = future.result()
            except Exception as exc:
                entry['exit_code'], error = 127, str(exc)
            if error:
                entry['launcher_error'] = error
            entry['state'] = 'FINISHED'
            if native is not None:
                sampling = native.record_module(module, entry)
                print(f'[native covergroup] {module}: {sampling}', flush=True)
            # Keep the launcher log alongside module evidence for local HTML links.
            source_log = Path(entry['launcher_log'])
            run = Path(entry['run_dir'])
            if source_log.is_file() and run.is_dir():
                source_log.replace(run / 'launcher.log')
            save_json(root / 'run_index.json', index)
            result = publish(root, index)
            row = next(x for x in result['modules'] if x['module'] == module)
            print(f'[{n}/{len(selected_modules)}] 结束 {module}: exit={entry["exit_code"]}, '
                  f'功能点={row["hit"]}/{row["total"]}', flush=True)
            launch_next(pool)
    result = publish(root, index)
    native_passed = True
    if native is not None:
        summary = native.finish()
        native_passed = summary['status'] == 'PASS'
        print(f"Native covergroup: {summary['status']} {summary['hit']}/{summary['total']}; {summary['native_vdb']}", flush=True)
    print(f'完整 HTML 报告: {root / "all_modules_report.html"}', flush=True)
    return 0 if result['status'] == 'PASS' and native_passed else 2


if __name__ == '__main__':
    raise SystemExit(main())
