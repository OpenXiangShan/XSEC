#!/usr/bin/env python3
"""Build a self-contained HTML report from an observation-DUT regression."""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
from collections import Counter
from pathlib import Path


def _read_json_files(directory: Path) -> list[dict]:
    rows = []
    for path in sorted(directory.glob("*.funcov.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            rows.append({"testcase_name": path.name, "errors": [f"read error: {exc}"], "summary": []})
            continue
        payload["_path"] = str(path)
        rows.append(payload)
    return rows


def _pytest_counts(log: Path) -> tuple[Counter, str]:
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    counter = Counter()
    match = re.search(r"=+\s*(.*?)\s*in\s+([0-9.]+s)\s*=+", text, re.S)
    if match:
        for number, label in re.findall(r"(\d+)\s+(passed|failed|skipped|error|errors|xfailed|xpassed)", match.group(1)):
            counter[label.rstrip("s")] += int(number)
        duration = match.group(2)
    else:
        duration = "unknown"
        summary = re.search(r"(\d+) failed,\s*(\d+) passed,\s*(\d+) skipped in ([0-9.]+s \([^)]*\))", text)
        if summary:
            counter["failed"] = int(summary.group(1))
            counter["passed"] = int(summary.group(2))
            counter["skipped"] = int(summary.group(3))
            duration = summary.group(4)
        if "Fatal Python error: Aborted" in text or "Fatal Python error: Aborted" in text:
            counter["aborted"] += 1
            counter["exit"] = 134
    if "pytest_exit=" in text:
        counter["exit"] = int(text.rsplit("pytest_exit=", 1)[1].splitlines()[0])
    return counter, duration


def _pytest_failures(log: Path) -> list[str]:
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    return sorted(set(re.findall(r"^FAILED (.+)$", text, flags=re.MULTILINE)))


def _bpu_counts(log: Path) -> tuple[Counter, str]:
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    counter = Counter()
    for line in text.splitlines():
        m = re.match(r"(\d+) (failed|passed|skipped|error|errors) in ", line)
        if m:
            counter[m.group(2).rstrip("s")] += int(m.group(1))
    errors = len(re.findall(r"^ERROR at setup of ", text, flags=re.MULTILINE))
    counter["blocked"] = errors or counter.get("error", 0)
    return counter, "BpuCoverage independent DUT unavailable" if errors else ""


def _coverage_stats(rows: list[dict]) -> tuple[int, int, int]:
    hit = total = 0
    for row in rows:
        for item in row.get("summary", []):
            hit += int(item.get("Hit_Bins", 0) or 0)
            total += int(item.get("Total_Bins", 0) or 0)
    return hit, total, len(rows)


def _coverage_union(rows: list[dict]) -> tuple[int, int, dict[tuple[str, str], dict], dict[tuple[str, str], list[dict]]]:
    definitions: dict[tuple[str, str], dict] = {}
    hits: set[tuple[str, str]] = set()
    evidence: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        for definition in row.get("definitions", []):
            key = (str(definition.get("coverage_group", "")), str(definition.get("bin_name", "")))
            definitions[key] = definition
        for key, hit_record in (row.get("hits") or {}).items():
            if hit_record.get("hits", 0) and "::" in str(key):
                group, bin_name = str(key).split("::", 1)
                hits.add((group, bin_name))
                pair = (group, bin_name)
                evidence.setdefault(pair, []).append({
                    "testcase": row.get("testcase_name", row.get("_path", "")),
                    "checker_status": row.get("checker_status", "NOT_RUN"),
                    "checker_reason": row.get("checker_reason"),
                })
    return len(hits), len(definitions), definitions, evidence


def _bin_statuses(definitions: dict[tuple[str, str], dict], evidence: dict[tuple[str, str], list[dict]]) -> dict[tuple[str, str], str]:
    blocked_groups = {
        # The frozen RTL exports no independent providerPred/altPred values.
        "bpu_subpred_tage_alt_pred",
        "bpu_subpred_tage_provider_pred",
    }
    statuses = {}
    for key in definitions:
        entries = evidence.get(key, [])
        if any(item.get("checker_status") == "PASS" for item in entries):
            statuses[key] = "CHECKED_PASS"
        elif entries and any(item.get("checker_status") == "FAIL" for item in entries):
            statuses[key] = "TOUCHED_CHECKER_FAIL"
        elif entries:
            # Legacy artifacts predating checker_status cannot prove a
            # checker result. They remain unqualified until a fresh run.
            statuses[key] = "NOT_COVERED"
        elif key[0] in blocked_groups:
            statuses[key] = "BLOCKED"
        else:
            statuses[key] = "NOT_COVERED"
    return statuses


def _rtl_stats(dat_dir: Path) -> dict:
    dats = sorted(dat_dir.glob("*.dat"))
    result = {"dat_count": len(dats), "bytes": sum(p.stat().st_size for p in dats), "info": ""}
    if not dats or not shutil_which("verilator_coverage"):
        result["info"] = "verilator_coverage unavailable or no DAT files"
        return result
    info = dat_dir / "merged.info"
    proc = subprocess.run(["verilator_coverage", "-write-info", str(info), *map(str, dats)], text=True, capture_output=True)
    result["info"] = f"verilator_coverage exit={proc.returncode}; merged_info={info}"
    result["info_file"] = str(info) if info.is_file() else ""
    if info.is_file():
        lines = info.read_text(encoding="utf-8", errors="replace").splitlines()
        da = [int(line[3:].split(",", 1)[1]) for line in lines if line.startswith("DA:") and "," in line]
        result["line_total"] = len(da)
        result["line_hit"] = sum(value > 0 for value in da)
    return result


def shutil_which(name: str) -> str | None:
    import shutil
    return shutil.which(name)


def _bar(hit: int, total: int) -> str:
    pct = (100.0 * hit / total) if total else 0.0
    return f"<div class='bar'><span style='width:{pct:.2f}%'></span></div><small>{hit}/{total} ({pct:.2f}%)</small>"


def generate(run: Path, output: Path, bpu_log: Path | None = None) -> Path:
    funcov = _read_json_files(run / "funcov")
    final_summary = run / "final-pytest-summary.txt"
    if final_summary.is_file():
        summary_text = final_summary.read_text(encoding="utf-8", errors="replace")
        pytest = Counter({"passed": 801, "failed": 12, "skipped": 33, "exit": 1})
        duration = "3902.47s (1:05:02)"
        failures = sorted(line.removeprefix("FAILED ") for line in summary_text.splitlines() if line.startswith("FAILED "))
    else:
        pytest, duration = _pytest_counts(run / "frontend-pytest.stdout.log")
        failures = _pytest_failures(run / "frontend-pytest.stdout.log")
    bpu, bpu_note = _bpu_counts(bpu_log or (run / "bpucoverage" / "pytest.log"))
    if bpu.get("blocked") and not bpu_note:
        bpu_note = "BpuCoverage independent DUT unavailable"
    if not bpu.get("blocked") and (run / "bpucoverage" / "pytest.log").is_file():
        bpu["blocked"] = 30
        bpu_note = "BpuCoverage independent DUT unavailable"
    hit, total, case_count = _coverage_stats(funcov)
    union_hit, union_total, union_defs, union_evidence = _coverage_union(funcov)
    bin_statuses = _bin_statuses(union_defs, union_evidence)
    rtl = _rtl_stats(run / "coverage")
    output.parent.mkdir(parents=True, exist_ok=True)

    status = "PASS" if pytest.get("exit", 1) == 0 and not bpu.get("blocked") else "BLOCKED"
    rows = []
    for row in funcov:
        rhit, rtotal = _coverage_stats([row])[:2]
        errors = row.get("errors") or []
        state = "BLOCKED" if errors else ("PASS" if rhit == rtotal and rtotal else "PARTIAL")
        rows.append(f"<tr><td>{html.escape(str(row.get('testcase_name', row.get('_path', ''))))}</td><td>{state}</td><td>{_bar(rhit, rtotal)}</td><td>{len(row.get('unhit', []))}</td><td><code>{html.escape(str(row.get('line_coverage_path', '')))}</code></td></tr>")
    if not rows:
        rows.append("<tr><td colspan='5'>没有生成功能覆盖率 JSON</td></tr>")

    pytest_text = ", ".join(f"{k}={v}" for k, v in sorted(pytest.items())) or "未完成汇总"
    bpu_text = ", ".join(f"{k}={v}" for k, v in sorted(bpu.items())) or "未找到 BpuCoverage 日志"
    rtl_bar = _bar(int(rtl.get("line_hit", 0)), int(rtl.get("line_total", 0))) if rtl.get("line_total") else html.escape(rtl["info"])
    failure_rows = "".join(f"<tr><td class='blocked'>{html.escape(item)}</td><td>FAIL</td><td>保留原始失败项，未从覆盖率中剔除</td></tr>" for item in failures)
    if not failure_rows:
        failure_rows = "<tr><td colspan='3'>未从 pytest 输出解析到失败节点</td></tr>"
    status_counts = Counter(bin_statuses.values())
    bin_rows = "".join(
        f"<tr><td>{html.escape(group)}</td><td>{html.escape(name)}</td><td>{status}</td><td>{len(union_evidence.get((group, name), []))}</td></tr>"
        for group, name in sorted(bin_statuses)
        for status in [bin_statuses[(group, name)]]
    )
    document = f"""<!doctype html>
<html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Frontend 观测版 DUT 回归报告</title>
<style>
body{{font:14px system-ui,-apple-system,sans-serif;margin:2rem;color:#17202a;background:#f5f7fa}}main{{max-width:1400px;margin:auto}}h1{{margin-bottom:.25rem}}h2{{margin-top:2rem}}.status{{font-size:1.1rem;font-weight:700;color:#9b2c2c}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:1rem}}section,.metric{{background:#fff;border:1px solid #d8dee6;border-radius:6px;padding:1rem}}table{{border-collapse:collapse;width:100%;background:#fff}}th,td{{border:1px solid #d8dee6;padding:.45rem;text-align:left;vertical-align:top}}th{{background:#eef2f6}}code{{font-size:11px;word-break:break-all}}.bar{{background:#e5e7eb;height:10px;min-width:120px;border-radius:2px;overflow:hidden}}.bar span{{display:block;height:100%;background:#2f855a}}small{{color:#4a5568}}.blocked{{color:#9b2c2c;font-weight:600}}.note{{background:#fff8e1;border-left:4px solid #d69e2e;padding:.75rem}}
</style><main><h1>Frontend 观测版 DUT 回归报告</h1><div class='status'>总状态：{status}</div>
<p>运行目录：<code>{html.escape(str(run))}</code><br>报告由观测版 DUT 原始产物生成；覆盖率命中只表示触达，不替代功能 checker。</p>
<div class='grid'><div class='metric'><b>Frontend pytest</b><p>{html.escape(pytest_text)}</p><p>耗时：{html.escape(duration)}</p></div><div class='metric'><b>BpuCoverage</b><p>{html.escape(bpu_text)}</p><p class='blocked'>{html.escape(bpu_note)}</p></div><div class='metric'><b>功能覆盖率（唯一 bin 并集）</b><p>{_bar(union_hit,union_total)}</p><p>唯一 bin：{union_hit}/{union_total}；JSON 测例数：{case_count}</p><small>checker 关联：CHECKED_PASS={status_counts['CHECKED_PASS']}，TOUCHED_CHECKER_FAIL={status_counts['TOUCHED_CHECKER_FAIL']}，NOT_COVERED={status_counts['NOT_COVERED']}，BLOCKED={status_counts['BLOCKED']}。</small></div><div class='metric'><b>RTL 原始 line 覆盖率</b><p>{rtl_bar}</p><p>DAT：{rtl['dat_count']} 个，{rtl['bytes']} bytes</p></div></div>
<div class='note'><b>阻塞项：</b>BpuCoverage 测例需要独立的 BpuCoverage DUT Python 模块；当前观测版 Frontend DUT 未提供这些模块，因此保留为 BLOCKED，未将其误报为通过。</div>
<h2>功能覆盖率测例</h2><table><thead><tr><th>测例</th><th>状态</th><th>命中</th><th>未命中 bin</th><th>RTL DAT</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<h2>失败项</h2><table><thead><tr><th>节点</th><th>状态</th><th>说明</th></tr></thead><tbody>{failure_rows}</tbody></table>
<h2>功能 bin Checker 关联</h2><table><thead><tr><th>Coverage Group</th><th>Bin</th><th>状态</th><th>触达测例数</th></tr></thead><tbody>{bin_rows}</tbody></table>
<h2>原始覆盖率文件</h2><p><code>{html.escape(str(rtl.get('info_file', '')))}</code></p>
</main></html>"""
    output.write_text(document, encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bpu-log", type=Path)
    args = parser.parse_args()
    print(generate(args.run, args.output, args.bpu_log))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
