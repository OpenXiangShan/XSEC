#!/usr/bin/env python3
"""Replay ABTB-13 proof and reject missing-T-request / ungated-endpoint faults."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from env.bpu_abtb_multihit import check_multihit_flush


def read_samples(path):
    return [(row["before"], row["after"])
            for row in map(json.loads, path.read_text().splitlines())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof_directory", type=Path)
    directory = parser.parse_args().proof_directory.resolve()
    proof = json.loads((directory / "ABTB-13.proof.json").read_text())
    assert proof["status"] == "PASS"
    samples = read_samples(directory / proof["samples"])
    control_samples = read_samples(directory / proof["control_samples"])
    cycles = json.loads((directory / proof["stimulus"]).read_text())["cycles"]
    t, end = proof["flush_cycle"], proof["flush_cycle"] + proof["window_cycles"]
    set_idx, bank_mask = proof["T_before"]["set_idx"], proof["T_before"]["bank_mask"]
    control = control_samples[t]
    check_multihit_flush(samples, cycles, t, end, control, set_idx, bank_mask)
    b = proof["T_before"]["selected_banks"][0]
    p = f"observe_bank{b}_"
    ways = proof["T_before"]["hit_ways"]
    faults = [
        ("past_multihit_but_no_T_multihit", t, 0,
         {f"observe_s2_hitMask_{way}": 0 for way in ways[1:]}),
        ("T_S2_not_live", t, 0, {"observe_s2_valid": 0}),
        ("T_bank_mask_empty", t, 0, {"observe_s2_bankMask": 0}),
        ("T_hits_have_different_positions", t, 0,
         {f"observe_s2_entries_{way}_position": way for way in ways}),
        ("T_request_missing", t, 0, {p + "writeReq_valid": 0}),
        ("T_request_wrong_set", t, 0, {p + "writeReq_setIdx": (set_idx + 1) % 64}),
        ("T_request_not_zero", t, 0, {p + "writeReq_entry_bits": 1}),
        ("T_request_wrong_needResetCtr", t, 0, {p + "writeReq_needResetCtr": 0}),
        ("T_source_is_training", t, 0, {"observe_t2_fire": 1}),
        ("T_gate_missing_but_flush_clears_buffer", t, 0, {p + "buffer_writeValid": 1}),
        ("later_window_gate_missing", t + 1, 0, {p + "buffer_writeValid": 1}),
        ("T_dirty_not_cleared", t, 1, {p + "dirty0": 1}),
        ("T_shadow_not_cleared", t, 1, {p + "shadow0": 1}),
        ("later_shadow_occupied", t + 1, 1, {p + "shadow0": 1}),
        ("T_flush_not_present", t, 0, {"observe_contextFlush": 0}),
    ]
    records = []
    for name, tick, phase, updates in faults:
        changed = samples.copy()
        pair = list(samples[tick])
        pair[phase] = dict(pair[phase], **updates)
        changed[tick] = tuple(pair)
        try:
            check_multihit_flush(changed, cycles, t, end, control, set_idx, bank_mask)
        except AssertionError as exc:
            records.append({"fault": name, "status": "DETECTED", "reason": str(exc)})
        else:
            raise AssertionError(f"ABTB-13: checker accepted {name}")
    for phase, updates, name in [
        (0, {p + "buffer_writeValid": 0}, "control_gate_always_closed"),
        (1, {p + f"dirty{i}": 0 for i in range(4)}, "control_zero_write_never_occupies_buffer"),
    ]:
        changed = list(control)
        changed[phase] = dict(changed[phase], **updates)
        try:
            check_multihit_flush(samples, cycles, t, end, tuple(changed), set_idx, bank_mask)
        except AssertionError as exc:
            records.append({"fault": name, "status": "DETECTED", "reason": str(exc)})
        else:
            raise AssertionError(f"ABTB-13: checker accepted {name}")
    output = directory / "multihit_fault_detection.json"
    output.write_text(json.dumps({"status": "PASS", "baseline_replays": 1,
                                  "detected_faults": len(records), "cases": records}, indent=2) + "\n")
    print(f"PASS: real baseline replay; {len(records)} evidence faults detected; {output}")


if __name__ == "__main__":
    main()
