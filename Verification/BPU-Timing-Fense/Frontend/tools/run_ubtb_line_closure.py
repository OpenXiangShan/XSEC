from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path


def _set(dut, name: str, value: int) -> None:
    getattr(dut, name).value = int(value)


def _cycle(dut, **values: int) -> None:
    for name, value in values.items():
        _set(dut, name, value)
    dut.Step(1)


def _train(
    dut,
    *,
    pc: int,
    position: int,
    target: int,
    branch_type: int = 1,
    ras_action: int = 0,
    taken: int = 1,
) -> None:
    _cycle(
        dut,
        io_fastTrain_valid=1,
        io_fastTrain_bits_startPc_addr=pc,
        io_fastTrain_bits_finalPrediction_cfiPosition=position,
        io_fastTrain_bits_finalPrediction_target_addr=target,
        io_fastTrain_bits_finalPrediction_attribute_branchType=branch_type,
        io_fastTrain_bits_finalPrediction_attribute_rasAction=ras_action,
        io_fastTrain_bits_finalPrediction_taken=taken,
    )


def _line_coverage_counts(path: Path) -> dict[str, int]:
    result: dict[str, int] = {}
    for raw in path.read_bytes().decode("latin1").splitlines():
        if "MicroBtb.sv" not in raw or "\x01t\x02line" not in raw:
            continue
        line_match = re.search(r"\x01l\x02(1487|1488|1490|1497|1509)\x01", raw)
        kind_match = re.search(r"\x01o\x02(if|else|elsif)\x01", raw)
        count_match = re.search(r"'\s+(\d+)\s*$", raw)
        if line_match is None or kind_match is None or count_match is None:
            continue
        key = f"{line_match.group(1)}:{kind_match.group(1)}"
        result[key] = int(count_match.group(1))
    return result


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def run(
    snapshot_dir: Path,
    module_dir: Path,
    coverage_path: Path,
    evidence_path: Path,
) -> dict:
    coverage_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(module_dir.parent))
    module = importlib.import_module(module_dir.name)
    dut_class = getattr(module, f"DUT{module_dir.name}")
    dut = dut_class()
    dut.InitClock("clock")
    dut.SetCoverage(str(coverage_path))

    for name in (
        "io_enable",
        "io_stageCtrl_s0_fire",
        "io_stageCtrl_s1_fire",
        "io_startPc_addr",
        "io_contextFlush",
        "io_bpuFlushing",
        "io_fastTrain_valid",
        "io_fastTrain_bits_startPc_addr",
        "io_fastTrain_bits_finalPrediction_cfiPosition",
        "io_fastTrain_bits_finalPrediction_target_addr",
        "io_fastTrain_bits_finalPrediction_attribute_branchType",
        "io_fastTrain_bits_finalPrediction_attribute_rasAction",
        "io_fastTrain_bits_finalPrediction_taken",
    ):
        _set(dut, name, 0)
    _set(dut, "io_enable", 1)
    _set(dut, "reset", 1)
    dut.Step(4)
    _set(dut, "reset", 0)
    dut.Step(2)

    # Start from an architecturally empty predictor state.
    _set(dut, "io_contextFlush", 1)
    _set(dut, "io_bpuFlushing", 1)
    dut.Step(1)
    _set(dut, "io_contextFlush", 0)
    _set(dut, "io_bpuFlushing", 0)
    dut.Step(1)

    pc = 0x80000000
    original = {"position": 0, "target": pc + 8, "branch_type": 1, "taken": 1}
    mismatch = {"position": 3, "target": pc + 0x40, "branch_type": 2, "taken": 1}

    # Back-to-back allocation and forwarding, then saturate at useful=3.
    for _ in range(5):
        _train(dut, pc=pc, **original)

    # Repeated mismatches drive useful 3->2->1->0; the next mismatch reinitializes.
    for _ in range(8):
        _train(dut, pc=pc, **mismatch)

    # Create useful=2 and then restore a matching train to exercise increment.
    for _ in range(4):
        _train(dut, pc=pc, **original)
    for _ in range(3):
        _train(dut, pc=pc, **mismatch)
    for _ in range(4):
        _train(dut, pc=pc, **original)

    _set(dut, "io_fastTrain_valid", 0)
    dut.Step(4)

    dut.Finish()
    counts = _line_coverage_counts(coverage_path)
    required_hit = (
        "1487:elsif",
        "1488:elsif",
        "1490:else",
        "1497:else",
        "1509:elsif",
    )
    missing = [key for key in required_hit if counts.get(key, 0) <= 0]
    if missing:
        raise AssertionError(
            f"reachable MicroBtb line points remain uncovered: {missing}; counts={counts}"
        )
    if counts.get("1490:if", 0) != 0:
        raise AssertionError(
            "protocol-unreachable MicroBtb 1490:if was reached; "
            f"counts={counts}"
        )

    identity = _read_json(snapshot_dir / "build_identity.json")
    delta = _read_json(snapshot_dir / "rtl_delta.json")
    modified = identity["modified"]
    rtl_root = Path(modified["rtl_root"])
    rtl_paths = [rtl_root / "MicroBtb.sv", rtl_root / "MicroBtbReplacer.sv"]
    expected_hashes = {
        str(item["path"]): str(item["sha256"])
        for item in modified["rtl_files"]
    }
    rtl_files = []
    for path in rtl_paths:
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        relative = "rtl/" + path.name
        expected = expected_hashes.get(relative)
        if actual != expected:
            raise AssertionError(
                f"frozen RTL hash mismatch: {relative} expected={expected} actual={actual}"
            )
        rtl_files.append({"path": str(path), "sha256": actual})
    evidence = {
        "schema": "frontend-ubtb-line-closure/v1",
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": modified["build_id"],
        "modified_rtl_set_sha256": modified["rtl_set_sha256"],
        "rtl_mode": "EXACT_FROZEN_MODIFIED_MODULE",
        "baseline_dynamic_run": False,
        "module": "MicroBtb",
        "rtl_files": rtl_files,
        "stimulus": {
            "pc": pc,
            "original": original,
            "mismatch": mismatch,
            "phases": [5, 8, 4, 3, 4],
        },
        "line_coverage_counts": counts,
        "required_hit": list(required_hit),
        "protocol_unreachable": {
            "point": "1490:if",
            "count": int(counts.get("1490:if", 0)),
            "reason": (
                "!t1_hitNotUseful requires the registered useful count to be nonzero; "
                "the only zero override is contextFlush, which implies bpuFlushing and blocks t0_fire"
            ),
        },
        "coverage_path": str(coverage_path.resolve()),
        "coverage_sha256": hashlib.sha256(coverage_path.read_bytes()).hexdigest(),
    }
    evidence_path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description="Drive exact frozen MicroBtb RTL line-closure matrix")
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--module-dir", type=Path, required=True)
    parser.add_argument("--coverage", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    result = run(
        args.snapshot.resolve(),
        args.module_dir.resolve(),
        args.coverage.resolve(),
        args.evidence.resolve(),
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
