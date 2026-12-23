#!/usr/bin/env python3
"""Generate the two BPU-top HTML reports from an existing regression run."""
from __future__ import annotations

import argparse
import difflib
import html
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


TOP_FILES = ("Bpu.sv", "BpuFlushCtrl.sv")
FEATURE_TESTS = {
    "BPU-01": ("test_bpu_context_flush_after_fencei_and_redirect",),
    "BPU-02": ("test_bpu_context_flush_global_disable_preserves_idle_behavior", "test_bpu_controller_cycle_contract"),
    "BPU-03": ("test_bpu_context_flush_after_fencei_and_redirect", "test_bpu_controller_cycle_contract"),
    "BPU-04": ("test_bpu_controller_cycle_contract", "test_bpu_end_to_end_refresh_contract"),
    "BPU-05": ("test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats",),
    "BPU-06": ("test_bpu_context_flush_mask_matrix_covers_control_encoding", "test_bpu_acceptance_all_masks"),
    "BPU-07": ("test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats",),
    "BPU-08": ("test_bpu_acceptance_all_masks", "test_bpu_end_to_end_refresh_contract"),
    "BPU-09": ("test_bpu_controller_cycle_contract", "test_bpu_acceptance_all_masks"),
    "BPU-10": ("test_bpu_controller_cycle_contract",),
    "BPU-11": ("test_bpu_controller_cycle_contract", "test_bpu_acceptance_all_masks"),
    "BPU-12": ("test_bpu_controller_cycle_contract", "test_bpu_end_to_end_refresh_contract"),
    "BPU-13": ("test_bpu_end_to_end_refresh_contract",),
    "BPU-14": ("test_bpu_controller_cycle_contract", "test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats"),
    "BPU-15": ("test_bpu_end_to_end_refresh_contract", "test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats"),
    "BPU-16": ("test_bpu_illegal_protocol_detection[BPU-29]",),
    "BPU-17": ("test_bpu_illegal_protocol_detection[BPU-30]",),
    "BPU-18": ("test_bpu_illegal_protocol_detection[BPU-31]",),
    "BPU-19": ("test_bpu_illegal_protocol_detection[BPU-32]",),
    "BPU-20": ("test_bpu_illegal_protocol_detection[BPU-33]",),
    "BPU-21": ("test_bpu_illegal_protocol_detection[BPU-34]",),
}
FEATURE_SIGNALS = {
    "BPU-01": "io.flush; fc.io.flush; fc.io.redirectEn",
    "BPU-02": "flushState; acceptFlush; activeFlushMask",
    "BPU-03": "io.redirectEn; io.contextFlush",
    "BPU-04": "io.resetDone; s_done; io.bpuFlushing",
    "BPU-05": "acceptFlush; flushState; activeFlushMask",
    "BPU-06": "currentFlushMask; getSubFlushEnable",
    "BPU-07": "activeFlushMask := io.flushMask",
    "BPU-08": "p.io.contextFlush; p.io.bpuFlushing; phr.io.contextFlush",
    "BPU-09": "predictorsDone; fc.io.resetDone",
    "BPU-10": "p.io.resetDone; contextFlush",
    "BPU-11": "predictorsDone; phr.io.resetDone; commonHR.io.resetDone",
    "BPU-12": "reset; sramResetDone; io.fromFtq",
    "BPU-13": "contextFlush; resetDone",
    "BPU-14": "bpuFlushing; p.io.bpuFlushing",
    "BPU-15": "flushState; activeFlushMask; contextFlush; bpuFlushing",
    "BPU-16": "io.contextFlush; s_waiting; s_flushing",
    "BPU-17": "io.contextFlush; io.bpuFlushing",
    "BPU-18": "s_flushing; io.resetDone; io.bpuFlushing",
    "BPU-19": "io.resetDone; fc.io.resetDone",
    "BPU-20": "p.io.resetDone; fc.io.resetDone",
    "BPU-21": "activeFlushMask; p.io.contextFlush; p.io.bpuFlushing",
}

# A matching pytest node is not sufficient for a feature to be functionally
# covered.  These are the results of auditing every condition in bpu.md
# against the stimulus and retained-DUT observations in this regression.
STRICT_AUDIT = {
    "BPU-01": ("PARTIAL", "只驱动了 fence.i；专用 bpuFlush/FENCE.TIME 输入和与 fence.i 同拍合并未驱动。"),
    "BPU-02": ("PARTIAL", "验证了 reset、disable 和 idle 接受，但未定向验证 flush+redirect 同拍、redirect-only 和参数非法值。"),
    "BPU-03": ("PARTIAL", "验证了一次 waiting 到 redirect 的事务，未验证无 redirect 长等待、重复 redirect 与无新 phase-1 的晚到 redirect。"),
    "BPU-04": ("COVERED", "真实 BpuFlushCtrl DUT 逐周期校验等待、完成当拍保持窗口、done 一拍和回到 idle；完整 Frontend 事务也观察到相同状态序列。"),
    "BPU-05": ("PARTIAL", "只在 waiting 注入一次忙时 fence.i 并验证下一事务；未定向覆盖 flushing/done 中请求和 flush 长时间为高。"),
    "BPU-06": ("PARTIAL", "覆盖当前七个可配 bit 和 128 个合法 mask，但未知 predictor 类型的 elaboration 报错未验证。"),
    "BPU-07": ("PARTIAL", "在 waiting 中改 CSR 后验证 mask 不变；未在完整 BPU 顶层 flushing 窗口中改 CSR 并核对下一事务。"),
    "BPU-08": ("STATIC_ONLY", "源码确认统一分发连线，但本次没有在完整 BPU 上逐个核对 selected/unselected 参与者的 contextFlush 与 bpuFlushing 端口。"),
    "BPU-09": ("PARTIAL", "不同真实参与者导致不同窗口长度，且控制器遍历所有 mask；但没有在完整 BPU 上逐项断言多参与者聚合、PHR 和 CommonHR 的完成输入。"),
    "BPU-10": ("PARTIAL", "观察产物记录了部分参与者的 resetDone 低到高，但回归未断言全部有状态参与者的真实握手，ITTAGE/RAS/历史模块缺少顶层接口证据。"),
    "BPU-11": ("PARTIAL", "与 BPU-09 相同：有状态机和部分完成时序证据，缺少完整 BPU 聚合输入的逐项断言。"),
    "BPU-12": ("PARTIAL", "只证明一次刷新后的架构继续提交；没有覆盖原硬件复位、sramResetDone 与无刷新数据路径保持。"),
    "BPU-13": ("NOT_COVERED", "清零与本地更新同拍的优先级属于参与者本地行为。本次按范围排除了子预测器，且没有顶层边界替代断言。"),
    "BPU-14": ("PARTIAL", "观察到全局窗口和 uBTB 清零；未对全部参与者验证窗口内输入/输出隔离及释放后请求处理。"),
    "BPU-15": ("PARTIAL", "端到端集成仅覆盖 uBTB 使能的一条路径，未同时满足本条要求的全部参与者完成归约和忙时场景。"),
    "BPU-16": ("MONITOR_ONLY", "只对 Python FlushProtocolMonitor 注入合成重复脉冲，没有在真实 BPU trace 上运行该检查。"),
    "BPU-17": ("MONITOR_ONLY", "只对 Python FlushProtocolMonitor 注入合成窗口缺失，没有在真实 BPU trace 上运行该检查。"),
    "BPU-18": ("MONITOR_ONLY", "只对 Python FlushProtocolMonitor 注入合成提前释放，没有在真实 BPU trace 上运行该检查。"),
    "BPU-19": ("MONITOR_ONLY", "只对 Python monitor 调用合成的 actual_clean=false；未把真实参与者清零状态与 resetDone 对照。"),
    "BPU-20": ("MONITOR_ONLY", "只对 Python FlushProtocolMonitor 注入合成完成电平下降，没有采样真实参与者完成保持。"),
    "BPU-21": ("MONITOR_ONLY", "只对 Python FlushProtocolMonitor 注入合成 mask/分发不一致，没有在真实 BPU 端口检查。"),
}


def esc(value: object) -> str:
    return html.escape(str(value))


def load_junit(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    root = ET.parse(path).getroot()
    for case in root.iter("testcase"):
        name = case.attrib.get("name", "")
        result[name] = "FAIL" if case.find("failure") is not None or case.find("error") is not None else "PASS"
    return result


def load_funcov(run: Path) -> tuple[dict, list[dict], dict[str, int]]:
    merged_path = run / "funcov" / "merged.funcov.json"
    merged = json.loads(merged_path.read_text(encoding="utf-8")) if merged_path.is_file() else {}
    rows = []
    for path in sorted((run / "funcov").glob("*.funcov.json")):
        if path.name == "merged.funcov.json":
            continue
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        row["_path"] = str(path)
        rows.append(row)
    groups: dict[str, list[int]] = {}
    for item in merged.get("summary", []):
        groups[str(item.get("Coverage_Group", ""))] = [int(item.get("Hit_Bins", 0) or 0), int(item.get("Total_Bins", 0) or 0)]
    return merged, rows, {k: v[0] * 1000 + v[1] for k, v in groups.items()}


def parse_info(path: Path) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    source = ""
    if not path.is_file():
        return result
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("SF:"):
            source = line[3:]
            if Path(source).name in TOP_FILES:
                result.setdefault(Path(source).name, {"lines": 0, "line_hit": 0, "branches": 0, "branch_hit": 0})
        elif source and Path(source).name in TOP_FILES and line.startswith("DA:"):
            result[Path(source).name]["lines"] += 1
            try:
                result[Path(source).name]["line_hit"] += int(line.split(",", 1)[1]) > 0
            except (IndexError, ValueError):
                pass
        elif source and Path(source).name in TOP_FILES and line.startswith("BRDA:"):
            result[Path(source).name]["branches"] += 1
            fields = line.split(",")
            result[Path(source).name]["branch_hit"] += len(fields) == 4 and fields[3] not in ("0", "-", "")
    return result


def feature_points(doc: Path) -> list[tuple[str, str, int]]:
    points = []
    for line_no, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        match = re.match(r"^\|\s*(BPU-\d+)\s+([^|]+)\|", line)
        if match:
            points.append((match.group(1), match.group(2).strip(), line_no))
    return points


def diff_summary(baseline: Path, candidate: Path) -> tuple[int, int, str]:
    if not candidate.is_file():
        return 0, 0, "candidate source missing"
    new = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    old = baseline.read_text(encoding="utf-8", errors="replace").splitlines() if baseline.is_file() else []
    added = sum(1 for line in difflib.ndiff(old, new) if line.startswith("+ "))
    removed = sum(1 for line in difflib.ndiff(old, new) if line.startswith("- "))
    return added, removed, "baseline file absent; candidate treated as entirely incremental" if not baseline.is_file() else ""


def diff_hunks(baseline: Path, candidate: Path, limit: int = 12) -> str:
    new = candidate.read_text(encoding="utf-8", errors="replace").splitlines() if candidate.is_file() else []
    old = baseline.read_text(encoding="utf-8", errors="replace").splitlines() if baseline.is_file() else []
    if not baseline.is_file():
        hunks = ["new file"]
    else:
        hunks = [line for line in difflib.unified_diff(old, new, n=1, lineterm="") if line.startswith("@@")]
    return "<br>".join(esc(line) for line in hunks[:limit]) or "no textual delta"


def bar(hit: int, total: int) -> str:
    pct = 100.0 * hit / total if total else 0.0
    return f"<div class='bar'><span style='width:{pct:.2f}%'></span></div><small>{hit}/{total} ({pct:.2f}%)</small>"


def status_for(point: str, junit: dict[str, str], source_text: str) -> tuple[str, str, str, str]:
    candidates = [name for name in junit if any(token in name for token in FEATURE_TESTS.get(point, ()))]
    passed = [name for name in candidates if junit[name] == "PASS"]
    failed = [name for name in candidates if junit[name] == "FAIL"]
    signals = FEATURE_SIGNALS.get(point, "")
    signal_count = sum(1 for signal in signals.split(";") if signal.strip() and signal.strip() in source_text)
    audited_state, audited_reason = STRICT_AUDIT[point]
    evidence = ", ".join(passed) or ", ".join(failed) or "无匹配测试节点"
    if failed:
        audited_state = "FAIL"
        audited_reason = "关联回归测试失败：" + ", ".join(failed)
    elif audited_state == "COVERED" and signal_count == 0:
        audited_state = "TEST_ONLY"
        audited_reason = "测试通过，但未能在顶层源码定位所有关键控制信号。"
    return audited_state, evidence, signals, audited_reason


def html_report(run: Path, title: str, body: str) -> str:
    return f"""<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>{esc(title)}</title><style>
body{{font:14px system-ui,-apple-system,sans-serif;margin:2rem;color:#17202a;background:#f5f7fa}}main{{max-width:1500px;margin:auto}}h1{{margin-bottom:.25rem}}h2{{margin-top:2rem}}section,.metric{{background:#fff;border:1px solid #d8dee6;border-radius:6px;padding:1rem;margin:1rem 0}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:1rem}}table{{border-collapse:collapse;width:100%;background:#fff}}th,td{{border:1px solid #d8dee6;padding:.45rem;text-align:left;vertical-align:top}}th{{background:#eef2f6}}code{{font-size:11px;word-break:break-all}}.bar{{background:#e5e7eb;height:10px;min-width:140px;border-radius:2px;overflow:hidden}}.bar span{{display:block;height:100%;background:#2f855a}}small{{color:#4a5568}}.warn{{color:#9b2c2c;font-weight:600}}.partial{{color:#9c6500;font-weight:600}}.covered{{color:#276749;font-weight:600}}.note{{background:#fff8e1;border-left:4px solid #d69e2e;padding:.75rem}}details{{margin:.35rem 0}}
</style><main><h1>{esc(title)}</h1><p>运行目录：<code>{esc(run)}</code></p>{body}</main></html>"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--function-doc", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--baseline-root", type=Path, required=True)
    args = parser.parse_args()
    run = args.run.resolve()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    junit = load_junit(run / "junit" / "bpu.xml")
    merged, rows, _ = load_funcov(run)
    info = parse_info(run / "coverage" / "merged.info")
    source = "\n".join((args.source_root / "src/main/scala/xiangshan/frontend/bpu/Bpu.scala").read_text(encoding="utf-8", errors="replace").splitlines() + (args.source_root / "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala").read_text(encoding="utf-8", errors="replace").splitlines())
    points = feature_points(args.function_doc)
    point_results = [
        (point, title, line_no, *status_for(point, junit, source))
        for point, title, line_no in points
    ]
    point_counts = Counter(item[3] for item in point_results)
    stats = Counter(junit.values())
    total_hit = sum(int(i.get("Hit_Bins", 0) or 0) for i in merged.get("summary", []))
    total_bins = sum(int(i.get("Total_Bins", 0) or 0) for i in merged.get("summary", []))
    # Keep only top-level BPU behavior.  The existing recorder also emits
    # predictor-specific bins, but those are outside this report's scope.
    bpu_groups = [
        i for i in merged.get("summary", [])
        if str(i.get("Coverage_Group", "")).startswith("bpu_")
        and not str(i.get("Coverage_Group", "")).startswith("bpu_subpred_")
    ]
    bpu_hit = sum(int(i.get("Hit_Bins", 0) or 0) for i in bpu_groups)
    bpu_total = sum(int(i.get("Total_Bins", 0) or 0) for i in bpu_groups)
    code_rows = []
    line_hit = line_total = branch_hit = branch_total = 0
    for name in TOP_FILES:
        item = info.get(name, {"lines": 0, "line_hit": 0, "branches": 0, "branch_hit": 0})
        line_total += item["lines"]
        line_hit += item["line_hit"]
        branch_total += item["branches"]
        branch_hit += item["branch_hit"]
        code_rows.append(f"<tr><td><code>{esc(name)}</code></td><td>{bar(item['line_hit'], item['lines'])}</td><td>{bar(item['branch_hit'], item['branches'])}</td></tr>")
    added_bpu, removed_bpu, bpu_note = diff_summary(args.baseline_root / "src/main/scala/xiangshan/frontend/bpu/Bpu.scala", args.source_root / "src/main/scala/xiangshan/frontend/bpu/Bpu.scala")
    added_ctrl, removed_ctrl, ctrl_note = diff_summary(args.baseline_root / "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala", args.source_root / "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala")
    failures = [name for name, state in junit.items() if state == "FAIL"]
    common = f"<div class='grid'><div class='metric'><b>pytest</b><p>PASS={stats['PASS']}，FAIL={stats['FAIL']}，总数={len(junit)}</p></div><div class='metric'><b>BPU 顶层代码覆盖率</b><p>{bar(line_hit, line_total)}</p><p>分支：{bar(branch_hit, branch_total)}</p></div><div class='metric'><b>现有 recorder 辅助 bin</b><p>{bar(bpu_hit, bpu_total)}</p><p>仅为 BPU 顶层信号 bin，非 bpu.md 21 个功能点。</p></div></div>"
    scope = "<div class='note'><b>代码范围：</b>仅统计生成 RTL 的 Bpu.sv、BpuFlushCtrl.sv；排除所有子预测器、Frontend wrapper、测试平台和 SRAM 生成文件。RTL-SPEC 14、15 文件按要求不纳入设计差异判断。</div>"
    code = f"<h2>代码覆盖率</h2>{scope}<table><tr><th>RTL 文件</th><th>行覆盖率</th><th>分支覆盖率</th></tr>{''.join(code_rows)}<tr><th>合计</th><th>{bar(line_hit,line_total)}</th><th>{bar(branch_hit,branch_total)}</th></tr></table>"
    funcs = "<h2>现有 recorder 辅助 bin 口径</h2><p>采用回归生成的 merged.funcov.json，按现有 Coverage_Group/bin 定义统计。该 recorder 未按 bpu.md 映射，不能将 bin 总数当作 21 个 BPU 顶层功能点；21 点结果见另一份映射报告。</p><table><tr><th>Coverage_Group</th><th>覆盖 bin</th><th>总 bin</th></tr>" + "".join(f"<tr><td>{esc(i.get('Coverage_Group'))}</td><td>{i.get('Hit_Bins',0)}</td><td>{i.get('Total_Bins',0)}</td></tr>" for i in bpu_groups) + "</table>"
    failure_html = "<h2>失败测试</h2><table><tr><th>节点</th><th>状态</th></tr>" + "".join(f"<tr><td><code>{esc(x)}</code></td><td class='warn'>FAIL</td></tr>" for x in failures) + ("" if failures else "<tr><td colspan='2'>无</td></tr>") + "</table>"
    existing_body = common + code + funcs + failure_html + "<h2>增量差异摘要</h2><table><tr><th>源文件</th><th>新增行</th><th>删除行</th><th>变更区段</th><th>说明</th></tr>" + f"<tr><td>Bpu.scala</td><td>{added_bpu}</td><td>{removed_bpu}</td><td><code>{diff_hunks(args.baseline_root / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala', args.source_root / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala')}</code></td><td>{esc(bpu_note or 'BPU flush top-level implementation delta')}</td></tr><tr><td>BpuFlushCtrl.scala</td><td>{added_ctrl}</td><td>{removed_ctrl}</td><td><code>{diff_hunks(args.baseline_root / 'src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala', args.source_root / 'src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala')}</code></td><td>{esc(ctrl_note or 'new controller file in incremental source')}</td></tr></table>"
    (output / "bpu_top_existing_functional.html").write_text(html_report(run, "BPU 顶层覆盖率报告（现有功能覆盖口径）", existing_body), encoding="utf-8")
    map_rows = []
    for point, title, line_no, state, evidence, signals, audit_reason in point_results:
        cls = "covered" if state == "COVERED" else "partial" if state in {"PARTIAL", "TEST_ONLY", "STATIC_ONLY", "MONITOR_ONLY"} else "warn"
        map_rows.append(f"<tr><td>{esc(point)}</td><td>{esc(title)}</td><td>{line_no}</td><td class='{cls}'>{state}</td><td><code>{esc(evidence)}</code></td><td><code>{esc(signals)}</code></td><td>{esc(audit_reason)}</td></tr>")
    mapping_note = "<div class='note'><b>严格审计方法：</b>逐项核对 bpu.md 的触发条件和预期结果。通过的关联测试不自动等同完整覆盖；只有真实 DUT 证据覆盖本条全部关键条件才记为 COVERED。STATIC_ONLY、MONITOR_ONLY 和 PARTIAL 均不计入完整覆盖。BPU-16..21 现有测试的标号仍是旧清单的 BPU-29..34，只能证明 Python monitor 自身可识别合成违例。</div>"
    point_summary = f"<section><h2>bpu.md 的 21 个 BPU 顶层功能点</h2><p><b>完整覆盖：</b>{point_counts['COVERED']}/21（{point_counts['COVERED'] * 100 / len(point_results):.2f}%）；<b>部分覆盖：</b>{point_counts['PARTIAL']}；<b>仅静态源码：</b>{point_counts['STATIC_ONLY']}；<b>仅 monitor 单元测试：</b>{point_counts['MONITOR_ONLY']}；<b>仅测试证据：</b>{point_counts['TEST_ONLY']}；<b>失败：</b>{point_counts['FAIL']}；<b>未覆盖：</b>{point_counts['NOT_COVERED']}。</p><p>本轮严格口径只把 BPU-04 记为完整覆盖：它由真实 BpuFlushCtrl DUT 的逐周期断言和完整 Frontend 事务共同覆盖。其他分点的缺口见表格。</p></section>"
    mapped_body = common + code + mapping_note + point_summary + f"<table><tr><th>功能点</th><th>标题</th><th>bpu.md 行</th><th>状态</th><th>测试/JUnit 证据</th><th>顶层 RTL 信号</th><th>分点说明</th></tr>{''.join(map_rows)}</table>{failure_html}<h2>增量差异摘要</h2><table><tr><th>源文件</th><th>新增行</th><th>删除行</th><th>变更区段</th><th>说明</th></tr>" + f"<tr><td>Bpu.scala</td><td>{added_bpu}</td><td>{removed_bpu}</td><td><code>{diff_hunks(args.baseline_root / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala', args.source_root / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala')}</code></td><td>{esc(bpu_note or 'BPU flush top-level implementation delta')}</td></tr><tr><td>BpuFlushCtrl.scala</td><td>{added_ctrl}</td><td>{removed_ctrl}</td><td><code>{diff_hunks(args.baseline_root / 'src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala', args.source_root / 'src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala')}</code></td><td>{esc(ctrl_note or 'new controller file in incremental source')}</td></tr></table>"
    (output / "bpu_top_function_mapping.html").write_text(html_report(run, "BPU 顶层覆盖率报告（bpu.md 功能点映射口径）", mapped_body), encoding="utf-8")
    print(output / "bpu_top_existing_functional.html")
    print(output / "bpu_top_function_mapping.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
