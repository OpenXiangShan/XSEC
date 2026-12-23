#!/usr/bin/env python3
"""Require dynamic, replayable evidence for every uRAS row and shared BPU tests."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

FRONTEND = Path(__file__).resolve().parents[1]
WORKSPACE = FRONTEND.parents[4]
CONTRACT = "uras-v3-receiver-isolation/20261111"


def design_documents():
    return [WORKSPACE / name for name in (
        "XiangShan-BPU/function-list/uras.md",
        "XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/07-uRAS设计分析与刷新方案.md",
        "XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/07-uRASCheckList.md")]



def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def status(case):
    if case.find("failure") is not None or case.find("error") is not None:
        return "FAIL"
    return "SKIP" if case.find("skipped") is not None else "PASS"


def replay_files(record):
    files = []
    for run in record["runs"]:
        directory, prefix = Path(run["directory"]), run["prefix"]
        if run["kind"] == "batch":
            files += [directory / f"stimulus_{prefix}.json", directory / f"samples_{prefix}.jsonl"]
        else:
            files += [directory / f"{prefix}.stimulus.jsonl", directory / f"{prefix}.samples.jsonl.gz"]
        files.append(directory / "interface.json")
    return files


def report(directory):
    cases = ET.parse(directory / "junit/uras.xml").findall(".//testcase")
    junit = {case.get("name"): case for case in cases
             if case.get("classname", "").endswith("test_uras_functions")}
    records = [json.loads(path.read_text()) for path in sorted((directory / "proof/cases").glob("*.json"))]
    doc = WORKSPACE / "XiangShan-BPU/function-list/uras.md"
    design_sha256 = {str(path): sha256(path) for path in design_documents()}
    rows = []
    for point, title in re.findall(r"^\|\s*(URAS-\d+)\s+([^|]+)\|", doc.read_text(), re.M):
        selected = [record for record in records if record["point"] == point and record["method"] == "RTL_DYNAMIC"]
        proved = []
        for record in selected:
            suffix = record["testcase"].split("::")[-1]
            case = junit.get(suffix)
            files = replay_files(record)
            if record.get("contract") == CONTRACT and record.get("design_sha256") == design_sha256 and record["passed"] and case is not None and status(case) == "PASS" and files and all(p.is_file() and p.stat().st_size for p in files):
                proved.append(record)
        names = {r["testcase"].split("::")[-1] for r in proved}
        # Critical supplementary checks must not be satisfied by an older
        # generic test with the same point number, or by static source checks.
        required = {
            "URAS-01": {"test_uras_each_register_dirty_before_clear[URAS-01]"},
            "URAS-17": {f"test_uras_bpu_return_consumer[{source}-URAS-17]" for source in ("ubtb", "abtb")},
            "URAS-32": {"test_uras_bpu_ras_mask_transaction[URAS-32-True]"},
            "URAS-33": {"test_uras_bpu_ras_mask_transaction[URAS-33-False]"},
            "URAS-34": {"test_uras_released_baseline_and_second_window[URAS-34]"},
            "URAS-35": {"test_uras_hardware_reset_dirty_state_and_rebuild[URAS-35]"},
            "URAS-36": {f"test_uras_receiver_input_aliases[{branch}-{action}-URAS-36]"
                        for branch in range(4) for action in range(4)},
            "URAS-37": {"test_uras_controls_run_on_neutral_data[URAS-37]"},
            "URAS-38": {"test_uras_normal_pairing_after_release[URAS-38]"} |
                       {f"test_uras_release_does_not_replay_inputs[{held}-event{event}-{target}-URAS-38]"
                        for held in (False, True) for event, target in ((0, 16388), (1, 32774), (2, 0))},
        }.get(point, set())
        passed = bool(proved) and len(proved) == len(selected) and required <= names
        rows.append({"point": point, "title": title.strip(), "status": "PASS" if passed else "INCOMPLETE",
                     "method": "RTL_DYNAMIC", "dynamic_cases": len(proved),
                     "missing_cases": ",".join(sorted(required - names))})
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
    shared_passed = {case.get("name") for case in shared if status(case) == "PASS"}
    counts = {value: sum(status(case) == value for case in cases) for value in ("PASS", "FAIL", "SKIP")}
    acceptance = {
        "all_documented_points_have_dynamic_evidence": {row["point"] for row in rows} == {f"URAS-{n:02d}" for n in range(1, 39)} and all(row["status"] == "PASS" for row in rows),
        "shared_bpu_tests_pass": required_shared <= shared_passed,
        "no_failures_or_skips": counts["FAIL"] == counts["SKIP"] == 0,
        "run_provenance_present": (directory / "command.json").is_file(),
        "bpu_instrumentation_recorded": (directory / "proof/bpu_rtl/instrumentation.json").is_file(),
    }
    summary = {"schema": "uras-function-proof/v2", "contract": CONTRACT, "design_sha256": design_sha256, "status": "PASS" if all(acceptance.values()) else "INCOMPLETE",
               "requirements": str(doc), "requirements_sha256": sha256(doc), "counts": counts,
               "acceptance": acceptance, "points": rows, "shared_test_count": len(shared),
               "missing_shared_tests": sorted(required_shared - shared_passed),
               "limits": ["HasBpuFlush=true; selected generated RTL configuration",
                          "BTB outputs are injected for consumer integration; BTB training/lookup is outside these tests",
                          "static source checks do not count as dynamic coverage",
                          "dual-configuration baseline equivalence and full checklist closure require separate evidence",
                          "cycle samples verify the synchronous contract, not gate-level transient hazards"]}
    (directory / "uras_proof.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    with (directory / "uras_coverage_matrix.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    lines = ["# uRAS 功能验收", "", f"状态：{summary['status']}；pytest：{counts}。", "",
             f"具有动态证据的功能点：{sum(row['status'] == 'PASS' for row in rows)}/{len(rows)}；BPU 共用测试：{len(shared)}。", "",
             "| 检查 | 结果 |", "| --- | --- |"]
    lines += [f"| {name} | {'PASS' if passed else 'INCOMPLETE'} |" for name, passed in acceptance.items()]
    lines += ["", "逐点映射见 uras_coverage_matrix.csv；刺激、边沿前后采样、接口和构建记录见 proof/。",
              "BPU 消费端测试在私有 RTL 副本的 BTB 输出边界注入预测；uRAS、主 RAS、控制器、mask 分发和消费表达式保持生产实现。",
              "仅验证所选 HasBpuFlush=true 构建和清单场景，不代表所有配置、输入组合或门级时序均已穷尽。", ""]
    (directory / "uras_proof.md").write_text("\n".join(lines))
    print(f"uRAS proof: {summary['status']}; {directory / 'uras_proof.md'}")
    return 0 if summary["status"] == "PASS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--record-command", action="store_true")
    args, extra = parser.parse_known_args()
    if not args.record_command:
        return report(args.directory)
    from env.bpu_rtl_dut import SOURCE_ROOT_PROVENANCE
    paths = [FRONTEND / rel for rel in (
        "tests/test_uras_functions.py", "tests/test_bpu_functions.py", "tests/conftest.py",
        "env/bpu_uras_dut.py", "env/bpu_rtl_dut.py", "env/bpu_source_contracts.py",
        "scripts/run_uras_function_proof.sh", "scripts/report_uras_function_proof.py")]
    paths.extend(design_documents())
    paths.append(FRONTEND / "scripts/build_uras_configuration.py")
    paths.append(FRONTEND.parents[1] / "scala/xiangshan/frontend/bpu/UrasConfigurationMain.scala")
    paths.append(WORKSPACE / "XiangShan-BPU/function-list/bpu.md")
    data = {"pytest_targets": [str(paths[0]), str(paths[1])], "extra_pytest_args": extra,
            "source": SOURCE_ROOT_PROVENANCE,
            "environment": {key: os.getenv(key) for key in ("TB_ENABLE_DUT_TESTS", "TB_BPU_RTL_BUILD_ROOT",
                "TB_DUT_BUILD_ROOT", "TB_URAS_PROOF_DIR", "TB_FUNCOV_DIR", "TB_ENABLE_FST_DUMP")},
            "sha256": {str(path): sha256(path) for path in paths}}
    (args.directory / "command.json").write_text(json.dumps(data, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
