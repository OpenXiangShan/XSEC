"""uBTB flush functionality with HasBpuFlush fixed true; no on/off build comparison."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from .bpu_rtl_dut import ModuleDut, SOURCE_ROOT, WORKSPACE, module_ports
from scripts.build_ubtb_flush_verification import build

NAMED_T1 = ("actualTaken", "position", "target", "attribute_branchType", "attribute_rasAction",
            "hit", "hitIdx", "hitNotUseful", "hitPositionSame", "hitAttributeSame", "hitTargetSame")


class UbtbVerificationDut(ModuleDut):
    """Same production implementation, three functional paths with flush enabled.

    Stimulus helpers describe a fastTrain-shaped transaction. Normal-train builds
    map that transaction to the actual io.train inputs before ModuleDut records or
    drives anything. stageCtrl.t0_fire and branches(0).valid/mispredict are driven,
    so the production mispredictBranch selector is exercised;
    no absent fastTrain port is silently ignored on the normal-train DUT.
    """

    def __init__(self, directory: Path, configuration: str):
        assert configuration in {"fast", "normal", "carry"}, configuration
        self.configuration = configuration
        self.fast = configuration != "normal"
        self.carry = configuration == "carry"
        source = Path(os.getenv("TB_UBTB_SOURCE_ROOT", str(SOURCE_ROOT))).resolve()
        builds = Path(os.getenv("TB_UBTB_VERIFY_BUILD_ROOT", str(WORKSPACE / "build-ubtb-flush-verification")))
        root = build(source, builds / configuration, fast=self.fast, carry=self.carry)
        metadata = json.loads((root / "bpu_function_build.json").read_text())
        assert metadata["parameters"] == {
            "UseFastTrain": self.fast, "EnableTargetFix": self.carry, "HasBpuFlush": True,
        }, "The module functional suite requires the selected path with flush enabled"
        module = "MicroBtbFlushVerification"
        observations = {
            name.removeprefix("io_"): (width, name)
            for direction, width, name in module_ports(module, root)
            if direction == "output" and name.startswith("io_observe_")
        }
        # Observe existing underlying RegEnable/RegNext storage as well as the
        # actual named Wire exports. Missing names fail fixture construction.
        rtl = (root / "rtl" / f"{module}.sv").read_text()
        for pattern in (r"t1_fire_REG", r"t1_tag_r", r"t1_hitEntry_r_.*"):
            matches = re.findall(r"^\s*reg\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*;", rtl, re.M)
            found = [(hi, lo, name) for hi, lo, name in matches if re.fullmatch(pattern, name)]
            assert found, f"{configuration}: missing production storage {pattern}"
            observations.update({"observe_" + name: (int(hi) - int(lo) + 1 if hi else 1, name)
                                 for hi, lo, name in found})
        observations["observe_plru"] = (31, "replacer.state_reg")
        # Existing tests use these names for the valid part of each bundle.
        observations["observe_pred_touch"] = observations["observe_pred_touch_valid"]
        observations["observe_train_touch"] = observations["observe_train_touch_valid"]
        super().__init__(module, directory, observations, build_root=root)
        (directory / "ubtb_parameters.json").write_text((root / "bpu_function_build.json").read_text())

    def run(self, cycles):
        actual = []
        for cycle in cycles:
            event = dict(cycle)
            if not self.fast:
                # stageCtrl is deliberately asserted even for valid=0 bubbles,
                # so ordinary training tests exercise the valid gate too.
                if "io_fastTrain_valid" in event:
                    event["io_stageCtrl_t0_fire"] = 1
                    event["io_train_branches_0_valid"] = event.pop("io_fastTrain_valid")
                    event["io_train_branches_0_bits_mispredict"] = 1
                for key in list(event):
                    if key == "io_fastTrain_bits_startPc_addr":
                        event["io_train_startPcVec_dup_0_0_addr"] = event.pop(key)
                    elif key.startswith("io_fastTrain_bits_finalPrediction_"):
                        suffix = key.removeprefix("io_fastTrain_bits_finalPrediction_")
                        event["io_train_branches_0_bits_" + suffix] = event.pop(key)
            actual.append(event)
        return super().run(actual)


def entries(sample):
    result = {name: value for name, value in sample.items() if name.startswith("observe_entries_")}
    assert result, "Missing entry observations must not count as empty"
    return result


def named_t1(sample):
    names = ["observe_t1_" + name for name in NAMED_T1]
    names += [name for name in sample if name.startswith("observe_t1_targetCarry_")]
    return {name: sample[name] for name in names}


def assert_empty(sample):
    assert not any(entries(sample).values()), {k: v for k, v in entries(sample).items() if v}


def assert_named_zero(sample):
    nonzero = {name: value for name, value in named_t1(sample).items() if value}
    assert not nonzero, nonzero


def assert_blocked(sample):
    for name in ("t0_fire", "t1_fire", "pred_touch", "train_touch", "t0_hitT1Update"):
        assert sample["observe_" + name] == 0, name
    assert sample["observe_trainReady"] == sample["observe_sramResetDone"] == 1


def assert_flush_edge(before, after):
    assert before["io_resetDone"] == 0
    assert_blocked(before)
    assert before["observe_t1_tag"] == 0
    assert not any(value for name, value in before.items() if name.startswith("observe_t1_hitEntry_")
                   and not name.startswith("observe_t1_hitEntry_r_"))
    assert_empty(after)
    assert_named_zero(after)
    assert after["observe_s1_hitOH"] == after["observe_plru"] == 0
    assert after["io_prediction_valid"] == 0


def assert_window(before, after, *, named=True):
    for sample in (before, after):
        assert_empty(sample)
        assert_blocked(sample)
        assert sample["io_resetDone"] == 1
        assert sample["observe_t1_fire_REG"] == 0
        assert sample["observe_plru"] == sample["observe_s1_hitOH"] == 0
        assert sample["io_prediction_valid"] == sample["io_prediction_bits_taken"] == 0
        if named:
            assert_named_zero(sample)


def record_entry_flush(dut, before, after):
    """Record sampled functionality without constraining generated RTL syntax.

    All fields are observed and zero after flush. A field already zero before
    flush is reported separately: that sample is not a nonzero clear witness.
    Reserved slot2 fields cannot be populated by legal training. The caller
    checks them across the trace and labels them as reachable zero invariants.
    """
    old, new = entries(before), entries(after)
    assert old.keys() == new.keys()
    assert_empty(after)
    report = {
        "scope": "module_flush_functionality",
        "parameters": {"HasBpuFlush": True, "UseFastTrain": dut.fast,
                       "EnableTargetFix": dut.carry},
        "fields": {name: {"before": old[name], "after": new[name],
                          "evidence": "nonzero_to_zero" if old[name] else "sampled_zero_to_zero"}
                   for name in sorted(old)},
        "reserved_slot2": "reachable zero values checked across the trace; no nonzero clear witness",
        "carry_nonzero_witnesses": "test_ubtb_11_carry_flush" if dut.carry else "not applicable",
    }
    (dut.directory / "entry_flush_evidence.json").write_text(json.dumps(report, indent=2) + "\n")
