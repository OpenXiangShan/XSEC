#!/usr/bin/env python3
"""仅合并本轮经证据校验的DAT，按原始插桩键去重并保留实际构建范围。"""
from __future__ import annotations
import argparse
from collections import defaultdict
import csv
import html
import hashlib
import json
from pathlib import Path
import re
import subprocess

FIELDS = re.compile(r'\x01([^\x02]+)\x02([^\x01]*)')
KINDS = ('line', 'branch', 'expr', 'toggle')


def merge_native_coverage(input_paths, merged, *, batch_size=64):
    """Bound wrapper command length while preserving the native point union."""
    parts_dir = merged.parent / 'coverage_merge_parts'
    parts_dir.mkdir(exist_ok=True)
    commands = []
    with (merged.parent / 'coverage_merge.log').open('w') as log:
        parts = []
        for offset in range(0, len(input_paths), batch_size):
            part = parts_dir / f'part_{offset // batch_size:04d}.dat'
            cmd = ['verilator_coverage', '--write', str(part), *input_paths[offset:offset + batch_size]]
            commands.append(cmd)
            subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=7200)
            parts.append(str(part))
        cmd = ['verilator_coverage', '--write', str(merged), *parts]
        commands.append(cmd)
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=7200)
    (merged.parent / 'coverage_merge_commands.json').write_text(json.dumps(commands, indent=2)+'\n')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-root', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    args = p.parse_args()
    root, out = args.run_root.resolve(), args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    aggregate = json.loads((root / 'all_modules_report.json').read_text())
    candidates = {}
    sources = {}
    rejected = []
    bpu_sources = set()
    walked = set()

    def register_hierarchy(rtl_root, top):
        rtl_root = Path(rtl_root)
        token = (str(rtl_root), top)
        if token in walked or top == 'CommonHR':
            return
        walked.add(token)
        source = rtl_root / (top + '.sv')
        if not source.is_file():
            return
        bpu_sources.add(str(source.resolve()))
        for kind, instance in re.findall(r'^  (\w+) (\w+) \(', source.read_text(errors='replace'), re.M):
            register_hierarchy(rtl_root, kind)
    for module in aggregate['modules']:
        run = Path(module['run_dir'])
        report = json.loads((run / 'module_report.json').read_text())
        for identity in report['builds'].values():
            top = identity['module']
            register_hierarchy(identity['rtl_root'], 'Bpu' if top == 'Frontend' else top)
        for row in report['native_code_coverage']:
            source = row['source']
            identity = report['builds'][row['build_id']]
            source_hash = identity['rtl_sha256'].get(Path(source).name) or (identity.get('runtime_sha256', {}) | identity.get('frontend_wrapper_sha256', {})).get(source)
            old = sources.get(source)
            if old and old['sha256'] != source_hash:
                raise ValueError(f'Conflicting RTL contents for same coverage path: {source}')
            entry = sources.setdefault(source, {'source': source, 'sha256': source_hash,
                'role': row['source_role'], 'modules': [], 'build_ids': []})
            if module['module'] not in entry['modules']:
                entry['modules'].append(module['module'])
            if row['build_id'] not in entry['build_ids']:
                entry['build_ids'].append(row['build_id'])
        unbound = set(report['unbound_coverage'])
        for name, digest in report['artifact_sha256'].items():
            path = Path(name)
            if path.suffix != '.dat' or not path.is_relative_to(run / 'coverage'):
                continue
            if str(path) in unbound:
                rejected.append(str(path)); continue
            # Identical file bytes need be read only once; keys retain exact
            # source and instance coordinates, so distinct configurations survive.
            candidates.setdefault(digest, str(path))
        rejected.extend(unbound)
    input_paths = sorted(set(candidates.values()))
    # Revalidate the report-bound bytes at merge time, not merely the filenames.
    for expected, filename in candidates.items():
        with Path(filename).open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != expected:
            raise ValueError(f'Coverage changed after module verification: {filename}')
    for filename, source in sources.items():
        with Path(filename).open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != source['sha256']:
            raise ValueError(f'RTL changed after module verification: {filename}')
    (out / 'code_coverage_inputs.json').write_text(json.dumps({
        'run_root': str(root), 'inputs': input_paths, 'excluded_unbound': sorted(set(rejected)),
        'source_identities': sources, 'hierarchy_scope': sorted(bpu_sources), 'deduplication': 'exact raw Verilator coverage key; duplicate input SHA256 removed'}, indent=2)+'\n')
    if not input_paths:
        raise ValueError('No verified current-run coverage inputs')
    merged = out / 'merged_native_coverage.dat'
    merge_native_coverage(input_paths, merged)
    per_source = defaultdict(lambda: {k: {'hit': 0, 'total': 0} for k in KINDS})
    # verilator_coverage has already formed the union of identical raw keys.
    filtered = (out / 'merged_bpu_coverage.dat').open('w')
    filtered.write('# SystemC::Coverage-3\n')
    for line in merged.open(errors='replace'):
        if not line.startswith('C '):
            continue
        raw, count = line.rsplit(' ', 1)
        fields = dict(FIELDS.findall(raw.rstrip("'")))
        source = str(Path(fields.get('f', '')).resolve())
        kind = fields.get('t')
        if source not in sources or kind not in KINDS:
            continue
        role = sources[source]['role']
        if role == 'GENERATED_VERIFICATION_TOP' or (role == 'GENERATED_MODULE' and source in bpu_sources):
            filtered.write(line)
        value = per_source[source][kind]
        value['total'] += 1
        value['hit'] += int(int(count) > 0)
    filtered.close()
    scopes = {name: {k: {'hit': 0, 'total': 0} for k in KINDS}
              for name in ('bpu_production', 'bpu_observation_top', 'verification_wrapper', 'other_rtl')}
    files = []
    for source, metrics in sorted(per_source.items()):
        meta = sources[source]
        if meta['role'] == 'VERIFICATION_WRAPPER':
            scope = 'verification_wrapper'
        elif meta['role'] == 'GENERATED_VERIFICATION_TOP':
            scope = 'bpu_observation_top'
        elif source in bpu_sources:
            scope = 'bpu_production'
        else:
            scope = 'other_rtl'
        for kind, metric in metrics.items():
            scopes[scope][kind]['hit'] += metric['hit']
            scopes[scope][kind]['total'] += metric['total']
            metric['percent'] = 100*metric['hit']/metric['total'] if metric['total'] else None
        files.append(dict(meta, scope=scope, metrics=metrics))
    for metrics in scopes.values():
        for metric in metrics.values():
            metric['percent'] = 100*metric['hit']/metric['total'] if metric['total'] else None
    combined = {}
    for kind in KINDS:
        hit = sum(scopes[s][kind]['hit'] for s in ('bpu_production','bpu_observation_top'))
        total = sum(scopes[s][kind]['total'] for s in ('bpu_production','bpu_observation_top'))
        combined[kind] = {'hit': hit, 'total': total, 'percent': 100*hit/total if total else None}
    result = {'schema': 'campaign-native-code-coverage/v1', 'run_root': str(root),
              'included_modules': [m['module'] for m in aggregate['modules']],
              'excluded_modules': aggregate.get('excluded_modules', []),
              'definition': 'Union of exact raw points over the current verified configuration set; absolute RTL paths and instance keys preserved. BPU descendant RTL including SRAM/storage helpers is included. Wrappers, non-BPU RTL and the CommonHR subtree are excluded from headline.',
              'overall': combined, 'scopes': scopes, 'files': files,
              'verified_inputs_after_sha_dedup': len(input_paths), 'excluded_unbound': sorted(set(rejected))}
    (out / 'overall_code_coverage.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    with (out/'code_coverage_by_file.csv').open('w',newline='') as f:
        writer=csv.writer(f);writer.writerow(['source','scope','modules','build_ids',*[f'{k}_{v}' for k in KINDS for v in ('hit','total','percent')]])
        for row in files:
            writer.writerow([row['source'],row['scope'],','.join(row['modules']),','.join(row['build_ids']),
                             *[row['metrics'][k][v] for k in KINDS for v in ('hit','total','percent')]])
    esc=lambda value:html.escape(str(value),quote=True)
    def cells(metrics):
        return ''.join(f'<td>{m["hit"]}/{m["total"]} ({m["percent"]:.2f}%)</td>' if m['percent'] is not None else '<td>—</td>' for m in (metrics[k] for k in KINDS))
    rows=''.join(f'<tr><td>{esc(row["source"])}</td><td>{esc(row["scope"])}</td>{cells(row["metrics"])}</tr>' for row in files)
    scope_rows=''.join(f'<tr><td>{esc(scope)}</td>{cells(metrics)}</tr>' for scope,metrics in scopes.items())
    (out/'overall_code_coverage.html').write_text(f'''<!doctype html><html lang="zh"><meta charset="utf-8"><title>11模块整体代码覆盖率</title><style>body{{font:15px sans-serif;margin:30px}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:7px;overflow-wrap:anywhere}}th{{background:#e8eef6}}</style><h1>11模块整体代码覆盖率</h1><p>仅使用本轮已校验数据，按原始插桩键取并集；同一文件和插桩点跨测试去重，独立配置保留各自分母。以下总体是本轮配置集合的加权覆盖率，非单一构建的覆盖率。按实际BPU层级包含存储、替换及通用依赖；CommonHR子树、验证wrapper及非BPU RTL不进入总体；uBTB只读观测顶层单列并纳入配置集合总体。</p><p><a href="overall_code_coverage.json">JSON</a> · <a href="code_coverage_by_file.csv">CSV</a> · <a href="code_coverage_inputs.json">输入与构建来源</a></p><table><tr><th>统计范围</th><th>line</th><th>branch</th><th>expr</th><th>toggle</th></tr><tr><td>本轮BPU配置集合总体</td>{cells(combined)}</tr>{scope_rows}</table><h2>逐实际RTL文件</h2><table><tr><th>源文件</th><th>范围</th><th>line</th><th>branch</th><th>expr</th><th>toggle</th></tr>{rows}</table></html>''')
    print(json.dumps({'overall':combined,'inputs':len(input_paths),'files':len(files)},ensure_ascii=False),flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
