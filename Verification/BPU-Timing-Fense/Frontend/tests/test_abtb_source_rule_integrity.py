"""Regression checks for rule loss; mutations below are synthetic source samples."""
from __future__ import annotations

import ast
from pathlib import Path
import re

import pytest

from env.bpu_abtb_source_rules import validate_source_check_keys


@pytest.mark.parametrize("point", ["ABTB-23", "ABTB-26", "ABTB-28"])
def test_abtb_duplicate_source_keys_are_rejected(point):
    # The second entry has different rules: evaluating this dict would lose one.
    text = f"SOURCE_CHECKS = {{\n    {point!r}: ['original'],\n    {point!r}: ['replacement'],\n}}\n"
    with pytest.raises(ValueError, match=rf"{point}: lines 2 and 3"):
        validate_source_check_keys(text, filename="duplicate_sample.py")


def test_abtb_distinct_source_keys_allow_shared_fields():
    # Reusing a field between function points is valid; only top-level keys matter.
    validate_source_check_keys(
        "# 'ABTB-23': comment is not a key\n"
        "OTHER = {'unused': 1, 'unused': 2}\n"
        "SOURCE_CHECKS = {'ABTB-23': [('clear', 'same_field')],\n"
        "                 'ABTB-26': [('clear', 'same_field')]}\n"
    )


@pytest.mark.parametrize("text", [
    "SOURCE_CHECKS = {'ABTB-23': [], **other}",
    "SOURCE_CHECKS = {point: []}",
    "SOURCE_CHECKS = {}; SOURCE_CHECKS = {}",
])
def test_abtb_source_key_validation_rejects_ambiguous_definitions(text):
    with pytest.raises(ValueError, match="SOURCE_CHECKS"):
        validate_source_check_keys(text)


@pytest.fixture(scope="module")
def abtb_source_rules():
    path = Path(__file__).with_name("test_abtb_functions.py")
    text = path.read_text(encoding="utf-8")
    validate_source_check_keys(text, filename=str(path))
    assignment = next(node for node in ast.parse(text).body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "SOURCE_CHECKS"
                              for target in node.targets))
    return ast.literal_eval(assignment.value)


@pytest.mark.parametrize("field", ["s1_setIdx", "s2_setIdx", "s3_setIdx"])
def test_abtb_23_rejects_missing_index_clear(abtb_source_rules, monkeypatch, field):
    from env import bpu_source_contracts as contracts

    rules = abtb_source_rules["ABTB-23"]
    contracts.check_rules(rules)
    # Keep the assignment executable, but make the flush value incorrect.
    mutated, count = re.subn(rf"\b{field}\s*:=\s*0\.U", f"{field} := 1.U",
                            contracts.bpu_source("abtb/AheadBtb.scala"))
    assert count == 1, "synthetic mutation must change exactly one clear assignment"
    monkeypatch.setattr(contracts, "bpu_source", lambda relative: mutated)
    with pytest.raises(AssertionError, match=rf"{field} not cleared"):
        contracts.check_rules(rules)


def test_abtb_26_rejects_lost_override_mux(abtb_source_rules, monkeypatch):
    from env import bpu_source_contracts as contracts

    rules = abtb_source_rules["ABTB-26"]
    contracts.check_rules(rules)
    mutated, count = re.subn(r"Mux\(overrideValid,\s*s3_entries,\s*s1_entries\)",
                            "Mux(overrideValid, s1_entries, s3_entries)",
                            contracts.bpu_source("abtb/AheadBtb.scala"))
    assert count == 1, "synthetic mutation must change exactly the override Mux"
    monkeypatch.setattr(contracts, "bpu_source", lambda relative: mutated)
    # This was the surviving rule before the fix: it cannot catch the wrong Mux.
    contracts.check_rules([rule for rule in rules if rule[0] == "clear"])
    with pytest.raises(AssertionError, match="required executable Chisel expression absent"):
        contracts.check_rules(rules)


@pytest.mark.parametrize("stage", ["t0", "t1", "t2"])
def test_abtb_28_rejects_missing_training_flush_gate(abtb_source_rules, monkeypatch, stage):
    from env import bpu_source_contracts as contracts

    rules = abtb_source_rules["ABTB-28"]
    contracts.check_rules(rules)
    mutated, count = re.subn(
        rf"(?m)^(\s*private val {stage}_fire\s*=.+) && \(if \(HasBpuFlush\) !bpuFlushing else true\.B\)$",
        r"\1", contracts.bpu_source("abtb/AheadBtb.scala"),
    )
    assert count == 1, "synthetic mutation must remove exactly one training flush gate"
    monkeypatch.setattr(contracts, "bpu_source", lambda relative: mutated)
    with pytest.raises(AssertionError, match=rf"private val {stage}_fire"):
        contracts.check_rules(rules)


@pytest.mark.parametrize("field", ["s2_jumpValidVec", "s2_conditionValidVec"])
@pytest.mark.parametrize("fault", ["remove", "override"])
def test_abtb_predctrl_clear_rejects_wrong_flush_scope(field, fault):
    from env.bpu_abtb_source_rules import require_predctrl_clear
    from env.bpu_source_contracts import bpu_source
    text = bpu_source("abtb/AheadBtb.scala")
    require_predctrl_clear(text)
    # A normal flush/reset clear elsewhere remains, so a global grep would pass.
    pattern = re.escape(field) + r"\s*:=\s*VecInit.fill\(NumAheadBtbPredictionEntries\)\(false.B\)"
    matches = list(re.finditer(pattern, text))
    assert len(matches) >= 2
    target = matches[-1]
    if fault == "remove":
        text = text[:target.start()] + text[target.end():]
    else:
        text += f"\n{field} := VecInit.fill(NumAheadBtbPredictionEntries)(true.B)\n"
    with pytest.raises(AssertionError, match=field):
        require_predctrl_clear(text)


def test_abtb_v3_design_inputs_exist():
    from env.bpu_abtb_source_rules import design_inputs
    paths = design_inputs()
    assert len(set(paths)) == 4 and all(path.is_file() for path in paths)
