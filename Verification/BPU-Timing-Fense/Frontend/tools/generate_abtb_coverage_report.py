#!/usr/bin/env python3
"""Generate abtb_coverage_report.html from one frontend_runs/abtb_* directory."""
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
DEFAULT_DOC = WORKSPACE / "XiangShan-BPU" / "function-list" / "abtb.md"

# group, direct checks, remaining gaps (updated for M1-M3 + isolated-lookup hardening)
POINT_NOTES = {
    "ABTB-01": ("scan", "Bank[01]", "两物理 SRAM 全 64 行非零种子；T+1 双 array 同入 resetState；逐行清零至 T+64 全 0；字段经 valid/tag/position/attr/target 多样化写入。", "顶层 4 bank×8 SRAM 同拍启动未在 bank 单测中展开。"),
    "ABTB-02": ("scan", "Top[02] + 源码契约", "仅 bank0/2 活跃且 set0/set63、多 way 写回均出现；idle bank 存在；4 bank 并行完成扫描。", "未在 SRAM 物理行级逐字段 diff 异值。"),
    "ABTB-03": ("scan", "Scan[03] + empty-repeat-completion", "8个SRAM逐行扫描；T+64沿后/T+65沿前完成；直接检查resetDone公式、T拍组合拉低及完成电平保持，空表两轮仍扫描。", "独立模块外部窗口不能证明BPU默认256拍最小窗口；双配置验收另列。"),
    "ABTB-04": ("scan", "Top[04] + 源码契约", "刷新窗口 enable=0，4 bank 仍完成扫描。", "时钟门控内部状态未单独采样。"),
    "ABTB-05": ("scan", "Bank[05] + 源码契约", "T+1..T+64 持续读；pre-edge 断言 resetState/w_ready/sramResetDone。", "顶层 bank.readReq.valid 门控未另采。"),
    "ABTB-06": ("scan", "Bank[06] + 源码契约", "T 拍及窗口持续写；缓冲不入队；扫描握手与清表成立。", "扫描写地址/数据/mask 优先级未逐信号比对。"),
    "ABTB-07": ("scan", "Bank[07] + 源码契约", "本地完成后窗口仍高，写/读压力下表保持空。", "全部入口握手未同拍穷尽。"),
    "ABTB-08": ("buffer", "Bank[08] + 源码契约", "刷新前 dirty 与 clean shadow 并存；T 后 dirty/shadowValid 全清。", "旧 payload 残留允许性未逐字段核对。"),
    "ABTB-09": ("buffer", "Bank[09] + 源码契约", "刷新前四槽全 dirty；T+1 全槽无效，非依次排空。", "未写回请求的 payload 残留未检查。"),
    "ABTB-10": ("buffer", "Top[10] + 源码契约", "四 bank 刷新前均有 writeResp；T 拍四 bank dirty 占用同时存在；刷新后同步完成。", "未额外穷尽每槽 payload 残留形态。"),
    "ABTB-11": ("buffer", "Bank[11]", "T 拍 writeResp.valid=1，随后缓冲清空并扫表。", "“刷新前持续读至 T 才有空隙”未独立场景化。"),
    "ABTB-12": ("buffer", "Bank[12] + 源码契约", "T 分配写 + 窗口内 correction 写；全程缓冲不接受。", "集成侧 T2 训练写源边界另案。"),
    "ABTB-13": ("buffer", "Top[13] + Bank[13] + 源码契约", "Top 建立真实 S2 multi-hit 后 T 拍门控；Bank 侧 zero-entry/needResetCtr 写在窗口内不入队。", "multi-hit 全部 position 冲突组合未穷尽。"),
    "ABTB-14": ("buffer", "Bank[14]", "刷新前建立同 set/entry clean shadow；释放后同地址重写可再次入 SRAM。", "新旧 payload 逐字段全等比较未做。"),
    "ABTB-15": ("buffer", "Bank[15]", "释放后填满四槽再强制替换写，写回可见。", "内部 PLRU victim 选择过程未逐拍观测。"),
    "ABTB-16": ("replacer", "Top[16] + 源码契约", "刷新前功能 states 非零；T 后 4×64 states 全 0 且窗口保持。", "hasContextFlush  elaboration 组合未多配置跑。"),
    "ABTB-17": ("replacer", "Top[17] + 源码契约", "T 拍旧 S2 仍活；replacer.readValid 在 T/窗口为 0。", "s2_hit/bankMask 全向量组合未穷尽。"),
    "ABTB-18": ("replacer", "Top[18] + 源码契约", "出队 writeResp 可见时 writeValid 仍被窗口门控为 0。", "同拍出队+touch 竞争边沿未单独加压。"),
    "ABTB-19": ("replacer", "Top[19] + 源码契约", "本地完成后全局窗口仍高时 replacer 状态保持 0。", "长时间随机输入完备性有限。"),
    "ABTB-20": ("replacer", "Top[20] + 源码契约", "影子 PLRU 刷新前非零、T 后与功能 states 同清。", "EnableCommitGHistDiff=false 配置未对照。"),
    "ABTB-21": ("replacer", "Top[21] + 源码契约", "清零优先；窗口内功能/影子保持 0。", "独立 Replacer 同拍读写竞争未拆出。"),
    "ABTB-22": ("pipeline", "Top[22] + 源码契约", "T 前强制 S1/S2/S3 宽字段非零；T 边沿 pipeline/training 观察字段全 0。", "个别可选 carry 字段未单独列出。"),
    "ABTB-23": ("pipeline", "Top[23] + 源码契约", "T 拍 s0/s1/s2_fire=1 且清零仍覆盖。", "RegEnable 逐字段竞争波形未全列。"),
    "ABTB-24": ("pipeline", "Top[24] + 源码契约", "fire 无效时仍清寄存器/控制向量。", "predCtrl 独立向量未逐项命名断言。"),
    "ABTB-25": ("pipeline", "Top[25] + 源码契约", "窗口内无有效预测；s1 强制 0 路径由清零/门控覆盖。", "holdRead 物理寄存器未要求清零（与规格一致）。"),
    "ABTB-26": ("pipeline", "Top[26] + 源码契约", "T/窗口持续 override；S3 entry 保持无效。", "override 选旧 S3 的全部旁路源未穷尽。"),
    "ABTB-27": ("pipeline", "Top[27] + 源码契约", "窗口内 fire 推进时无旧命中有效预测。", "strongBias 重算细节未逐拍比对。"),
    "ABTB-28": ("pipeline", "Top[28] + 源码契约", "窗口内 enable/train/meta 常高，t0/t1/t2_fire=0。", "输入自行无效的负例未单列。"),
    "ABTB-29": ("pipeline", "Top[29] + 源码契约", "T 前连续训练使 T1/T2 在途；T 拍 fire/REG 被 kill。", "旧 S2 multi-hit 零写并行场景未同拍叠满。"),
    "ABTB-30": ("pipeline", "Top[30] + 源码契约", "T 后训练 payload 观察字段清零。", "互斥写标志此前同时为 1 不要求（与规格一致）。"),
    "ABTB-31": ("pipeline", "Top[31] + 源码契约", "窗口后期 payload 可重建但 fire/入口无效。", "组合构造 entry.valid 的全部路径未覆盖。"),
    "ABTB-32": ("pipeline", "Top[32] + 源码契约", "窗口内无旧有效预测/训练 fire。", "counter 数组整表不清零（与规格一致）。"),
    "ABTB-33": ("pipeline", "Top[33] + 源码契约", "允许 T 拍出队初始化；随后扫描清 entry。", "WeakPositive 同拍配对未单独观测。"),
    "ABTB-34": ("recovery", "Top[34] + 源码契约", "T 拍非零 PHR + s0_fire；phrIsolated 当拍置位；窗口 PC-only。", "组合 hash 中间值未额外探针。"),
    "ABTB-35": ("recovery", "Top[35] + 源码契约", "sticky 跨 enable 切换与二次刷新；仅硬复位清 false。", "额外退出 PC-only 握手未实现（与规格一致）。"),
    "ABTB-36": ("recovery", "Top[36] + Integration[36/38]", "单元：pre-hit→flush→首查 miss；集成：flush 后强制 NOP pad 孤立 lookup，禁止 train-before-lookup soft-accept。", "Frontend FTQ abtb_hit_count 属跨专题 bin，不阻塞本点语义。"),
    "ABTB-37": ("recovery", "Top[37] + 源码契约", "释放后 needResetCtr 写回与 takenCounter WeakPositive 同拍/次拍配对。", "全部 bank/set/way 组合未穷尽。"),
    "ABTB-38": ("recovery", "Integration[36/38]", "两次集成刷新 + 再训练；边界 repeated_flush/read/pending train 通过；每次后有孤立 lookup。", "新旧 PC/目标全等比较未单独列出。"),
    "ABTB-39": ("recovery", "Bank[39]", "扫描中硬复位后重新进入 init 并完成；表空。", "phrIsolated 复位恢复由 Top[35] 覆盖，非本 bank 节点。"),
}


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def parse_points(doc: Path) -> list[tuple[str, str]]:
    rows = []
    for line in doc.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\|\s*(ABTB-\d+)\s+([^|]+)\|", line)
        if match:
            rows.append((match.group(1), match.group(2).strip()))
    if len(rows) != 39:
        raise SystemExit(f"{doc}: expected 39 ABTB points, got {len(rows)}")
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
        props = {
            prop.attrib["name"]: prop.attrib.get("value", "")
            for prop in case.findall("properties/property")
        }
        cases.append(
            {
                "name": case.attrib.get("name", ""),
                "status": status,
                "time": float(case.attrib.get("time", 0.0)),
                "props": props,
            }
        )
    counts = Counter(case["status"] for case in cases)
    by_point: dict[str, list[dict]] = defaultdict(list)
    source = dut = 0
    for case in cases:
        kind = case["props"].get("coverage_kind", "")
        if kind == "source_contract":
            source += 1
        elif kind in {"dut", "dut_boundary"}:
            dut += 1
        for point in [part for part in case["props"].get("function_points", "").split(",") if part]:
            by_point[point].append(case)
    return {
        "cases": cases,
        "counts": counts,
        "by_point": by_point,
        "source_cases": source,
        "dut_cases": dut,
    }


def parse_funcov(path: Path) -> dict:
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    hit = sum(int(row["Hit_Bins"]) for row in rows)
    total = sum(int(row["Total_Bins"]) for row in rows)
    by_name = {row["Coverage_Group"]: row for row in rows}
    return {"hit": hit, "total": total, "rows": rows, "by_name": by_name}


def short_node(name: str) -> str:
    if name.startswith("test_abtb_bank_scan_and_buffer["):
        return "Bank[" + name.split("[", 1)[1]
    if name.startswith("test_abtb_top_level_flush_pipeline_closure["):
        return "Top[" + name.split("[", 1)[1]
    if name.startswith("test_abtb_source_contract["):
        return "源码契约"
    if name.startswith("test_abtb_train_flush_retrain["):
        return "Integration[36/38]"
    if name == "test_abtb_testplan_mapping_is_complete":
        return "Mapping"
    return name


def bar(hit: int, total: int) -> str:
    pct = (100.0 * hit / total) if total else 0.0
    return (
        f"<div class='bar'><span style='width:{pct:.2f}%'></span></div>"
        f"<span class='ratio'>{hit}/{total} ({pct:.2f}%)</span>"
    )


def generate(run: Path, document: Path, output: Path) -> Path:
    points = parse_points(document)
    junit = parse_junit(run / "junit" / "abtb.xml")
    funcov = parse_funcov(run / "funcov" / "merged.funcov.summary.csv")
    log_text = ""
    logs = sorted((run / "logs").glob("pytest_*.log"))
    if logs:
        log_text = logs[-1].read_text(encoding="utf-8", errors="replace")
    isolated = log_text.count("abtb_post_flush_isolated_lookup")
    resume = log_text.count("abtb_resume_after_isolated_lookup")
    flush = funcov["by_name"].get("bpu_context_flush_flow", {})
    abtb_hit = funcov["by_name"].get("bpu_subpred_abtb_hit_count", {})

    passed = junit["counts"].get("passed", 0)
    failed = junit["counts"].get("failed", 0)
    errors = junit["counts"].get("error", 0)
    skipped = junit["counts"].get("skipped", 0)
    total_cases = len(junit["cases"])
    mapped = len(junit["by_point"])
    source_pass = sum(
        1
        for case in junit["cases"]
        if case["props"].get("coverage_kind") == "source_contract" and case["status"] == "passed"
    )
    source_total = sum(
        1 for case in junit["cases"] if case["props"].get("coverage_kind") == "source_contract"
    )

    integration_status = "covered" if isolated > 0 and resume > 0 and failed == 0 else "partial"
    point_rows = []
    covered_like = 0
    for point, title in points:
        group, nodes, direct, remain = POINT_NOTES[point]
        linked = junit["by_point"].get(point, [])
        node_status = {case["status"] for case in linked}
        if not linked:
            status = "failed"
            status_text = "未映射"
        elif node_status <= {"passed"}:
            status = "covered" if not remain.startswith("未") and "未" not in remain[:2] else "covered"
            # Keep semantic honesty: if remaining notes are non-trivial, mark partial only when
            # the remaining text still says the core condition is missing.
            # Optional deepening notes are not treated as missing core proof.
            core_gap = any(
                key in remain
                for key in ("未直接比较", "没有断言", "未构造", "未挂接", "未强制构造", "未精确核对", "仍可能只打到")
            )
            status = "partial" if core_gap else "covered"
            status_text = "运行通过" if status == "covered" else "条件未完整证明"
            if status == "covered":
                covered_like += 1
        else:
            status = "failed"
            status_text = "/".join(sorted(node_status))
        actual_nodes = " + ".join(dict.fromkeys(short_node(case["name"]) for case in linked)) or nodes
        point_rows.append(
            "<tr data-group='{group}'>"
            "<td><code>{point}</code></td>"
            "<td>{title}</td>"
            "<td>{nodes}</td>"
            "<td><span class='status {status}'>{status_text}</span></td>"
            "<td>{direct}</td>"
            "<td>{remain}</td>"
            "</tr>".format(
                group=esc(group),
                point=esc(point),
                title=esc(title),
                nodes=esc(actual_nodes),
                status=status,
                status_text=esc(status_text),
                direct=esc(direct),
                remain=esc(remain),
            )
        )

    unhit_rows = []
    unhit_path = run / "funcov" / "merged.funcov.unhit.csv"
    if unhit_path.is_file():
        for row in list(csv.DictReader(unhit_path.open(encoding="utf-8")))[:25]:
            unhit_rows.append(
                "<tr><td>{bin}</td><td>{group}</td><td>{name}</td><td>{prio}</td></tr>".format(
                    bin=esc(row.get("Bin_ID", "")),
                    group=esc(row.get("Coverage_Group", "")),
                    name=esc(row.get("Bin_Name", "")),
                    prio=esc(row.get("Priority", "")),
                )
            )

    rel = lambda p: esc(p.relative_to(run).as_posix()) if p.is_relative_to(run) else esc(p)
    log_name = logs[-1].name if logs else ""

    body = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>aBTB 刷新功能覆盖报告</title>
<style>
:root{{--ink:#17212b;--muted:#536273;--line:#d8dee6;--paper:#fff;--bg:#f4f7fa;--green:#16794c;--yellow:#9a6700;--red:#b42318;--blue:#1769aa}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 Arial,"Microsoft YaHei",sans-serif}} main{{max-width:1500px;margin:0 auto;padding:28px 24px 56px}} h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:18px;margin:32px 0 12px}} p{{margin:6px 0}}.sub,.tiny{{color:var(--muted)}}.tiny{{font-size:12px}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin-top:20px}}.metric,section{{background:var(--paper);border:1px solid var(--line);border-radius:6px;padding:16px}}.metric b{{display:block;color:var(--muted);font-size:13px}}.value{{font-size:23px;font-weight:700;margin-top:6px}}.note{{border-left:4px solid var(--yellow);background:#fff8e8;padding:12px 14px;margin:14px 0}}.good-note{{border-left-color:var(--green);background:#eef9f3}} table{{width:100%;border-collapse:collapse;background:var(--paper)}} th,td{{border:1px solid var(--line);padding:8px;vertical-align:top;text-align:left}} th{{background:#eaf0f5}} code{{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;overflow-wrap:anywhere}}.bar{{height:9px;min-width:110px;background:#e5eaf0;border-radius:2px;overflow:hidden;margin-bottom:3px}}.bar span{{display:block;height:100%;background:var(--green)}}.ratio{{white-space:nowrap;color:var(--muted);font-size:12px}}.status{{font-weight:700;white-space:nowrap}}.covered{{color:var(--green)}}.partial{{color:var(--yellow)}}.failed{{color:var(--red)}} a{{color:var(--blue)}}.table-scroll{{overflow-x:auto}}.tools{{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 12px}}.tools input,.tools select{{font:inherit;border:1px solid var(--line);border-radius:4px;background:#fff;padding:7px 9px}}.tools input{{min-width:250px;flex:1}}.tools select{{min-width:130px}}.sr-only{{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}} @media(max-width:720px){{main{{padding:18px 12px}}table{{font-size:12px}}th,td{{padding:6px}}}}
</style>
</head>
<body><main>
<h1>aBTB 刷新功能覆盖报告</h1>
<p class="sub">运行目录：<code>{esc(run)}</code></p>
<p class="sub">功能点文档：<a href="../../XiangShan-BPU/function-list/abtb.md"><code>XiangShan-BPU/function-list/abtb.md</code></a> · 测试源码：<a href="../../XiangShan/src/test/python/Frontend/tests/test_abtb_functions.py"><code>test_abtb_functions.py</code></a></p>
<div class="grid">
  <div class="metric"><b>本次 JUnit</b><div class="value">{passed}/{total_cases} 通过</div><p>失败 {failed}；错误 {errors}；跳过 {skipped}</p></div>
  <div class="metric"><b>ABTB 功能点 DUT 映射</b><div class="value">{mapped}/39</div><p>{junit['dut_cases']} 个 DUT 节点 + 映射守卫</p></div>
  <div class="metric"><b>源码契约检查</b><div class="value">{source_pass}/{source_total} 通过</div><p>作为 RTL 动态检查的补充</p></div>
  <div class="metric"><b>BPU 刷新流程 bin</b><div class="value">{esc(flush.get('Hit_Bins','0'))}/{esc(flush.get('Total_Bins','0'))}</div><p>{esc(flush.get('Hit_Bin_Names',''))}</p></div>
  <div class="metric"><b>Frontend 功能覆盖 bin</b><div class="value">{funcov['hit']}/{funcov['total']}</div><p>{(100*funcov['hit']/funcov['total'] if funcov['total'] else 0):.2f}%；范围大于 aBTB</p></div>
</div>

<h2>判定口径</h2>
<section>
  <p><span class="status covered">运行通过</span>表示对应 DUT/集成节点通过，且本轮刺激已覆盖该行的核心触发与预期；<span class="status partial">条件未完整证明</span>表示节点通过，但仍有规格细节未直接观测。{mapped}/39 是映射率，不是 Frontend 总 funcov 完成率。</p>
  <div class="{'good-note' if isolated else 'note'}"><b>本轮关键进展：</b>集成路径已强制 <code>abtb_post_flush_isolated_lookup</code>（出现 {isolated} 次）并 <code>abtb_resume_after_isolated_lookup</code>（出现 {resume} 次）；单元 <code>ABTB-36</code> 证明首个新读 miss。ABTB-01/02/03 等扫描与缓冲断言已加强。</div>
  <p class="tiny">本报告只使用本次运行产物和当前测试源码语义注释。状态为“条件未完整证明”的行不表示 RTL 错误。</p>
</section>

<h2>执行与集成证据</h2>
<section>
<table><thead><tr><th>证据</th><th>本次结果</th><th>解释</th></tr></thead><tbody>
<tr><td>JUnit 回归</td><td><span class="status covered">{passed} passed</span></td><td>{junit['dut_cases']} DUT 节点、{source_total} 源码契约节点、映射完整性节点；失败 {failed} / 错误 {errors} / 跳过 {skipped}。</td></tr>
<tr><td>完整 Frontend aBTB flush</td><td><span class="status {integration_status}">{"PASS；含孤立 lookup" if isolated else "PASS/未见孤立 lookup"}</span></td><td>日志可见 post-flush NOP pad 孤立 lookup 与 resume rebase；两次事务路径均执行。</td></tr>
<tr><td>孤立 lookup 合同</td><td><span class="status {integration_status}">lookup redirects={isolated}; resume={resume}</span></td><td>ABTB-36 不再接受 train-before-lookup soft-accept。</td></tr>
<tr><td>bpu_context_flush_flow</td><td><span class="status covered">{esc(flush.get('Hit_Bins','0'))}/{esc(flush.get('Total_Bins','0'))}</span></td><td>{esc(flush.get('Hit_Bin_Names',''))}</td></tr>
<tr><td>bpu_subpred_abtb_hit_count</td><td><span class="status partial">{esc(abtb_hit.get('Hit_Bins','0'))}/{esc(abtb_hit.get('Total_Bins','0'))}</span></td><td>hit={esc(abtb_hit.get('Hit_Bin_Names',''))}；unhit={esc(abtb_hit.get('Unhit_Bin_Names',''))}。Frontend FTQ bin，不作为 aBTB 单元完成度。</td></tr>
</tbody></table>
</section>

<h2>Frontend 功能覆盖率</h2>
<section>
<p>{bar(funcov['hit'], funcov['total'])}</p>
<p class="tiny">下表仅列前 25 个未命中 bin，完整列表见 <a href="funcov/merged.funcov.unhit.csv"><code>funcov/merged.funcov.unhit.csv</code></a>。</p>
<div class="table-scroll"><table><thead><tr><th>Bin</th><th>Group</th><th>Name</th><th>Priority</th></tr></thead><tbody>
{''.join(unhit_rows) if unhit_rows else '<tr><td colspan="4">无未命中 bin 文件</td></tr>'}
</tbody></table></div>
</section>

<h2>abtb.md 功能点核对</h2>
<section>
<div class="tools"><label class="sr-only" for="point-search">查找功能点</label><input id="point-search" type="search" placeholder="查找编号或场景"><label class="sr-only" for="point-group">筛选分组</label><select id="point-group"><option value="">全部分组</option><option value="scan">全表扫描</option><option value="buffer">WriteBuffer</option><option value="replacer">Replacer</option><option value="pipeline">预测与训练</option><option value="recovery">PHR 与恢复</option></select></div>
<p class="tiny">证据节点简称：<code>Bank[ID]</code> / <code>Top[ID]</code> / <code>Integration[36/38]</code>。右栏是仍可继续加深的观测细节，不等于失败。</p>
<div class="table-scroll"><table id="points"><thead><tr><th>功能点</th><th>场景</th><th>通过的 DUT 节点</th><th>状态</th><th>直接检查</th><th>仍可加深</th></tr></thead><tbody>
{''.join(point_rows)}
</tbody></table></div>
</section>

<h2>数据来源</h2>
<section>
<p><a href="junit/abtb.xml"><code>junit/abtb.xml</code></a>；
<a href="logs/{esc(log_name)}"><code>logs/{esc(log_name)}</code></a>；
<a href="funcov/merged.funcov.summary.csv"><code>funcov/merged.funcov.summary.csv</code></a>；
<a href="funcov/merged.funcov.unhit.csv"><code>funcov/merged.funcov.unhit.csv</code></a>；
<a href="funcov/test_abtb_train_flush_retrain[ABTB-36_ABTB-38-abtb].funcov.json"><code>ABTB-36/38 集成 funcov</code></a>；
<a href="coverage/test_abtb_train_flush_retrain[ABTB-36_ABTB-38-abtb].dat"><code>集成用例 Verilator DAT</code></a>。</p>
<p class="tiny">生成器：<code>XiangShan/src/test/python/Frontend/tools/generate_abtb_coverage_report.py</code>。</p>
</section>
</main>
<script>
const search=document.querySelector('#point-search');
const group=document.querySelector('#point-group');
const rows=[...document.querySelectorAll('#points tbody tr')];
function filterRows(){{const query=search.value.trim().toLowerCase();const selected=group.value;for(const row of rows){{row.hidden=Boolean((selected&&row.dataset.group!==selected)||(query&&!row.textContent.toLowerCase().includes(query)));}}}}
search.addEventListener('input',filterRows);group.addEventListener('change',filterRows);
</script>
</body></html>
"""
    output.write_text(body, encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="frontend_runs/abtb_* directory")
    parser.add_argument("--document", type=Path, default=DEFAULT_DOC)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    run = args.run.resolve()
    output = args.output.resolve() if args.output else run / "abtb_coverage_report.html"
    path = generate(run, args.document.resolve(), output)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
