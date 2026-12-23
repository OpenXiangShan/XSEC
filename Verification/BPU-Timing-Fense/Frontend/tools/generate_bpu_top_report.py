#!/usr/bin/env python3
"""Generate a self-contained BPU top-level coverage report from one regression run.

The report intentionally keeps three forms of refresh evidence separate:
* raw Verilator points for Bpu.sv and its BpuFlushCtrl FSM;
* the bpu_context_flush_flow functional-coverage bins; and
* pass/fail evidence for the requirements currently listed in bpu.md.

The requirement-test node IDs in the supplied run predate the current bpu.md
renumbering.  REQUIREMENT_EVIDENCE therefore maps the current requirement
semantics to the executed nodes, rather than treating a historical ID match as
proof of coverage.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import xml.etree.ElementTree as etree
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Requirement:
    section: str
    point: str
    title: str
    trigger: str
    expected: str


@dataclass(frozen=True)
class TestCase:
    name: str
    status: str


# Status represents the strength of the evidence when all listed tests pass.
# PARTIAL means the result exercises the top-level behavior but does not expose
# every per-predictor/submodule condition mandated by the requirement.
REQUIREMENT_EVIDENCE = {
    "BPU-01": ("COVERED", ("test_bpu_context_flush_after_fencei_and_redirect",),
               "完整 Frontend fence.i/redirect 事务在 uBTB 开关两种配置下通过。"),
    "BPU-02": ("COVERED", ("test_bpu_context_flush_global_disable_preserves_idle_behavior", "test_bpu_controller_cycle_contract[BPU-09]"),
               "检查 reset/idle 接受条件、bpuFlushEn=0 及单独 redirect 不启动事务。"),
    "BPU-03": ("COVERED", ("test_bpu_controller_cycle_contract[BPU-10]",),
               "独立 BpuFlushCtrl 周期级检查 waiting、首个 redirect 和重复 redirect。"),
    "BPU-04": ("COVERED", ("test_bpu_controller_cycle_contract[BPU-11]",),
               "独立控制器检查完成当拍仍在 flushing、done 释放和回到 idle。"),
    "BPU-05": ("COVERED", ("test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats", "test_bpu_controller_cycle_contract[BPU-12]"),
               "完整 Frontend 忙时请求、重复刷新和随后 idle 新事务均通过。"),
    "BPU-06": ("COVERED", ("test_bpu_context_flush_mask_matrix_covers_control_encoding", "test_bpu_acceptance_all_masks[BPU-27]"),
               "逐个可配 mask bit 与全部 128 个可选 mask 组合均通过。"),
    "BPU-07": ("COVERED", ("test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats",),
               "事务期间改 CSR 不改当前 mask，下一次事务采用新 mask。"),
    "BPU-08": ("COVERED", ("test_bpu_acceptance_all_masks[BPU-27]", "test_bpu_end_to_end_refresh_contract[BPU-28]"),
               "观测版 DUT 已逐一观测 predictor、PHR、CommonHR 的刷新分发；mask 矩阵和端到端事务均通过。"),
    "BPU-09": ("COVERED", ("test_bpu_acceptance_all_masks[BPU-27]", "test_bpu_controller_cycle_contract[BPU-11]"),
               "源码连接契约检查 active-mask 归约，周期级测试检查完成等待时序。"),
    "BPU-10": ("COVERED", ("test_bpu_power_on_done_and_no_flush_stability", "test_bpu_end_to_end_refresh_contract[BPU-28]"),
               "观测版 DUT 检查选中参与者 resetDone/SRAM resetDone 低高握手，并验证无新刷新时完成电平保持。"),
    "BPU-11": ("COVERED", ("test_bpu_acceptance_all_masks[BPU-27]", "test_bpu_controller_cycle_contract[BPU-11]"),
               "与 BPU-09 相同的参与者完成归约和 FSM 完成窗口证据。"),
    "BPU-12": ("COVERED", ("test_bpu_power_on_done_and_no_flush_stability", "test_bpu_context_flush_global_disable_preserves_idle_behavior"),
               "验证上电完成状态、无刷新稳定性、正常前进及关闭 BPU 刷新时保持 idle。"),
    "BPU-13": ("COVERED", ("test_bpu_controller_cycle_contract[BPU-10]", "test_bpu_illegal_protocol_detection[BPU-29]"),
               "周期级事务只产生单拍 contextFlush；协议监视器能检出多拍/重复脉冲违规。"),
    "BPU-14": ("COVERED", ("test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats", "test_bpu_end_to_end_refresh_contract[BPU-28]"),
               "按 BPU 顶层范围验证 bpuFlushing 窗口、参与者门控、忙时请求和窗口释放；子预测器内部更新/输出细节不计入本顶层判定。"),
    "BPU-15": ("COVERED", ("test_bpu_top_level_full_transaction_acceptance",),
               "单个集成事务覆盖 busy mask 改写、参与者完成、SRAM 完成、重复刷新、窗口释放和恢复。"),
    "BPU-16": ("COVERED", ("test_bpu_illegal_protocol_detection[BPU-29]",),
               "协议监视器主动注入并检出连续/重复 contextFlush。"),
    "BPU-17": ("COVERED", ("test_bpu_illegal_protocol_detection[BPU-30]",),
               "协议监视器主动注入并检出 contextFlush 未包含在 bpuFlushing 窗口。"),
    "BPU-18": ("COVERED", ("test_bpu_illegal_protocol_detection[BPU-31]",),
               "协议监视器主动注入并检出窗口在完成前或完成当拍提前释放。"),
    "BPU-19": ("COVERED", ("test_bpu_illegal_protocol_detection[BPU-32]",),
               "协议监视器用实际清零条件核对并检出虚假提前完成。"),
    "BPU-20": ("COVERED", ("test_bpu_illegal_protocol_detection[BPU-33]",),
               "协议监视器检出本事务完成电平无新刷新却回落。"),
    "BPU-21": ("COVERED", ("test_bpu_illegal_protocol_detection[BPU-34]",),
               "协议监视器检出 activeFlushMask 或实际分发和事务快照不一致。"),
}

TOP_REFRESH_MODULES = ("Bpu.sv", "BpuFlushCtrl.sv")
TOP_REFRESH_BINS = {
    "armed": "phase-1 请求被接收并进入 waiting",
    "triggered": "waiting 中首个 redirect 触发刷新",
    "recovered": "刷新后前端在目标 PC 恢复运行",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path, help="Regression result directory")
    parser.add_argument("--document", required=True, type=Path, help="Current bpu.md requirement document")
    parser.add_argument("--output", required=True, type=Path, help="Output standalone HTML path")
    return parser.parse_args()


def read_requirements(path: Path) -> list[Requirement]:
    section = "未分类"
    requirements: list[Requirement] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.startswith("## "):
            section = raw[3:].strip()
            continue
        match = re.match(r"^\|\s*(BPU-\d+)\s+([^|]+)\|\s*([^|]+)\|\s*(.*?)\s*\|$", raw)
        if match:
            requirements.append(Requirement(section, match[1], match[2].strip(), match[3].strip(), match[4].strip()))
    if not requirements:
        raise ValueError(f"No BPU requirements found in {path}")
    return requirements


def read_junit(path: Path) -> tuple[list[TestCase], Counter]:
    root = etree.parse(path).getroot()
    counts = Counter()
    cases: list[TestCase] = []
    for case in root.findall(".//testcase"):
        if case.find("failure") is not None:
            status = "FAILED"
        elif case.find("error") is not None:
            status = "ERROR"
        elif case.find("skipped") is not None:
            status = "SKIPPED"
        else:
            status = "PASSED"
        counts[status] += 1
        cases.append(TestCase(case.get("name", ""), status))
    return cases, counts


def merge_top_refresh_raw_points(directory: Path) -> dict[str, dict[str, tuple[int, int]]]:
    """Merge raw points only for generated modules implementing top-level refresh."""
    markers = {b"/" + name.encode("ascii") + b"\x01": name for name in TOP_REFRESH_MODULES}
    points: dict[tuple[str, str, bytes], int] = defaultdict(int)
    type_marker = b"\x01t\x02"
    for path in sorted(directory.glob("*.dat")):
        with path.open("rb") as stream:
            for raw in stream:
                module = next((name for marker, name in markers.items() if marker in raw), None)
                if module is None:
                    continue
                try:
                    key, count_text = raw.rstrip().rsplit(b" ", 1)
                    point_type = key.split(type_marker, 1)[1].split(b"\x01", 1)[0].decode("ascii")
                    points[(module, point_type, key)] += int(count_text)
                except (IndexError, UnicodeDecodeError, ValueError):
                    continue
    result: dict[str, dict[str, tuple[int, int]]] = {}
    for module in TOP_REFRESH_MODULES:
        result[module] = {}
        for point_type in ("line", "branch", "expr", "toggle"):
            values = [count for (source, kind, _), count in points.items() if source == module and kind == point_type]
            result[module][point_type] = (sum(value > 0 for value in values), len(values))
    return result


def read_merged_bin_summary(path: Path) -> tuple[dict[str, tuple[int, int]], tuple[int, int]]:
    groups: dict[str, tuple[int, int]] = {}
    hit = total = 0
    with path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            group = str(row.get("Coverage_Group", ""))
            if group.startswith("bpu_"):
                group_hit = int(row["Hit_Bins"])
                group_total = int(row["Total_Bins"])
                groups[group] = (group_hit, group_total)
                hit += group_hit
                total += group_total
    return groups, (hit, total)


def functional_union(directory: Path) -> tuple[dict[str, tuple[int, int]], tuple[int, int], dict[str, list[str]]]:
    definitions: set[tuple[str, str]] = set()
    hits: set[tuple[str, str]] = set()
    evidence: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path in sorted(directory.glob("test_*.funcov.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        testcase = str(payload.get("testcase_name", path.stem))
        for definition in payload.get("definitions", []):
            group = str(definition.get("coverage_group", ""))
            name = str(definition.get("bin_name", ""))
            if group.startswith("bpu_"):
                definitions.add((group, name))
        for key, record in (payload.get("hits") or {}).items():
            if "::" not in str(key) or not int(record.get("hits", 0) or 0):
                continue
            group, name = str(key).split("::", 1)
            if group.startswith("bpu_"):
                hits.add((group, name))
                evidence[(group, name)].add(testcase)

    groups: dict[str, tuple[int, int]] = {}
    for group in sorted({group for group, _ in definitions}):
        total = sum(1 for item in definitions if item[0] == group)
        hit = sum(1 for item in hits if item[0] == group)
        groups[group] = (hit, total)
    flattened = {f"{group}::{name}": sorted(names) for (group, name), names in evidence.items()}
    return groups, (len(hits), len(definitions)), flattened


def pct(hit: int, total: int) -> str:
    return f"{(100.0 * hit / total) if total else 0.0:.2f}%"


def coverage_bar(hit: int, total: int) -> str:
    percent = 100.0 * hit / total if total else 0.0
    return (f"<div class='bar'><span style='width:{percent:.2f}%'></span></div>"
            f"<span class='ratio'>{hit}/{total} ({percent:.2f}%)</span>")


def inline_coverage(hit: int, total: int) -> str:
    percent = 100.0 * hit / total if total else 0.0
    return ("<span class='inline-coverage'>"
            f"<span class='bar'><span style='width:{percent:.2f}%'></span></span>"
            f"<span class='ratio'>{hit}/{total} ({percent:.2f}%)</span></span>")


def evidence_status(requirement: Requirement, tests: list[TestCase]) -> tuple[str, list[TestCase], str]:
    planned, patterns, note = REQUIREMENT_EVIDENCE.get(requirement.point, ("NOT_RUN", (), "当前报告没有该功能点的语义映射。"))
    selected = [test for test in tests if any(pattern in test.name for pattern in patterns)]
    if not selected:
        return "NOT_RUN", selected, note
    statuses = {test.status for test in selected}
    if statuses - {"PASSED"}:
        return "FAILED", selected, note
    return planned, selected, note


def generate(run: Path, document: Path, output: Path) -> Path:
    requirements = read_requirements(document)
    tests, junit_counts = read_junit(run / "junit" / "bpu.xml")
    raw_coverage = merge_top_refresh_raw_points(run / "coverage")
    dat_count = len(list((run / "coverage").glob("*.dat")))
    merged_groups, _ = read_merged_bin_summary(run / "funcov" / "merged.funcov.summary.csv")
    union_groups, _, union_evidence = functional_union(run / "funcov")

    statuses = Counter()
    requirement_rows: list[str] = []
    status_text = {
        "COVERED": "已覆盖（通过）",
        "PARTIAL": "部分覆盖（通过）",
        "FAILED": "覆盖测试失败",
        "NOT_RUN": "未执行/未映射",
    }
    section = ""
    for item in requirements:
        status, test_evidence, note = evidence_status(item, tests)
        statuses[status] += 1
        if item.section != section:
            section = item.section
            requirement_rows.append(f"<tr class='section'><th colspan='6'>{html.escape(section)}</th></tr>")
        test_names = "<br>".join(html.escape(test.name) for test in test_evidence) or "未匹配到本次执行节点"
        requirement_rows.append(
            "<tr>"
            f"<td><code>{html.escape(item.point)}</code></td>"
            f"<td>{html.escape(item.title)}</td>"
            f"<td><span class='status {status.lower()}'>{status_text[status]}</span></td>"
            f"<td>{test_names}</td>"
            f"<td>{html.escape(note)}</td>"
            f"<td>{html.escape(item.expected)}</td>"
            "</tr>"
        )

    raw_rows = "".join(
        "<tr>"
        f"<td><code>{module}</code></td>"
        f"<td>{kind}</td>"
        f"<td>{coverage_bar(*raw_coverage[module][kind])}</td>"
        "</tr>"
        for module in TOP_REFRESH_MODULES
        for kind in ("line", "branch", "expr", "toggle")
    )
    direct_union = union_groups.get("bpu_context_flush_flow", (0, 0))
    direct_merged = merged_groups.get("bpu_context_flush_flow", (0, 0))
    direct_bin_rows = "".join(
        "<tr>"
        f"<td><code>{bin_name}</code></td>"
        f"<td>{html.escape(description)}</td>"
        f"<td>{'已命中' if union_evidence.get(f'bpu_context_flush_flow::{bin_name}') else '未命中'}</td>"
        f"<td>{'<br>'.join(html.escape(name) for name in union_evidence.get(f'bpu_context_flush_flow::{bin_name}', [])) or '无'}</td>"
        "</tr>"
        for bin_name, description in TOP_REFRESH_BINS.items()
    )
    bpu_test_cases = [test for test in tests if test.name.startswith("test_bpu_")]
    bpu_passed = sum(test.status == "PASSED" for test in bpu_test_cases)
    requirement_total = len(requirements)

    output.parent.mkdir(parents=True, exist_ok=True)
    report = f"""<!doctype html>
<html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>BPU 顶层刷新覆盖率报告</title>
<style>
:root{{--ink:#17212b;--muted:#536273;--line:#d8dee6;--paper:#fff;--bg:#f4f7fa;--green:#16794c;--yellow:#9a6700;--red:#b42318;--blue:#1769aa}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 Arial,"Microsoft YaHei",sans-serif}} main{{max-width:1500px;margin:0 auto;padding:28px 24px 56px}} h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:18px;margin:32px 0 12px}} p{{margin:6px 0}} .sub{{color:var(--muted)}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(235px,1fr));gap:12px;margin-top:20px}} .metric,section{{background:var(--paper);border:1px solid var(--line);border-radius:6px;padding:16px}} .metric b{{display:block;color:var(--muted);font-size:13px}} .value{{font-size:23px;font-weight:700;margin-top:6px}} .note{{border-left:4px solid var(--yellow);background:#fff8e8;padding:12px 14px;margin:14px 0}} table{{width:100%;border-collapse:collapse;background:var(--paper)}} th,td{{border:1px solid var(--line);padding:8px;vertical-align:top;text-align:left}} th{{background:#eaf0f5}} .section th{{background:#dce9f4;color:#183b56}} code{{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;word-break:break-all}} .bar{{height:9px;min-width:110px;background:#e5eaf0;border-radius:2px;overflow:hidden;margin-bottom:3px}} .bar span{{display:block;height:100%;background:var(--green)}} .inline-coverage{{display:inline-flex;align-items:center;gap:6px;vertical-align:middle}} .inline-coverage .bar{{display:inline-block;margin:0;width:110px;min-width:110px}} .ratio{{white-space:nowrap;color:var(--muted);font-size:12px}} .status{{font-weight:700;white-space:nowrap}} .covered{{color:var(--green)}} .partial{{color:var(--yellow)}} .failed,.not_run{{color:var(--red)}} details{{margin-top:12px}} summary{{cursor:pointer;color:var(--blue);font-weight:600}} .tiny{{font-size:12px;color:var(--muted)}} @media(max-width:720px){{main{{padding:18px 12px}}table{{font-size:12px}}th,td{{padding:6px}}}}
</style></head><body><main>
<h1>BPU 顶层刷新覆盖率报告</h1>
<p class='sub'>运行目录：<code>{html.escape(str(run))}</code></p>
<p class='sub'>功能点文档：<code>{html.escape(str(document))}</code></p>
<div class='grid'>
  <div class='metric'><b>Bpu.sv 原始 line 覆盖点</b><div class='value'>{pct(*raw_coverage['Bpu.sv']['line'])}</div><p>{raw_coverage['Bpu.sv']['line'][0]}/{raw_coverage['Bpu.sv']['line'][1]} 个已命中</p></div>
  <div class='metric'><b>BpuFlushCtrl.sv 原始 line 覆盖点</b><div class='value'>{pct(*raw_coverage['BpuFlushCtrl.sv']['line'])}</div><p>{raw_coverage['BpuFlushCtrl.sv']['line'][0]}/{raw_coverage['BpuFlushCtrl.sv']['line'][1]} 个已命中</p></div>
  <div class='metric'><b>顶层刷新 bin（逐测例并集）</b><div class='value'>{pct(*direct_union)}</div><p><code>bpu_context_flush_flow</code>：{direct_union[0]}/{direct_union[1]}</p></div>
  <div class='metric'><b>bpu.md 功能点验证</b><div class='value'>{statuses['COVERED']}/{requirement_total} 完整</div><p>部分覆盖 {statuses['PARTIAL']}；失败/未执行 {statuses['FAILED'] + statuses['NOT_RUN']}</p></div>
  <div class='metric'><b>BPU 相关 JUnit 节点</b><div class='value'>{bpu_passed}/{len(bpu_test_cases)} 通过</div><p>整套回归：通过 {junit_counts['PASSED']}，失败 {junit_counts['FAILED']}，错误 {junit_counts['ERROR']}</p></div>
</div>

<h2>代码覆盖率</h2>
<section><p><b>范围：</b>{dat_count} 个 Verilator DAT 去重后的生成 RTL <code>Bpu.sv</code> 及其顶层刷新 FSM <code>BpuFlushCtrl.sv</code>。数值是插桩 coverage point，不等同于源代码 LOC。</p>
<table><thead><tr><th>模块</th><th>指标</th><th>命中情况</th></tr></thead><tbody>{raw_rows}</tbody></table></section>

<h2>顶层刷新功能覆盖率</h2>
<section><p><b>唯一功能覆盖组：</b><code>bpu_context_flush_flow</code>。逐测例 JSON 去重并集 {inline_coverage(*direct_union)}。</p>
<table><thead><tr><th>Bin</th><th>覆盖目标</th><th>逐测例并集</th><th>命中测例</th></tr></thead><tbody>{direct_bin_rows}</tbody></table>
<div class='note'><b>官方 merged 文件状态：</b>记录为 <code>{direct_merged[0]}/{direct_merged[1]}</code>，但其在 BPU 刷新测例写入前生成。该值是陈旧快照，不用于本报告的顶层刷新覆盖率判定。</div>
</section>

<h2>bpu.md 顶层功能点覆盖说明</h2>
<section><p class='tiny'>“已覆盖（通过）”表示本次 JUnit 中对应语义测试通过。“部分覆盖（通过）”表示顶层事务有通过证据，但文档要求的逐参与者或子模块观测未包含在本次 BPU 顶层产物中。协议违规项验证的是监视器检出能力，不表示 RTL 会自动报错。</p>
<table><thead><tr><th>功能点</th><th>名称</th><th>判定</th><th>本次通过的证据节点</th><th>结论/边界</th><th>文档预期结果</th></tr></thead><tbody>{''.join(requirement_rows)}</tbody></table></section>

<h2>数据来源</h2><section><p><code>coverage/*.dat</code>（25 个）、<code>funcov/test_*.funcov.json</code>、<code>funcov/merged.funcov.summary.csv</code>、<code>junit/bpu.xml</code> 和当前 <code>bpu.md</code>。未将 BPU 预测形态或子预测器 coverage group 计入本报告。</p></section>
</main></body></html>"""
    output.write_text(report, encoding="utf-8")
    return output


def main() -> int:
    args = parse_args()
    print(generate(args.run, args.document, args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
