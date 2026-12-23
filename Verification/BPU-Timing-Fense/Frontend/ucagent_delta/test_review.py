from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from .coverage import _pytest_log_entries
from .report_model import build_delta_functional_model
from .schema import read_json, utc_now, write_json


def _latest_results(
    catalog: dict[str, Any], log_paths: Iterable[Path]
) -> dict[str, list[dict[str, Any]]]:
    results: dict[str, list[dict[str, Any]]] = {}
    for log_path in log_paths:
        current_log: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for entry in _pytest_log_entries(catalog, log_path):
            if entry.get("review") is None:
                continue
            current_log[str(entry["testcase_id"])].append(entry)
        for testcase_id, entries in current_log.items():
            results[testcase_id] = sorted(
                entries, key=lambda item: str(item["name"])
            )
    return results


def _result_status(entries: list[dict[str, Any]]) -> str:
    outcomes = {str(entry.get("outcome", "NOT_RUN")) for entry in entries}
    if not entries:
        return "NOT_RUN_CURRENT_REVIEW"
    if "FAILED" in outcomes:
        return "FAILED"
    if outcomes == {"PASSED"}:
        return "PASSED"
    if outcomes == {"RTL_IMPLEMENTATION_BLOCKED"}:
        return "RTL_IMPLEMENTATION_BLOCKED"
    if outcomes == {"RTL_OBSERVABILITY_BLOCKED"}:
        return "RTL_OBSERVABILITY_BLOCKED"
    if outcomes == {"RTL_STIMULUS_BLOCKED"}:
        return "RTL_STIMULUS_BLOCKED"
    if outcomes == {"RTL_VALIDATION_FAILED"}:
        return "RTL_VALIDATION_FAILED"
    if outcomes.issubset({"PASSED", "SKIPPED"}):
        return "PASSED_WITH_SKIP"
    return "/".join(sorted(outcomes))


def _functional_review(
    spec: dict[str, Any], evidence: dict[str, Any], scope: dict[str, Any]
) -> dict[str, Any]:
    model = build_delta_functional_model(
        spec,
        evidence,
        {"feature_review": scope.get("feature_review", {})},
    )
    if model is None:
        return {"verified": 0, "total": 0, "pct": 0.0, "features": []}
    features = [
        feature
        for group in model.get("groups", [])
        for feature in group.get("features", [])
    ]
    return {
        "verified": int(model.get("verified", 0)),
        "total": int(model.get("total", 0)),
        "pct": float(model.get("pct", 0.0)),
        "blocked_implementation_feature_ids": model.get(
            "blocked_implementation_feature_ids", []
        ),
        "features": [
            {
                "fc_id": feature["fc_id"],
                "title": feature["title"],
                "verification_readiness": feature["verification_readiness"],
                "included_in_current_denominator": feature[
                    "included_in_formal_denominator"
                ],
                "status": feature["final_status"],
                "tests": feature["tests"],
                "checker_statuses": {
                    checker["checker_id"]: checker["status"]
                    for checker in feature["checkers"]
                },
            }
            for feature in features
        ],
    }


def build_bpu_refresh_test_review(
    catalog_path: Path,
    pytest_logs: list[Path],
    scope_path: Path,
    spec_path: Path,
    evidence_path: Path,
    output_json: Path,
    output_markdown: Path,
) -> dict[str, Any]:
    catalog = read_json(catalog_path)
    results = _latest_results(catalog, pytest_logs)
    reviewed = [
        testcase
        for testcase in catalog.get("testcases", [])
        if isinstance(testcase.get("review"), dict)
    ]
    rows = []
    for testcase in reviewed:
        testcase_id = str(testcase["testcase_id"])
        entries = results.get(testcase_id, [])
        review = dict(testcase["review"])
        actual_items = [
            {
                "name": str(entry["name"]),
                "outcome": str(entry["outcome"]),
            }
            | (
                {"reason": str(entry["reason"])}
                if entry.get("reason")
                else {}
            )
            for entry in entries
        ]
        rows.append(
            {
                "testcase_id": testcase_id,
                "path": str(testcase["path"]),
                "name": str(testcase["name"]),
                "source_status": str(testcase["status"]),
                "source_label": str(testcase["source_label"]),
                "scope": str(review["scope"]),
                "decision": str(review["decision"]),
                "purpose": str(review["purpose"]),
                "evidence": str(review["evidence"]),
                "functional_points": list(map(str, review.get("functional_points", []))),
                "result": _result_status(entries),
                "actual_items": actual_items,
            }
        )

    decision_summary = dict(Counter(row["decision"] for row in rows))
    dut_items = sum(
        len(row["actual_items"])
        for row in rows
        if row["decision"] == "KEEP"
    )
    harness_items = sum(
        len(row["actual_items"])
        for row in rows
        if row["decision"] == "KEEP_HARNESS_ONLY"
    )
    blocked_items = sum(
        len(row["actual_items"])
        for row in rows
        if row["decision"] == "KEEP_RTL_IMPLEMENTATION_BLOCKED"
    )
    payload = {
        "schema": "bpu-refresh-test-review/v1",
        "created_at": utc_now(),
        "policy": {
            "dut_evidence": "must drive compiled Frontend DUT and assert refresh state or post-refresh behavior",
            "harness_only": "may protect API/observer/FakeDUT logic but cannot count as BPU refresh evidence",
            "duplicates": "same stimulus, assertion and evidence contribution must be merged",
            "functional_points": "placeholder implementation responsibilities remain planned but are outside the current denominator",
        },
        "summary": {
            "reviewed_test_functions": len(rows),
            "decision_summary": decision_summary,
            "kept_dut_actual_items": dut_items,
            "kept_harness_actual_items": harness_items,
            "rtl_implementation_blocked_actual_items": blocked_items,
            "removed_duplicate_dut_items": 6,
            "before_mask_parameterized_items": 7,
            "after_mask_matrix_items": 1,
        },
        "pytest_logs": [str(path.resolve()) for path in pytest_logs],
        "tests": sorted(rows, key=lambda row: (row["decision"], row["path"], row["name"])),
        "functional_review": _functional_review(
            read_json(spec_path), read_json(evidence_path), read_json(scope_path)
        ),
    }
    write_json(output_json, payload)
    output_markdown.parent.mkdir(parents=True, exist_ok=True)
    output_markdown.write_text(_render_markdown(payload), encoding="utf-8")
    return payload


def _render_markdown(payload: dict[str, Any]) -> str:
    summary = payload["summary"]
    functional = payload["functional_review"]
    lines = [
        "# BPU 刷新策略测试与功能点校验清单",
        "",
        "## 校验结论",
        "",
        f"- 正式保留的真实 DUT 测试：{summary['kept_dut_actual_items']} 个实际 item。",
        f"- 仅保护环境/API/observer 的单元测试：{summary['kept_harness_actual_items']} 个实际 item，不计作刷新功能证据。",
        f"- 尚未实现完整刷新 RTL 的对象：{summary['rtl_implementation_blocked_actual_items']} 个 item 为 RTL_IMPLEMENTATION_BLOCKED，不计入 PASS/FAIL/skip。",
        f"- mask 校验由 {summary['before_mask_parameterized_items']} 个重复启动 item 合并为 {summary['after_mask_matrix_items']} 个矩阵 item，减少 {summary['removed_duplicate_dut_items']} 个重复 DUT item。",
        f"- 当前可验证功能覆盖：{functional['verified']} / {functional['total']} = {functional['pct']:.2f}%。",
        "",
    ]
    decision_titles = (
        ("KEEP", "真实 DUT 刷新策略测试"),
        ("KEEP_HARNESS_ONLY", "环境/API/observer 单元测试（不计功能证据）"),
        ("KEEP_RTL_IMPLEMENTATION_BLOCKED", "完整 Frontend 预测器契约（RTL_IMPLEMENTATION_BLOCKED）"),
        ("EXCLUDE_FROM_BPU_REFRESH_SCOPE", "从 BPU 刷新策略清单排除"),
    )
    for decision, title in decision_titles:
        selected = [row for row in payload["tests"] if row["decision"] == decision]
        if not selected:
            continue
        lines.extend([f"## {title}", ""])
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in selected:
            grouped[row["path"]].append(row)
        if decision == "EXCLUDE_FROM_BPU_REFRESH_SCOPE":
            lines.extend(
                [
                    "| 测试文件 | 函数数 | 已记录实际 item | 排除原因 |",
                    "|---|---:|---:|---|",
                ]
            )
            for path, tests in sorted(grouped.items()):
                item_count = sum(len(row["actual_items"]) for row in tests)
                reasons = sorted({row["purpose"] for row in tests})
                lines.append(
                    "| `{}` | {} | {} | {} |".format(
                        path,
                        len(tests),
                        item_count,
                        "；".join(reasons).replace("|", "/"),
                    )
                )
            lines.append("")
            continue
        for path, tests in sorted(grouped.items()):
            lines.extend(
                [
                    f"### `{path}`",
                    "",
                    "| 测试 | 结果 | 功能/作用 | 证据边界/失败原因 |",
                    "|---|---|---|---|",
                ]
            )
            for row in tests:
                items = row["actual_items"] or [
                    {"name": row["name"], "outcome": row["result"]}
                ]
                for item in items:
                    lines.append(
                        "| `{}` | {} | {} | {} |".format(
                            item["name"],
                            item["outcome"],
                            row["purpose"].replace("|", "/"),
                            (
                                row["evidence"]
                                + (
                                    "；原因：" + str(item.get("reason"))
                                    if item.get("reason")
                                    else ""
                                )
                            ).replace("|", "/"),
                        )
                    )
            lines.append("")

    lines.extend(
        [
            "## 功能点校验",
            "",
            "| 功能点 | 当前范围 | 状态 | 关联测试 |",
            "|---|---|---|---|",
        ]
    )
    for feature in functional["features"]:
        scope_text = (
            "进入当前分母"
            if feature["included_in_current_denominator"]
            else "实现阻塞，暂不进入分母"
        )
        lines.append(
            "| `{}` {} | {} | {} | {} |".format(
                feature["fc_id"],
                feature["title"],
                scope_text,
                feature["status"],
                "、".join(feature["tests"]) or "-",
            )
        )
    lines.append("")
    return "\n".join(lines)
