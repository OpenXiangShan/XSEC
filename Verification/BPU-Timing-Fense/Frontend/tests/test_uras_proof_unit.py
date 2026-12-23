"""Evidence acceptance must reject pre-isolation and stale design claims."""
import importlib.util
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest


@pytest.mark.parametrize("invalid", [None, "old_contract", "changed_design", "skipped"])
def test_uras_proof_binds_current_contract_and_junit(tmp_path, monkeypatch, invalid):
    script = Path(__file__).parents[1] / "scripts/report_uras_function_proof.py"
    spec = importlib.util.spec_from_file_location("uras_report_under_test", script)
    reporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reporter)
    monkeypatch.setattr(reporter, "WORKSPACE", tmp_path)
    for path in reporter.design_documents():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("| URAS-37 Controls | event | expected |\n")
    hashes = {str(path): reporter.sha256(path) for path in reporter.design_documents()}
    run = tmp_path / "run"
    (run / "proof/cases").mkdir(parents=True)
    (run / "junit").mkdir()
    trace = run / "trace"
    trace.mkdir()
    for name in ("stimulus_0001.json", "samples_0001.jsonl", "interface.json"):
        (trace / name).write_text("{}\n")
    name = "test_uras_controls_run_on_neutral_data[URAS-37]"
    suite = ET.Element("testsuite")
    case = ET.SubElement(suite, "testcase", classname="XiangShan.src.test.python.Frontend.tests.test_uras_functions", name=name)
    if invalid == "skipped":
        ET.SubElement(case, "skipped")
    ET.ElementTree(suite).write(run / "junit/uras.xml")
    record = {"testcase": "tests/test_uras_functions.py::" + name,
              "point": "URAS-37", "method": "RTL_DYNAMIC", "passed": True,
              "contract": reporter.CONTRACT if invalid != "old_contract" else "pre-isolation",
              "design_sha256": hashes,
              "runs": [{"kind": "batch", "directory": str(trace), "prefix": "0001"}]}
    (run / "proof/cases/case.json").write_text(json.dumps(record))
    if invalid == "changed_design":
        reporter.design_documents()[1].write_text("changed requirement\n")
    assert reporter.report(run) == 1  # full suite was intentionally not provided
    result = json.loads((run / "uras_proof.json").read_text())
    assert result["points"][0]["status"] == ("PASS" if invalid is None else "INCOMPLETE")
    assert result["status"] == "INCOMPLETE"
