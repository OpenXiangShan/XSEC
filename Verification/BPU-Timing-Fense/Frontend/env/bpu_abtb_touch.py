"""Exact pre-edge source/gate evidence for ABTB-17 and ABTB-18."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .bpu_rtl_dut import BUILD_ROOT, instance_modules


def touch_observations():
    observations = {}
    for bank in range(4):
        r = f"replacers_{bank}."
        for alias, path, width in (("contextFlush", "io_contextFlush", 1),
                                    ("readSetIdx", "io_readSetIdx", 6),
                                    ("writeSetIdx", "io_writeSetIdx", 6),
                                    ("writeWayIdx", "io_writeWayIdx", 2)):
            observations[f"observe_replacer{bank}_{alias}"] = (width, r + path)
        for way in range(4):
            observations[f"observe_replacer{bank}_readWayMask{way}"] = (1, r + f"io_readWayMask_{way}")
        b = f"banks_{bank}."
        for alias, path in (("readReq_valid", "io_readReq_valid"),
                            ("sram_writeReady", "_sram_io_w_req_ready"),
                            ("dequeue_valid", "writeBuffer.io_read_0_valid"),
                            ("dequeue_ready", "writeBuffer.io_read_0_ready")):
            observations[f"observe_bank{bank}_{alias}"] = (1, b + path)
    return observations


def _dirty(sample, bank):
    return [sample[f"observe_bank{bank}_dirty{slot}"] for slot in range(4)]


def _source(sample, point, set_idx, bank_mask):
    selected = [bank for bank in range(4) if bank_mask & (1 << bank)]
    assert selected, f"{point}: no selected source bank"
    if point == "ABTB-17":
        assert sample["observe_s2_valid"] == 1, "ABTB-17: no live old S2 at T"
        assert sample["observe_s2_setIdx"] == set_idx
        assert sample["observe_s2_bankMask"] == bank_mask, "ABTB-17: missing selected old bank at T"
        hit_ways = [way for way in range(4) if sample[f"observe_s2_hitMask_{way}"]]
        assert hit_ways, "ABTB-17: valid S2 without actual hit at T"
        for way in hit_ways:
            assert sample[f"observe_s2_entries_{way}_valid"] == 1
            assert sample[f"observe_s2_entries_{way}_tag"] == (sample["observe_s2_startPc_addr"] & 0xFFFFFF)
        for bank in selected:
            r = f"observe_replacer{bank}_"
            assert sample[r + "readSetIdx"] == set_idx
            assert [sample[r + f"readWayMask{way}"] for way in range(4)] == [sample[f"observe_s2_hitMask_{way}"] for way in range(4)]
        return {"selected_banks": selected, "s2_valid": 1, "s2_hit": True,
                "s2_bankMask": bank_mask, "set_idx": set_idx, "hit_ways": hit_ways}
    assert point == "ABTB-18"
    actual = [bank for bank in range(4) if sample[f"observe_bank{bank}_io_writeResp_valid"]]
    assert actual == selected, "ABTB-18: old dequeue is not on the T beat / wrong bank"
    entries = []
    for bank in selected:
        b, r = f"observe_bank{bank}_", f"observe_replacer{bank}_"
        assert any(_dirty(sample, bank)), "ABTB-18: no pending dirty request at T"
        assert sample[b + "readReq_valid"] == 0, "ABTB-18: read still stalls old dequeue on T"
        assert sample[b + "sram_writeReady"] == 1, "ABTB-18: SRAM not writable on T"
        assert sample[b + "dequeue_valid"] == 1 and sample[b + "dequeue_ready"] == 1, "ABTB-18: no real dequeue handshake on T"
        assert sample[b + "io_writeResp_bits_setIdx"] == set_idx
        way = sample[b + "io_writeResp_bits_wayIdx"]
        assert sample[r + "writeSetIdx"] == set_idx and sample[r + "writeWayIdx"] == way
        entries.append({"bank": bank, "set_idx": set_idx, "way_idx": way,
                        "dirty_slots": _dirty(sample, bank), "writeResp_valid": 1,
                        "dequeue_valid": 1, "dequeue_ready": 1, "readReq_valid": 0, "sram_writeReady": 1})
    return {"selected_banks": selected, "dequeues": entries}


def check_touch_flush(samples, cycles, t, end, control, point, set_idx, bank_mask):
    """Normal source survives at T while the parent gates both replacer valids."""
    assert point in {"ABTB-17", "ABTB-18"}
    assert cycles[t]["io_contextFlush"] == 1 and cycles[t]["io_bpuFlushing"] == 1
    before = samples[t][0]
    assert before["observe_contextFlush"] == 1 and before["observe_bpuFlushing"] == 1
    source = _source(before, point, set_idx, bank_mask)
    assert source == _source(control[0], point, set_idx, bank_mask), f"{point}: control source differs from T"
    assert control[0]["observe_contextFlush"] == 0 and control[0]["observe_bpuFlushing"] == 0
    valid = "readValid" if point == "ABTB-17" else "writeValid"
    selected = source["selected_banks"]
    for bank in range(4):
        assert control[0][f"observe_replacer{bank}_{valid}"] == int(bank in selected), f"{point}: touch never enabled even without flush"
    # Identical old PLRU state at the boundary; do not create a mismatched copy
    # by forcing registers. Normal touches and the actual RTL build both copies.
    for bank in range(4):
        for row in range(64):
            key = f"observe_replacer{bank}_state{row}"
            assert before[key] == control[0][key]
    stall = []
    if point == "ABTB-18":
        # These are genuinely consecutive read stalls through T-1, not merely
        # a response observed somewhere in the nearby history.
        assert t >= 3
        for tick in range(t - 3, t):
            for bank in selected:
                p = f"observe_bank{bank}_"
                sample = samples[tick][0]
                assert cycles[tick]["io_stageCtrl_s0_fire"] == 1
                assert sample[p + "readReq_valid"] == 1
                assert sample[p + "dequeue_valid"] == 1 and any(_dirty(sample, bank))
                assert sample[p + "dequeue_ready"] == 0
                assert sample[p + "io_writeResp_valid"] == 0
            stall.append(tick - t)
    window = []
    for tick in range(t, end):
        assert cycles[tick]["io_bpuFlushing"] == 1
        for phase, sample in zip(("before", "after"), samples[tick]):
            assert sample["observe_bpuFlushing"] == 1
            for bank in range(4):
                r = f"observe_replacer{bank}_"
                assert sample[r + "contextFlush"] == int(tick == t)
                assert sample[r + "readValid"] == 0, f"{point}: read touch not gated at T+{tick-t} {phase}"
                assert sample[r + "writeValid"] == 0, f"{point}: write touch not gated at T+{tick-t} {phase}"
                if tick > t or phase == "after":
                    assert all(sample[r + f"state{row}"] == 0 for row in range(64)), f"{point}: functional PLRU residual"
        window.append({"offset": tick-t, "read_valid_mask": sum(samples[tick][0][f"observe_replacer{b}_readValid"] << b for b in range(4)),
                       "write_valid_mask": sum(samples[tick][0][f"observe_replacer{b}_writeValid"] << b for b in range(4))})
    if point == "ABTB-18":
        for bank in selected:
            assert not any(_dirty(samples[t][1], bank)), "ABTB-18: old dirty not cleared"
        # No late response/replay of a pre-flush write after its allowed T edge.
        for before_tail, after_tail in samples[t + 1:]:
            for sample in (before_tail, after_tail):
                assert all(sample[f"observe_bank{bank}_io_writeResp_valid"] == 0 for bank in range(4)), "ABTB-18: old dequeue replayed after T"
    return {"status": "PASS", "point": point, "flush_cycle": t, "window_cycles": end-t,
            "T_before": source, "gated_valid": valid, "control_same_source": True,
            "control_valid_mask": bank_mask, "T_valid_mask": 0,
            "read_stall_offsets_before_T": stall,
            "all_bank_states_clear_and_held": True, "window": window}


def snapshot_touch_sources(directory: Path):
    from . import bpu_rtl_dut
    root = Path(__file__).resolve().parents[6]
    files = [Path(__file__), Path(bpu_rtl_dut.__file__),
             Path(__file__).parent / "bpu_abtb_multihit.py",
             Path(__file__).parent.parent / "tests/test_abtb_functions.py",
             Path(__file__).parent.parent / "tools/check_abtb_touch_faults.py",
             root / "XiangShan-BPU/function-list/abtb.md"]
    target = directory / "touch_source_snapshot"
    target.mkdir(parents=True, exist_ok=True)
    from .bpu_abtb_source_rules import design_inputs
    files += [Path(__file__).parent / "bpu_abtb_source_rules.py", *design_inputs()]
    hashes = {}
    for path in files:
        content = path.read_bytes()
        (target / path.name).write_bytes(content)
        hashes[str(path)] = hashlib.sha256(content).hexdigest()
    modules = {"AheadBtb"}
    bank, = instance_modules("AheadBtb", r"banks_[0-3]")
    replacer, = instance_modules("AheadBtb", r"replacers_[0-3]")
    modules.update([bank, replacer])
    modules.update(instance_modules(bank, "writeBuffer"))
    modules.update(instance_modules(replacer, "states"))
    rtl = {name: {"path": str(BUILD_ROOT / "rtl" / f"{name}.sv"),
                  "sha256": hashlib.sha256((BUILD_ROOT / "rtl" / f"{name}.sv").read_bytes()).hexdigest()}
           for name in sorted(modules)}
    (directory / "touch_source_binding.json").write_text(json.dumps({"source_sha256": hashes, "rtl_modules": rtl}, indent=2) + "\n")
