# coding=utf-8
import os
import sys
import uuid

import pytest

_PARENT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
from frontend_sim import install_path
install_path()

pytest_plugins = [
    'Frontend_api',
    'Frontend_env',
]


def pytest_runtest_setup(item):
    from env.module_run_evidence import set_current_test
    set_current_test(item.nodeid)


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    # A module/session proof fixture may run its simulation once and return the
    # saved observations to several tests. Bind those users to this exact
    # fixture instance rather than borrowing any same-module simulation.
    from env import module_run_evidence
    previous = module_run_evidence._CURRENT_FIXTURE
    token = uuid.uuid4().hex
    module_run_evidence._CURRENT_FIXTURE = token
    try:
        yield
    finally:
        module_run_evidence._CURRENT_FIXTURE = previous
        fixturedef._module_evidence_fixture_id = token


def pytest_configure(config):
    config._tage_run_id = uuid.uuid4().hex
    config._frontend_outcomes = []
    config.addinivalue_line('markers', 'function_points(*ids): documented function-point association')
    config.addinivalue_line(
        "markers",
        "rtl_implementation_blocked(reason): predictor refresh RTL is incomplete and cannot run the full-Frontend white-box contract",
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        item.rep_call = report
    if report.when == "call" or (report.when == "setup" and not report.passed) or (report.when == "teardown" and report.failed):
        properties = dict(item.user_properties)
        params = getattr(getattr(item, "callspec", None), "params", {})
        points = properties.get("function_points", "").split(",")
        if not any(points):
            raw = ([point for point, _ in params['cases']] if 'cases' in params
                   else params.get("points", [params.get("point", "")]))
            points = list(raw) if isinstance(raw, (list, tuple)) else [str(raw)]
        from env.module_run_evidence import run_root, write_json
        campaign_root = run_root()
        if campaign_root is not None and os.getenv('TB_MODULE_PLAN_ONLY') != '1':
            import hashlib
            key = hashlib.sha256((item.nodeid + report.when).encode()).hexdigest()
            write_json(campaign_root / 'proof/outcomes' / (key + '.json'), {
                'testcase': item.nodeid, 'phase': report.when,
                'outcome': 'error' if report.when != 'call' and report.failed else report.outcome,
                'points': [str(p) for p in points if p],
                'properties': properties,
                'fixture_ids': [getattr(fixture, '_module_evidence_fixture_id', None)
                                for fixture in item._request._fixture_defs.values()
                                if getattr(fixture, '_module_evidence_fixture_id', None)],
            })
        item.config._frontend_outcomes.append({
            "testcase": item.nodeid, "phase": report.when,
            "outcome": "error" if report.when != "call" and report.failed else report.outcome,
            "points": [str(p) for p in points if p],
            "reason": str(report.longrepr) if not report.passed else None,
            "proof_campaign": properties.get('tage_proof_campaign'),
        })


def pytest_collection_modifyitems(config, items):
    from ucagent_delta.module_campaign import collect_items
    collect_items(config, items)
    from env.bpu_tage_proof import campaign_for_testcase
    for item in items:
        campaign = campaign_for_testcase(item.nodeid)
        if campaign:
            item.user_properties.append(('tage_proof_campaign', campaign))
        marker = item.get_closest_marker("rtl_implementation_blocked")
        if marker is None:
            continue
        predictor = str(getattr(item, "callspec", None).params.get("predictor", item.nodeid))
        item.user_properties.extend(
            [
                ("rtl_block_status", "RTL_IMPLEMENTATION_BLOCKED"),
                ("rtl_block_predictor", predictor),
                ("rtl_block_reason", str(marker.kwargs.get("reason", "RTL implementation is incomplete"))),
            ]
        )


@pytest.hookimpl(tryfirst=True)
def pytest_report_teststatus(report, config):
    properties = dict(getattr(report, "user_properties", []))
    status = properties.get("rtl_block_status")
    if report.when == "call" and status and not report.failed:
        return str(status).lower(), "B", str(status)
    return None


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    blocked = [
        report
        for key, reports in terminalreporter.stats.items()
        if key
        in {
            "rtl_implementation_blocked",
            "rtl_observability_blocked",
            "rtl_stimulus_blocked",
            "rtl_validation_failed",
        }
        for report in reports
    ]
    if not blocked:
        return
    terminalreporter.write_sep("-", "blocked full-Frontend predictor contracts")
    for report in blocked:
        properties = dict(getattr(report, "user_properties", []))
        terminalreporter.write_line(
            "{}: {} - {}".format(
                properties.get("rtl_block_predictor", report.nodeid),
                properties.get("rtl_block_status", "RTL_BLOCKED"),
                properties.get("rtl_block_reason", "required full-Frontend evidence is unavailable"),
            )
        )


def pytest_sessionfinish(session, exitstatus):
    """Rebuild the run-level functional coverage after every test outcome.

    The fixture-level merge historically ran only while ``testsfailed == 0``;
    a later failure therefore left ``merged.funcov.*`` as an earlier snapshot
    and silently omitted artifacts written by subsequent tests.
    """
    try:
        from env.fixtures import _check_merged_functional_coverage, _funcov_dir, _merge_run_functional_coverage

        output_dir = _funcov_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        _merge_run_functional_coverage(output_dir)
        # Setup errors/skips may have no funcov file; they still affect run status.
        import json
        outcomes = session.config._frontend_outcomes
        (output_dir / "pytest_outcomes.json").write_text(json.dumps(outcomes, indent=2) + "\n")
        sc_tests = any(o['testcase'].split('::', 1)[0].rsplit('/', 1)[-1]
                       in {'test_sc_functions.py', 'test_sc_directed.py'} for o in outcomes)
        if sc_tests or os.getenv('TB_SC_REQUIRE_FULL_PROOF') == '1':
            from env.bpu_sc_proof import summarize as summarize_sc
            sc_summary = summarize_sc(session.config._tage_run_id, outcomes)
            if os.getenv('TB_SC_REQUIRE_FULL_PROOF') == '1' and sc_summary['proved_points'] != sc_summary['total_points']:
                session.exitstatus = 1
                session.config.get_terminal_writer().line(
                    f"SC proof incomplete: {sc_summary['proved_points']}/{sc_summary['total_points']}", red=True)
        merged_path = output_dir / "merged.funcov.json"
        if merged_path.exists():
            merged = json.loads(merged_path.read_text())
            merged["pytest_outcomes"] = outcomes
            if any(o["outcome"] in {"failed", "error"} for o in outcomes):
                merged["checker_status"] = "FAIL"
                merged["checker_reason"] = "pytest call/setup/teardown failure; see pytest_outcomes"
            elif any(o["outcome"] == "skipped" for o in outcomes) and merged["checker_status"] == "PASS":
                merged["checker_status"] = "PARTIAL"
                merged["checker_reason"] = "campaign includes skipped tests; see pytest_outcomes"
            merged_path.write_text(json.dumps(merged, indent=2) + "\n")
        from env.bpu_tage_proof import campaign_for_testcase
        campaigns = {campaign_for_testcase(o['testcase']) for o in outcomes}
        campaigns.discard(None)
        if os.getenv('TB_ENABLE_TAGE_FRONTEND_INTEGRATION') != '1':
            campaigns.discard('frontend')
        if campaigns or os.getenv('TB_TAGE_REQUIRE_DOCUMENT_PROOF') == '1':
            from env.bpu_tage_proof import proof_directory, summarize
            proof = summarize(proof_directory(), session.config._tage_run_id, outcomes)
            if os.getenv("TB_TAGE_REQUIRE_FULL_PROOF") == "1":
                for campaign in sorted(campaigns):
                    summary = proof['campaigns'][campaign]
                    if summary['proved_points'] != summary['total_points']:
                        session.exitstatus = 1
                        session.config.get_terminal_writer().line(
                            f"TAGE {campaign} proof incomplete: "
                            f"{summary['proved_points']}/{summary['total_points']}", red=True)
            if os.getenv('TB_TAGE_REQUIRE_DOCUMENT_PROOF') == '1' and (
                    proof['proved_points'] != proof['total_points'] or proof.get('build_error')):
                session.exitstatus = 1
                session.config.get_terminal_writer().line(
                    f"TAGE document proof incomplete: {proof['proved_points']}/{proof['total_points']}", red=True)
        if exitstatus == 0:
            _check_merged_functional_coverage(output_dir)
    except Exception as exc:
        if (os.getenv("TB_TAGE_REQUIRE_FULL_PROOF") == "1"
                or os.getenv('TB_TAGE_REQUIRE_DOCUMENT_PROOF') == '1'
                or os.getenv('TB_SC_REQUIRE_FULL_PROOF') == '1'):
            session.exitstatus = 1
        session.config.get_terminal_writer().line(
            f"functional coverage final merge failed: {exc}", red=True
        )
