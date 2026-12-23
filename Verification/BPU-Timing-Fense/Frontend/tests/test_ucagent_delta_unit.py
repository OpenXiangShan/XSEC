from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ucagent_delta.approval import ApprovalError, approve_snapshot, verify_snapshot
from ucagent_delta.agent_context import (
    DeltaSpecError,
    build_agent_context,
    merge_partial_specs,
    reuse_unchanged_partial_specs,
    split_agent_context,
    validate_delta_spec,
    validate_partial_spec,
)
from ucagent_delta.coverage import (
    _coverage_rtl_root,
    _dedupe_persisted_syntax_points,
    _iter_coverage_points,
    _merge_supplemental_point_counts,
    _pytest_log_entries,
    _pytest_item_source_summary,
    _validate_supplemental_coverage,
    extract_delta_coverage,
)
from ucagent_delta.diff import build_rtl_delta
from ucagent_delta.evidence import (
    audit_observability,
    create_evidence_template,
    record_run_manifest,
    validate_dynamic_evidence,
    validate_run_manifest,
)
from ucagent_delta.identity import snapshot_build
from ucagent_delta.impact import build_impact
from ucagent_delta.normalize import (
    canonical_diff_code_lines,
    canonical_generated_cone_lines,
    normalized_sha256,
    normalized_token_values,
)
from ucagent_delta.report_model import (
    build_delta_functional_model,
    build_delta_line_model,
    build_delta_syntax_model,
)
from ucagent_delta.schema import read_json, write_json
from ucagent_delta.scope import _strategy_rtl_scope, build_scoped_delta
from ucagent_delta.source_identity import _side_validation
from ucagent_delta.test_catalog import classify_tests
from ucagent_delta import scope as scope_module
from ucagent_delta import strategy_evidence
from ucagent_delta import coverage as coverage_module


def _make_build(root: Path, files: dict[str, str]) -> Path:
    build = root / "build-frontend"
    rtl = build / "rtl"
    rtl.mkdir(parents=True)
    (rtl / "filelist.f").write_text("".join(f"{name}\n" for name in files))
    for name, content in files.items():
        (rtl / name).write_text(content)
    modules = []
    for name in files:
        module = Path(name).stem
        modules.append(
            f"  module {module} : @["
            f"/frozen/XiangShan/src/main/scala/xiangshan/frontend/{module}.scala 10:7]\n"
        )
    (rtl / "FrontendTop.fir").write_text("circuit Frontend :\n" + "".join(modules))
    return build


def _write_snapshot(snapshot: Path, baseline: dict, modified: dict, delta: dict) -> None:
    snapshot.mkdir()
    write_json(snapshot / "build_identity.json", {"baseline": baseline, "modified": modified})
    write_json(snapshot / "rtl_delta.json", delta)
    write_json(snapshot / "impact.json", {"current_pair_id": delta["pair_id"]})
    write_json(snapshot / "preflight.json", {"structural_validation": {}})


def test_supplemental_coverage_merges_only_existing_source_points() -> None:
    fields = {
        "f": "/frozen/rtl/MicroBtb.sv",
        "l": "1487",
        "t": "line",
        "o": "elsif",
        "S": "1487",
        "h": "TOP.Frontend.ubtb",
    }
    base = {
        "base-key": {
            "fields": fields,
            "count": 0,
            "coverage_files": ["frontend.dat"],
        }
    }
    supplemental = {
        "module-key": {
            "fields": fields | {"h": "TOP.MicroBtbClosure.MicroBtb"},
            "count": 11,
            "coverage_files": ["microbtb.dat"],
        },
        "new-point": {
            "fields": fields | {"l": "9999", "h": "TOP.MicroBtbClosure.MicroBtb"},
            "count": 3,
            "coverage_files": ["microbtb.dat"],
        },
    }

    summary = _merge_supplemental_point_counts(base, supplemental)

    assert summary == {"matched": 1, "ignored": 1}
    assert len(base) == 1
    assert base["base-key"]["count"] == 11
    assert base["base-key"]["coverage_files"] == ["frontend.dat", "microbtb.dat"]


def test_coverage_root_normalizes_redundant_dot_path_component(tmp_path: Path) -> None:
    coverage = tmp_path / "frontend.dat"
    source = tmp_path / "build" / "." / "rtl" / "MicroBtb.sv"
    source.parent.mkdir(parents=True)
    source.write_text("module MicroBtb; endmodule\n")
    coverage.write_text(
        "C \x01f\x02"
        + str(source)
        + "\x01l\x021\x01t\x02line\x01o\x02if\x01h\x02TOP.Frontend 1\n"
    )

    _, roots = _iter_coverage_points([coverage])

    assert roots == {str((tmp_path / "build" / "rtl").resolve())}


def test_coverage_root_resolves_each_rtl_root_once(monkeypatch, tmp_path: Path) -> None:
    rtl = tmp_path / "build" / "rtl"
    rtl.mkdir(parents=True)
    source_a = str(rtl / "Bpu.sv")
    source_b = str(rtl / "MicroBtb.sv")
    expected = str(rtl.resolve())
    calls = []
    original_resolve = coverage_module.Path.resolve

    def counted_resolve(path, *args, **kwargs):
        calls.append(path)
        return original_resolve(path, *args, **kwargs)

    coverage_module._resolve_coverage_rtl_root.cache_clear()
    monkeypatch.setattr(coverage_module.Path, "resolve", counted_resolve)
    assert _coverage_rtl_root(source_a) == expected
    assert _coverage_rtl_root(source_b) == expected
    assert len(calls) == 1


def test_persisted_syntax_evidence_is_not_recounted_per_unit() -> None:
    point = {
        "coverage_point_id": "CP-BRANCH",
        "path": "rtl/Bpu.sv",
        "line": 10,
        "kind": "branch",
        "description": "if",
        "branch_arm": "if",
        "statement_range": {"start": 10, "end": 20},
        "count": 1,
        "hit": True,
    }
    repeated = [dict(point), dict(point), dict(point, count=0, hit=False)]

    result = _dedupe_persisted_syntax_points(repeated)

    assert len(result) == 1
    assert result[0]["count"] == 1
    assert result[0]["hit"] is True


def test_pytest_item_source_summary_preserves_parameterized_item_counts(
    tmp_path: Path,
) -> None:
    log = tmp_path / "pytest.log"
    log.write_text(
        "src/test/python/Frontend/tests/test_old.py::test_plain\n"
        "---------------- live log call ----------------\n"
        "INFO useful diagnostic\n"
        "PASSED\n"
        "src/test/python/Frontend/tests/test_changed.py::test_mode[a] PASSED\n"
        "src/test/python/Frontend/tests/test_changed.py::test_mode[b] SKIPPED\n"
        "src/test/python/Frontend/tests/test_new.py::TestFlow::test_case[1] PASSED\n"
        "src/test/python/Frontend/tests/test_new.py::TestFlow::test_case[driver0-stale state] PASSED\n"
    )
    catalog = {
        "testcases": [
            {"testcase_id": "tests/test_old.py::test_plain", "status": "ORIGINAL"},
            {"testcase_id": "tests/test_changed.py::test_mode", "status": "MODIFIED"},
            {"testcase_id": "tests/test_new.py::TestFlow.test_case", "status": "NEW"},
        ]
    }

    result = _pytest_item_source_summary(catalog, log)

    assert result is not None
    assert result["total"] == 5
    assert result["summary"]["ORIGINAL"] == {
        "passed": 1,
        "skipped": 0,
        "failed": 0,
        "total": 1,
    }
    assert result["summary"]["MODIFIED"] == {
        "passed": 1,
        "skipped": 1,
        "failed": 0,
        "total": 2,
    }
    assert result["summary"]["NEW"] == {
        "passed": 2,
        "skipped": 0,
        "failed": 0,
        "total": 2,
    }
    assert result["unmatched"] == []


def test_pytest_log_entries_preserve_rtl_implementation_blocked_status(tmp_path: Path) -> None:
    log = tmp_path / "pytest.log"
    log.write_text(
        "src/test/python/Frontend/tests/test_bpu_predictor_flush_whitebox.py::"
        "test_bpu_predictor_flush_implementation_blocked[tage] RTL_IMPLEMENTATION_BLOCKED\n"
    )
    testcase_id = (
        "tests/test_bpu_predictor_flush_whitebox.py::test_bpu_predictor_flush_implementation_blocked"
    )
    catalog = {
        "testcases": [
            {
                "testcase_id": testcase_id,
                "status": "NEW",
                "source_label": "新增测试函数",
                "review": {"decision": "KEEP_RTL_IMPLEMENTATION_BLOCKED"},
            }
        ]
    }

    entries = _pytest_log_entries(catalog, log)

    assert entries == [
        {
            "path": "tests/test_bpu_predictor_flush_whitebox.py",
            "name": "test_bpu_predictor_flush_implementation_blocked[tage]",
            "normalized_name": "test_bpu_predictor_flush_implementation_blocked",
            "testcase_id": testcase_id,
            "outcome": "RTL_IMPLEMENTATION_BLOCKED",
            "source_status": "NEW",
            "source_label": "新增测试函数",
            "purpose": "",
            "review": {"decision": "KEEP_RTL_IMPLEMENTATION_BLOCKED"},
        }
    ]


def test_pytest_log_entries_attach_parameterized_rtl_block_reason(tmp_path: Path) -> None:
    log = tmp_path / "pytest.log"
    log.write_text(
        "tests/test_bpu_predictor_flush_whitebox.py::"
        "test_bpu_predictor_flush_whitebox[sc] RTL_OBSERVABILITY_BLOCKED\n"
        "sc: RTL_OBSERVABILITY_BLOCKED - SC state changed but useScPred was never observed\n"
    )
    testcase_id = (
        "tests/test_bpu_predictor_flush_whitebox.py::test_bpu_predictor_flush_whitebox"
    )
    catalog = {
        "testcases": [
            {
                "testcase_id": testcase_id,
                "status": "NEW",
                "source_label": "新增测试函数",
                "review": {"decision": "KEEP"},
            }
        ]
    }

    entries = _pytest_log_entries(catalog, log)

    assert len(entries) == 1
    assert entries[0]["reason"] == "SC state changed but useScPred was never observed"


def test_supplemental_coverage_is_bound_to_frozen_modified_rtl(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot"
    rtl_root = tmp_path / "modified" / "rtl"
    rtl_root.mkdir(parents=True)
    rtl_files = []
    for name in ("MicroBtb.sv", "MicroBtbReplacer.sv"):
        path = rtl_root / name
        path.write_text(f"module {path.stem}; endmodule\n")
        rtl_files.append(
            {
                "path": f"rtl/{name}",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    snapshot.mkdir()
    write_json(
        snapshot / "build_identity.json",
        {
            "modified": {
                "build_id": "build",
                "rtl_set_sha256": "rtl-set",
                "rtl_root": str(rtl_root),
                "rtl_files": rtl_files,
            }
        },
    )
    write_json(snapshot / "rtl_delta.json", {"pair_id": "pair", "delta_sha256": "delta"})
    coverage = tmp_path / "microbtb.dat"
    coverage.write_text("# coverage\n")
    evidence = tmp_path / "evidence.json"
    write_json(
        evidence,
        {
            "schema": "frontend-ubtb-line-closure/v1",
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "modified_rtl_set_sha256": "rtl-set",
            "rtl_mode": "EXACT_FROZEN_MODIFIED_MODULE",
            "baseline_dynamic_run": False,
            "coverage_path": str(coverage.resolve()),
            "coverage_sha256": hashlib.sha256(coverage.read_bytes()).hexdigest(),
            "rtl_files": [
                {
                    "path": str(rtl_root / Path(item["path"]).name),
                    "sha256": item["sha256"],
                }
                for item in rtl_files
            ],
            "required_hit": ["1487:elsif"],
            "line_coverage_counts": {"1487:elsif": 1, "1490:if": 0},
            "protocol_unreachable": {"point": "1490:if", "count": 0},
        },
    )

    result = _validate_supplemental_coverage(snapshot, [coverage], [evidence])
    assert result["status"] == "PASS"

    coverage.write_text("# tampered\n")
    result = _validate_supplemental_coverage(snapshot, [coverage], [evidence])
    assert result["status"] == "BLOCKED"
    assert any(error.endswith(":coverage-hash") for error in result["errors"])


def test_normalizer_ignores_comments_and_spacing_but_keeps_temporal_operator() -> None:
    compact = "module A; assert property (a ##1 b); endmodule\n"
    formatted = "// comment\nmodule A;\n  assert property ( a ## 1 b ); /* note */\nendmodule\n"

    assert normalized_sha256(compact) == normalized_sha256(formatted)
    assert "##" in normalized_token_values(compact)


def test_diff_normalizer_ignores_firtool_temp_numbers_but_preserves_aliases() -> None:
    before = "wire _GEN_3 = a; wire _GEN_17 = _GEN_3 | _GEN_3;\n"
    renumbered = "wire _GEN_44 = a; wire _GEN_91 = _GEN_44 | _GEN_44;\n"
    rewired = "wire _GEN_44 = a; wire _GEN_45 = b; wire _GEN_91 = _GEN_44 | _GEN_45;\n"

    assert canonical_diff_code_lines(before) == canonical_diff_code_lines(renumbered)
    assert canonical_diff_code_lines(before) != canonical_diff_code_lines(rewired)


def test_diff_normalizer_detects_generated_logic_cone_rewire() -> None:
    before = "wire _GEN_1 = a;\nwire _GEN_2 = b;\nassign y = _GEN_1;\n"
    rewired = "wire _GEN_7 = a;\nwire _GEN_8 = b;\nassign y = _GEN_8;\n"

    assert canonical_diff_code_lines(before) == canonical_diff_code_lines(rewired)
    assert canonical_generated_cone_lines(before) != canonical_generated_cone_lines(rewired)


def test_format_only_change_does_not_create_delta_denominator(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Frontend.sv": "module Frontend; wire a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Frontend.sv": "// generated\nmodule Frontend;\n  wire a;\nendmodule\n"},
    )

    delta = build_rtl_delta(snapshot_build(baseline_path), snapshot_build(modified_path))

    assert delta["files"][0]["status"] == "FORMAT_ONLY"
    assert delta["summary"]["delta_point_count"] == 0
    assert delta["summary"]["modified_in_scope_hunk_count"] == 0


def test_scoped_delta_keeps_only_explicit_rtl_line_ranges() -> None:
    delta = {
        "pair_id": "a" * 64,
        "delta_sha256": "b" * 64,
        "delta_points": [
            {
                "point_id": "DP-BPU-FLUSH",
                "path": "rtl/Bpu.sv",
                "modified_lines": {"start": 10, "end": 30},
                "eligible_for_coverage_mapping": True,
            },
            {
                "point_id": "DP-UNRELATED",
                "path": "rtl/Ftq.sv",
                "modified_lines": {"start": 1, "end": 5},
                "eligible_for_coverage_mapping": True,
            },
        ],
    }
    scope = {
        "scope_id": "SPEC01_BPU_FLUSH",
        "pair_id": "a" * 64,
        "delta_sha256": "b" * 64,
        "rtl_line_ranges": [
            {"point_id": "DP-BPU-FLUSH", "path": "rtl/Bpu.sv", "start": 17, "end": 19}
        ],
    }

    scoped = build_scoped_delta(delta, scope)

    assert len(scoped["delta_points"]) == 1
    assert scoped["delta_points"][0]["point_id"] == "DP-BPU-FLUSH"
    assert scoped["delta_points"][0]["modified_lines"] == {"start": 17, "end": 19}


def test_test_catalog_distinguishes_original_modified_and_new_files(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    current = tmp_path / "current"
    (baseline / "tests").mkdir(parents=True)
    (current / "tests").mkdir(parents=True)
    (baseline / "tests/original.py").write_text("assert True\n")
    (baseline / "tests/changed.py").write_text("assert 1\n")
    sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
    (baseline / "manifest.json").write_text(
        '{"files":[{"path":"tests/original.py","sha256":"%s"},{"path":"tests/changed.py","sha256":"%s"}]}\n'
        % (sha("assert True\n"), sha("assert 1\n"))
    )
    (current / "tests/original.py").write_text("assert True\n")
    (current / "tests/changed.py").write_text("assert 2\n")
    (current / "tests/new.py").write_text("assert False\n")
    output = tmp_path / "catalog.json"
    catalog = classify_tests(baseline, current, output)
    statuses = {row["path"]: row["status"] for row in catalog["tests"]}
    assert statuses == {
        "tests/original.py": "ORIGINAL",
        "tests/changed.py": "MODIFIED",
        "tests/new.py": "NEW",
    }


def test_test_catalog_classifies_test_functions_within_modified_files(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    current = tmp_path / "current"
    (baseline / "tests").mkdir(parents=True)
    (current / "tests").mkdir(parents=True)
    baseline_text = "def test_same():\n    assert True\n\ndef test_changed():\n    assert 1\n"
    current_text = "def test_same():\n    assert True\n\ndef test_changed():\n    assert 2\n\ndef test_new():\n    assert True\n"
    (baseline / "tests/test_cases.py").write_text(baseline_text)
    (current / "tests/test_cases.py").write_text(current_text)
    write_json(
        baseline / "manifest.json",
        {
            "files": [
                {
                    "path": "tests/test_cases.py",
                    "sha256": hashlib.sha256(baseline_text.encode()).hexdigest(),
                }
            ]
        },
    )

    catalog = classify_tests(baseline, current, tmp_path / "catalog.json")
    statuses = {row["name"]: row["status"] for row in catalog["testcases"]}

    assert statuses == {
        "test_same": "ORIGINAL",
        "test_changed": "MODIFIED",
        "test_new": "NEW",
    }
    assert catalog["testcase_summary"] == {
        "ORIGINAL": 1,
        "NEW": 1,
        "MODIFIED": 1,
    }


def test_test_catalog_marks_bpu_refresh_evidence_boundaries(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    current = tmp_path / "current"
    (baseline / "tests").mkdir(parents=True)
    (current / "tests").mkdir(parents=True)
    source = (
        "def test_bpu_context_flush_mask_matrix_covers_control_encoding():\n"
        "    \"\"\"matrix purpose\"\"\"\n"
        "    assert True\n"
    )
    (current / "tests/test_bpu_context_flush.py").write_text(source)
    write_json(baseline / "manifest.json", {"files": []})

    catalog = classify_tests(baseline, current, tmp_path / "catalog.json")
    testcase = catalog["testcases"][0]

    assert testcase["purpose"] == "matrix purpose"
    assert testcase["review"]["decision"] == "KEEP"
    assert testcase["review"]["scope"] == "BPU_REFRESH_DUT"
    assert testcase["review"]["functional_points"] == [
        "FC-BPU-FLUSH-MASK",
        "FC-BPU-FLUSH-CONTROL",
    ]


def test_blocked_implementation_features_do_not_enter_current_denominator() -> None:
    spec = {
        "feature_groups": [
            {
                "features": [
                    {
                        "fc_id": "FC-ACTIVE",
                        "title": "active",
                        "verification_readiness": "ACTIVE_VERIFICATION",
                        "semantic_checkers": [
                            {"checker_id": "CK-ACTIVE-I"},
                            {"checker_id": "CK-ACTIVE-E"},
                        ],
                    },
                    {
                        "fc_id": "FC-BLOCKED",
                        "title": "placeholder",
                        "verification_readiness": "BLOCKED_IMPLEMENTATION",
                        "semantic_checkers": [
                            {"checker_id": "CK-BLOCKED-I"},
                            {"checker_id": "CK-BLOCKED-E"},
                        ],
                    },
                ]
            }
        ]
    }
    evidence = {
        "functional_features": [
            {"fc_id": "FC-ACTIVE", "status": "HIT", "occurrence_count": 1}
        ],
        "semantic_checkers": [
            {"checker_id": "CK-ACTIVE-I", "status": "PASS", "attempts": 1, "passes": 1},
            {"checker_id": "CK-ACTIVE-E", "status": "PASS", "attempts": 1, "passes": 1},
        ],
    }
    policy = {
        "feature_review": {
            "status": "APPROVED",
            "approved_feature_ids": ["FC-ACTIVE", "FC-BLOCKED"],
        }
    }

    model = build_delta_functional_model(spec, evidence, policy)

    assert model is not None
    assert model["verified"] == 1
    assert model["total"] == 1
    assert model["blocked_implementation_feature_ids"] == ["FC-BLOCKED"]
    blocked = model["groups"][0]["features"][1]
    assert blocked["final_status"] == "BLOCKED_IMPLEMENTATION"
    assert blocked["included_in_formal_denominator"] is False


def test_runtime_blocker_is_explicit_in_functional_model() -> None:
    spec = {
        "feature_groups": [
            {
                "features": [
                    {
                        "fc_id": "FC-SC",
                        "title": "SC refresh",
                        "semantic_checkers": [
                            {"checker_id": "CK-SC-I"},
                            {"checker_id": "CK-SC-E"},
                        ],
                    }
                ]
            }
        ]
    }
    evidence = {
        "functional_features": [
            {
                "fc_id": "FC-SC",
                "status": "NOT_RUN",
                "occurrence_count": 0,
                "block_status": "RTL_STIMULUS_BLOCKED",
                "block_reasons": ["monitor_error"],
                "tests": ["test_sc"],
            }
        ],
        "semantic_checkers": [
            {"checker_id": "CK-SC-I", "status": "VACUOUS"},
            {"checker_id": "CK-SC-E", "status": "VACUOUS"},
        ],
    }
    policy = {"feature_review": {"approved_feature_ids": ["FC-SC"]}}

    model = build_delta_functional_model(spec, evidence, policy)

    assert model is not None
    feature = model["groups"][0]["features"][0]
    assert feature["final_status"] == "RTL_STIMULUS_BLOCKED"
    assert feature["blocker_reasons"] == ["monitor_error"]
    assert feature["included_in_formal_denominator"] is True
    assert model["total"] == 1


def test_strategy_evidence_requires_attempted_checker_for_pass(tmp_path: Path, monkeypatch) -> None:
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    write_json(snapshot / "build_identity.json", {"modified": {"build_id": "build"}})
    write_json(snapshot / "rtl_delta.json", {"pair_id": "pair", "delta_sha256": "delta"})
    scope = tmp_path / "scope.json"
    spec = tmp_path / "spec.json"
    manifest = tmp_path / "manifest.json"
    funcov = tmp_path / "funcov"
    funcov.mkdir()
    write_json(scope, {"scope_id": "BPU_FLUSH_STRATEGY", "pair_id": "pair", "delta_sha256": "delta", "modified_build_id": "build", "selected_delta_point_ids": ["DP1"]})
    write_json(
        spec,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "feature_groups": [{"features": [{"fc_id": "FC-BPU-FLUSH-04", "delta_point_ids": ["DP1"], "semantic_checkers": [{"checker_id": "CK-BPU-FLUSH-04-I"}, {"checker_id": "CK-BPU-FLUSH-04-E"}]}]}],
            "invariants": [
                {
                    "assertion_id": "AS-BPU-FLUSH-03",
                    "attempt_condition": "waiting && !redirectEn",
                    "property": "contextFlush remains low",
                }
            ],
            "unresolved_delta_point_ids": [],
        },
    )
    write_json(manifest, {"pair_id": "pair", "delta_sha256": "delta", "modified_build_id": "build", "run_id": "run", "state": "FINISHED", "pytest_rc": 0})
    write_json(
        funcov / "case.funcov.json",
        {
            "testcase_name": "case",
            "run_binding": {"pair_id": "pair", "modified_build_id": "build", "run_id": "run", "baseline_dynamic_run": False},
            "hits": {},
            "bpu_flush_semantic_evidence": {"available": True, "transitions": {"0->1": 1, "1->2": 1, "2->3": 1, "3->0": 1}, "transaction_complete": True, "context_flush_cycles": 1, "bpu_flushing_cycles": 2, "failures": [], "samples": [{"cycle": 1, "state": 1, "mask": 27, "context_flush": 0}, {"cycle": 2, "state": 1, "mask": 27, "context_flush": 1}]},
        },
    )
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)
    output = tmp_path / "evidence.json"
    payload = strategy_evidence.build_strategy_evidence(snapshot, scope, spec, funcov, manifest, output)
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert results["CK-BPU-FLUSH-04-I"]["status"] == "PASS"
    assert results["CK-BPU-FLUSH-04-I"]["attempts"] == 1
    assert results["CK-BPU-FLUSH-04-E"]["status"] == "VACUOUS"
    assert results["CK-BPU-FLUSH-04-E"]["attempts"] == 0
    assertions = {row["assertion_id"]: row for row in payload["invariants"]}
    assert assertions["AS-BPU-FLUSH-03"]["status"] == "PASS"
    assert assertions["AS-BPU-FLUSH-03"]["attempts"] == 1
    assert strategy_evidence.validate_scoped_strategy_evidence(
        snapshot, scope, spec, output
    )["status"] == "PASS"


def _strategy_evidence_fixture(
    tmp_path: Path,
    *,
    feature_id: str,
    testcase_name: str,
    semantic: dict,
) -> tuple[Path, Path, Path, Path]:
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    write_json(snapshot / "build_identity.json", {"modified": {"build_id": "build"}})
    write_json(snapshot / "rtl_delta.json", {"pair_id": "pair", "delta_sha256": "delta"})
    scope = tmp_path / "scope.json"
    spec = tmp_path / "spec.json"
    manifest = tmp_path / "manifest.json"
    funcov = tmp_path / "funcov"
    funcov.mkdir()
    write_json(
        scope,
        {
            "scope_id": "BPU_FLUSH_STRATEGY",
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "selected_delta_point_ids": ["DP1"],
        },
    )
    write_json(
        spec,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "feature_groups": [
                {
                    "features": [
                        {
                            "fc_id": feature_id,
                            "delta_point_ids": ["DP1"],
                            "semantic_checkers": [
                                {"checker_id": f"CK-{feature_id}-I"},
                                {"checker_id": f"CK-{feature_id}-E"},
                            ],
                        }
                    ]
                }
            ],
            "invariants": [],
            "unresolved_delta_point_ids": [],
        },
    )
    write_json(
        manifest,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "run_id": "run",
            "state": "FINISHED",
            "pytest_rc": 0,
        },
    )
    write_json(
        funcov / "case.funcov.json",
        {
            "testcase_name": testcase_name,
            "run_binding": {
                "pair_id": "pair",
                "modified_build_id": "build",
                "run_id": "run",
                "baseline_dynamic_run": False,
            },
            "hits": {},
            "bpu_flush_semantic_evidence": semantic,
        },
    )
    return snapshot, scope, spec, manifest, funcov


def test_history_internal_and_external_checkers_require_independent_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    snapshot, scope, spec, manifest, funcov = _strategy_evidence_fixture(
        tmp_path,
        feature_id="FC-BPU-FLUSH-PHR",
        testcase_name="history_case",
        semantic={"samples": [], "transactions": [], "failures": []},
    )
    spec_payload = read_json(spec)
    feature = spec_payload["feature_groups"][0]["features"][0]
    feature["semantic_checkers"] = [
        {"checker_id": "CK-BPU-FLUSH-PHR-I"},
        {"checker_id": "CK-BPU-FLUSH-PHR-E"},
    ]
    write_json(spec, spec_payload)
    payload_path = funcov / "case.funcov.json"
    raw = read_json(payload_path)
    raw["bpu_history_flush_evidence"] = {
        "status": "PASS",
        "dut_mode": "FULL_FRONTEND_WHITEBOX",
        "histories": {"phr": {"status": "PASS", "window_nonzero": {}}},
        "external": {"phr": {"status": "VACUOUS", "reason": "not sampled"}},
    }
    write_json(payload_path, raw)
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)

    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert results["CK-BPU-FLUSH-PHR-I"]["status"] == "PASS"
    assert results["CK-BPU-FLUSH-PHR-E"]["status"] == "VACUOUS"

    raw["bpu_history_flush_evidence"]["external"]["phr"] = {
        "status": "PASS",
        "requirements": {"postflush_training_consumes_new_history": True},
    }
    write_json(payload_path, raw)
    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence_external.json"
    )
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert results["CK-BPU-FLUSH-PHR-E"]["status"] == "PASS"


def test_strategy_evidence_records_predictor_runtime_block_without_checker_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    snapshot, scope, spec, manifest, funcov = _strategy_evidence_fixture(
        tmp_path,
        feature_id="FC-BPU-FLUSH-SC",
        testcase_name="sc_case",
        semantic={"samples": [], "transactions": [], "failures": []},
    )
    spec_payload = read_json(spec)
    spec_payload["feature_groups"][0]["features"][0]["semantic_checkers"] = [
        {"checker_id": "CK-BPU-FLUSH-SC-I"},
        {"checker_id": "CK-BPU-FLUSH-SC-E"},
    ]
    write_json(spec, spec_payload)
    payload_path = funcov / "case.funcov.json"
    raw = read_json(payload_path)
    raw["bpu_predictor_flush_evidence"] = {
        "predictor": "sc",
        "status": "BLOCKED",
        "blocker_status": "RTL_STIMULUS_BLOCKED",
        "blocker_reasons": ["monitor_error"],
        "dut_mode": "FULL_FRONTEND_WHITEBOX",
    }
    write_json(payload_path, raw)
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)

    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )

    feature = payload["functional_features"][0]
    assert feature["block_status"] == "RTL_STIMULUS_BLOCKED"
    assert feature["block_reasons"] == ["monitor_error"]
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert results["CK-BPU-FLUSH-SC-I"]["status"] == "VACUOUS"
    assert results["CK-BPU-FLUSH-SC-E"]["status"] == "VACUOUS"


def test_strategy_evidence_records_history_observability_block_for_both_features(
    tmp_path: Path, monkeypatch
) -> None:
    snapshot, scope, spec, manifest, funcov = _strategy_evidence_fixture(
        tmp_path,
        feature_id="FC-BPU-FLUSH-PHR",
        testcase_name="history_case",
        semantic={"samples": [], "transactions": [], "failures": []},
    )
    scope_payload = read_json(scope)
    scope_payload["selected_delta_point_ids"].append("DP2")
    write_json(scope, scope_payload)
    spec_payload = read_json(spec)
    phr = spec_payload["feature_groups"][0]["features"][0]
    phr["semantic_checkers"] = [
        {"checker_id": "CK-BPU-FLUSH-PHR-I"},
        {"checker_id": "CK-BPU-FLUSH-PHR-E"},
    ]
    spec_payload["feature_groups"][0]["features"].append(
        {
            "fc_id": "FC-BPU-FLUSH-COMMONHR",
            "delta_point_ids": ["DP2"],
            "semantic_checkers": [
                {"checker_id": "CK-BPU-FLUSH-COMMONHR-I"},
                {"checker_id": "CK-BPU-FLUSH-COMMONHR-E"},
            ],
        }
    )
    write_json(spec, spec_payload)
    payload_path = funcov / "case.funcov.json"
    raw = read_json(payload_path)
    raw["bpu_history_flush_evidence"] = {
        "status": "BLOCKED",
        "blocker_status": "RTL_OBSERVABILITY_BLOCKED",
        "blocker_reasons": ["history downstream signals unavailable"],
        "dut_mode": "FULL_FRONTEND_WHITEBOX",
        "histories": {
            "phr": {"status": "PASS"},
            "commonhr": {"status": "PASS"},
        },
        "external": {
            "phr": {"status": "VACUOUS", "reason": "not exported"},
            "commonhr": {"status": "VACUOUS", "reason": "not exported"},
        },
    }
    write_json(payload_path, raw)
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)

    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )

    features = {row["fc_id"]: row for row in payload["functional_features"]}
    for fc_id in ("FC-BPU-FLUSH-PHR", "FC-BPU-FLUSH-COMMONHR"):
        assert features[fc_id]["block_status"] == "RTL_OBSERVABILITY_BLOCKED"
        assert features[fc_id]["block_reasons"] == [
            "history downstream signals unavailable"
        ]
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert results["CK-BPU-FLUSH-PHR-I"]["status"] == "PASS"
    assert results["CK-BPU-FLUSH-PHR-E"]["status"] == "VACUOUS"
    assert results["CK-BPU-FLUSH-COMMONHR-I"]["status"] == "PASS"
    assert results["CK-BPU-FLUSH-COMMONHR-E"]["status"] == "VACUOUS"


def test_strategy_evidence_requires_one_test_to_cover_the_full_mask_matrix(
    tmp_path: Path, monkeypatch
) -> None:
    required_masks = {0x19 | (1 << bit) for bit in (1, 2, 5, 6, 7, 8, 9)}
    transactions = [
        {"expected_mask": mask, "complete": True}
        for mask in sorted(required_masks)
    ]
    inputs = _strategy_evidence_fixture(
        tmp_path,
        feature_id="FC-BPU-FLUSH-MASK",
        testcase_name="test_bpu_context_flush_mask_matrix_covers_control_encoding",
        semantic={"samples": [], "transactions": transactions, "failures": []},
    )
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)
    snapshot, scope, spec, manifest, funcov = inputs

    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )

    assert payload["functional_features"][0]["status"] == "HIT"
    assert payload["functional_features"][0]["tests"] == [
        "test_bpu_context_flush_mask_matrix_covers_control_encoding"
    ]


def test_strategy_evidence_does_not_combine_unrelated_tests_into_mask_matrix(
    tmp_path: Path, monkeypatch
) -> None:
    required_masks = {0x19 | (1 << bit) for bit in (1, 2, 5, 6, 7, 8, 9)}
    samples = [{"state": 1, "mask": mask} for mask in sorted(required_masks)]
    inputs = _strategy_evidence_fixture(
        tmp_path,
        feature_id="FC-BPU-FLUSH-MASK",
        testcase_name="test_bpu_context_flush_after_fencei_and_redirect[with_ubtb_clear]",
        semantic={"samples": samples, "transactions": [], "failures": []},
    )
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)
    snapshot, scope, spec, manifest, funcov = inputs

    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )

    assert payload["functional_features"][0]["status"] == "NOT_RUN"


def test_strategy_evidence_requires_busy_fencei_for_repeat_recovery(
    tmp_path: Path, monkeypatch
) -> None:
    transactions = [
        {"expected_mask": 0x1B, "start_cycle": 10, "end_cycle": 20},
        {"expected_mask": 0x219, "start_cycle": 30, "end_cycle": 40},
    ]
    inputs = _strategy_evidence_fixture(
        tmp_path,
        feature_id="FC-BPU-FLUSH-RECOVERY",
        testcase_name="test_bpu_context_flush_mask_matrix_covers_control_encoding",
        semantic={"samples": [], "transactions": transactions, "control_events": [], "failures": []},
    )
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)
    snapshot, scope, spec, manifest, funcov = inputs

    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )

    assert payload["functional_features"][0]["status"] == "NOT_RUN"

    payload_path = funcov / "case.funcov.json"
    raw = read_json(payload_path)
    raw["bpu_flush_semantic_evidence"]["control_events"] = [
        {"type": "fencei", "cycle": 12}
    ]
    write_json(payload_path, raw)
    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence_with_busy.json"
    )
    assert payload["functional_features"][0]["status"] == "HIT"


def test_ubtb_useful_clear_is_partial_evidence_not_semantic_pass(
    tmp_path: Path, monkeypatch
) -> None:
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    write_json(snapshot / "build_identity.json", {"modified": {"build_id": "build"}})
    write_json(snapshot / "rtl_delta.json", {"pair_id": "pair", "delta_sha256": "delta"})
    scope = tmp_path / "scope.json"
    spec = tmp_path / "spec.json"
    manifest = tmp_path / "manifest.json"
    funcov = tmp_path / "funcov"
    funcov.mkdir()
    write_json(
        scope,
        {
            "scope_id": "BPU_FLUSH_STRATEGY",
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "selected_delta_point_ids": ["DP1"],
        },
    )
    write_json(
        spec,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "feature_groups": [
                {
                    "features": [
                        {
                            "fc_id": "FC-BPU-FLUSH-UBTB",
                            "source_path": "src/main/scala/xiangshan/frontend/bpu/ubtb/MicroBtb.scala",
                            "delta_point_ids": ["DP1"],
                            "semantic_checkers": [
                                {"checker_id": "CK-BPU-FLUSH-UBTB-I"},
                                {"checker_id": "CK-BPU-FLUSH-UBTB-E"},
                            ],
                        }
                    ]
                }
            ],
            "invariants": [],
            "unresolved_delta_point_ids": [],
        },
    )
    write_json(
        manifest,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "run_id": "run",
            "state": "FINISHED",
            "pytest_rc": 0,
        },
    )
    write_json(
        funcov / "case.funcov.json",
        {
            "testcase_name": "case",
            "run_binding": {
                "pair_id": "pair",
                "modified_build_id": "build",
                "run_id": "run",
                "baseline_dynamic_run": False,
            },
            "hits": {"bpu_context_flush_flow::recovered": {"hits": 1}},
            "bpu_flush_semantic_evidence": {
                "transactions": [
                    {
                        "expected_mask": 1 << 1,
                        "pre_ubtb_useful_counters": [3] + [0] * 31,
                        "post_ubtb_useful_counters": [0] * 32,
                    }
                ],
                "failures": [],
            },
        },
    )
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)
    payload = strategy_evidence.build_strategy_evidence(
        snapshot,
        scope,
        spec,
        funcov,
        manifest,
        tmp_path / "evidence.json",
    )

    feature = payload["functional_features"][0]
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert feature["status"] == "HIT"
    assert "useful" in feature["evidence"][0]["condition"]
    assert results["CK-BPU-FLUSH-UBTB-I"]["status"] == "VACUOUS"
    assert results["CK-BPU-FLUSH-UBTB-E"]["status"] == "VACUOUS"


def test_strategy_evidence_resolves_feature_id_from_source_path() -> None:
    features = {
        "FC-AUTO-031": {
            "source_path": "src/main/scala/xiangshan/frontend/bpu/utage/MicroTage.scala"
        },
        "FC-AUTO-032": {"source_path": "other.scala"},
    }

    assert strategy_evidence._feature_id_for_source(
        features,
        "src/main/scala/xiangshan/frontend/bpu/utage/MicroTage.scala",
    ) == "FC-AUTO-031"


def test_strategy_feature_ownership_is_semantic_and_complete() -> None:
    expected = {
        "src/main/scala/xiangshan/frontend/bpu/Bpu.scala": "FC-BPU-FLUSH-PROTOCOL",
        "src/main/scala/xiangshan/backend/decode/DecodeUnit.scala": "FC-BPU-FLUSH-FENCE-TIME",
        "src/main/scala/xiangshan/backend/fu/FuConfig.scala": "FC-BPU-FLUSH-FENCE-TIME",
        "src/main/scala/xiangshan/frontend/Frontend.scala": "FC-BPU-FLUSH-FENCE-TIME",
        "src/main/scala/xiangshan/frontend/bpu/WriteBuffer.scala": "FC-BPU-FLUSH-SHARED-STATE",
        "src/main/scala/xiangshan/frontend/bpu/abtb/AheadBtbBank.scala": "FC-BPU-FLUSH-ABTB",
        "src/main/scala/xiangshan/frontend/bpu/mbtb/MainBtb.scala": "FC-BPU-FLUSH-MBTB",
        "src/main/scala/xiangshan/frontend/bpu/utage/MicroTage.scala": "FC-BPU-FLUSH-UTAGE",
        "src/main/scala/xiangshan/frontend/bpu/ras/MicroRas.scala": "FC-BPU-FLUSH-RAS",
    }
    assert {
        path: scope_module._strategy_feature_id_for_source(path)
        for path in expected
    } == expected
    assert len(scope_module.STRATEGY_FEATURE_DEFS) == 17
    assert not any("AUTO" in item["fc_id"] for item in scope_module.STRATEGY_FEATURE_DEFS)
    assert {
        item["fc_id"]
        for item in scope_module.STRATEGY_FEATURE_DEFS
        if item.get("planned_implementation_blocked")
    } == set()


def test_strategy_readiness_only_blocks_resetdone_placeholders(tmp_path: Path) -> None:
    implemented = tmp_path / "src/main/scala/xiangshan/frontend/bpu/tage/Tage.scala"
    placeholder = tmp_path / "src/main/scala/xiangshan/frontend/bpu/ittage/Ittage.scala"
    implemented.parent.mkdir(parents=True)
    placeholder.parent.mkdir(parents=True)
    implemented.write_text(
        "when(io.contextFlush.get) { state := 0.U }\n"
        "io.resetDone.get := !io.contextFlush.get\n"
    )
    placeholder.write_text("io.resetDone.get := true.B\n")

    assert scope_module._strategy_verification_readiness(
        tmp_path, [implemented.relative_to(tmp_path).as_posix()]
    ) == "ACTIVE_VERIFICATION"
    assert scope_module._strategy_verification_readiness(
        tmp_path, [placeholder.relative_to(tmp_path).as_posix()]
    ) == "BLOCKED_IMPLEMENTATION"


def test_strategy_spec_document_mapping_does_not_leak_common_basenames(
    monkeypatch,
) -> None:
    changed = ["src/main/scala/xiangshan/frontend/bpu/abtb/Bundles.scala"]
    monkeypatch.setattr(scope_module, "_changed_source_files", lambda *_args: changed)
    selected, _, documents = scope_module._strategy_source_selection(
        Path("/unused"),
        "baseline",
        "modified",
        {
            "03-aBTB设计分析与刷新方案.md": [],
            "08-TAGE设计分析与刷新方案.md": [
                "src/main/scala/xiangshan/frontend/bpu/tage/Bundles.scala"
            ],
        },
    )
    assert selected == changed
    assert documents[changed[0]] == ["03-aBTB设计分析与刷新方案.md"]


def test_predictor_resetdone_handshake_does_not_create_functional_occurrence(
    tmp_path: Path, monkeypatch
) -> None:
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    write_json(snapshot / "build_identity.json", {"modified": {"build_id": "build"}})
    write_json(snapshot / "rtl_delta.json", {"pair_id": "pair", "delta_sha256": "delta"})
    scope = tmp_path / "scope.json"
    spec = tmp_path / "spec.json"
    manifest = tmp_path / "manifest.json"
    funcov = tmp_path / "funcov"
    funcov.mkdir()
    feature_id = "FC-BPU-FLUSH-AUTO-013"
    write_json(
        scope,
        {
            "scope_id": "BPU_FLUSH_STRATEGY",
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "selected_delta_point_ids": ["DP1"],
        },
    )
    write_json(
        spec,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "feature_groups": [
                {
                    "features": [
                        {
                            "fc_id": feature_id,
                            "source_path": "src/main/scala/xiangshan/frontend/bpu/abtb/AheadBtb.scala",
                            "delta_point_ids": ["DP1"],
                            "semantic_checkers": [
                                {"checker_id": "CK-BPU-FLUSH-AUTO-013-I"},
                                {"checker_id": "CK-BPU-FLUSH-AUTO-013-E"},
                            ],
                        }
                    ]
                }
            ],
            "invariants": [],
            "unresolved_delta_point_ids": [],
        },
    )
    write_json(
        manifest,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "modified_build_id": "build",
            "run_id": "run",
            "state": "FINISHED",
            "pytest_rc": 0,
        },
    )
    write_json(
        funcov / "case.funcov.json",
        {
            "testcase_name": "case",
            "run_binding": {
                "pair_id": "pair",
                "modified_build_id": "build",
                "run_id": "run",
                "baseline_dynamic_run": False,
            },
            "hits": {"bpu_context_flush_flow::recovered": {"hits": 1}},
            "bpu_flush_semantic_evidence": {
                "available": True,
                "transactions": [
                    {
                        "expected_mask": 1 << 2,
                        "predictor_completion": {
                            "abtb": {"low_seen": True, "high_after_low": True}
                        },
                    }
                ],
                "transaction_complete": True,
                "failures": [],
            },
        },
    )
    monkeypatch.setattr(strategy_evidence, "require_approved_snapshot", lambda _path: None)
    payload = strategy_evidence.build_strategy_evidence(
        snapshot, scope, spec, funcov, manifest, tmp_path / "evidence.json"
    )

    feature = payload["functional_features"][0]
    results = {row["checker_id"]: row for row in payload["semantic_checkers"]}
    assert feature["status"] == "NOT_RUN"
    assert feature["occurrence_count"] == 0
    assert results["CK-BPU-FLUSH-AUTO-013-I"]["status"] == "VACUOUS"
    assert results["CK-BPU-FLUSH-AUTO-013-E"]["status"] == "VACUOUS"


def test_design_change_is_included_and_generated_wrapper_is_excluded(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {
            "Bpu.sv": "module Bpu; wire y = a; endmodule\n",
            "SRAMTemplate.sv": "module SRAMTemplate; wire y = a; endmodule\n",
        },
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {
            "Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n",
            "SRAMTemplate.sv": "module SRAMTemplate; wire y = a & test; endmodule\n",
        },
    )

    delta = build_rtl_delta(snapshot_build(baseline_path), snapshot_build(modified_path))
    files = {item["path"]: item for item in delta["files"]}
    points = {item["path"]: item for item in delta["delta_points"]}

    assert files["rtl/Bpu.sv"]["scope"] == "INCLUDED"
    assert files["rtl/SRAMTemplate.sv"]["scope"] == "EXCLUDED"
    assert points["rtl/Bpu.sv"]["eligible_for_coverage_mapping"] is True
    assert points["rtl/SRAMTemplate.sv"]["eligible_for_coverage_mapping"] is False


def test_bpu_flush_generated_specialization_is_included(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"DelayN.sv": "module DelayN; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {
            "DelayN.sv": (
                "module DelayN; wire y = a; "
                "reg bpuFlushEn; reg ubtbFlushEnable; endmodule\n"
            )
        },
    )

    delta = build_rtl_delta(snapshot_build(baseline_path), snapshot_build(modified_path))

    assert delta["files"][0]["scope"] == "INCLUDED"
    assert delta["files"][0]["exclusion_reason"] == "bpu-flush-generated-specialization"
    assert delta["delta_points"][0]["eligible_for_coverage_mapping"] is True


@pytest.mark.parametrize("marker", ["extra_reset", "io_flush"])
def test_bpu_flush_generated_reset_specialization_is_included(
    tmp_path: Path, marker: str
) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"SRAMTemplate.sv": "module SRAMTemplate; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {
            "SRAMTemplate.sv": (
                f"module SRAMTemplate; input {marker}; wire y = a & ~{marker}; endmodule\n"
            )
        },
    )

    delta = build_rtl_delta(snapshot_build(baseline_path), snapshot_build(modified_path))

    assert delta["files"][0]["scope"] == "INCLUDED"
    assert delta["files"][0]["exclusion_reason"] == "bpu-flush-generated-specialization"


def test_strategy_scope_keeps_flush_generated_specialization_without_false_source_owner() -> None:
    delta = {
        "delta_points": [
            {
                "point_id": "DP-DELAY",
                "path": "rtl/DelayN.sv",
                "modified_lines": {"start": 10, "end": 12},
                "eligible_for_coverage_mapping": True,
                "exclusion_reason": "bpu-flush-generated-specialization",
                "source_mappings": [
                    {"source": "/repo/utility/src/main/scala/utility/Hold.scala"}
                ],
            }
        ]
    }

    rows = _strategy_rtl_scope(
        delta,
        {"src/main/scala/xiangshan/frontend/Frontend.scala"},
    )

    assert rows == [
        {
            "point_id": "DP-DELAY",
            "path": "rtl/DelayN.sv",
            "start": 10,
            "end": 12,
            "source_files": ["<generated-from-bpu-flush-protocol>"],
        }
    ]


def test_strategy_scope_approval_requires_complete_exact_mapping(
    tmp_path: Path, monkeypatch
) -> None:
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    write_json(
        snapshot / "rtl_delta.json",
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "delta_points": [
                {
                    "point_id": "DP1",
                    "eligible_for_coverage_mapping": True,
                    "modified_lines": {"start": 1, "end": 1},
                }
            ],
        },
    )
    write_json(snapshot / "source_identity.json", {"status": "PASS"})
    scope = snapshot / "scope.json"
    spec = snapshot / "spec.json"
    write_json(
        scope,
            {
                "pair_id": "pair",
                "delta_sha256": "delta",
                "mapping_status": "EXACT_SAME_BASELINE_RTL",
                "ucagent_model_review": {"status": "PASS"},
                "selected_delta_point_ids": ["DP1"],
            },
    )
    write_json(
        spec,
        {
            "pair_id": "pair",
            "delta_sha256": "delta",
            "feature_groups": [
                {"features": [{"fc_id": "FC1", "delta_point_ids": ["DP1"]}]}
            ],
            "unresolved_delta_point_ids": [],
        },
    )
    monkeypatch.setattr(scope_module, "require_approved_snapshot", lambda _path: None)

    approval = scope_module.approve_bpu_flush_strategy_scope(
        snapshot, scope, spec, approver="reviewer", note="reviewed"
    )

    assert approval["status"] == "APPROVED"
    assert approval["approved_delta_point_count"] == 1
    assert read_json(scope)["feature_review"]["approved_feature_ids"] == ["FC1"]


def test_strategy_implementation_audit_follows_current_rtl_spec(tmp_path: Path) -> None:
    source = tmp_path / "source"
    spec = tmp_path / "spec"
    csr = source / "src/main/scala/xiangshan/backend/fu/NewCSR/CSRCustom.scala"
    ctrl = source / "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala"
    predictor = source / "src/main/scala/xiangshan/frontend/bpu/Foo.scala"
    csr.parent.mkdir(parents=True)
    ctrl.parent.mkdir(parents=True)
    spec.mkdir()
    csr.write_text("val BPU_FLUSH_EN = RW(7).withReset(true.B)\n")
    ctrl.write_text("when(io.resetDone) { flushState := s_done }\n")
    predictor.write_text(
        "when(io.contextFlush.get) { state := 0.U }\n"
        "io.resetDone.get := !io.contextFlush.get\n"
    )
    (spec / "01-BPU刷新方案概览.md").write_text(
        "| **BPU_FLUSH_EN** | 7 | 1 | default on |\n"
        "状态机直接使用 resetDone，不再增加 `allResetDone` 锁存。\n"
    )

    rows = scope_module._strategy_implementation_audit(
        source,
        ["src/main/scala/xiangshan/frontend/bpu/Foo.scala"],
        spec,
    )

    by_item = {row["item"]: row for row in rows}
    assert by_item["BPU_FLUSH_EN 复位值"]["status"] == "IMPLEMENTED"
    assert by_item["allResetDone 锁存语义"]["status"] == "IMPLEMENTED"
    assert by_item["Foo"]["status"] == "IMPLEMENTED"


def test_strategy_implementation_audit_flags_stale_placeholder_overview(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    spec = tmp_path / "spec"
    csr = source / "src/main/scala/xiangshan/backend/fu/NewCSR/CSRCustom.scala"
    ctrl = source / "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala"
    predictor = source / "src/main/scala/xiangshan/frontend/bpu/Foo.scala"
    csr.parent.mkdir(parents=True)
    ctrl.parent.mkdir(parents=True)
    spec.mkdir()
    csr.write_text("val BPU_FLUSH_EN = RW(7).withReset(true.B)\n")
    ctrl.write_text("when(io.resetDone) { flushState := s_done }\n")
    predictor.write_text(
        "when(io.contextFlush.get) { state := 0.U }\n"
        "io.resetDone.get := !io.contextFlush.get\n"
    )
    (spec / "01-BPU刷新方案概览.md").write_text(
        "| **BPU_FLUSH_EN** | 7 | 1 | default on |\n"
        "不再增加 `allResetDone` 锁存。\n"
        "当前落地阶段暂不实现 02～10 中的子预测器真实刷新方案。\n"
    )

    rows = scope_module._strategy_implementation_audit(
        source,
        ["src/main/scala/xiangshan/frontend/bpu/Foo.scala"],
        spec,
    )

    assert any(row["status"] == "SPEC_INCONSISTENCY" for row in rows)


def test_approval_is_invalidated_when_modified_rtl_changes(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    delta = build_rtl_delta(baseline, modified)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, delta)

    first = approve_snapshot(snapshot, approver="reviewer", note="reviewed")
    second = approve_snapshot(snapshot, approver="reviewer", note="reviewed")
    assert first == second
    assert verify_snapshot(snapshot)["status"] == "PASS"

    (modified_path / "rtl/Bpu.sv").write_text(
        "module Bpu; wire y = a & enable & mode; endmodule\n"
    )
    result = verify_snapshot(snapshot)
    assert result["status"] == "BLOCKED"
    assert "stale:modified_build_id" in result["errors"]
    assert "stale:delta_sha256" in result["errors"]


def test_stale_candidate_cannot_be_approved(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, build_rtl_delta(baseline, modified))
    (modified_path / "rtl/Bpu.sv").write_text(
        "module Bpu; wire y = a & enable & mode; endmodule\n"
    )

    with pytest.raises(ApprovalError, match="modified build changed"):
        approve_snapshot(snapshot, approver="reviewer")


def test_agent_context_is_gated_and_delta_spec_must_assign_every_point(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    delta = build_rtl_delta(baseline, modified)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, delta)

    with pytest.raises(ApprovalError):
        build_agent_context(snapshot)

    approve_snapshot(snapshot, approver="reviewer")
    context = build_agent_context(snapshot)
    point_id = context["coverage_mapping_hunks"][0]["point_id"]
    assert context["baseline"]["mode"] == "STATIC_ONLY"
    assert context["baseline"]["must_not_run"] is True
    assert context["modified"]["mode"] == "ONLY_DYNAMIC_DUT"

    spec_path = tmp_path / "delta_spec.json"
    write_json(
        spec_path,
        {
            "schema": "frontend-delta-spec/v1",
            "pair_id": delta["pair_id"],
            "delta_sha256": delta["delta_sha256"],
            "feature_groups": [
                {
                    "fg_id": "FG-BPU",
                    "title": "BPU delta",
                    "features": [
                        {
                            "fc_id": "FC-BPU-001",
                            "title": "enable affects output",
                            "intent_status": "INFERRED",
                            "delta_point_ids": [point_id],
                            "occurrence": {"event": "enable"},
                            "semantic_checkers": [{"checker_id": "CK-BPU-001"}],
                        }
                    ],
                }
            ],
            "invariants": [
                {
                    "assertion_id": "AS-BPU-001",
                    "scope": "Bpu",
                    "property": "no update while disabled",
                    "attempt_condition": "disabled",
                }
            ],
            "unresolved_delta_point_ids": [],
        },
    )
    result = validate_delta_spec(snapshot, spec_path)
    assert result["status"] == "PASS"
    assert result["assigned_point_count"] == 1

    chunks = split_agent_context(snapshot, tmp_path / "chunks", max_hunks=1)
    assert chunks["hunk_count"] == 1
    assert chunks["chunk_count"] == 1
    chunk = (tmp_path / "chunks/chunks/0001_Bpu_001.json").read_text()
    assert '"baseline_mode": "STATIC_ONLY"' in chunk
    assert "before_units" not in chunk

    partial_path = tmp_path / "partial_spec.json"
    write_json(
        partial_path,
        {
            "schema": "frontend-delta-partial-spec/v1",
            "pair_id": delta["pair_id"],
            "delta_sha256": delta["delta_sha256"],
            "chunk_id": "0001_Bpu_001",
            "feature_groups": [
                {
                    "fg_id": "FG-0001-BPU",
                    "features": [
                        {
                            "fc_id": "FC-0001-BPU-001",
                            "critical": True,
                            "observability": "OBSERVABLE",
                            "delta_point_ids": [point_id],
                            "occurrence": {"event": "enable"},
                            "semantic_checkers": [
                                {
                                    "checker_id": "CK-0001-I",
                                    "layer": "INTERNAL_PROTOCOL",
                                    "attempt_condition": "enable",
                                    "pass_condition": "internal update",
                                },
                                {
                                    "checker_id": "CK-0001-E",
                                    "layer": "EXTERNAL_BEHAVIOR",
                                    "attempt_condition": "lookup",
                                    "pass_condition": "prediction changes",
                                },
                            ],
                        }
                    ],
                }
            ],
            "invariants": [
                {
                    "assertion_id": "AS-0001-001",
                    "attempt_condition": "not enable",
                    "property": "state is stable",
                }
            ],
            "unresolved_delta_point_ids": [],
        },
    )
    partial_result = validate_partial_spec(
        snapshot,
        tmp_path / "chunks/chunks/0001_Bpu_001.json",
        partial_path,
    )
    assert partial_result["status"] == "PASS"


def test_impact_reuses_stable_points_but_invalidates_new_dut_results(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu;\nwire y = a;\nendmodule\n"},
    )
    modified_one_path = _make_build(
        tmp_path / "modified-one",
        {"Bpu.sv": "module Bpu;\nwire y = a & enable;\nendmodule\n"},
    )
    modified_two_path = _make_build(
        tmp_path / "modified-two",
        {
            "Bpu.sv": (
                "// line movement must not change the existing point\n"
                "module Bpu;\nwire y = a & enable;\nwire z = mode;\nendmodule\n"
            )
        },
    )
    baseline = snapshot_build(baseline_path)
    first = build_rtl_delta(baseline, snapshot_build(modified_one_path))
    second = build_rtl_delta(baseline, snapshot_build(modified_two_path))

    impact = build_impact(second, first)

    assert impact["reused_delta_point_ids"] == []
    assert len(impact["rebased_delta_points"]) == 1
    assert len(impact["new_delta_point_ids"]) == 1
    assert impact["dynamic_results_reusable"] is False
    assert impact["dynamic_result_policy"] == "STALE_DIFFERENT_MODIFIED_BUILD"
    assert impact["required_actions"]["signoff_requires_full_modified_regression"] is True
    assert impact["affected_modules"] == ["Bpu"]


def test_merge_partial_specs_requires_all_chunks_and_validates_output(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    delta = build_rtl_delta(baseline, modified)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, delta)
    approve_snapshot(snapshot, approver="reviewer")

    chunks_dir = snapshot / "agent_chunks"
    index = split_agent_context(snapshot, chunks_dir, max_hunks=1)
    chunk_path = chunks_dir / index["chunks"][0]["path"]
    point_id = index["chunks"][0]["point_ids"][0]
    partial_path = tmp_path / "partial.json"
    write_json(
        partial_path,
        {
            "schema": "frontend-delta-partial-spec/v1",
            "pair_id": delta["pair_id"],
            "delta_sha256": delta["delta_sha256"],
            "chunk_id": index["chunks"][0]["chunk_id"],
            "feature_groups": [
                {
                    "fg_id": "FG-BPU",
                    "title": "BPU delta",
                    "features": [
                        {
                            "fc_id": "FC-BPU-001",
                            "title": "enable affects output",
                            "intent_status": "INFERRED",
                            "critical": True,
                            "observability": "OBSERVABLE",
                            "delta_point_ids": [point_id],
                            "occurrence": {"event": "enable"},
                            "semantic_checkers": [
                                {
                                    "checker_id": "CK-BPU-I",
                                    "layer": "INTERNAL_PROTOCOL",
                                    "attempt_condition": "enable",
                                    "pass_condition": "internal update",
                                },
                                {
                                    "checker_id": "CK-BPU-E",
                                    "layer": "EXTERNAL_BEHAVIOR",
                                    "attempt_condition": "lookup",
                                    "pass_condition": "prediction changes",
                                },
                            ],
                        }
                    ],
                }
            ],
            "invariants": [
                {
                    "assertion_id": "AS-BPU-001",
                    "scope": "Bpu",
                    "attempt_condition": "disabled",
                    "property": "state is stable",
                }
            ],
            "unresolved_delta_point_ids": [],
        },
    )

    output = tmp_path / "delta_spec.json"
    result = merge_partial_specs(snapshot, [partial_path], output)
    assert result["status"] == "PASS"
    assert result["assigned_point_count"] == 1
    assert read_json(output)["schema"] == "frontend-delta-spec/v1"

    previous_partial_dir = tmp_path / "previous_partials"
    previous_partial_path = previous_partial_dir / index["chunks"][0]["chunk_id"] / "partial_spec.json"
    write_json(previous_partial_path, read_json(partial_path))
    reuse_dir = tmp_path / "reused_partials"
    reuse = reuse_unchanged_partial_specs(
        snapshot,
        snapshot,
        previous_partial_dir,
        reuse_dir,
    )
    assert len(reuse["reused_chunks"]) == 1
    assert reuse["pending_chunks"] == []
    assert (reuse_dir / index["chunks"][0]["chunk_id"] / "partial_spec.json").is_file()

    index["chunks"].append(
        {
            "chunk_id": "0002_missing_001",
            "path": "chunks/0002_missing_001.json",
            "point_ids": ["DP-missing"],
            "hunk_count": 1,
        }
    )
    write_json(chunks_dir / "chunk_index.json", index)
    with pytest.raises(DeltaSpecError, match="missing-chunks"):
        merge_partial_specs(snapshot, [partial_path], tmp_path / "incomplete.json")

    with pytest.raises(DeltaSpecError, match="no partial specs supplied"):
        merge_partial_specs(snapshot, [], tmp_path / "missing.json")


def test_extract_delta_coverage_separates_metric_kinds_and_writes_html(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    delta = build_rtl_delta(baseline, modified)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, delta)
    approve_snapshot(snapshot, approver="reviewer")

    source = modified_path / "rtl/Bpu.sv"
    prefix = "\x01"
    suffix = "\x02"
    dat_a = tmp_path / "a.dat"
    dat_b = tmp_path / "b.dat"
    rows_a = [
        f"C '{prefix}f{suffix}{source}{prefix}l{suffix}1{prefix}t{suffix}line' 1\n",
        f"C '{prefix}f{suffix}{source}{prefix}l{suffix}1{prefix}t{suffix}branch' 0\n",
    ]
    rows_b = [
        f"C '{prefix}f{suffix}{source}{prefix}l{suffix}1{prefix}t{suffix}expr' 2\n",
        f"C '{prefix}f{suffix}{source}{prefix}l{suffix}1{prefix}t{suffix}toggle' 3\n",
    ]
    dat_a.write_text("# SystemC::Coverage-3\n" + "".join(rows_a))
    dat_b.write_text("# SystemC::Coverage-3\n" + "".join(rows_b))

    output = tmp_path / "coverage.json"
    html = tmp_path / "coverage.html"
    report = extract_delta_coverage(snapshot, [dat_a, dat_b], output, output_html=html)
    assert report["status"] == "PASS"
    assert report["signoff_status"] == "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
    assert report["static_delta_point_count"] == 1
    assert report["instrumented_delta_point_count"] == 1
    assert report["code_coverage"]["line"]["hit"] == 1
    assert report["code_coverage"]["branch"]["hit"] == 0
    assert report["code_coverage"]["expr"]["hit"] == 1
    assert report["code_coverage"]["toggle"]["hit"] == 1
    assert report["incremental_code_coverage"]["definition"] == (
        "COMPLETE_DYNAMIC_EXECUTABLE_SYSTEMVERILOG_SYNTAX_UNITS"
    )
    assert report["delta_syntax_units"]
    assert report["module_coverage"][0]["name"] == "Bpu.sv"
    assert report["module_coverage"][0]["metrics"]["branch"]["miss"] == 1
    html_text = html.read_text()
    assert "Frontend 增量覆盖率" in html_text
    assert "动态增量代码" in html_text
    assert "分类与静态审计" in html_text
    assert "正式增量代码覆盖率" in html_text
    assert "原生 Verilator 行证据" in html_text
    assert "增量结构变更" in html_text
    assert "综合原生覆盖点" not in html_text
    assert ".unit.covered{border-left-color:var(--green)}" in html_text
    assert ".unit.partial{border-left-color:var(--yellow)}" in html_text
    assert ".unit.uncovered{border-left-color:var(--red)}" in html_text
    assert ".file-tree{overflow:auto;flex:1;min-height:0}" in html_text
    assert "基本块推导" not in html_text
    assert "紫色" not in html_text
    assert "最近控制范围" in html_text


def test_dynamic_evidence_is_build_bound_and_distinguishes_vacuous(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    delta = build_rtl_delta(baseline, modified)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, delta)
    approve_snapshot(snapshot, approver="reviewer")
    point_id = next(
        item["point_id"]
        for item in delta["delta_points"]
        if item["eligible_for_coverage_mapping"]
    )
    spec = {
        "schema": "frontend-delta-spec/v1",
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "feature_groups": [
            {
                "fg_id": "FG-BPU",
                "title": "BPU",
                "features": [
                    {
                        "fc_id": "FC-BPU-001",
                        "title": "enable",
                        "intent_status": "INFERRED",
                        "delta_point_ids": [point_id],
                        "occurrence": {"event": "enable", "signals": ["enable"]},
                        "semantic_checkers": [
                            {
                                "checker_id": "CK-BPU-001",
                                "layer": "INTERNAL_PROTOCOL",
                                "attempt_condition": "enable",
                                "pass_condition": "y follows enable",
                                "required_signals": ["enable", "y"],
                            }
                        ],
                    }
                ],
            }
        ],
        "invariants": [
            {
                "assertion_id": "AS-BPU-001",
                "scope": "Bpu",
                "attempt_condition": "clock",
                "property": "stable",
            }
        ],
        "unresolved_delta_point_ids": [],
    }
    spec_path = tmp_path / "delta_spec.json"
    write_json(spec_path, spec)
    evidence_path = tmp_path / "evidence.json"
    create_evidence_template(snapshot, spec_path, evidence_path, run_id="run-1")
    assert validate_dynamic_evidence(snapshot, spec_path, evidence_path)["status"] == "PASS"

    payload = read_json(evidence_path)
    payload["functional_features"][0].update({"status": "HIT", "occurrence_count": 1})
    payload["semantic_checkers"][0].update(
        {"status": "PASS", "attempts": 1, "passes": 1, "failures": 0}
    )
    payload["invariants"][0]["status"] = "VACUOUS"
    write_json(evidence_path, payload)
    assert validate_dynamic_evidence(snapshot, spec_path, evidence_path)["status"] == "PASS"

    payload["semantic_checkers"][0]["status"] = "PASS"
    payload["semantic_checkers"][0]["attempts"] = 0
    write_json(evidence_path, payload)
    result = validate_dynamic_evidence(snapshot, spec_path, evidence_path)
    assert result["status"] == "BLOCKED"
    assert "invalid-pass:CK-BPU-001" in result["errors"]


def test_run_manifest_and_observability_audit_are_explicitly_bound(tmp_path: Path) -> None:
    baseline_path = _make_build(
        tmp_path / "baseline",
        {"Bpu.sv": "module Bpu; wire y = a; endmodule\n"},
    )
    modified_path = _make_build(
        tmp_path / "modified",
        {"Bpu.sv": "module Bpu; wire y = a & enable; endmodule\n"},
    )
    baseline = snapshot_build(baseline_path)
    modified = snapshot_build(modified_path)
    delta = build_rtl_delta(baseline, modified)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, baseline, modified, delta)
    approve_snapshot(snapshot, approver="reviewer")
    point_id = next(
        item["point_id"]
        for item in delta["delta_points"]
        if item["eligible_for_coverage_mapping"]
    )
    spec_path = tmp_path / "delta_spec.json"
    write_json(
        spec_path,
        {
            "schema": "frontend-delta-spec/v1",
            "pair_id": delta["pair_id"],
            "delta_sha256": delta["delta_sha256"],
            "feature_groups": [
                {
                    "fg_id": "FG",
                    "title": "feature",
                    "features": [
                        {
                            "fc_id": "FC",
                            "title": "feature",
                            "intent_status": "UNKNOWN",
                            "delta_point_ids": [point_id],
                            "occurrence": {"event": "enable", "signals": ["enable"]},
                            "semantic_checkers": [
                                {
                                    "checker_id": "CK",
                                    "layer": "INTERNAL_PROTOCOL",
                                    "attempt_condition": "enable",
                                    "pass_condition": "y",
                                    "required_signals": ["enable"],
                                }
                            ],
                        }
                    ],
                }
            ],
            "invariants": [],
            "unresolved_delta_point_ids": [],
        },
    )
    audit_path = tmp_path / "audit.json"
    audit = audit_observability(snapshot, spec_path, audit_path)
    assert audit["status"] == "ACTION_REQUIRED"
    assert audit["summary"]

    coverage_dir = tmp_path / "coverage"
    functional_dir = tmp_path / "funcov"
    coverage_dir.mkdir()
    functional_dir.mkdir()
    manifest = tmp_path / "run_manifest.json"
    record_run_manifest(
        snapshot,
        manifest,
        run_id="run-1",
        coverage_dir=coverage_dir,
        functional_dir=functional_dir,
        state="RUNNING",
    )
    record_run_manifest(
        snapshot,
        manifest,
        run_id="run-1",
        coverage_dir=coverage_dir,
        functional_dir=functional_dir,
        state="FINISHED",
        pytest_rc=0,
    )
    dat = coverage_dir / "v.dat"
    dat.write_text("# coverage\n")
    assert validate_run_manifest(snapshot, manifest, [dat], functional_dir)["status"] == "PASS"


def test_delta_line_model_distinguishes_all_hit_uncovered_uninstrumented_and_deleted(
    tmp_path: Path,
) -> None:
    modified_rtl = tmp_path / "modified" / "rtl"
    baseline_rtl = tmp_path / "baseline" / "rtl"
    modified_rtl.mkdir(parents=True)
    baseline_rtl.mkdir(parents=True)
    (modified_rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_ff @(posedge clock) q <= d;\n"
        "if (enable) q <= d;\n"
        "assign next_q = q;\n"
        "q <= q;\n"
        "endmodule\n"
    )
    (baseline_rtl / "Bpu.sv").write_text("module Bpu;\nold_state <= d;\nendmodule\n")
    delta = {
        "delta_points": [
            {
                "point_id": "DP-HIT",
                "change_kind": "insert",
                "path": "rtl/Bpu.sv",
                "modified_lines": {"start": 2, "end": 2},
                "eligible_for_coverage_mapping": True,
                "modules": ["Bpu"],
                "source_mappings": [],
            },
            {
                "point_id": "DP-MISS",
                "change_kind": "replace",
                "path": "rtl/Bpu.sv",
                "modified_lines": {"start": 3, "end": 3},
                "eligible_for_coverage_mapping": True,
                "modules": ["Bpu"],
                "source_mappings": [],
            },
            {
                "point_id": "DP-NO-INSTRUMENT",
                "change_kind": "insert",
                "path": "rtl/Bpu.sv",
                "modified_lines": {"start": 4, "end": 4},
                "eligible_for_coverage_mapping": True,
                "modules": ["Bpu"],
                "source_mappings": [],
            },
            {
                "point_id": "DP-NO-EVIDENCE",
                "change_kind": "insert",
                "path": "rtl/Bpu.sv",
                "modified_lines": {"start": 5, "end": 5},
                "eligible_for_coverage_mapping": True,
                "modules": ["Bpu"],
                "source_mappings": [],
            },
            {
                "point_id": "DP-DELETE",
                "change_kind": "delete",
                "path": "rtl/Bpu.sv",
                "baseline_lines": {"start": 2, "end": 2},
                "eligible_for_coverage_mapping": False,
                "modules": ["Bpu"],
                "source_mappings": [],
            },
        ]
    }
    points = [
        {"path": "rtl/Bpu.sv", "line": 2, "kind": "line", "hit": True, "waived": False},
        {"path": "rtl/Bpu.sv", "line": 3, "kind": "line", "hit": True, "waived": False},
        {"path": "rtl/Bpu.sv", "line": 3, "kind": "line", "hit": False, "waived": False},
        {"path": "rtl/Bpu.sv", "line": 3, "kind": "branch", "hit": False, "waived": False},
        {"path": "rtl/Bpu.sv", "line": 4, "kind": "expr", "hit": True, "waived": False},
    ]
    model = build_delta_line_model(delta, points, modified_rtl, baseline_rtl)
    by_line = {row["line"]: row for row in model["lines"]}
    assert by_line[2]["display_status"] == "COVERED"
    assert by_line[2]["execution_evidence"]["classification"] == "DIRECT_LINE_COVERAGE"
    assert by_line[3]["display_status"] == "UNCOVERED"
    assert by_line[4]["display_status"] == "UNINSTRUMENTED"
    assert by_line[4]["execution_evidence"]["classification"] == "INDIRECT_COVERAGE_EVIDENCE"
    assert by_line[5]["display_status"] == "UNINSTRUMENTED"
    assert by_line[5]["execution_evidence"]["classification"] == "NO_COVERAGE_EVIDENCE"
    assert model["summary"]["COVERED"] == 1
    assert model["summary"]["UNCOVERED"] == 1
    assert model["summary"]["UNINSTRUMENTED"] == 2
    assert model["deletions"][0]["point_id"] == "DP-DELETE"

    points[0]["waived"] = True
    waived_model = build_delta_line_model(delta, points, modified_rtl, baseline_rtl)
    assert {row["line"]: row for row in waived_model["lines"]}[2]["display_status"] == "N/A"


def test_source_identity_side_gate_requires_clean_baseline_but_allows_modified_patch(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    build_root = tmp_path / "build"
    (build_root / "rtl").mkdir(parents=True)
    (build_root / "rtl/FrontendTop.fir").write_text(
        "module Frontend @[{}{} 1:1]\n".format(source_root, "/src/main/scala/Frontend.scala")
    )
    source = {
        "root": str(source_root),
        "head": "a" * 40,
        "tracked_dirty": False,
        "untracked_source_files": [],
        "nested_repositories": [],
    }
    build = {"build_root": str(build_root)}
    assert _side_validation(source, build, require_clean=True)["status"] == "PASS"

    dirty = dict(source, tracked_dirty=True)
    result = _side_validation(dirty, build, require_clean=True)
    assert result["status"] == "BLOCKED"
    assert "baseline-tracked-worktree-dirty" in result["errors"]
    assert _side_validation(dirty, build, require_clean=False)["status"] == "PASS"

    untracked = dict(
        source,
        untracked_source_files=[
            {"path": "src/main/scala/New.scala", "sha256": "1" * 64}
        ],
    )
    result = _side_validation(untracked, build, require_clean=True)
    assert "baseline-source-untracked-files" in result["errors"]

    allowed = _side_validation(
        untracked,
        build,
        require_clean=True,
        allowed_untracked_sources={
            "src/main/scala/New.scala": untracked["untracked_source_files"][0]["sha256"]
        },
    )
    assert allowed["status"] == "PASS"
    assert allowed["verified_harness_overlays"] == [
        {
            "path": "src/main/scala/New.scala",
            "sha256": untracked["untracked_source_files"][0]["sha256"],
            "purpose": "VERIFICATION_HARNESS_OVERLAY",
        }
    ]

    mismatched = _side_validation(
        untracked,
        build,
        require_clean=True,
        allowed_untracked_sources={"src/main/scala/New.scala": "0" * 64},
    )
    assert mismatched["status"] == "BLOCKED"
    assert mismatched["harness_overlay_errors"] == [
        "sha256-mismatch:src/main/scala/New.scala"
    ]


def test_source_identity_accepts_main_root_when_dependency_has_more_locators(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    dependency_root = source_root / "rocket-chip"
    build_root = tmp_path / "build"
    (build_root / "rtl").mkdir(parents=True)
    (build_root / "rtl/FrontendTop.fir").write_text(
        "module Main @[{}{} 1:1]\n".format(
            source_root, "/src/main/scala/Main.scala"
        )
        + "".join(
            "module Dep{} @[{}{} 1:1]\n".format(
                index, dependency_root, "/src/main/scala/Dep.scala"
            )
            for index in range(3)
        )
    )
    source = {
        "root": str(source_root),
        "head": "a" * 40,
        "tracked_dirty": False,
        "untracked_source_files": [],
        "nested_repositories": [],
    }

    result = _side_validation(source, {"build_root": str(build_root)}, require_clean=True)

    assert result["status"] == "PASS"
    assert result["firrtl_source_root"]["path"] == str(dependency_root)
    assert result["firrtl_source_root"]["validated_source_root_locator_count"] == 1


def test_branch_statement_range_is_auxiliary_evidence_without_changing_native_line_color(
    tmp_path: Path,
) -> None:
    modified_rtl = tmp_path / "modified/rtl"
    baseline_rtl = tmp_path / "baseline/rtl"
    modified_rtl.mkdir(parents=True)
    baseline_rtl.mkdir(parents=True)
    (modified_rtl / "Bpu.sv").write_text(
        "module Bpu;\nif (flush) begin\nstate <= 0;\nend\nendmodule\n"
    )
    (baseline_rtl / "Bpu.sv").write_text("module Bpu;\nendmodule\n")
    delta = {
        "delta_points": [
            {
                "point_id": "DP-BLOCK",
                "change_kind": "insert",
                "path": "rtl/Bpu.sv",
                "modified_lines": {"start": 2, "end": 3},
                "eligible_for_coverage_mapping": True,
                "modules": ["Bpu"],
                "source_mappings": [],
            }
        ]
    }
    points = [
        {
            "coverage_point_id": "CP-BRANCH",
            "path": "rtl/Bpu.sv",
            "line": 1,
            "kind": "branch",
            "hit": True,
            "count": 1,
            "waived": False,
            "statement_range": {"start": 2, "end": 3},
            "branch_arm": "if",
        }
    ]
    model = build_delta_line_model(
        delta,
        [],
        modified_rtl,
        baseline_rtl,
        branch_span_evidence=points,
    )
    by_line = {row["line"]: row for row in model["lines"]}
    assert by_line[2]["display_status"] == "UNINSTRUMENTED"
    assert by_line[2]["visual_status"] == "UNINSTRUMENTED"
    assert by_line[3]["display_status"] == "UNINSTRUMENTED"
    assert by_line[3]["visual_status"] == "UNINSTRUMENTED"
    assert by_line[3]["execution_evidence"]["classification"] == "BRANCH_RANGE_EXECUTED"


def _syntax_delta(path: str, start: int, end: int) -> dict[str, object]:
    return {
        "delta_points": [
            {
                "point_id": "DP-SYNTAX",
                "change_kind": "replace",
                "path": path,
                "modified_lines": {"start": start, "end": end},
                "eligible_for_coverage_mapping": True,
                "modules": [Path(path).stem],
                "source_mappings": [],
            }
        ]
    }


def _syntax_point(
    *,
    line: int,
    kind: str,
    hit: bool,
    arm: str | None = None,
    statement_range: tuple[int, int] | None = None,
) -> dict[str, object]:
    return {
        "coverage_point_id": f"CP-{kind}-{line}-{arm or 'point'}",
        "path": "rtl/Bpu.sv",
        "line": line,
        "kind": kind,
        "hit": hit,
        "count": 3 if hit else 0,
        "waived": False,
        "description": arm or kind,
        "branch_arm": arm,
        "statement_range": (
            None
            if statement_range is None
            else {"start": statement_range[0], "end": statement_range[1]}
        ),
    }


def test_delta_syntax_model_expands_a_changed_multiline_assignment(tmp_path: Path) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_comb begin\n"
        "  next_state = select ?\n"
        "    first_value :\n"
        "    second_value;\n"
        "end\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 4, 4),
        [_syntax_point(line=3, kind="line", hit=True)],
        rtl,
    )
    executable = [unit for unit in model["units"] if unit["included_in_denominator"]]
    assert [(unit["kind"], unit["start"], unit["end"]) for unit in executable] == [
        ("ASSIGNMENT", 3, 5)
    ]
    assert executable[0]["changed_lines"] == [4]
    assert executable[0]["status"] == "COVERED"
    assert executable[0]["coverage_category"] == "DYNAMIC_EXECUTABLE"


def test_delta_syntax_model_condition_only_does_not_count_unchanged_bodies(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_ff @(posedge clock) begin\n"
        "  if (flush && valid) begin\n"
        "    state <= 0;\n"
        "  end else begin\n"
        "    state <= next_state;\n"
        "  end\n"
        "end\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 3, 3),
        [
            _syntax_point(line=3, kind="branch", hit=True, arm="if", statement_range=(3, 4)),
            _syntax_point(line=3, kind="branch", hit=True, arm="else", statement_range=(5, 7)),
        ],
        rtl,
    )
    executable = [unit for unit in model["units"] if unit["included_in_denominator"]]
    assert [(unit["kind"], unit["start"], unit["end"]) for unit in executable] == [
        ("DECISION", 3, 3)
    ]
    assert executable[0]["status"] == "COVERED"
    assert {line["line"] for line in executable[0]["context_lines"]} == {3, 4, 5, 6, 7}


def test_delta_syntax_model_new_if_else_tracks_partial_decision_and_statements(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_ff @(posedge clock) begin\n"
        "  if (flush) begin\n"
        "    state <= 0;\n"
        "  end else begin\n"
        "    state <= next_state;\n"
        "  end\n"
        "end\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 3, 7),
        [
            _syntax_point(line=3, kind="branch", hit=True, arm="if", statement_range=(3, 4)),
            _syntax_point(line=3, kind="branch", hit=False, arm="else", statement_range=(5, 7)),
        ],
        rtl,
    )
    executable = [unit for unit in model["units"] if unit["included_in_denominator"]]
    by_kind_and_line = {(unit["kind"], unit["start"]): unit for unit in executable}
    assert by_kind_and_line[("DECISION", 3)]["status"] == "PARTIAL"
    assert by_kind_and_line[("ASSIGNMENT", 4)]["status"] == "COVERED"
    assert by_kind_and_line[("ASSIGNMENT", 6)]["status"] == "UNCOVERED"
    assert model["coverage"]["hit"] == 1
    assert model["coverage"]["total"] == 3
    assert model["coverage"]["partial"] == 1
    assert model["coverage"]["uncovered"] == 1


def test_delta_syntax_model_case_arms_are_tracked_independently(tmp_path: Path) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_comb begin\n"
        "  case (state)\n"
        "    2'd0: next_state = idle;\n"
        "    2'd1: next_state = busy;\n"
        "    default: next_state = error;\n"
        "  endcase\n"
        "end\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 3, 6),
        [
            _syntax_point(line=3, kind="branch", hit=True, arm="2'd0", statement_range=(4, 4)),
            _syntax_point(line=3, kind="branch", hit=False, arm="2'd1", statement_range=(5, 5)),
            _syntax_point(line=3, kind="branch", hit=True, arm="default", statement_range=(6, 6)),
        ],
        rtl,
    )
    executable = [unit for unit in model["units"] if unit["included_in_denominator"]]
    decision = next(unit for unit in executable if unit["kind"] == "DECISION")
    assignments = {unit["start"]: unit for unit in executable if unit["kind"] == "ASSIGNMENT"}

    assert decision["decision_kind"] == "CASE"
    assert decision["status"] == "PARTIAL"
    assert {arm["name"]: arm["status"] for arm in decision["arms"]} == {
        "2'd0": "COVERED",
        "2'd1": "UNCOVERED",
        "default": "COVERED",
    }
    assert assignments[4]["status"] == "COVERED"
    assert assignments[5]["status"] == "UNCOVERED"
    assert assignments[6]["status"] == "COVERED"


def test_delta_syntax_model_structural_change_is_outside_dynamic_denominator(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu(\n"
        "  input logic context_flush\n"
        ");\n"
        "Child child (\n"
        "  .extra_reset(context_flush)\n"
        ");\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 2, 5),
        [],
        rtl,
    )
    assert model["coverage"]["total"] == 0
    assert model["coverage"]["structural_change_count"] >= 1
    assert all(not unit["included_in_denominator"] for unit in model["units"])
    structural_kinds = {unit["structural_kind"] for unit in model["structural_changes"]}
    assert "PORT_DECLARATION" in structural_kinds
    assert "INSTANCE_CONNECTION" in structural_kinds


def test_delta_syntax_model_toggle_only_is_not_covered(tmp_path: Path) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_ff @(posedge clock) state <= next_state;\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 2, 2),
        [_syntax_point(line=2, kind="toggle", hit=True)],
        rtl,
    )
    executable = [unit for unit in model["units"] if unit["included_in_denominator"]]
    assert executable[0]["status"] == "NO_RELIABLE_EVIDENCE"
    assert executable[0]["coverage_category"] == "DYNAMIC_EXECUTABLE"
    assert executable[0]["evidence"]["toggle_points"]
    assert model["coverage"]["hit"] == 0


def test_delta_syntax_model_continuous_dataflow_is_classified_outside_denominator(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "wire next_valid = flush ? 1'b0 : valid;\n"
        "assign next_state = flush ? 2'b0 : state;\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 2, 3),
        [
            _syntax_point(line=2, kind="expr", hit=True),
            _syntax_point(line=3, kind="expr", hit=True),
        ],
        rtl,
    )
    dataflow = model["continuous_dataflow_changes"]

    assert len(dataflow) == 2
    assert model["coverage"]["total"] == 0
    assert model["coverage"]["continuous_dataflow_count"] == 2
    assert all(unit["status"] == "CONTINUOUS_DATAFLOW" for unit in dataflow)
    assert all(unit["evidence_status"] == "COVERED" for unit in dataflow)
    assert all(not unit["included_in_denominator"] for unit in dataflow)


def test_delta_syntax_model_initial_block_is_not_runtime_coverage(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "initial begin\n"
        "  if (RANDOMIZE) begin\n"
        "    state <= 0;\n"
        "  end\n"
        "end\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 3, 4),
        [],
        rtl,
    )
    initialization = model["initialization_changes"]

    assert {(unit["kind"], unit["start"]) for unit in initialization} == {
        ("DECISION", 3),
        ("ASSIGNMENT", 4),
    }
    assert model["coverage"]["total"] == 0
    assert model["coverage"]["initialization_only_count"] == 2
    assert all(unit["status"] == "INITIALIZATION_ONLY" for unit in initialization)
    assert all(not unit["included_in_denominator"] for unit in initialization)


def test_delta_syntax_model_inherits_line_statement_range_into_if_body(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_ff @(posedge clock) begin\n"
        "  if (flush) begin\n"
        "    state <= 0;\n"
        "    valid <= 0;\n"
        "  end\n"
        "end\n"
        "endmodule\n"
    )
    model = build_delta_syntax_model(
        _syntax_delta("rtl/Bpu.sv", 3, 5),
        [
            _syntax_point(
                line=3,
                kind="line",
                hit=True,
                arm="elsif",
                statement_range=(3, 5),
            )
        ],
        rtl,
    )
    executable = [unit for unit in model["units"] if unit["included_in_denominator"]]
    assignments = [unit for unit in executable if unit["kind"] == "ASSIGNMENT"]

    assert len(assignments) == 2
    assert all(unit["status"] == "COVERED" for unit in assignments)
    assert all(unit["evidence"]["primary_kind"] == "control" for unit in assignments)
    assert all(
        unit["evidence"]["controlling_execution_points"][0]["kind"] == "line"
        for unit in assignments
    )


def test_delta_syntax_model_uses_nearest_nested_control_evidence(
    tmp_path: Path,
) -> None:
    rtl = tmp_path / "modified/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Bpu.sv").write_text(
        "module Bpu;\n"
        "always_ff @(posedge clock) begin\n"
        "  if (outer) begin\n"
        "    if (inner) begin\n"
        "      state <= 0;\n"
        "    end\n"
        "  end\n"
        "end\n"
        "endmodule\n"
    )
    delta = _syntax_delta("rtl/Bpu.sv", 3, 5)
    outer = _syntax_point(
        line=3,
        kind="line",
        hit=True,
        arm="elsif",
        statement_range=(3, 7),
    )
    inner = _syntax_point(
        line=4,
        kind="line",
        hit=False,
        arm="elsif",
        statement_range=(4, 6),
    )

    model = build_delta_syntax_model(delta, [outer, inner], rtl)
    assignment = next(
        unit for unit in model["units"] if unit["kind"] == "ASSIGNMENT"
    )
    assert assignment["status"] == "UNCOVERED"
    assert assignment["controlling_decision"]["header_start"] == 4
    assert assignment["evidence"]["points"][0]["line"] == 4

    missing_inner = build_delta_syntax_model(delta, [outer], rtl)
    assignment = next(
        unit for unit in missing_inner["units"] if unit["kind"] == "ASSIGNMENT"
    )
    assert assignment["status"] == "NO_RELIABLE_EVIDENCE"
    assert assignment["evidence"]["points"] == []


def test_funcov_merge_preserves_binding_and_rejects_mixed_runs(tmp_path: Path) -> None:
    from env.functional_coverage import FunctionalCoverageRecorder
    binding = {'pair_id': 'pair', 'modified_build_id': 'build', 'run_id': 'run', 'baseline_dynamic_run': False}
    paths = [tmp_path / 'a.funcov.json', tmp_path / 'b.funcov.json']
    for path in paths:
        write_json(path, {'definitions': [], 'hits': {}, 'run_binding': binding, 'checker_status': 'PASS'})
    merged = FunctionalCoverageRecorder.merge_raw_files(paths, artifact_tag='merged', output_dir=tmp_path)
    assert merged.run_binding == binding
    merged.write_artifacts()
    assert coverage_module._functional_summary(tmp_path, expected_pair_id='pair', expected_modified_build_id='build')['status'] == 'BOUND_TO_MODIFIED_BUILD'
    for other in (None, binding | {'run_id': 'other'}, binding | {'modified_build_id': 'other'}):
        write_json(paths[1], {'definitions': [], 'hits': {}, 'run_binding': other})
        with pytest.raises(ValueError, match='run_binding'):
            FunctionalCoverageRecorder.merge_raw_files(paths, artifact_tag='merged', output_dir=tmp_path)


def _function_point_fixture(tmp_path: Path):
    import xml.etree.ElementTree as ET
    from ucagent_delta.function_points import digest, documented_points
    run = tmp_path / 'abtb_run'
    (run / 'junit').mkdir(parents=True)
    proof_dir = run / 'proof/abtb_remaining_rtl'
    proof_dir.mkdir(parents=True)
    spec, test = tmp_path / 'abtb.md', tmp_path / 'test_abtb_functions.py'
    spec.write_text('## Pipeline\n' + ''.join(f'| ABTB-{i:02d} point{i} | trigger | expect |\n' for i in range(1, 40)))
    test.write_text('# collected test source\n')
    sources = {str(p): digest(p) for p in (spec, test)}
    write_json(proof_dir / 'source_binding.json', {'source_sha256': sources})
    write_json(run / 'run_manifest.json', {'pair_id': 'pair', 'modified_build_id': 'build', 'run_id': run.name, 'baseline_dynamic_run': False})
    suite = ET.Element('testsuite')
    planned = []
    for i in range(1, 40):
        point = f'ABTB-{i:02d}'
        for variant in (('conditional', 'jump') if i == 24 else ('main',)):
            name = f'test_dut[{point}-{variant}]'
            planned.append({'test': name, 'points': [point]})
            node = ET.SubElement(suite, 'testcase', name=name)
            props = ET.SubElement(node, 'properties')
            ET.SubElement(props, 'property', name='function_points', value=point)
            ET.SubElement(props, 'property', name='coverage_kind', value='dut_boundary' if i == 25 else 'dut')
            if i == 25:
                proof = proof_dir / 'ABTB-25.proof.json'
                write_json(proof_dir / 'stimulus.json', {'cycles': [{}]})
                (proof_dir / 'samples.jsonl').write_text('{"before": {}, "after": {}}\n')
                write_json(proof, {'status': 'PASS', 'point': point, 'stimulus': 'stimulus.json',
                                  'samples': 'samples.jsonl', 'source_binding': 'source_binding.json'})
                ET.SubElement(props, 'property', name='boundary_proof', value=str(proof))
    ET.ElementTree(suite).write(run / 'junit/abtb.xml')
    return run, {'points': documented_points(spec), 'tests': planned, 'source_sha256': sources}, suite


def test_function_points_require_every_planned_variant_and_valid_proof(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET
    from ucagent_delta.function_points import build_report
    run, plan, suite = _function_point_fixture(tmp_path)
    report = build_report(run, plan)
    assert (report['hit'], report['total'], report['formal_signoff']) == (39, 39, False)
    suite.remove(next(n for n in suite if n.get('name') == 'test_dut[ABTB-24-jump]'))
    ET.ElementTree(suite).write(run / 'junit/abtb.xml')
    partial = build_report(run, plan)
    assert partial['hit'] == 38
    assert next(p for p in partial['points'] if p['point'] == 'ABTB-24')['missing_tests'] == ['test_dut[ABTB-24-jump]']
    proof = run / 'proof/abtb_remaining_rtl/ABTB-25.proof.json'
    payload = read_json(proof)
    write_json(proof, payload | {'status': 'FAIL'})
    assert build_report(run, plan)['hit'] == 37
    write_json(proof, payload)
    (proof.parent / 'samples.jsonl').unlink()
    assert build_report(run, plan)['hit'] == 37


def test_function_point_binding_and_artifact_integrity(tmp_path: Path) -> None:
    from ucagent_delta.function_points import build_report, load_report
    run, plan, _ = _function_point_fixture(tmp_path)
    path = run / 'funcov/function_points.json'
    write_json(path, build_report(run, plan))
    assert load_report(path, pair_id='pair', modified_build_id='build', run_id=run.name)['hit'] == 39
    with pytest.raises(ValueError, match='another build/run'):
        load_report(path, pair_id='pair', modified_build_id='other')
    with pytest.raises(ValueError, match='another build/run'):
        load_report(path, pair_id='pair', modified_build_id='build', run_id='other')
    (run / 'proof/abtb_remaining_rtl/samples.jsonl').write_text('changed\n')
    with pytest.raises(ValueError, match='changed or missing'):
        load_report(path, pair_id='pair', modified_build_id='build')


def test_function_point_html_is_distinct_from_formal_signoff(tmp_path: Path) -> None:
    from ucagent_delta.function_points import build_report
    run, plan, _ = _function_point_fixture(tmp_path)
    payload = {'function_point_coverage': build_report(run, plan),
               'signoff_status': 'BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE',
               'functional_coverage': {'hit': 76, 'total': 176, 'pct': 76 / 176 * 100,
                                       'status': 'BOUND_TO_MODIFIED_BUILD'}}
    output = run / 'report.html'
    coverage_module._write_html(output, payload)
    text = output.read_text()
    assert 'ABTB功能点测试覆盖率' in text and '39 / 39 文档功能点' in text
    assert '100.00%' in text and '76/176 (43.18%)' in text
    assert 'BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE' in text and 'ABTB-25.proof.json' in text
    coverage_module._write_html(output, {})
    text = output.read_text()
    assert '未接入' in text and '暂无有效统计分母' in text
    assert '<div class="metric-label">增量功能覆盖率</div><div class="metric-value">未接入</div>' in text


def test_pytest_summary_reads_launcher_log_directory(tmp_path: Path) -> None:
    path = tmp_path / 'run_manifest.json'
    write_json(path, {})
    (tmp_path / 'logs').mkdir()
    (tmp_path / 'logs/pytest.log').write_text('===== 83 passed in 765.60s (0:12:45) =====\n')
    result = coverage_module._pytest_run_summary(path)
    assert result['passed'] == 83 and result['status'] == 'PASS'


def test_function_points_module_only_manifest_preserves_delta_boundary(tmp_path: Path) -> None:
    from ucagent_delta.function_points import build_report, load_report
    run, plan, _ = _function_point_fixture(tmp_path)
    manifest = {'schema': 'module-coverage-run/v1', 'run_id': run.name,
                'baseline_dynamic_run': False, 'static_delta': 'EXCLUDED_OPTIONAL_DIAGNOSTIC'}
    write_json(run / 'run_manifest.json', manifest)
    report = build_report(run, plan)
    assert report['status'] == 'PASS' and report['hit'] == report['total'] == 39
    assert report['run_binding'] == manifest
    path = run / 'funcov/function_points.json'
    write_json(path, report)
    with pytest.raises(ValueError, match='module-only report cannot'):
        load_report(path, pair_id='pair', modified_build_id='build')
    write_json(run / 'run_manifest.json', manifest | {'static_delta': 'UNDECLARED'})
    with pytest.raises(ValueError, match='explicitly exclude'):
        build_report(run, plan)


def test_syntax_evidence_index_preserves_plain_query_results_with_overlaps():
    import random
    from ucagent_delta import report_model as model
    rng = random.Random(20261106)
    points = []
    for i in range(240):
        line = rng.randrange(1, 61)
        kind = rng.choice(('line', 'branch', 'expr', 'toggle'))
        points.append({'coverage_point_id': f'CP-{i % 120}', 'path': 'rtl/Bpu.sv',
            'line': line, 'kind': kind, 'hit': bool(i % 3), 'count': i % 5,
            'waived': i % 7 == 0, 'description': rng.choice(('if', 'else', 'value')),
            'branch_arm': 'if' if kind == 'branch' else None,
            'statement_range': {'start': max(1,line-2),'end': line+8} if i % 4 else None})
    indexed = model._SyntaxPointIndex(points)
    for _ in range(150):
        start, end = sorted((rng.randrange(1, 61), rng.randrange(1, 61)))
        for kind in ('line','branch','expr','toggle'):
            assert model._points_in_lines(indexed,kind,start,end) == model._points_in_lines(points,kind,start,end)
        assert model._control_points_for_decision(indexed,start,end) == model._control_points_for_decision(points,start,end)
        decision = {'header_start': max(1,start-4), 'header_end': start}
        assert model._controlling_execution_points(indexed,start,end,decision) == model._controlling_execution_points(points,start,end,decision)
