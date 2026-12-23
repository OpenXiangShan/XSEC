#!/usr/bin/env python3
"""Replay saved SRAM evidence and check that representative faults are rejected.

Mutations affect Python samples only, never RTL, live state or archived samples.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from env.bpu_abtb_scan import check_scan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof_directory", type=Path)
    args = parser.parse_args()
    directory = args.proof_directory.resolve()
    records = []
    for point in ("ABTB-01", "ABTB-02", "ABTB-03"):
        proof = json.loads((directory / f"{point}.proof.json").read_text())
        cycles = json.loads((directory / proof["stimulus"]).read_text())["cycles"]
        samples = [(r["before"], r["after"]) for r in map(json.loads, (directory / proof["samples"]).read_text().splitlines())]
        t = proof["flush_cycle"]
        instances = proof["instances"]
        check_scan(samples, cycles, t, point, instances)
        p = instances[-1]["prefix"]  # The eighth array must never be omitted.
        faults = [
            ("eighth_array_missing_flush", t, 0, p + "extra_reset", 0),
            ("late_first_scan_address", t + 1, 0, p + "RW0_addr", 1),
            ("partial_waymask", t + 32, 0, p + "RW0_wmask", 1),
            ("nonzero_scan_data", t + 32, 0, p + "RW0_wdata", 1),
            ("scan_write_disabled", t + 32, 0, p + "RW0_en", 0),
            ("last_row_residual", t + 64, 1, p + "rows", 1 << 63),
            ("done_one_edge_early", t + 64, 0, p + "done", 1),
            ("done_one_edge_late", t + 65, 0, p + "done", 0),
            ("wrong_bank_reduction", t + 1, 0, "observe_scan_bank3_done", 1),
            ("T_done_not_masked", t, 0, "io_resetDone", 1),
            ("done_early", t + 64, 0, "io_resetDone", 1),
            ("done_wrongly_window_gated", t + 65, 0, "io_resetDone", 0),
            ("done_drops_in_idle", len(samples) - 1, 0, "io_resetDone", 0),
            ("wrong_top_reduction", t + 1, 0, "io_sramResetDone", 1),
        ]
        if point == "ABTB-02":
            active = next(i["prefix"] for i in instances if i["bank"] == 2)
            faults.append(("missing_boundary_way", t, 0, active + "valid1", 0))
        else:
            faults.append(("unseeded_last_array", t, 0, p + "rows", 0))
        for name, tick, phase, signal, value in faults:
            changed = samples.copy()
            pair = list(samples[tick])
            pair[phase] = dict(pair[phase], **{signal: value})
            changed[tick] = tuple(pair)
            try:
                check_scan(changed, cycles, t, point, instances)
            except AssertionError as exc:
                records.append({"point": point, "fault": name, "status": "DETECTED", "reason": str(exc)})
            else:
                raise AssertionError(f"{point}: checker accepted {name}")
    output = directory / "fault_detection.json"
    output.write_text(json.dumps({"status": "PASS", "baseline_replays": 3,
                                  "detected_faults": len(records), "cases": records}, indent=2) + "\n")
    print(f"PASS: 3 saved baselines; {len(records)} injected evidence faults detected; {output}")


if __name__ == "__main__":
    main()
