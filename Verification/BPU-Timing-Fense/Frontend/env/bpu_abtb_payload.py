"""ABTB pipeline/training flush evidence tied to generated physical fields."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, instance_modules, module_ports


PREDICTION_ROOTS = (
    "s1_setIdx", "s1_bankIdx", "s1_bankMask",
    "s2_setIdx", "s2_bankIdx", "s2_bankMask", "s2_entries", "s2_hitMask",
    "s2_startPc", "s2_ctrResult", "s2_strongBias", "s2_jumpValidVec", "s2_conditionValidVec",
    "s3_setIdx", "s3_bankIdx", "s3_bankMask", "s3_entries", "s3_startPc", "s3_ctrResult", "s3_strongBias",
)
TRAINING_ROOTS = ("t1_train", "t2_victimWayIdx", "t2_setIdx", "t2_bankMask", "t2_hitMaskOH",
                  "t2_needWriteNewEntry", "t2_needCorrectTarget", "t2_writeEntry")
OPTIMIZED_ROOTS = {"s2_bankIdx", "s3_bankIdx", "s3_startPc", "s2_strongBias", "s3_strongBias"}


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _members(root, declarations):
    return {name: width for name, width in declarations.items() if name == root or name.startswith(root + "_")}


def payload_observations():
    from .bpu_source_contracts import bpu_source, require_clear_fields
    rtl = (BUILD_ROOT / "rtl/AheadBtb.sv").read_text()
    registers = {name: int(high) - int(low) + 1 if high else 1
                 for high, low, name in re.findall(r"^\s*reg\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*;", rtl, re.M)}
    declarations = {name: int(high) - int(low) + 1 if high else 1
                    for high, low, name in re.findall(r"^\s*(?:reg|wire)\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*[;=]", rtl, re.M)}
    vectors = {"s2_jumpValidVec", "s2_conditionValidVec"}
    require_clear_fields("abtb/AheadBtb.scala", tuple(r for r in PREDICTION_ROOTS + TRAINING_ROOTS if r not in vectors))
    source = bpu_source("abtb/AheadBtb.scala")
    bodies = []
    for block in re.finditer(r"when\s*\(contextFlush\)\s*\{", source):
        begin, end, depth = block.end(), block.end(), 1
        while depth:
            depth += (source[end] == "{") - (source[end] == "}")
            end += 1
        bodies.append(source[begin:end - 1])
    for vector in vectors:
        assert any(re.search(vector + r"\s*:=\s*VecInit.fill\([^)]*\)\(false.B\)", b) for b in bodies), vector
    candidates = [BUILD_ROOT / 'rtl' / name for name in ('FrontendTop.fir', 'XSTop.fir')]
    fir_path = next((path for path in candidates if path.is_file()), None)
    assert fir_path is not None, f'No generated FIRRTL in selected RTL build: {candidates}'
    # Full-core XSTop.fir may exceed 1 GB. Retain just the actual module;
    # never substitute FIRRTL from another RTL generation.
    module_lines = []
    with fir_path.open() as stream:
        for line in stream:
            if re.match(r'^  (?:public )?module AheadBtb\s*:', line):
                module_lines.append(line)
            elif module_lines:
                if re.match(r'^  (?:public )?(?:module|extmodule) ', line):
                    break
                module_lines.append(line)
    assert module_lines, 'no AheadBtb in selected generated FIRRTL'
    module_fir = ''.join(module_lines)
    fir_flush_bodies = re.findall(r"^    when io.contextFlush :[^\n]*\n((?:^      [^\n]*\n|^\n)*)", module_fir, re.M)
    assert fir_flush_bodies, "FIRRTL has no contextFlush body"
    inventory = {}
    obs = {}
    for root in PREDICTION_ROOTS + TRAINING_ROOTS:
        members = _members(root, registers)
        if members:
            inventory[root] = {"status": "DYNAMIC", "fields": members}
            obs.update({"observe_" + name: (width, name) for name, width in members.items()})
        else:
            # Never replace a missing physical register with a fabricated zero
            # or a logical alias and then claim a dynamic state check.
            assert root in OPTIMIZED_ROOTS, f"required physical register group missing: {root}"
            assert re.search(r"\breg(?:reset)? " + re.escape(root) + r"\s*:", module_fir)
            clear_lines = [line.strip() for body in fir_flush_bodies for line in body.splitlines()
                           if re.search(r"connect " + re.escape(root) + r"(?:[.\[]|,)", line)]
            assert clear_lines and all(re.search(r", UInt<\d+>\(0h0\)", line) for line in clear_lines), root
            inventory[root] = {"status": "OPTIMIZED_OUT_SOURCE_AND_FIR_CHECKED", "fields": {},
                               "FIRRTL_contextFlush_assignments": clear_lines,
                               "note": "No physical register in selected final RTL; not dynamically sampled"}
    # Every generated leaf of entries/t1_train/t2_writeEntry is included, including
    # targetCarry subfields when EnableTargetFix actually elaborates them.
    bank_kind, = instance_modules("AheadBtb", r"banks_[0-3]")
    carry_ports = {name: width for direction, width, name in module_ports(bank_kind)
                   if direction == "input" and "io_writeReq_bits_entry_targetCarry" in name}
    carry_fields = {name: width for name, width in registers.items()
                    if "targetCarry" in name and (name.startswith("s2_entries_") or name.startswith("s3_entries_") or name.startswith("t2_writeEntry_"))}
    assert bool(carry_ports) == bool(carry_fields), "carry interface/state configuration mismatch"
    assert set(carry_fields) <= {name for item in inventory.values() for name in item["fields"]}
    # Independent generated interface inventory catches a new/forgotten entry leaf.
    entry_suffixes = [name.removeprefix("io_writeReq_bits_entry_") for direction, _, name in module_ports(bank_kind)
                      if direction == "input" and name.startswith("io_writeReq_bits_entry_")]
    for stage in ("s2", "s3"):
        for way in range(4):
            for suffix in entry_suffixes:
                assert f"{stage}_entries_{way}_{suffix}" in registers, f"missing {stage} entry leaf {suffix}"
    for suffix in entry_suffixes:
        assert f"t2_writeEntry_{suffix}" in registers, f"missing T2 entry leaf {suffix}"
    for name in ("s0_setIdx", "s0_bankMask", "s0_fire", "s1_fire", "s2_fire", "s1_valid", "s2_valid", "t0_fire", "t1_fire", "t2_fire"):
        assert name in declarations, name
        obs["observe_" + name] = (declarations[name], name)
    for name, width in declarations.items():
        if re.fullmatch(r"s1_realEntries_[0-3]_(?:valid|tag)", name):
            obs["observe_" + name] = (width, name)
    obs["observe_contextFlush"] = (1, "io_contextFlush")
    obs["observe_bpuFlushing"] = (1, "io_bpuFlushing")
    for bank in range(4):
        obs[f"observe_bank{bank}_writeResp"] = (1, f"banks_{bank}.io_writeResp_valid")
        obs[f"observe_bank{bank}_writeSetIdx"] = (6, f"banks_{bank}.io_writeResp_bits_setIdx")
        obs[f"observe_bank{bank}_writeWayIdx"] = (2, f"banks_{bank}.io_writeResp_bits_wayIdx")
    training_input_leaves = {}
    for direction, width, name in module_ports("AheadBtb"):
        if direction == "input" and name.startswith("io_fastTrain_bits_"):
            state = "t1_train_" + name.removeprefix("io_fastTrain_bits_")
            if state in registers:
                assert state in inventory["t1_train"]["fields"]
                training_input_leaves[state] = {"width": width, "status": "DYNAMIC"}
            else:
                # abtbMeta.valid only authorizes T0; the whole t1_train source
                # Bundle is cleared, but its unused valid leaf is eliminated.
                assert state == "t1_train_abtbMeta_valid", f"unaccounted training leaf: {state}"
                assert "abtbMeta" in module_fir and "valid : UInt<1>" in module_fir
                training_input_leaves[state] = {"width": width, "status": "OPTIMIZED_OUT_SOURCE_BUNDLE_CLEAR_CHECKED"}
    groups = {"prediction": [name for root in PREDICTION_ROOTS for name in inventory[root]["fields"]],
              "training": [name for root in TRAINING_ROOTS for name in inventory[root]["fields"]]}
    target_slice = re.search(r"t2_writeEntry_targetLowerBits\s*<=\s*t1_train_finalPrediction_target_addr\[(\d+):(\d+)\]", rtl)
    assert target_slice, "unsupported targetLowerBits generation; do not guess metadata encoding"
    config = {"inventory": inventory, "groups": groups,
              "target_lower_bit_range": [int(target_slice[1]), int(target_slice[2])],
              "training_input_leaf_inventory": training_input_leaves,
              "target_carry_present": bool(carry_ports), "carry_fields": carry_fields,
              "carry_status": "DYNAMIC_FIELDS_INCLUDED" if carry_ports else "NOT_APPLICABLE_NOT_GENERATED",
              "firrtl_path": str(fir_path), "firrtl_sha256": _file_sha256(fir_path)}
    return obs, config


def _get(sample, name):
    return sample["observe_" + name]


def check_payload(samples, cycles, t, point, variant, config, control):
    before, after = samples[t]
    assert before["observe_contextFlush"] == 1 and before["observe_bpuFlushing"] == 1
    groups = config["groups"]
    fields = groups["training"] if point == "ABTB-30" else groups["prediction"]
    residual = {name: _get(after, name) for name in fields if _get(after, name)}
    assert not residual, f"{point}/{variant}: T-edge uncleared fields {residual}"
    pre_nonzero = {name: _get(before, name) for name in fields if _get(before, name)}
    assert pre_nonzero, f"{point}: no prestate"
    conditions = {}
    ctrl_pre, ctrl_post = control
    for name in fields:
        assert _get(before, name) == _get(ctrl_pre, name), f"{point}: control prestate differs: {name}"
    assert ctrl_pre["observe_contextFlush"] == 0 and ctrl_pre["observe_bpuFlushing"] == 0
    if point in {"ABTB-22", "ABTB-23", "ABTB-24"}:
        hits = [w for w in range(4) if _get(before, f"s2_hitMask_{w}")]
        assert before["observe_s2_valid"] == 1 and hits, f"{point}: no live old S2 hit"
        for w in hits:
            assert _get(before, f"s2_entries_{w}_valid") == 1
            assert _get(before, f"s2_entries_{w}_tag") == (_get(before, "s2_startPc_addr") & 0xFFFFFF)
        jump = [w for w in range(4) if _get(before, f"s2_jumpValidVec_{w}")]
        conditional = [w for w in range(4) if _get(before, f"s2_conditionValidVec_{w}")]
        for w in range(4):
            assert before[f"io_predCtrl_jumpValidVec_{w}"] == _get(before, f"s2_jumpValidVec_{w}")
            assert before[f"io_predCtrl_conditionValidVec_{w}"] == _get(before, f"s2_conditionValidVec_{w}")
            assert after[f"io_predCtrl_jumpValidVec_{w}"] == after[f"io_predCtrl_conditionValidVec_{w}"] == 0
        if point in {"ABTB-22", "ABTB-23"}:
            assert jump and conditional, f"{point}: both predCtrl classes must be seeded"
            assert before["observe_s1_valid"] == 1
            assert _get(before, "s1_bankMask") != 0 and _get(before, "s1_setIdx") != 0
            assert any(_get(ctrl_pre, f"s1_realEntries_{w}_valid") for w in range(4)), f"{point}: normal S1 data not present"
            if point == "ABTB-22":
                assert _get(before, "s3_bankMask") != 0
                assert any(_get(before, f"s3_entries_{w}_valid") for w in range(4)), "ABTB-22: S3 empty"
        fires = {name: before["observe_" + name] for name in ("s0_fire", "s1_fire", "s2_fire")}
        if point == "ABTB-23":
            assert all(fires.values()), "ABTB-23: all three fires must be active BEFORE T edge"
            destinations = [name for name in groups["prediction"] if name.startswith("s3_")]
            assert any(_get(ctrl_post, name) != _get(ctrl_pre, name) for name in destinations), "ABTB-23: control S3 did not actually change"
            for name in destinations:
                source_name = "s2_" + name[3:]
                assert _get(ctrl_post, name) == _get(ctrl_pre, source_name), f"ABTB-23: normal S2-to-S3 copy not observed: {name}"
        if point == "ABTB-24":
            assert not any(fires.values()), "ABTB-24: pipeline not stalled on T"
            required = jump if variant == "jump" else conditional
            assert required, f"ABTB-24/{variant}: old predCtrl vector was not nonzero"
            assert t > 0
            prev = samples[t - 1][0]
            assert prev["observe_s2_valid"] == 1
            for name in groups["prediction"]:
                if name.startswith(("s2_entries_", "s2_hitMask_", "s2_jumpValidVec_", "s2_conditionValidVec_")):
                    assert _get(prev, name) == _get(before, name), f"ABTB-24: old S2 did not hold: {name}"
            for name in fields:
                assert _get(ctrl_post, name) == _get(ctrl_pre, name), f"ABTB-24: normal stalled state not held: {name}"
        conditions.update(hit_ways=hits, jump_vector_ways=jump, conditional_vector_ways=conditional, T_pre_fires=fires)
    else:
        assert point == "ABTB-30"
        assert _get(before, "t1_train_startPc_addr") and _get(before, "t1_train_abtbMeta_bankMask")
        assert _get(before, "t2_writeEntry_valid") == 1 and _get(before, "t2_bankMask") != 0
        assert _get(before, "t2_setIdx") != 0
        flag = "t2_needWriteNewEntry" if variant == "allocate" else "t2_needCorrectTarget"
        other = "t2_needCorrectTarget" if variant == "allocate" else "t2_needWriteNewEntry"
        assert _get(before, flag) == 1 and _get(before, other) == 0, f"ABTB-30/{variant}: expected old T2 transaction not present"
        if variant == "correct":
            assert any(_get(before, f"t2_hitMaskOH_{w}") for w in range(4))
        assert any(_get(before, f"t2_victimWayIdx_{b}") for b in range(4)), "ABTB-30: old T2 victim indices never nonzero"
        assert any(name.startswith("t1_train_abtbMeta_entries_") for name in pre_nonzero), "ABTB-30: metadata not seeded"
        assert _get(before, "t1_train_startPc_addr") != 0
        assert ctrl_pre["observe_t1_fire"] == ctrl_pre["observe_t2_fire"] == 1, "ABTB-30: control T1/T2 not both live"
        assert all(samples[tick][0]["observe_t0_fire"] == 1 for tick in (t - 2, t - 1)), "ABTB-30: missing back-to-back accepted training"
        assert _get(ctrl_post, "t2_writeEntry_valid") == 1, "ABTB-30: control does not sample a new payload"
        conditions.update(old_T2_kind=variant, active_write_flag=flag, mutually_exclusive_flags_respected=True)
    # Only T-edge payload clear is mandatory. T2's unconditional RegNext may
    # legally repopulate entry.valid later; do not require permanent payload zero.
    if point == "ABTB-30":
        assert _get(samples[t + 2][1], "t2_writeEntry_valid") == 1
        assert samples[t + 2][1]["observe_t2_fire"] == 0
    return {"status": "PASS", "point": point, "variant": variant, "flush_cycle": t,
            "checked_fields": fields, "checked_field_count": len(fields),
            "pre_nonzero_fields": pre_nonzero, "conditions": conditions,
            "carry_status": config["carry_status"],
            "optimized_groups": [name for name, item in config["inventory"].items() if item["status"] != "DYNAMIC"],
            "control_uses_same_prestate": True, "T_edge_all_applicable_fields_clear": True}


def snapshot_payload_sources(directory: Path, config):
    from . import bpu_rtl_dut
    files = [Path(__file__), Path(bpu_rtl_dut.__file__),
             Path(__file__).parent / "bpu_source_contracts.py",
             Path(__file__).parent.parent / "tests/test_abtb_functions.py",
             Path(__file__).parent.parent / "tools/check_abtb_payload_faults.py",
             Path(__file__).resolve().parents[6] / "XiangShan-BPU/function-list/abtb.md",
             SOURCE_ROOT / "src/main/scala/xiangshan/frontend/bpu/abtb/AheadBtb.scala"]
    target = directory / "source_snapshot"; target.mkdir(parents=True, exist_ok=True)
    from .bpu_abtb_source_rules import design_inputs
    files += [Path(__file__).parent / "bpu_abtb_source_rules.py", *design_inputs()]
    hashes = {}
    for path in files:
        content = path.read_bytes(); (target / path.name).write_bytes(content)
        hashes[str(path)] = hashlib.sha256(content).hexdigest()
    rtl = BUILD_ROOT / "rtl/AheadBtb.sv"
    (directory / "source_binding.json").write_text(json.dumps({"source_sha256": hashes,
        "rtl_path": str(rtl), "rtl_sha256": hashlib.sha256(rtl.read_bytes()).hexdigest(), "config": config}, indent=2) + "\n")
