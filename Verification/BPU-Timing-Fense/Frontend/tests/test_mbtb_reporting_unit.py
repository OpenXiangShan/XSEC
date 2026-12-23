"""Prevent source-only/partial mBTB runs from becoming full acceptance claims."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture(scope='module')
def reporter():
    path = Path(__file__).resolve().parents[1] / 'tools/generate_mbtb_coverage_report.py'
    spec = importlib.util.spec_from_file_location('mbtb_reporter', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_source_only_run_does_not_accept_dynamic_point(reporter):
    cases = [{'status': 'passed', 'props': {'coverage_kind': 'source'}}]
    assert reporter.point_result('MBTB-01', cases)[0] == 'INCOMPLETE'


def test_skipped_required_variant_prevents_complete_point(reporter):
    cases = [{'status': 'passed', 'props': {'coverage_kind': 'dut'}},
             {'status': 'skipped', 'props': {'coverage_kind': 'dut'}}]
    assert reporter.point_result('MBTB-37', cases)[0] == 'PARTIAL'


def test_old_junit_preserves_new_v3_evidence_gaps(reporter, tmp_path):
    # A historical source-only run must render against the current document,
    # including handshake MBTB-40; disabled configuration is outside this scope.
    (tmp_path / 'junit').mkdir()
    (tmp_path / 'junit/mbtb.xml').write_text('''<testsuite><testcase name="source">
      <properties><property name="function_points" value="MBTB-22"/>
      <property name="coverage_kind" value="source"/></properties></testcase></testsuite>''')
    output = reporter.generate(tmp_path, reporter.DEFAULT_DOC, tmp_path / 'report.html')
    data = json.loads(output.with_suffix('.json').read_text())
    assert data['status'] == 'INCOMPLETE'
    assert data['points']['MBTB-22']['status'] == 'INCOMPLETE'
    for point in ('MBTB-40',):
        assert data['points'][point]['status'] == 'NOT_RUN'
    assert len(data['points']) == 40
