"""Read-only evidence for the eight physical SRAMs below production AheadBtb.

All seeds enter through AheadBtb fastTrain.  Macro observations include the
actual post-mux write bus, so a zero public prediction cannot hide stale bits.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, instance_modules, memory_observations, module_ports


SETS = 64
BANKS = 4
FULL_ROWS = (1 << SETS) - 1


def scan_observations():
    """Bind exactly four banks / two arrays, deriving widths from generated RTL."""
    raw = memory_observations("AheadBtb", boundary_rows=True)
    observations = {}
    instances = []
    bank_kinds = instance_modules("AheadBtb", r"banks_[0-3]")
    assert len(bank_kinds) == 1, f"unsupported heterogeneous bank layout: {bank_kinds}"
    split_kind, = instance_modules(bank_kinds[0], "sram")
    template_kind, = instance_modules(split_kind, r"array_0_[01]_0")
    macro_kind, = instance_modules(template_kind, "array")
    macro_ports = {name: width for _, width, name in module_ports(macro_kind)}
    lane_width = macro_ports["RW0_wdata"] // macro_ports["RW0_wmask"]
    assert macro_ports["RW0_wmask"] == 2
    assert macro_ports["RW0_addr"] == 6
    # The first Bundle field is the valid bit. Confirm its generated position,
    # including when an optional targetCarry changes the entry width.
    split_rtl = (BUILD_ROOT / "rtl" / f"{split_kind}.sv").read_text()
    valid = re.search(r"assign io_r_resp_data_0_valid = [\w]+\[(\d+)\];", split_rtl)
    assert valid and int(valid[1]) == lane_width - 1, "unsupported entry packing"
    for name, (rows, _) in raw.items():
        if not re.fullmatch(r"observe_memory_\d+", name):
            continue
        index = name.rsplit("_", 1)[1]
        width, first_path = raw[f"observe_boundary_memory_{index}_first"]
        match = re.fullmatch(r"(banks_([0-3])\.sram\.array_0_([01])_0)\.array\.array_ext\.Memory\[0\]", first_path)
        assert match, f"unmapped physical SRAM: {first_path}"
        template, bank, split = match[1], int(match[2]), int(match[3])
        assert rows == SETS and width == macro_ports["RW0_wdata"]
        prefix = f"observe_scan_b{bank}_a{split}_"
        memory = first_path[:-3]
        observations[prefix + "rows"] = raw[name]
        for label in ("first", "last"):
            observations[prefix + label] = raw[f"observe_boundary_memory_{index}_{label}"]
        for lane in range(2):
            valid_bit = (lane + 1) * lane_width - 1
            terms = [f"subject.{memory}[{row}][{valid_bit}]" for row in reversed(range(SETS))]
            observations[prefix + f"valid{lane}"] = (SETS, "@{" + ",".join(terms) + "}")
        for alias, signal, bits in (("extra_reset", "extra_reset", 1),
                                    ("reset_state", "_resetState", 1),
                                    ("reset_set", "_resetSet", 6),
                                    ("done", "io_resetDone", 1)):
            observations[prefix + alias] = (bits, template + "." + signal)
        for signal in ("RW0_addr", "RW0_en", "RW0_wmode", "RW0_wmask", "RW0_wdata"):
            observations[prefix + signal] = (macro_ports[signal], template + ".array." + signal)
        instances.append({"bank": bank, "array": split, "prefix": prefix,
                          "template_path": template, "memory_path": memory,
                          "row_width": width, "lane_width": lane_width})
    instances.sort(key=lambda item: (item["bank"], item["array"]))
    assert [(i["bank"], i["array"]) for i in instances] == [(b, a) for b in range(BANKS) for a in range(2)]
    for bank in range(BANKS):
        observations[f"observe_scan_bank{bank}_done"] = (1, f"banks_{bank}.io_sramResetDone")
    return observations, instances, {"banks": BANKS, "sets": SETS, "ways": 4,
                                     "physical_srams": len(instances), "row_width": macro_ports["RW0_wdata"],
                                     "entry_width": lane_width,
                                     "target_carry_present": any("targetCarry" in name for _, _, name in module_ports(bank_kinds[0]))}


def check_scan(samples, cycles, flush_start, point, instances):
    """Check real seeds, all 64 scan writes and both sides of completion edges."""
    check_completion(samples, cycles, [flush_start])
    active = {0, 2} if point == "ABTB-02" else set(range(BANKS))
    seeded_rows = {0, 63} if point == "ABTB-02" else set(range(SETS))
    expected_rows = sum(1 << row for row in seeded_rows)
    pre = samples[flush_start][0]
    result = []
    all_boundary_entries = []
    # T is evaluated before its active edge; the 64 scan writes occur on
    # T+1..T+64 edges. At T+65 all local done inputs are already high.
    for instance in instances:
        p = instance["prefix"]
        bank, array = instance["bank"], instance["array"]
        expected = [0] * SETS
        writes = set()
        normal_writes = 0
        for tick in range(flush_start):
            before, _ = samples[tick]
            if cycles[tick].get("reset") or before[p + "reset_state"]:
                continue
            if not (before[p + "RW0_en"] and before[p + "RW0_wmode"] and before[p + "RW0_wmask"]):
                continue
            row = before[p + "RW0_addr"]
            lane_bits = instance["lane_width"]
            lane_mask = (1 << lane_bits) - 1
            for lane in range(2):
                if before[p + "RW0_wmask"] & (1 << lane):
                    mask = lane_mask << (lane * lane_bits)
                    expected[row] = (expected[row] & ~mask) | (before[p + "RW0_wdata"] & mask)
                    writes.add((row, array * 2 + lane))
            normal_writes += 1
        required = {(row, array * 2 + lane) for row in seeded_rows for lane in range(2)} if bank in active else set()
        assert writes == required, f"{point} {p}: actual write coverage {sorted(writes ^ required)}"
        mask = expected_rows if bank in active else 0
        assert pre[p + "rows"] == mask, f"{point} {p}: SRAM nonzero prestate missing"
        for lane in range(2):
            assert pre[p + f"valid{lane}"] == mask, f"{point} {p}: way {array * 2 + lane} not installed"
        for label, row in (("first", 0), ("last", 63)):
            assert pre[p + label] == expected[row], f"{point} {p}: {label} packed payload differs from actual writes"
            if bank in active:
                lane_mask = (1 << instance["lane_width"]) - 1
                all_boundary_entries.extend((expected[row] >> (lane * instance["lane_width"])) & lane_mask for lane in range(2))
        assert pre[p + "done"] == 1 and pre[p + "reset_state"] == 0
        assert pre[p + "extra_reset"] == 1, f"{point} {p}: missing T broadcast"
        assert samples[flush_start][1][p + "reset_state"] == 1
        assert samples[flush_start][1][p + "rows"] == mask, f"{point} {p}: scan wrote before T+1"
        scan_rows = []
        for offset in range(1, 66):
            before, after = samples[flush_start + offset]
            expected_before = mask & (FULL_ROWS ^ ((1 << min(offset - 1, SETS)) - 1))
            expected_after = mask & (FULL_ROWS ^ ((1 << min(offset, SETS)) - 1))
            assert before[p + "rows"] == expected_before, f"{point} {p}: early/missed row before T+{offset}"
            assert after[p + "rows"] == expected_after, f"{point} {p}: residual/early row after T+{offset}"
            for lane in range(2):
                assert before[p + f"valid{lane}"] == expected_before
                assert after[p + f"valid{lane}"] == expected_after
            assert before[p + "extra_reset"] == 0
            assert before[p + "done"] == int(offset >= 65), f"{point} {p}: wrong pre-edge done at +{offset}"
            assert after[p + "done"] == int(offset >= 64), f"{point} {p}: wrong post-edge done at +{offset}"
            assert before[p + "reset_state"] == int(offset <= 64)
            assert after[p + "reset_state"] == int(offset < 64)
            if offset <= 64:
                assert before[p + "reset_set"] == offset - 1
                assert before[p + "RW0_addr"] == offset - 1
                assert before[p + "RW0_en"] == 1 and before[p + "RW0_wmode"] == 1
                assert before[p + "RW0_wmask"] == 3, f"{point} {p}: partial scan mask"
                assert before[p + "RW0_wdata"] == 0, f"{point} {p}: nonzero scan payload"
                scan_rows.append(before[p + "RW0_addr"])
        result.append(dict(instance, seeded_row_bitmap=hex(mask), valid_way_bitmaps=[hex(pre[p + f"valid{lane}"]) for lane in range(2)],
                           normal_write_count=normal_writes, written_set_ways=[list(pair) for pair in sorted(writes)],
                           boundary_rows={label: hex(pre[p + label]) for label in ("first", "last")},
                           scan_addresses=scan_rows, scan_writes=64, start_offset=1,
                           last_write_offset=64, done_post_edge_offset=64, done_next_pre_edge_offset=65))
    # In the partial-bank scenario every selected bank/set/way contains its own
    # payload. Idle banks are still required to execute all 64 scan writes.
    if point == "ABTB-02":
        assert len(all_boundary_entries) == 16 and len(set(all_boundary_entries)) == 16, "ABTB-02: boundary entries are not distinct"
    for offset in range(66):
        for phase in (0, 1):
            sample = samples[flush_start + offset][phase]
            for bank in range(BANKS):
                local = [sample[i["prefix"] + "done"] for i in instances if i["bank"] == bank]
                assert sample[f"observe_scan_bank{bank}_done"] == int(all(local)), f"{point}: bank{bank} done reduction"
            assert sample["io_sramResetDone"] == int(all(sample[i["prefix"] + "done"] for i in instances)), f"{point}: top done reduction at +{offset} phase {phase}"
    return {"status": "PASS", "point": point, "flush_cycle": flush_start,
            "active_banks": sorted(active), "seeded_sets": sorted(seeded_rows), "instances": result,
            "completion_note": "T+64 post-edge done equals T+65 pre-edge done; not eight serial scans",
            "top_and_bank_done_reductions_checked": True}


def snapshot_sources(directory: Path):
    """Preserve the exact Python/spec inputs and hashes of the RTL dependency tree."""
    from . import bpu_rtl_dut
    root = Path(__file__).resolve().parents[6]
    files = [Path(__file__), Path(bpu_rtl_dut.__file__),
             Path(__file__).parent.parent / "tests/test_abtb_functions.py",
             Path(__file__).parent.parent / "tools/check_abtb_scan_faults.py",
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
    visited = {}

    def visit(module):
        if module in visited:
            return
        path = BUILD_ROOT / "rtl" / f"{module}.sv"
        if not path.exists():
            return
        text = path.read_bytes()
        visited[module] = {"path": str(path), "sha256": hashlib.sha256(text).hexdigest()}
        for child in re.findall(rb"^  (\w+) \w+ \(", text, re.M):
            visit(child.decode())

    visit("AheadBtb")
    (directory / "source_binding.json").write_text(json.dumps({"source_sha256": hashes, "rtl_dependencies": visited}, indent=2) + "\n")


def check_completion(samples, cycles, starts):
    """Check the local completion contract on both sides of every clock edge."""
    assert len(samples) == len(cycles), "incomplete completion samples"
    assert [i for i, event in enumerate(cycles) if event.get("io_contextFlush", 0)] == list(starts)
    for tick, pair in enumerate(samples):
        pulse = cycles[tick].get("io_contextFlush", 0)
        for phase, sample in enumerate(pair):
            expected = int(bool(sample["io_sramResetDone"]) and not pulse)
            assert sample["io_resetDone"] == expected, f"resetDone formula at cycle {tick} phase {phase}"
    for start in starts:
        assert samples[start][0]["io_sramResetDone"] == 1, "T must start from ready SRAMs"
        for offset in range(66):
            assert cycles[start + offset].get("io_bpuFlushing") == 1
            for phase, sample in enumerate(samples[start + offset]):
                expected = int(offset >= (65 if phase == 0 else 64))
                assert sample["io_resetDone"] == expected, f"resetDone completion edge T+{offset} phase {phase}"
    return {"completion_formula_checked_samples": len(samples) * 2,
            "T_combinational_low_checked": True, "local_done_edge_checked": True}
