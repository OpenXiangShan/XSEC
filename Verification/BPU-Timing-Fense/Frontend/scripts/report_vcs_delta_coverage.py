#!/usr/bin/env python3
"""Native VCS source-line delta report bound to verified simulation evidence."""
from __future__ import annotations
import argparse
from collections import defaultdict
import html
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from env.module_run_evidence import digest, write_json
from ucagent_delta.vcs_coverage import summarize


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--baseline-rtl',type=Path,required=True)
    parser.add_argument('--modified-rtl',type=Path,required=True)
    args=parser.parse_args()
    run=args.run.resolve()
    report=json.loads((run/'module_report.json').read_text())
    groups=defaultdict(list)
    for row in report.get('native_vcs_coverage',[]):
        groups[row['build']].append(Path(row['path']))
    files=[]
    for build,vdbs in groups.items():
        identity=report['builds'][build]
        registered=report['artifact_sha256']
        for vdb in vdbs:
            if registered.get(str(vdb))!=digest(vdb):
                raise ValueError(f'Changed VDB evidence: {vdb}')
        for row in summarize(vdbs,identity,args.baseline_rtl.resolve(),args.modified_rtl.resolve()):
            files.append(dict(row,build_id=build,vdbs=list(map(str,vdbs))))
    exact=[r for r in files if r['matches_selected_rtl']]
    # Equal source hashes may be observed by several independently built tops.
    # Merge only the same source+line, OR observations across executions.
    combined={}
    for row in exact:
        for line in row['delta_lines']:
            key=row['source_sha256'],Path(row['source']).name,line['line']
            combined[key]=combined.get(key,False) or line['hit']
    hit=sum(combined.values());total=len(combined)
    result={'schema':'vcs-incremental-source-line-coverage/v1','simulator':'vcs',
            'status':'MEASURED' if groups else 'NO_VERIFIED_RUNTIME_DATA',
            'baseline_rtl':str(args.baseline_rtl.resolve()),'modified_rtl':str(args.modified_rtl.resolve()),
            'definition':'Added/modified physical source lines containing nonignored VCS linestmt; all native blocks on a line must be hit; tests and instances ORed per block',
            'merge_policy':'Only identical selected source hashes combined; parameter/verification variants listed separately',
            'baseline_dynamic_run':False,'line':{'hit':hit,'total':total,'percent':100*hit/total if total else None},
            'files':files}
    write_json(run/'delta_coverage.json',result)
    for row in report.get('native_vcs_coverage', []):
        row.update(status='QUANTIFIED_NATIVE_SOURCE_LINE', note='See delta_coverage.json for hash-bound source-line coverage and incremental lines.')
    report['native_vcs_line_coverage'] = result
    for row in files:
        metrics = {kind: {'hit': 0, 'total': 0, 'pct': None} for kind in ('line', 'branch', 'expr', 'toggle')}
        metrics['line'] = dict(row['line'], pct=100*row['line']['hit']/row['line']['total'] if row['line']['total'] else None)
        report.setdefault('native_code_coverage', []).append({'build_id': row['build_id'],
            'source': row['source'], 'source_role': 'GENERATED_MODULE' if row['matches_selected_rtl'] else 'VERIFICATION_VARIANT',
            'simulator': 'vcs', 'metrics': metrics})
    write_json(run/'module_report.json', report)
    from ucagent_delta.module_campaign import render_html
    (run/'module_report.html').write_text(render_html(report))
    esc=lambda x:html.escape(str(x))
    rows=''.join(f'<tr><td>{esc(r["build_id"][:12])}</td><td>{esc(r["source"])}</td><td>{r["matches_selected_rtl"]}</td><td>{r["line"]["hit"]}/{r["line"]["total"]}</td><td>{r["delta_line"]["hit"]}/{r["delta_line"]["total"]}</td></tr>' for r in files)
    (run/'delta_coverage.html').write_text(f'<!doctype html><meta charset="utf-8"><title>VCS 增量行覆盖率</title><h1>VCS 增量行覆盖率：{hit}/{total}</h1><p>{esc(result["definition"])}</p><p>仅统计与指定 RTL 内容哈希一致的源文件；无插桩的修改行另列在 JSON，不视为已覆盖。</p><a href="delta_coverage.json">逐行 JSON</a><table border="1"><tr><th>Build</th><th>源文件</th><th>与指定 RTL 一致</th><th>原生代码行</th><th>增量代码行</th></tr>{rows}</table>')
    print('VCS delta source lines:',hit,'/',total,run/'delta_coverage.html')
    return 0 if groups else 2

if __name__=='__main__':raise SystemExit(main())
