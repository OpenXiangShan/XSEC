#!/usr/bin/env python3
"""Replay real ABTB-21 writes and test rejection of artificial sample defects.

Sample mutations are checker self-tests, not actual RTL failures.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from env.bpu_abtb_recovery import check_recovery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof_directory", type=Path)
    directory = parser.parse_args().proof_directory.resolve()
    proof = json.loads((directory / "ABTB-21.proof.json").read_text())
    assert proof["status"] == "PASS"
    cycles = json.loads((directory / proof["stimulus"]).read_text())["cycles"]
    samples = [(r["before"], r["after"]) for r in map(json.loads, (directory / proof["samples"]).read_text().splitlines())]
    t, end, row = proof["flush_cycle"], proof["release_cycle"], proof["target_set"]
    check_recovery(samples, cycles, t, end, row)
    event = next(e for e in proof["transitions"] if e["bank"] == 0)
    tick, state = event["cycle"], event["state_before"]
    r = "observe_replacer0_"
    faults = [
        ("writeValid_without_response", tick, 0, {"observe_bank0_writeResp": 0}),
        ("response_not_forwarded_to_replacer", tick, 0, {r + "writeValid": 0}),
        ("internal_state_write_disabled", tick, 0, {r + "train_writeValid": 0}),
        ("assertion_never_executed", tick, 1, {r + "assert_checks": samples[tick][0][r + "assert_checks"]}),
        ("functional_update_missing", tick, 1, {r + f"state{row}": state}),
        ("shadow_update_missing", tick, 1, {r + f"shadow{row}": state}),
        ("wrong_set_touched", tick, 0, {r + "writeSetIdx": (row + 1) % 64}),
        ("assertion_queries_wrong_set", tick, 0, {r + "replaceSetIdx": (row + 1) % 64}),
        ("victim_consistency_false", tick, 0, {r + "diff": 0}),
        ("shadow_victim_wrong", tick, 0, {r + "shadow_victim": (event["victim_before"] + 1) % 4}),
        ("shadow_not_cleared", t, 1, {r + f"shadow{row}": 1}),
        ("no_accepted_post_release_train", end, 0, {"observe_t0_fire": 0}),
        ("unrelated_set_polluted", tick, 1, {r + "state63": 1, r + "shadow63": 1}),
    ]
    records = []
    for name, cycle, phase, updates in faults:
        changed = samples.copy()
        pair = list(samples[cycle]); pair[phase] = dict(pair[phase], **updates)
        changed[cycle] = tuple(pair)
        try:
            check_recovery(changed, cycles, t, end, row)
        except AssertionError as exc:
            records.append({"fault": name, "status": "DETECTED", "reason": str(exc)})
        else:
            raise AssertionError(f"ABTB-21: checker accepted {name}")
    output = directory / "recovery_fault_detection.json"
    output.write_text(json.dumps({"status": "PASS", "baseline_replays": 1, "detected_faults": len(records), "cases": records}, indent=2) + "\n")
    print(f"PASS: real baseline replay, {len(records)} artificial sample faults detected; {output}")


if __name__ == "__main__":
    main()
