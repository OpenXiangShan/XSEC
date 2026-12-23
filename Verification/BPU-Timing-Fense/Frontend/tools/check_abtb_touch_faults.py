#!/usr/bin/env python3
"""Check saved ABTB-17/18 evidence and reject representative sample faults.

These are synthetic sample changes; no production RTL or archived sample is edited.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from env.bpu_abtb_touch import check_touch_flush


def read_samples(path):
    return [(row["before"], row["after"]) for row in map(json.loads, path.read_text().splitlines())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof_directory", type=Path)
    directory = parser.parse_args().proof_directory.resolve()
    records = []
    for point in ("ABTB-17", "ABTB-18"):
        proof = json.loads((directory / f"{point}.proof.json").read_text())
        assert proof["status"] == "PASS"
        samples = read_samples(directory / proof["samples"])
        control_samples = read_samples(directory / proof["control_samples"])
        cycles = json.loads((directory / proof["stimulus"]).read_text())["cycles"]
        t, end = proof["flush_cycle"], proof["flush_cycle"] + proof["window_cycles"]
        b = proof["T_before"]["selected_banks"][0]
        bank_mask = sum(1 << bank for bank in proof["T_before"]["selected_banks"])
        set_idx = (proof["T_before"]["set_idx"] if point == "ABTB-17" else proof["T_before"]["dequeues"][0]["set_idx"])
        control = control_samples[t]
        check_touch_flush(samples, cycles, t, end, control, point, set_idx, bank_mask)
        r, p = f"observe_replacer{b}_", f"observe_bank{b}_"
        faults = [
            ("T_read_gate_missing_but_post_state_clear", t, 0, {r + "readValid": 1}),
            ("T_write_gate_missing_but_post_state_clear", t, 0, {r + "writeValid": 1}),
            ("later_read_gate_missing", t + 1, 0, {r + "readValid": 1}),
            ("later_write_gate_missing", t + 1, 0, {r + "writeValid": 1}),
            ("T_flush_not_present", t, 0, {"observe_contextFlush": 0}),
            ("T_replacer_flush_not_received", t, 0, {r + "contextFlush": 0}),
            ("T_state_not_cleared", t, 1, {r + "state63": 1}),
            ("late_state_pollution", t + 1, 1, {r + "state63": 1}),
        ]
        if point == "ABTB-17":
            faults += [
                ("valid_S2_without_hit", t, 0, {f"observe_s2_hitMask_{w}": 0 for w in range(4)}),
                ("S2_invalid_on_T", t, 0, {"observe_s2_valid": 0}),
                ("no_selected_old_bank", t, 0, {"observe_s2_bankMask": 0}),
                ("wrong_replacer_read_set", t, 0, {r + "readSetIdx": (set_idx + 1) % 64}),
            ]
        else:
            faults += [
                ("response_only_in_history_not_T", t, 0, {p + "io_writeResp_valid": 0}),
                ("no_dirty_old_request", t, 0, {p + f"dirty{i}": 0 for i in range(4)}),
                ("no_dequeue_handshake", t, 0, {p + "dequeue_ready": 0}),
                ("read_still_blocks_T", t, 0, {p + "readReq_valid": 1}),
                ("SRAM_not_ready_on_T", t, 0, {p + "sram_writeReady": 0}),
                ("read_stall_ended_early", t - 1, 0, {p + "readReq_valid": 0}),
                ("old_response_replayed", t + 1, 0, {p + "io_writeResp_valid": 1}),
            ]
        for name, tick, phase, updates in faults:
            changed = samples.copy()
            pair = list(samples[tick]); pair[phase] = dict(pair[phase], **updates)
            changed[tick] = tuple(pair)
            try:
                check_touch_flush(changed, cycles, t, end, control, point, set_idx, bank_mask)
            except AssertionError as exc:
                records.append({"point": point, "fault": name, "status": "DETECTED", "reason": str(exc)})
            else:
                raise AssertionError(f"{point}: accepted {name}")
        changed = (dict(control[0], **{r + proof["gated_valid"]: 0}), control[1])
        try:
            check_touch_flush(samples, cycles, t, end, changed, point, set_idx, bank_mask)
        except AssertionError as exc:
            records.append({"point": point, "fault": "control_touch_always_disabled", "status": "DETECTED", "reason": str(exc)})
        else:
            raise AssertionError(f"{point}: control touch never enabled")
    output = directory / "touch_fault_detection.json"
    output.write_text(json.dumps({"status": "PASS", "baseline_replays": 2, "detected_faults": len(records), "cases": records}, indent=2) + "\n")
    print(f"PASS: 2 real baseline replays; {len(records)} synthetic sample faults detected; {output}")


if __name__ == "__main__":
    main()
