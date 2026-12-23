"""Non-vacuous T-edge evidence for AheadBtb multi-hit invalidation (ABTB-13)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .bpu_rtl_dut import BUILD_ROOT, instance_modules, module_ports


def multihit_observations():
    """Observe both sides of the bank entry gate, including all entry bits."""
    bank_kind, = instance_modules("AheadBtb", r"banks_[0-3]")
    ports = module_ports(bank_kind)
    fields = [(name, width) for direction, width, name in ports
              if direction == "input" and name.startswith("io_writeReq_bits_entry_")]
    assert fields and any(name.endswith("_valid") for name, _ in fields)
    width = sum(bits for _, bits in fields)
    observations = {
        "observe_contextFlush": (1, "io_contextFlush"),
        "observe_bpuFlushing": (1, "io_bpuFlushing"),
        "observe_s2_multiHitWayIdx": (2, "s2_multiHitWayIdx"),
    }
    for bank in range(4):
        base = f"banks_{bank}."
        p = f"observe_bank{bank}_"
        for alias, path, bits in (("contextFlush", "io_contextFlush", 1),
                                  ("bpuFlushing", "io_bpuFlushing", 1),
                                  ("writeReq_setIdx", "io_writeReq_bits_setIdx", 6),
                                  ("writeReq_wayIdx", "io_writeReq_bits_wayIdx", 2),
                                  ("buffer_writeValid", "writeBuffer.io_write_0_valid", 1),
                                  ("buffer_contextFlush", "writeBuffer.io_contextFlush", 1)):
            observations[p + alias] = (bits, base + path)
        observations[p + "writeReq_entry_bits"] = (
            width, "@{" + ",".join("subject." + base + name for name, _ in fields) + "}")
    return observations, {"entry_width": width, "entry_fields": dict(fields),
                           "target_carry_present": any("targetCarry" in name for name, _ in fields)}


def _source(sample, set_idx, bank_mask):
    """Require a live, actual request in this sample, never in nearby cycles."""
    assert sample["observe_s2_valid"] == 1, "ABTB-13: S2 not live on T"
    assert sample["observe_s2_setIdx"] == set_idx, "ABTB-13: wrong S2 set on T"
    assert bank_mask and sample["observe_s2_bankMask"] == bank_mask, "ABTB-13: wrong/empty S2 bank mask on T"
    assert sample["observe_s2_startPc_addr"] == 0x1000 + 7 * 0x40, "ABTB-13: wrong old lookup PC"
    assert sample["observe_t2_fire"] == 0, "ABTB-13: ordinary training write could mask multi-hit source"
    ways = [way for way in range(4) if sample[f"observe_s2_hitMask_{way}"]]
    assert len(ways) >= 2, "ABTB-13: no real multi-hit on T"
    positions = {way: sample[f"observe_s2_entries_{way}_position"] for way in ways}
    pairs = [(a, b) for a in ways for b in ways if a < b and positions[a] == positions[b]]
    assert pairs, "ABTB-13: multiple tag hits have no position conflict"
    for way in ways:
        assert sample[f"observe_s2_entries_{way}_valid"] == 1
        assert sample[f"observe_s2_entries_{way}_tag"] == (sample["observe_s2_startPc_addr"] & 0xFFFFFF)
    victim = sample["observe_s2_multiHitWayIdx"]
    assert any(victim in pair for pair in pairs), "ABTB-13: invalid multi-hit victim"
    selected = [bank for bank in range(4) if bank_mask & (1 << bank)]
    for bank in range(4):
        p = f"observe_bank{bank}_"
        assert sample[p + "writeReq_valid"] == int(bank in selected), f"ABTB-13: bank{bank} T request missing/misrouted"
        if bank in selected:
            assert sample[p + "writeReq_needResetCtr"] == 1
            assert sample[p + "writeReq_setIdx"] == set_idx
            assert sample[p + "writeReq_wayIdx"] == victim
            assert sample[p + "writeReq_entry_bits"] == 0, f"ABTB-13: bank{bank} entry not entirely zero"
    return {"s2_valid": 1, "set_idx": set_idx, "bank_mask": bank_mask,
            "hit_ways": ways, "equal_position_pairs": pairs, "positions": positions,
            "multi_hit_way": victim, "t2_fire": 0, "selected_banks": selected}


def check_multihit_flush(samples, cycles, t, end, control, set_idx, bank_mask):
    """Prove source=1 / gated endpoint=0 before T, and no buffer occupation."""
    assert cycles[t]["io_contextFlush"] == 1 and cycles[t]["io_bpuFlushing"] == 1
    before = samples[t][0]
    assert before["observe_contextFlush"] == 1 and before["observe_bpuFlushing"] == 1
    source = _source(before, set_idx, bank_mask)
    control_source = _source(control[0], set_idx, bank_mask)
    assert source == control_source, "ABTB-13: control and flush have different old requests"
    assert control[0]["observe_contextFlush"] == 0 and control[0]["observe_bpuFlushing"] == 0
    for bank in source["selected_banks"]:
        p = f"observe_bank{bank}_"
        assert control[0][p + "buffer_writeValid"] == 1, "ABTB-13: control request not accepted at entry"
        assert any(control[1][p + f"dirty{slot}"] for slot in range(4)), "ABTB-13: control zero write did not occupy buffer"
    window = []
    for tick in range(t, end):
        assert cycles[tick]["io_bpuFlushing"] == 1
        for phase, sample in zip(("before", "after"), samples[tick]):
            assert sample["observe_bpuFlushing"] == 1
            for bank in range(4):
                p = f"observe_bank{bank}_"
                assert sample[p + "bpuFlushing"] == 1
                assert sample[p + "buffer_writeValid"] == 0, f"ABTB-13: bank{bank} ungated buffer input at T+{tick-t} {phase}"
                if tick == t:
                    assert sample[p + "contextFlush"] == 1
                    assert sample[p + "buffer_contextFlush"] == 1
                if sample[p + "writeReq_valid"]:
                    assert sample[p + "writeReq_entry_bits"] == 0
                # T pre-edge may contain legitimate pre-flush clean shadows.
                if tick > t or phase == "after":
                    for slot in range(4):
                        assert sample[p + f"dirty{slot}"] == 0, f"ABTB-13: bank{bank} dirty during window"
                        assert sample[p + f"shadow{slot}"] == 0, f"ABTB-13: bank{bank} shadow occupied during window"
        window.append({"offset": tick-t, "pre_request_mask": sum(samples[tick][0][f"observe_bank{b}_writeReq_valid"] << b for b in range(4)),
                       "pre_buffer_write_mask": sum(samples[tick][0][f"observe_bank{b}_buffer_writeValid"] << b for b in range(4))})
    return {"status": "PASS", "point": "ABTB-13", "flush_cycle": t, "window_cycles": end-t,
            "T_before": source, "T_source_request_mask": bank_mask, "T_buffer_input_mask": 0,
            "control": {"same_source": True, "buffer_input_mask": bank_mask, "zero_write_occupies_buffer": True},
            "window": window, "post_edge_dirty_and_shadow_clear": True}


def snapshot_multihit_sources(directory: Path, config):
    from . import bpu_rtl_dut
    root = Path(__file__).resolve().parents[6]
    files = [Path(__file__), Path(bpu_rtl_dut.__file__),
             Path(__file__).parent.parent / "tests/test_abtb_functions.py",
             Path(__file__).parent.parent / "tools/check_abtb_multihit_faults.py",
             root / "XiangShan-BPU/function-list/abtb.md"]
    snapshots = directory / "source_snapshot"
    snapshots.mkdir(parents=True, exist_ok=True)
    from .bpu_abtb_source_rules import design_inputs
    files += [Path(__file__).parent / "bpu_abtb_source_rules.py", *design_inputs()]
    hashes = {}
    for path in files:
        content = path.read_bytes()
        (snapshots / path.name).write_bytes(content)
        hashes[str(path)] = hashlib.sha256(content).hexdigest()
    # Preserve identities for the actual source, entry gate and buffer consumer.
    modules = ["AheadBtb"]
    modules.extend(instance_modules("AheadBtb", r"banks_[0-3]"))
    modules.extend(instance_modules(modules[1], "writeBuffer"))
    rtl = {name: {"path": str(BUILD_ROOT / "rtl" / f"{name}.sv"),
                  "sha256": hashlib.sha256((BUILD_ROOT / "rtl" / f"{name}.sv").read_bytes()).hexdigest()}
           for name in modules}
    (directory / "multihit_source_binding.json").write_text(json.dumps({"source_sha256": hashes, "rtl_modules": rtl, "config": config}, indent=2) + "\n")
