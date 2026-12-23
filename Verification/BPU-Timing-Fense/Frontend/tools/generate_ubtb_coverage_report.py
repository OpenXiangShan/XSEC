#!/usr/bin/env python3
"""Generate ubtb_coverage_report.html from one frontend_runs/ubtb_* directory."""
from __future__ import annotations

import argparse
import csv
import html
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]  # .../XiangShan
WORKSPACE = REPO.parent
DEFAULT_DOC = WORKSPACE / "XiangShan-BPU" / "function-list" / "ubtb.md"

POINT_GROUP = {
    **{f"UBTB-{i:02d}": "cleanup" for i in range(1, 12)},
    **{f"UBTB-{i:02d}": "predict_train" for i in range(12, 22)},
    **{f"UBTB-{i:02d}": "replacer" for i in range(22, 26)},
    **{f"UBTB-{i:02d}": "release" for i in range(26, 34)},
}

POINT_METHOD = {
    "UBTB-11": "configured_dut",
    "UBTB-18": "configured_dut",
    "UBTB-22": "replacer_dut",
    "UBTB-23": "replacer_dut",
}


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def parse_points(doc: Path) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for match in re.finditer(r"\|\s*(UBTB-\d+)\s+([^|]+)\|", doc.read_text(encoding="utf-8")):
        point = match.group(1)
        title = match.group(2).strip()
        if not any(existing == point for existing, _ in rows):
            rows.append((point, title))
    if len(rows) != 33:
        raise SystemExit(f"{doc}: expected 33 UBTB points, got {len(rows)}")
    return rows


def parse_junit(path: Path) -> dict:
    root = ET.parse(path).getroot()
    cases = []
    for case in root.findall(".//testcase"):
        status = "passed"
        if case.find("failure") is not None:
            status = "failed"
        elif case.find("error") is not None:
            status = "error"
        elif case.find("skipped") is not None:
            status = "skipped"
        name = case.attrib.get("name", "")
        props = {p.get("name"): p.get("value", "") for p in case.findall("properties/property")}
        points = set(re.findall(r"UBTB-\d+", props.get("function_points", "") + " " + name))
        direct = re.match(r"test_ubtb_(\d{2})_", name)
        if direct:
            points.add("UBTB-" + direct[1])
        points = sorted(points)
        cases.append(
            {
                "name": name,
                "classname": case.attrib.get("classname", ""),
                "status": status,
                "time": float(case.attrib.get("time", 0.0)),
                "points": points,
                "message": "",
            }
        )
        node = case.find("failure") if case.find("failure") is not None else case.find("error")
        if node is not None:
            cases[-1]["message"] = node.attrib.get("message") or (node.text or "")
    counts = Counter(case["status"] for case in cases)
    by_point: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        for point in case["points"]:
            by_point[point].append(case)
    return {"cases": cases, "counts": counts, "by_point": by_point}


def parse_funcov(path: Path) -> dict:
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    hit = sum(int(row["Hit_Bins"]) for row in rows)
    total = sum(int(row["Total_Bins"]) for row in rows)
    by_name = {row["Coverage_Group"]: row for row in rows}
    return {"hit": hit, "total": total, "rows": rows, "by_name": by_name}


def short_node(name: str) -> str:
    if name.startswith("test_ubtb_directed_flush["):
        return "Directed[" + name.split("[", 1)[1]
    if name.startswith("test_ubtb_22_23_replacer_priority["):
        return "Replacer" + name[name.rfind("[") :]
    if name.startswith("test_ubtb_optional_configuration_source["):
        return "Source[" + name.split("[", 1)[1]
    if name.startswith("test_ubtb_train_flush_retrain["):
        return "Integration[flush]"
    if name.startswith("test_ubtb_prediction_payload_matrix["):
        return "Matrix" + name[name.rfind("[") :]
    return name


def bar(hit: int, total: int) -> str:
    pct = (100.0 * hit / total) if total else 0.0
    return (
        f"<div class='bar'><span style='width:{pct:.2f}%'></span></div>"
        f"<span class='ratio'>{hit}/{total} ({pct:.2f}%)</span>"
    )


def status_span(kind: str, text: str) -> str:
    return f"<span class='status {esc(kind)}'>{esc(text)}</span>"


def generate(run: Path, document: Path, output: Path) -> Path:
    points = parse_points(document)
    junit_path = run / "junit" / "ubtb.xml"
    if not junit_path.is_file():
        # tolerate generic name
        xmls = sorted((run / "junit").glob("*.xml"))
        if not xmls:
            raise SystemExit(f"no junit xml under {run / 'junit'}")
        junit_path = xmls[0]
    junit = parse_junit(junit_path)
    funcov = parse_funcov(run / "funcov" / "merged.funcov.summary.csv")

    logs = sorted((run / "logs").glob("pytest_*.log"))
    log_name = logs[-1].name if logs else ""

    unhit_path = run / "funcov" / "merged.funcov.unhit.csv"
    unhit_rows = []
    if unhit_path.is_file():
        for row in list(csv.DictReader(unhit_path.open(encoding="utf-8")))[:25]:
            unhit_rows.append(
                "<tr>"
                f"<td>{esc(row.get('Bin_ID',''))}</td>"
                f"<td>{esc(row.get('Coverage_Group',''))}</td>"
                f"<td>{esc(row.get('Bin_Name',''))}</td>"
                f"<td>{esc(row.get('Priority',''))}</td>"
                "</tr>"
            )

    passed = junit["counts"].get("passed", 0)
    failed = junit["counts"].get("failed", 0)
    errors = junit["counts"].get("error", 0)
    skipped = junit["counts"].get("skipped", 0)
    total_cases = len(junit["cases"])

    # Classify cases
    directed = [c for c in junit["cases"] if c["name"].startswith("test_ubtb_directed_flush[")]
    replacer = [c for c in junit["cases"] if "replacer_priority" in c["name"]]
    source = [c for c in junit["cases"] if "optional_configuration_source" in c["name"]]
    matrix = [c for c in junit["cases"] if "prediction_payload_matrix" in c["name"]]
    integration = [c for c in junit["cases"] if "train_flush_retrain" in c["name"]]

    flush = funcov["by_name"].get("bpu_context_flush_flow", {})
    ubtb_hit = funcov["by_name"].get("bpu_subpred_ubtb_hit", {})
    ubtb_pos = funcov["by_name"].get("bpu_subpred_ubtb_cfi_pos", {})
    ubtb_type = funcov["by_name"].get("bpu_subpred_ubtb_branch_type", {})

    def group_status(row: dict | None) -> tuple[str, str]:
        if not row:
            return "failed", "缺失"
        hit = int(row.get("Hit_Bins", 0))
        total = int(row.get("Total_Bins", 0))
        if total and hit == total:
            return "covered", f"{hit}/{total}"
        if hit:
            return "partial", f"{hit}/{total}"
        return "failed", f"{hit}/{total}"

    md_covered = 0
    point_rows = []
    for point, title in points:
        linked = junit["by_point"].get(point, [])
        method = POINT_METHOD.get(point, "directed_dut")
        group = POINT_GROUP.get(point, "other")
        if linked and {case["status"] for case in linked} <= {"passed"}:
            md_covered += 1
            status = "covered"
            if method == "source_contract":
                status_text = "源码契约 PASS"
            elif method == "replacer_dut":
                status_text = "Replacer DUT PASS"
            else:
                status_text = "Directed DUT PASS"
        elif linked:
            status = "failed"
            status_text = "有失败节点"
        else:
            status = "failed"
            status_text = "未映射"
        nodes = ", ".join(esc(short_node(case["name"])) for case in linked[:4])
        if len(linked) > 4:
            nodes += f" …(+{len(linked) - 4})"
        remain = ""
        if method == "source_contract":
            remain = "当前 DUT elaboration 下以源码分支契约证明；未另跑 EnableTargetFix/UseFastTrain=false 全量 RTL。"
        elif method == "replacer_dut":
            remain = "独立 MicroBtbReplacer 单元证明；顶层同拍组合按文档允许拆分。"
        point_rows.append(
            "<tr data-group='"
            + esc(group)
            + "'>"
            f"<td><code>{esc(point)}</code></td>"
            f"<td>{esc(title)}</td>"
            f"<td>{nodes or '-'}</td>"
            f"<td>{status_span(status, status_text)}</td>"
            f"<td>{esc(remain)}</td>"
            "</tr>"
        )

    failed_cases = [c for c in junit["cases"] if c["status"] in {"failed", "error"}]
    failed_rows = []
    for case in failed_cases:
        failed_rows.append(
            "<tr>"
            f"<td><code>{esc(case['name'])}</code></td>"
            f"<td>{esc(case['status'])}</td>"
            f"<td>{case['time']:.3f}s</td>"
            f"<td><pre>{esc(case['message'][:800])}</pre></td>"
            "</tr>"
        )

    ubtb_groups = []
    for name in (
        "bpu_context_flush_flow",
        "bpu_subpred_ubtb_hit",
        "bpu_subpred_ubtb_cfi_pos",
        "bpu_subpred_ubtb_branch_type",
    ):
        row = funcov["by_name"].get(name)
        kind, text = group_status(row)
        ubtb_groups.append(
            "<tr>"
            f"<td><code>{esc(name)}</code></td>"
            f"<td>{status_span(kind, text)}</td>"
            f"<td>hit=[{esc((row or {}).get('Hit_Bin_Names',''))}]</td>"
            f"<td>unhit=[{esc((row or {}).get('Unhit_Bin_Names',''))}]</td>"
            "</tr>"
        )

    md_pct = 100.0 * md_covered / len(points)
    funcov_ubtb_hit = sum(
        int((funcov["by_name"].get(name) or {}).get("Hit_Bins", 0))
        for name in (
            "bpu_context_flush_flow",
            "bpu_subpred_ubtb_hit",
            "bpu_subpred_ubtb_cfi_pos",
            "bpu_subpred_ubtb_branch_type",
        )
    )
    funcov_ubtb_total = sum(
        int((funcov["by_name"].get(name) or {}).get("Total_Bins", 0))
        for name in (
            "bpu_context_flush_flow",
            "bpu_subpred_ubtb_hit",
            "bpu_subpred_ubtb_cfi_pos",
            "bpu_subpred_ubtb_branch_type",
        )
    )

    body = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>uBTB 覆盖率报告 · {esc(run.name)}</title>
<style>
:root {{ --bg:#0b1020; --card:#141b2d; --text:#e8eefc; --muted:#9aa7c2; --line:#24304a; --ok:#1f9d63; --partial:#c9851b; --bad:#d4534c; --accent:#6ea8fe; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font-family:ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,Helvetica,Arial; background:linear-gradient(180deg,#0b1020,#11182a); color:var(--text); }}
main {{ max-width:1200px; margin:0 auto; padding:28px 20px 64px; }}
h1,h2 {{ margin:0 0 12px; }}
h1 {{ font-size:28px; }}
h2 {{ margin-top:28px; font-size:20px; }}
.sub,.tiny {{ color:var(--muted); }}
.tiny {{ font-size:12px; }}
.grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; margin:16px 0 8px; }}
.metric {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:14px; }}
.metric b {{ display:block; color:var(--muted); font-size:12px; margin-bottom:8px; }}
.metric .value {{ font-size:28px; font-weight:700; }}
.metric p {{ margin:8px 0 0; color:var(--muted); font-size:12px; }}
section {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px; margin-top:12px; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th,td {{ border-bottom:1px solid var(--line); padding:8px 10px; vertical-align:top; text-align:left; }}
th {{ color:var(--muted); font-weight:600; }}
.table-scroll {{ overflow:auto; }}
.status {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:700; }}
.status.covered {{ background:rgba(31,157,99,.18); color:#6dffb0; }}
.status.partial {{ background:rgba(201,133,27,.18); color:#ffd28a; }}
.status.failed {{ background:rgba(212,83,76,.18); color:#ffb0ab; }}
.bar {{ position:relative; height:10px; background:#1c2438; border-radius:999px; overflow:hidden; display:inline-block; width:180px; vertical-align:middle; margin-right:8px; }}
.bar > span {{ display:block; height:100%; background:linear-gradient(90deg,var(--accent),#8ef0c2); }}
.ratio {{ color:var(--muted); font-size:12px; }}
.tools {{ display:flex; gap:8px; margin-bottom:10px; }}
input,select {{ background:#0f1628; color:var(--text); border:1px solid var(--line); border-radius:10px; padding:8px 10px; }}
pre {{ white-space:pre-wrap; margin:0; color:#ffd7d4; font-size:12px; }}
a {{ color:var(--accent); }}
.sr-only {{ position:absolute; left:-10000px; }}
.callout {{ border-left:4px solid var(--accent); padding:8px 12px; background:rgba(110,168,254,.08); border-radius:8px; margin:8px 0; }}
@media (max-width:960px) {{ .grid {{ grid-template-columns:1fr 1fr; }} }}
</style>
</head>
<body>
<main>
<h1>uBTB 覆盖率报告</h1>
<p class="sub">运行目录：<code>{esc(run.name)}</code> · 功能点文档：
<a href="../../XiangShan-BPU/function-list/ubtb.md"><code>XiangShan-BPU/function-list/ubtb.md</code></a> ·
测试源码：<a href="../../XiangShan/src/test/python/Frontend/tests/test_ubtb_functions.py"><code>test_ubtb_functions.py</code></a></p>

<div class="grid">
  <div class="metric"><b>ubtb.md 功能点</b><div class="value">{md_covered}/33</div><p>{md_pct:.1f}% 有对应用例且本轮全绿</p></div>
  <div class="metric"><b>JUnit</b><div class="value">{passed}/{total_cases}</div><p>failed={failed} error={errors} skipped={skipped}</p></div>
  <div class="metric"><b>uBTB/Flush Funcov</b><div class="value">{funcov_ubtb_hit}/{funcov_ubtb_total}</div><p>context flush + ubtb hit/pos/type</p></div>
  <div class="metric"><b>全量 Funcov</b><div class="value">{funcov['hit']}/{funcov['total']}</div><p>{(100.0*funcov['hit']/funcov['total'] if funcov['total'] else 0):.2f}%</p></div>
</div>

<div class="callout">
<strong>两套口径不要混用：</strong>
<code>ubtb.md</code> 的 UBTB-01..33 由 Directed/Replacer/Source/Integration 证明；
Frontend <code>bpu_subpred_ubtb_*</code> 为预测功能覆盖率统计，不作为 md 刷新增量功能点的验收条件；
<code>bpu_context_flush_flow</code> 单独展示刷新集成流程覆盖情况。
</div>

<h2>结论摘要</h2>
<section>
<table><thead><tr><th>口径</th><th>结果</th><th>说明</th></tr></thead><tbody>
<tr><td><code>ubtb.md</code> 功能点</td><td>{status_span('covered' if md_covered==33 else 'partial', f'{md_covered}/33')}</td>
<td>Directed {len(directed)} + Replacer {len(replacer)} + Source {len(source)}；UBTB-11/18 为适用配置下的RTL动态测试。</td></tr>
<tr><td>上下文刷新集成</td><td>{status_span('covered' if integration and all(c['status']=='passed' for c in integration) else 'failed', 'train_flush_retrain')}</td>
<td>{esc(', '.join(short_node(c['name'])+':'+c['status'] for c in integration) or '无')}</td></tr>
<tr><td>uBTB/Flush 相关 Funcov</td><td>{status_span(*group_status({'Hit_Bins': str(funcov_ubtb_hit), 'Total_Bins': str(funcov_ubtb_total)}))}</td>
<td>flush={esc(flush.get('Coverage_Pct','?'))}%；hit={esc(ubtb_hit.get('Coverage_Pct','?'))}%；pos={esc(ubtb_pos.get('Coverage_Pct','?'))}%；type={esc(ubtb_type.get('Coverage_Pct','?'))}%</td></tr>
<tr><td>模块 payload 矩阵</td><td>{status_span('covered' if matrix and all(c['status']=='passed' for c in matrix) else 'partial', f'{sum(1 for c in matrix if c["status"]=="passed")}/{len(matrix)}')}</td>
<td>补充证明 branchType×cfi_pos，不属于 md 33 项正文。</td></tr>
</tbody></table>
</section>

<h2>uBTB / 上下文刷新 Funcov</h2>
<section>
<table><thead><tr><th>Coverage Group</th><th>状态</th><th>Hit</th><th>Unhit</th></tr></thead><tbody>
{''.join(ubtb_groups)}
</tbody></table>
<p class="tiny">{bar(funcov_ubtb_hit, funcov_ubtb_total)} 仅统计 flush + ubtb 四个 group。</p>
</section>

<h2>失败测例</h2>
<section>
<div class="table-scroll"><table><thead><tr><th>Case</th><th>Status</th><th>Time</th><th>Message</th></tr></thead><tbody>
{''.join(failed_rows) if failed_rows else '<tr><td colspan="4">无失败测例</td></tr>'}
</tbody></table></div>
</section>

<h2>Frontend 全量功能覆盖率</h2>
<section>
<p>{bar(funcov['hit'], funcov['total'])}</p>
<p class="tiny">下表仅列前 25 个未命中 bin，完整列表见
<a href="funcov/merged.funcov.unhit.csv"><code>funcov/merged.funcov.unhit.csv</code></a>。</p>
<div class="table-scroll"><table><thead><tr><th>Bin</th><th>Group</th><th>Name</th><th>Priority</th></tr></thead><tbody>
{''.join(unhit_rows) if unhit_rows else '<tr><td colspan="4">无未命中 bin 文件</td></tr>'}
</tbody></table></div>
</section>

<h2>ubtb.md 功能点核对</h2>
<section>
<div class="tools">
<label class="sr-only" for="point-search">查找功能点</label>
<input id="point-search" type="search" placeholder="查找编号或场景">
<label class="sr-only" for="point-group">筛选分组</label>
<select id="point-group">
<option value="">全部分组</option>
<option value="cleanup">状态清理与并发</option>
<option value="predict_train">预测残留与训练入口</option>
<option value="replacer">替换状态与窗口保持</option>
<option value="release">释放与重新学习</option>
</select>
</div>
<p class="tiny">证据节点简称：<code>Directed[ID]</code> / <code>Replacer[...]</code> / <code>Source[ID]</code> / <code>Integration[flush]</code>。</p>
<div class="table-scroll"><table id="points"><thead><tr><th>功能点</th><th>场景</th><th>通过的节点</th><th>状态</th><th>备注</th></tr></thead><tbody>
{''.join(point_rows)}
</tbody></table></div>
</section>

<h2>数据来源</h2>
<section>
<p>
<a href="junit/{esc(junit_path.name)}"><code>junit/{esc(junit_path.name)}</code></a>；
{f'<a href="logs/{esc(log_name)}"><code>logs/{esc(log_name)}</code></a>；' if log_name else ''}
<a href="funcov/merged.funcov.summary.csv"><code>funcov/merged.funcov.summary.csv</code></a>；
<a href="funcov/merged.funcov.unhit.csv"><code>funcov/merged.funcov.unhit.csv</code></a>；
<a href="funcov/test_ubtb_train_flush_retrain[ubtb].funcov.json"><code>flush integration funcov</code></a>。
</p>
<p class="tiny">生成器：<code>XiangShan/src/test/python/Frontend/tools/generate_ubtb_coverage_report.py</code>。</p>
</section>
</main>
<script>
const search=document.querySelector('#point-search');
const group=document.querySelector('#point-group');
const rows=[...document.querySelectorAll('#points tbody tr')];
function filterRows(){{
  const query=search.value.trim().toLowerCase();
  const selected=group.value;
  for (const row of rows) {{
    row.hidden=Boolean((selected && row.dataset.group!==selected) || (query && !row.textContent.toLowerCase().includes(query)));
  }}
}}
search.addEventListener('input', filterRows);
group.addEventListener('change', filterRows);
</script>
</body>
</html>
"""
    output.write_text(body, encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="frontend_runs/ubtb_* directory")
    parser.add_argument("--document", type=Path, default=DEFAULT_DOC)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    run = args.run.resolve()
    output = args.output.resolve() if args.output else run / "ubtb_coverage_report.html"
    path = generate(run, args.document.resolve(), output)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
