#!/usr/bin/env python3
"""Report actual RAS runs, retaining the distinction between RTL and source checks."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import xml.etree.ElementTree as ET


FRONTEND = Path(__file__).resolve().parents[1]
WORKSPACE = FRONTEND.parents[4]


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def outcome(case):
    if case is None:
        return "NOT_RUN"
    if case.find("failure") is not None or case.find("error") is not None:
        return "FAIL"
    if case.find("skipped") is not None:
        return "SKIP"
    return "PASS"


SUPPORTED_STATIC_FIELDS = {"timingNos_flag", "timingNos_value", "timingTop_ctr"}
SUPPLEMENTARY = {
    **{f"stack_priority_{a}_{b}": (f"test_ras_stack_clear_priority[{a}-{b}]", ("RAS-01", "RAS-16", "RAS-17")) for a in (1, 2) for b in (0, 1, 2)},
    **{f"current_commit_{action}": (f"test_ras_current_commit_blocked[{action}]", ("RAS-11", "RAS-12", "RAS-23", "RAS-24")) for action in range(3)},
    **{f"redirect_action_{action}": (f"test_ras_window_redirect_actions[{action}]", ("RAS-25", "RAS-35")) for action in range(3)},
}


def proof_errors(proof, point):
    """A pytest PASS alone cannot authorize a missing or stale evidence file."""
    if not isinstance(proof, dict):
        return ["proof missing"]
    errors = []
    for key, value in (("point", point), ("status", "PASS"), ("verification", "RTL_DYNAMIC")):
        if proof.get(key) != value:
            errors.append(f"invalid {key}")
    for key in ("stimulus", "samples", "interface"):
        path = Path(proof[key]) if proof.get(key) else None
        if path is None or not path.is_file():
            errors.append(f"{key} missing")
        elif sha256(path) != proof.get("artifact_sha256", {}).get(key):
            errors.append(f"{key} hash mismatch")
    if set(proof.get("optimized_fields", {})) - SUPPORTED_STATIC_FIELDS:
        errors.append("unknown static field substitution")
    return errors


def source_errors(proof):
    if not isinstance(proof, dict):
        return ["source evidence missing"]
    errors = []
    if proof.get("status") != "PASS" or proof.get("verification") != "SOURCE_STATIC" or proof.get("dynamic_equivalence_claimed") is not False:
        errors.append("invalid source evidence classification")
    for key, digest in (("source", "source_sha256"), ("ras_source", "ras_source_sha256"),
                        ("rtl", "rtl_sha256"), ("elaborated_module", "rasstack_fir_sha256")):
        path = Path(proof[key]) if proof.get(key) else None
        if path is None or not path.is_file() or sha256(path) != proof.get(digest):
            errors.append(f"{key} missing or changed")
    return errors


def snapshot_sources(directory, files):
    records = []
    for index, path in enumerate(dict.fromkeys(files)):
        snapshot = directory / "sources" / f"{index:02d}" / path.name
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, snapshot)
        records.append({"source": str(path), "snapshot": str(snapshot), "sha256": sha256(path)})
    return records


def snapshot_errors(directory):
    path = directory / "run_command.json"
    if not path.is_file():
        return ["run_command.json missing"]
    records = json.loads(path.read_text()).get("sources", [])
    if not records:
        return ["source snapshots missing"]
    errors = []
    for record in records:
        for key in ("source", "snapshot"):
            source = Path(record[key])
            if not source.is_file() or sha256(source) != record["sha256"]:
                errors.append(f"{key} missing or changed: {source}")
    return errors


def report(directory, shared_junit=None):
    cases = ET.parse(directory / "junit/ras.xml").findall(".//testcase")
    if shared_junit is not None:
        cases += ET.parse(shared_junit).findall(".//testcase")
    ras = {case.get("name"): case for case in cases
           if case.get("classname", "").endswith("test_ras_functions")}
    source_file = directory / "proof/optimized_timing_fields.source.json"
    source = json.loads(source_file.read_text()) if source_file.is_file() else None
    source_failures = source_errors(source)
    source_ok = outcome(ras.get("test_ras_optimized_timing_fields_source_contract")) == "PASS" and not source_failures
    snapshot_failures = snapshot_errors(directory)
    supplemental = {}
    for key, (name, _) in SUPPLEMENTARY.items():
        path = directory / "proof" / f"{key}.proof.json"
        proof = json.loads(path.read_text()) if path.is_file() else None
        errors = proof_errors(proof, key)
        status = outcome(ras.get(name))
        if status == "PASS" and errors:
            status = "EVIDENCE_MISSING"
        supplemental[key] = {"status": status, "errors": errors, "proof": str(path)}
    points = []
    doc = WORKSPACE / "XiangShan-BPU/function-list/ras.md"
    for line in doc.read_text().splitlines():
        match = re.match(r"^\|\s*(RAS-\d+)\s+([^|]+)\|", line)
        if not match:
            continue
        point, title = match.groups()
        proof_file = directory / "proof" / (point + ".proof.json")
        proof = json.loads(proof_file.read_text()) if proof_file.is_file() else None
        status = outcome(ras.get(f"test_ras_directed_flush[{point}]"))
        missing = [] if proof is None else list(proof.get("optimized_fields", {}))
        errors = proof_errors(proof, point)
        required = [key for key, (_, mapping) in SUPPLEMENTARY.items() if point in mapping]
        if status == "PASS" and (errors or (missing and not source_ok) or any(supplemental[key]["status"] != "PASS" for key in required)):
            status = "EVIDENCE_MISSING"
        points.append({"point": point, "title": title.strip(), "status": status,
                       "method": "RTL_DYNAMIC" + ("+SOURCE_STATIC" if missing else ""),
                       "source_checked_fields": ",".join(missing),
                       "proof": str(proof_file), "evidence_errors": "; ".join(errors),
                       "supplementary_required": ",".join(required),
                       "stimulus": proof.get("stimulus", "") if proof else "",
                       "samples": proof.get("samples", "") if proof else ""})
    integration_file = directory / "funcov/test_ras_train_flush_retrain[ras].funcov.json"
    integration = json.loads(integration_file.read_text()) if integration_file.is_file() else {}
    predictor = integration.get("bpu_predictor_flush_evidence") or {}
    transactions = predictor.get("transactions", [])
    shared = [case for case in cases if case.get("classname", "").endswith("test_bpu_functions")]
    required_shared = {
        "test_bpu_context_flush_after_fencei_and_redirect[with_ubtb_clear]",
        "test_bpu_context_flush_after_fencei_and_redirect[fsm_only]",
        "test_bpu_context_flush_mask_matrix_covers_control_encoding",
        "test_bpu_context_flush_global_disable_preserves_idle_behavior",
        "test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats",
        "test_bpu_top_level_input_acceptance_matrix",
        "test_bpu_power_on_done_and_no_flush_stability",
        "test_bpu_top_level_full_transaction_acceptance",
    }
    required_shared.update(f"test_bpu_controller_cycle_contract[BPU-{n:02d}]" for n in (9, 10, 11, 12, 14))
    counts = {status: sum(outcome(case) == status for case in cases) for status in ("PASS", "FAIL", "SKIP")}
    acceptance = {
        "ras_points_pass": len(points) == 36 and all(row["status"] == "PASS" for row in points),
        "optimized_source_checks_pass": source_ok,
        "supplementary_checks_pass": all(item["status"] == "PASS" for item in supplemental.values()),
        "sources_unchanged": not snapshot_failures,
        "integration_pass": outcome(ras.get("test_ras_train_flush_retrain[ras]")) == "PASS" and predictor.get("status") == "PASS",
        "two_completed_nonempty_flushes": len(transactions) == 2 and all(t.get("trained_core_points", 0) > 0 for t in transactions),
        "retraining_observed": predictor.get("retrain", {}).get("new_training_events", 0) > 0,
        "isolated_cold_lookups": len(transactions) == 2 and all(
            t.get("stale_lookup", {}).get("lookups", 0) > 0
            and t["stale_lookup"].get("training_events") == 0
            and t["stale_lookup"].get("stale_hits") == 0 for t in transactions),
        "shared_tests_pass": required_shared <= {case.get("name") for case in shared}
        and all(outcome(case) == "PASS" for case in shared),
        "no_failures_or_skips": counts["FAIL"] == counts["SKIP"] == 0,
    }
    summary = {"schema": "ras-function-proof/v2", "status": "DYNAMIC_CHECKS_PASS" if all(acceptance.values()) else "INCOMPLETE",
               "module_status": "DYNAMIC_CHECKS_PASS" if acceptance["ras_points_pass"] and source_ok and acceptance["supplementary_checks_pass"] and not snapshot_failures else "INCOMPLETE",
               "full_checklist_status": "INCOMPLETE",
               "pending_requirements": ["checklist #11: HasBpuFlush true/false elaboration, disabled RTL pruning and baseline comparison",
                                        "RAS-34: integration proof of upstream old-redirect drain before release"],
               "source_errors": source_failures, "snapshot_errors": snapshot_failures, "supplementary": supplemental,
               "requirements": str(doc), "requirements_sha256": sha256(doc),
               "counts": counts, "acceptance": acceptance, "points": points,
               "optimized_fields": source, "integration": predictor,
               "shared_test_count": len(shared),
               "shared_junit": str(shared_junit) if shared_junit is not None else str(directory / "junit/ras.xml"),
               "missing_shared_tests": sorted(required_shared - {case.get("name") for case in shared}),
               "limits": ["timingNos and timingTop.ctr removed from generated RTL are checked in source, not dynamically",
                          "this campaign uses HasBpuFlush=true and the selected default-size build"]}
    (directory / "ras_proof.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    with (directory / "ras_coverage_matrix.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(points[0]))
        writer.writeheader()
        writer.writerows(points)
    lines = ["# RAS 验收结果", "", f"状态：{summary['status']}；pytest：{counts}。", "",
             f"RAS 编号用例：{sum(p['status'] == 'PASS' for p in points)}/36 PASS；BPU 共用测试：{len(shared)} 项。", "",
             f"完整 Frontend 刷新事务：{len(transactions)} 次；再训练证据：{predictor.get('retrain', {})}。", "",
             "| 验收检查 | 结果 |", "| --- | --- |"]
    lines += [f"| {name} | {'PASS' if passed else 'INCOMPLETE'} |" for name, passed in acceptance.items()]
    lines += ["", "优化掉的 timingNos 和 timingTop.ctr 使用源码补充检查；不将其算作动态仿真覆盖。",
              "使用指定 HasBpuFlush=true、默认栈大小的构建，不能据此宣称所有配置动态等价。",
              f"模块检查状态：{summary['module_status']}；完整 checklist：INCOMPLETE（双配置验收及上游排净证明待补）。", "",
              "逐点证据见 ras_coverage_matrix.csv、proof/；完整 Frontend 证据见 funcov/ 的单用例文件。", ""]
    (directory / "ras_proof.md").write_text("\n".join(lines))
    print(f"RAS proof: {summary['status']}; {directory / 'ras_proof.md'}")
    return 0 if summary["status"] == "DYNAMIC_CHECKS_PASS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--record-command", action="store_true")
    parser.add_argument("--shared-junit", type=Path)
    args, extra = parser.parse_known_args()
    if args.record_command:
        files = [FRONTEND / "tests/test_ras_functions.py", FRONTEND / "tests/test_bpu_functions.py"]
        files += [FRONTEND / name for name in ("env/backend_model.py", "env/bpu_flush_scenarios.py",
                                               "env/bpu_predictor_flush_whitebox.py", "env/sequences/redirect_sequences.py")]
        sys.path.insert(0, str(FRONTEND))
        from env.bpu_rtl_dut import BUILD_ROOT
        from env.bpu_source_contracts import bpu_source_path
        files += [Path(__file__).resolve(), FRONTEND / "env/bpu_rtl_dut.py",
                  FRONTEND / "env/bpu_source_contracts.py", FRONTEND / "tests/test_ras_scenarios_unit.py",
                  FRONTEND / "tests/test_ras_proof_unit.py", WORKSPACE / "XiangShan-BPU/function-list/ras.md",
                  WORKSPACE / "XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/06-RAS设计分析与刷新方案.md",
                  WORKSPACE / "XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/06-RASCheckList.md",
                  bpu_source_path("ras/Ras.scala"), bpu_source_path("ras/RasStack.scala"),
                  BUILD_ROOT / "rtl/Ras.sv", BUILD_ROOT / "rtl/RasStack.sv"]
        data = {"sources": snapshot_sources(args.directory, files), "pytest_argv": ["pytest", "-p", "no:rerunfailures", "-s", "-o", "log_cli=true",
                                "--log-cli-level=" + os.getenv("TB_LOG_CLI_LEVEL", os.getenv("TB_ENV_LOG_LEVEL", "INFO")),
                                *map(str, files[:2]), "--junitxml=" + str(args.directory / "junit/ras.xml"), *extra],
                "environment": {key: os.getenv(key) for key in ("TB_ENABLE_DUT_TESTS", "TB_BPU_RTL_BUILD_ROOT",
                                 "TB_DUT_BUILD_ROOT", "TB_RAS_PROOF_DIR", "TB_FUNCOV_DIR", "TB_COVERAGE_DIR", "TB_WAVEFORM_DIR")},
                "test_source_sha256": {str(path): sha256(path) for path in files}}
        (args.directory / "run_command.json").write_text(json.dumps(data, indent=2) + "\n")
        return 0
    return report(args.directory, args.shared_junit)


if __name__ == "__main__":
    sys.exit(main())
