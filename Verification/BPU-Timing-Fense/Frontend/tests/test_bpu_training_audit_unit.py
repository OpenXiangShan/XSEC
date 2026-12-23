"""Regression tests for evidence acceptance, independent of DUT simulation."""
import importlib.util
import json
from pathlib import Path

import pytest


def _auditor():
    script = Path(__file__).resolve().parents[1] / "scripts/audit_bpu_training_drain.py"
    spec = importlib.util.spec_from_file_location("training_audit", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.audit


def _fixture(tmp_path):
    out = tmp_path / "funcov"
    out.mkdir()
    for mask in (0x19, 0x1B, 0x119, 0x3FF):
        rows = []
        for cycle in range(290):
            row = dict(cycle=cycle, state=1 if cycle == 0 else 2 if cycle < 257 else 0,
                       context_flush=int(cycle == 0), flushing=int(cycle < 257),
                       train_valid=int(cycle < 3 or cycle == 260), train_ready=int(cycle != 1),
                       meta_write=0, prediction_override=0, prediction_flag=0, prediction_value=0,
                       cache_valid=int(cycle < 3 or cycle == 260), stall_count=int(cycle == 1),
                       cache_ftq_flag=0, cache_ftq_value=1 if cycle < 3 else 10,
                       rq_valid=int(cycle < 3), rq_ready=1, rq_enq_flag=0, rq_enq_value=2,
                       rq_deq_flag=0, rq_deq_value=0 if cycle < 3 else 2,
                       rq_ftq_flag=0, rq_ftq_value=1,
                       tage_ready=int(cycle != 1), sc_ready=int(cycle != 1),
                       tage_t0=0, tage_t1=0, tage_t2=0, tage_t3=0,
                       sc_t0=0, sc_t1=0, sc_write=0, ubtb_t0=0)
            for index in range(16):
                row.update({f"rq_mem_{index}_valid":int(index == 0 and cycle < 2),
                            f"rq_mem_{index}_flag":0, f"rq_mem_{index}_value":1,
                            f"rq_mem_{index}_flushed":0})
            for lane in range(3):
                row.update({f"backend_{lane}_valid":int(lane == 0 and cycle == 1),
                            f"backend_{lane}_flag":0, f"backend_{lane}_value":1})
            rows.append(row)
        data = {"bpu_flush_semantic_evidence":{
            "transactions":[{"start_cycle":0,"end_cycle":259,"expected_mask":mask}],
            "training_drain":{"trace":rows,"missing":[]}}}
        (out / f"test_bpu_mask_{mask}.funcov.json").write_text(json.dumps(data))
    return tmp_path


def test_drain_audit_accepts_observed_pressure_and_retired_old_tags(tmp_path):
    result = _auditor()(_fixture(tmp_path))
    assert result["status"] == "PASS", result
    assert result["metrics"]["sc_conflicts_in_window"] == 4


@pytest.mark.parametrize("violation", ["old_train", "selected_update", "early_release"])
def test_drain_audit_rejects_actual_protocol_violations(tmp_path, violation):
    run = _fixture(tmp_path)
    path = next((run / "funcov").glob("test_bpu_*.json"))
    data = json.loads(path.read_text())
    rows = data["bpu_flush_semantic_evidence"]["training_drain"]["trace"]
    if violation == "old_train":
        rows[260]["cache_ftq_value"] = 1
    elif violation == "selected_update":
        rows[2]["ubtb_t0"] = 1
        # Ensure the exercised case selects uBTB.
        data["bpu_flush_semantic_evidence"]["transactions"][0]["expected_mask"] = 0x1B
    else:
        rows[256]["flushing"] = 0
    path.write_text(json.dumps(data))
    result = _auditor()(run)
    assert result["status"] == "FAIL"
    assert result["violations"]


def test_drain_audit_does_not_accept_missing_conflict_coverage(tmp_path):
    run = _fixture(tmp_path)
    for path in (run / "funcov").glob("test_bpu_*.json"):
        data = json.loads(path.read_text())
        for row in data["bpu_flush_semantic_evidence"]["training_drain"]["trace"]:
            row["sc_ready"] = 1
        path.write_text(json.dumps(data))
    result = _auditor()(run)
    assert result["status"] == "UNCOVERED"
    assert not result["violations"]


def test_drain_audit_distinguishes_reused_ftq_pointer_generation(tmp_path):
    run = _fixture(tmp_path)
    path = next((run / "funcov").glob("test_bpu_*.json"))
    data = json.loads(path.read_text())
    rows = data["bpu_flush_semantic_evidence"]["training_drain"]["trace"]
    rows[250].update(meta_write=1, prediction_override=0, prediction_flag=0, prediction_value=1)
    rows[260]["cache_ftq_value"] = 1
    path.write_text(json.dumps(data))
    result = _auditor()(run)
    assert result["status"] == "PASS", result


def test_drain_audit_retains_old_cache_generation_across_metadata_rewrite(tmp_path):
    run = _fixture(tmp_path)
    path = next((run / "funcov").glob("test_bpu_*.json"))
    data = json.loads(path.read_text())
    rows = data["bpu_flush_semantic_evidence"]["training_drain"]["trace"]
    for row in rows[2:261]:
        row.update(cache_valid=1, train_valid=1, train_ready=0, cache_ftq_value=1)
    rows[250].update(meta_write=1, prediction_override=0, prediction_flag=0, prediction_value=1)
    rows[260]["train_ready"] = 1
    path.write_text(json.dumps(data))
    result = _auditor()(run)
    assert result["status"] == "FAIL"
    assert any(v["reason"] == "old train accepted after release" for v in result["violations"])


def test_drain_audit_requires_generation_observation(tmp_path):
    run = _fixture(tmp_path)
    for path in (run / "funcov").glob("test_bpu_*.json"):
        data = json.loads(path.read_text())
        for row in data["bpu_flush_semantic_evidence"]["training_drain"]["trace"]:
            row.pop("meta_write")
        path.write_text(json.dumps(data))
    result = _auditor()(run)
    assert result["status"] == "UNCOVERED"
    assert any(g["reason"] == "FTQ generation metadata unavailable" for g in result["gaps"])


@pytest.mark.parametrize("wire_valid", [False, True])
def test_drain_audit_qualifies_delayed_old_reply_with_real_input(wire_valid, tmp_path):
    run = _fixture(tmp_path)
    for path in (run / "funcov").glob("test_bpu_*.json"):
        data = json.loads(path.read_text())
        evidence = data["bpu_flush_semantic_evidence"]
        for row in evidence["training_drain"]["trace"]:
            row["backend_0_valid"] = 0
        # This packet's captured source predates the trigger; its generation
        # differs from the current metadata index, so pointer equality alone
        # cannot establish provenance.
        evidence["control_events"] = [
            {"type":"delayed_resolve_source","cycle":0,"flag":0,"value":2,"epoch":4},
            {"type":"delayed_resolve_delivery","cycle":1,"origin_cycle":0,"flag":0,"value":2,"epoch":4},
        ]
        evidence["training_drain"]["trace"][1].update(backend_0_valid=int(wire_valid),backend_0_value=2)
        path.write_text(json.dumps(data))
    result = _auditor()(run)
    assert result["status"] == ("PASS" if wire_valid else "UNCOVERED"), result
