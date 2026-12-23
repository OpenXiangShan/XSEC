#!/usr/bin/env python3
"""Replay payload-clear samples and reject any retained cleared-field residual.

All mutations are checker self-tests of in-memory copies, not RTL fault reports.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from env.bpu_abtb_payload import check_payload


def read_samples(path):
    return [(r["before"], r["after"]) for r in map(json.loads, path.read_text().splitlines())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof_directory", type=Path)
    directory = parser.parse_args().proof_directory.resolve()
    config = json.loads((directory / "source_binding.json").read_text())["config"]
    records = []
    proofs = sorted(directory.glob("ABTB-*.proof.json"))
    assert len(proofs) == 6
    for path in proofs:
        proof = json.loads(path.read_text()); assert proof["status"] == "PASS"
        point, variant, t = proof["point"], proof["variant"], proof["flush_cycle"]
        samples = read_samples(directory / proof["samples"])
        control = read_samples(directory / proof["control_samples"])[t]
        cycles = json.loads((directory / proof["stimulus"]).read_text())["cycles"]
        check_payload(samples, cycles, t, point, variant, config, control)
        faults = [("residual_" + name, t, 1, {"observe_" + name: 1}) for name in proof["checked_fields"]]
        if point in {"ABTB-22", "ABTB-23", "ABTB-24"}:
            faults.append(("no_real_old_hit", t, 0, {f"observe_s2_hitMask_{w}": 0 for w in range(4)}))
        if point == "ABTB-23":
            faults.append(("not_all_fires_on_T", t, 0, {"observe_s2_fire": 0}))
        if point == "ABTB-24":
            vector = "jumpValidVec" if variant == "jump" else "conditionValidVec"
            faults.append(("missing_old_control_vector", t, 0, {f"observe_s2_{vector}_{w}": 0 for w in range(4)}))
            faults.append(("T_not_stalled", t, 0, {"observe_s0_fire": 1}))
        if point == "ABTB-30":
            faults.append(("T2_transaction_not_live", t, 0, {"observe_t2_writeEntry_valid": 0}))
        for name, tick, phase, updates in faults:
            changed = samples.copy(); pair = list(samples[tick])
            pair[phase] = dict(pair[phase], **updates); changed[tick] = tuple(pair)
            try:
                check_payload(changed, cycles, t, point, variant, config, control)
            except AssertionError as exc:
                records.append({"point": point, "variant": variant, "fault": name, "status": "DETECTED", "reason": str(exc)})
            else:
                raise AssertionError(f"{point}/{variant}: accepted {name}")
    output = directory / "payload_fault_detection.json"
    output.write_text(json.dumps({"status": "PASS", "baseline_replays": len(proofs), "detected_faults": len(records), "cases": records}, indent=2) + "\n")
    print(f"PASS: {len(proofs)} real baseline replays; {len(records)} artificial sample faults detected; {output}")


if __name__ == "__main__":
    main()
