"""Evidence gates for RAS: reject stale/missing artifacts and static substitution."""
import hashlib
import json
from pathlib import Path

import pytest

from scripts.report_ras_function_proof import (
    proof_errors, snapshot_errors, snapshot_sources, source_errors,
)


def valid_proof(tmp_path):
    proof = {"point": "RAS-01", "status": "PASS", "verification": "RTL_DYNAMIC",
             "optimized_fields": {}, "artifact_sha256": {}}
    for key in ("stimulus", "samples", "interface"):
        path = tmp_path / key
        path.write_text(key)
        proof[key] = str(path)
        proof["artifact_sha256"][key] = hashlib.sha256(path.read_bytes()).hexdigest()
    return proof


def test_complete_point_evidence(tmp_path):
    assert proof_errors(valid_proof(tmp_path), "RAS-01") == []


@pytest.mark.parametrize("key,value", [("status", "FAIL"), ("verification", "SOURCE_STATIC"), ("point", "RAS-02")])
def test_junit_pass_does_not_override_invalid_point(tmp_path, key, value):
    proof = valid_proof(tmp_path)
    proof[key] = value
    assert proof_errors(proof, "RAS-01")


@pytest.mark.parametrize("key", ["stimulus", "samples", "interface"])
@pytest.mark.parametrize("mutation", ["delete", "change"])
def test_point_artifacts_must_exist_and_match_hash(tmp_path, key, mutation):
    proof = valid_proof(tmp_path)
    path = Path(proof[key])
    if mutation == "delete":
        path.unlink()
    else:
        path.write_text("stale or replaced")
    assert proof_errors(proof, "RAS-01")


def test_only_known_optimized_fields_may_use_source_evidence(tmp_path):
    proof = valid_proof(tmp_path)
    proof["optimized_fields"] = {"commitStack_0_retAddr_addr": "SOURCE_STATIC"}
    assert "unknown static field substitution" in proof_errors(proof, "RAS-01")


def test_missing_evidence_is_rejected():
    assert proof_errors(None, "RAS-01")
    assert source_errors(None)


@pytest.mark.parametrize("kind", ["source", "snapshot"])
def test_snapshots_bind_both_tested_sources_and_frozen_copy(tmp_path, kind):
    source = tmp_path / "source.py"
    source.write_text("original")
    records = snapshot_sources(tmp_path, [source])
    (tmp_path / "run_command.json").write_text(json.dumps({"sources": records}))
    assert snapshot_errors(tmp_path) == []
    Path(records[0][kind]).write_text("changed")
    assert snapshot_errors(tmp_path)


def test_source_evidence_cannot_claim_dynamic_equivalence():
    errors = source_errors({"status": "PASS", "verification": "RTL_DYNAMIC",
                            "dynamic_equivalence_claimed": True})
    assert "invalid source evidence classification" in errors


def test_missing_redirect_supplement_demotes_affected_function_points(tmp_path, monkeypatch):
    from scripts import report_ras_function_proof as reporter
    import xml.etree.ElementTree as ET

    monkeypatch.setattr(reporter, "WORKSPACE", tmp_path)
    requirements = tmp_path / "XiangShan-BPU/function-list/ras.md"
    requirements.parent.mkdir(parents=True)
    requirements.write_text("\n".join(f"| RAS-{n:02d} title | condition | result |" for n in range(1, 37)))
    directory = tmp_path / "run"
    (directory / "proof").mkdir(parents=True)
    (directory / "junit").mkdir()
    suite = ET.Element("testsuite")
    identifiers = {f"RAS-{n:02d}": f"test_ras_directed_flush[RAS-{n:02d}]" for n in range(1, 37)}
    identifiers.update({key: name for key, (name, _) in reporter.SUPPLEMENTARY.items()})
    for key, name in identifiers.items():
        ET.SubElement(suite, "testcase", classname="tests.test_ras_functions", name=name)
        proof = valid_proof(tmp_path)
        proof["point"] = key
        (directory / "proof" / f"{key}.proof.json").write_text(json.dumps(proof))
    (directory / "proof/redirect_action_1.proof.json").unlink()
    ET.ElementTree(suite).write(directory / "junit/ras.xml")
    assert reporter.report(directory) == 1
    result = json.loads((directory / "ras_proof.json").read_text())
    points = {point["point"]: point["status"] for point in result["points"]}
    assert points["RAS-25"] == points["RAS-35"] == "EVIDENCE_MISSING"
    assert points["RAS-01"] == "PASS"
    assert result["full_checklist_status"] == "INCOMPLETE"
