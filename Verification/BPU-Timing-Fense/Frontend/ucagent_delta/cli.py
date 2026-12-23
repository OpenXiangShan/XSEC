from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .agent_context import (
    DeltaSpecError,
    export_agent_context,
    fill_missing_partial_specs,
    merge_partial_specs,
    reuse_unchanged_partial_specs,
    split_agent_context,
    validate_delta_spec,
    validate_partial_spec,
)
from .approval import ApprovalError, approve_snapshot, verify_snapshot
from .coverage import extract_delta_coverage, rescope_delta_coverage
from .diff import build_rtl_delta, write_review_markdown, write_unified_patch
from .evidence import (
    audit_observability,
    create_evidence_template,
    record_run_manifest,
    validate_dynamic_evidence,
)
from .identity import IdentityError, snapshot_build, validate_structure
from .impact import build_impact
from .schema import SCHEMA_VERSION, file_sha256, read_json, utc_now, write_json
from .source_identity import (
    SourceIdentityError,
    create_source_identity,
)
from .scope import (
    approve_bpu_flush_strategy_scope,
    create_bpu_flush_scope,
    create_bpu_flush_strategy_scope,
)
from .test_catalog import classify_tests, create_test_baseline
from .strategy_evidence import build_strategy_evidence, validate_scoped_strategy_evidence


def _legacy_diff_status(build: dict[str, Any]) -> dict[str, Any]:
    path = Path(str(build["rtl_root"])) / ".__diff__"
    if not path.is_file():
        return {"path": str(path), "status": "MISSING"}
    return {
        "path": str(path),
        "status": "PRESENT_UNVERIFIED",
        "size": path.stat().st_size,
        "sha256": file_sha256(path),
    }


def _ensure_empty_output(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise ApprovalError(f"output directory is not empty: {path}")
    path.mkdir(parents=True, exist_ok=True)


def snapshot_command(args: argparse.Namespace) -> int:
    output = args.output.expanduser().resolve()
    _ensure_empty_output(output)
    baseline = snapshot_build(args.baseline_build)
    modified = snapshot_build(args.modified_build)
    structural: dict[str, Any] = {}
    if not args.skip_structural_validation:
        structural = {
            "baseline": validate_structure(baseline, top_module=args.top_module),
            "modified": validate_structure(modified, top_module=args.top_module),
        }
    delta = build_rtl_delta(baseline, modified)
    identity = {
        "schema": SCHEMA_VERSION,
        "created_at": utc_now(),
        "baseline": baseline,
        "modified": modified,
    }
    previous = None
    if args.previous_snapshot:
        previous = read_json(args.previous_snapshot / "rtl_delta.json")
    impact = build_impact(delta, previous)
    preflight = {
        "schema": SCHEMA_VERSION,
        "created_at": utc_now(),
        "status": "AWAITING_DIFF_APPROVAL",
        "pair_id": delta["pair_id"],
        "structural_validation": structural,
        "legacy_diff": {
            "baseline": _legacy_diff_status(baseline),
            "modified": _legacy_diff_status(modified),
            "policy": "legacy diff is evidence only; approved rtl_delta.json is authoritative",
        },
        "downstream_allowed": False,
        "blocking_reasons": ["diff_approval.json is missing"],
    }
    write_json(output / "build_identity.json", identity)
    write_json(output / "rtl_delta.json", delta)
    write_json(output / "impact.json", impact)
    write_json(output / "preflight.json", preflight)
    write_unified_patch(output / "rtl_delta.patch", baseline, modified, delta)
    write_review_markdown(output / "review.md", baseline, modified, delta)
    print(json.dumps({"snapshot": str(output), "pair_id": delta["pair_id"], **delta["summary"]}, indent=2))
    return 0


def approve_command(args: argparse.Namespace) -> int:
    approval = approve_snapshot(args.snapshot, approver=args.approver, note=args.note)
    preflight_path = args.snapshot / "preflight.json"
    preflight = read_json(preflight_path)
    preflight.update(
        {
            "status": "APPROVED",
            "downstream_allowed": True,
            "blocking_reasons": [],
            "approval": {
                "approver": approval["approver"],
                "approved_at": approval["approved_at"],
                "delta_sha256": approval["delta_sha256"],
            },
        }
    )
    write_json(preflight_path, preflight)
    print(json.dumps(approval, indent=2, ensure_ascii=False))
    return 0


def check_command(args: argparse.Namespace) -> int:
    result = verify_snapshot(args.snapshot, recompute=not args.no_recompute)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 2


def export_agent_context_command(args: argparse.Namespace) -> int:
    context = export_agent_context(args.snapshot, args.output)
    print(
        json.dumps(
            {
                "status": "PASS",
                "output": str(args.output),
                "pair_id": context["pair_id"],
                "coverage_mapping_hunk_count": len(context["coverage_mapping_hunks"]),
            },
            indent=2,
        )
    )
    return 0


def validate_delta_spec_command(args: argparse.Namespace) -> int:
    result = validate_delta_spec(args.snapshot, args.spec, recompute=not args.no_recompute)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 2


def split_agent_context_command(args: argparse.Namespace) -> int:
    index = split_agent_context(
        args.snapshot,
        args.output_dir,
        max_hunks=args.max_hunks,
        max_metadata_bytes=args.max_metadata_bytes,
    )
    print(json.dumps(index | {"chunks": f"{index['chunk_count']} chunk records"}, indent=2))
    return 0


def validate_partial_spec_command(args: argparse.Namespace) -> int:
    result = validate_partial_spec(
        args.snapshot,
        args.chunk,
        args.spec,
        recompute=not args.no_recompute,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 2


def merge_partial_specs_command(args: argparse.Namespace) -> int:
    partial_paths: list[Path] = []
    for path in args.partial:
        partial_paths.append(path)
    if args.partial_dir:
        partial_paths.extend(
            path for path in args.partial_dir.expanduser().resolve().rglob("partial_spec.json")
            if path.is_file()
        )
    result = merge_partial_specs(
        args.snapshot,
        partial_paths,
        args.output,
        chunk_index_path=args.chunk_index,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def reuse_partial_specs_command(args: argparse.Namespace) -> int:
    result = reuse_unchanged_partial_specs(
        args.snapshot,
        args.previous_snapshot,
        args.previous_partial_dir,
        args.output_dir,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def recover_missing_partials_command(args: argparse.Namespace) -> int:
    result = fill_missing_partial_specs(
        args.snapshot,
        args.chunk_index,
        args.source_dir,
        args.output_dir,
        reason=args.reason,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def extract_delta_coverage_command(args: argparse.Namespace) -> int:
    coverage_paths = list(args.coverage)
    if args.coverage_dir:
        coverage_paths.extend(sorted(args.coverage_dir.expanduser().resolve().glob("*.dat")))
    report = extract_delta_coverage(
        args.snapshot,
        coverage_paths,
        args.output,
        output_html=args.html,
        functional_dir=args.functional_dir,
        spec_path=args.spec,
        evidence_path=args.evidence,
        run_manifest_path=args.run_manifest,
        supplemental_coverage_paths=list(args.supplemental_coverage),
        supplemental_evidence_paths=list(args.supplemental_evidence),
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "output": str(args.output),
                "html": str(args.html) if args.html else None,
                "code_coverage": report["code_coverage"],
                "incremental_code_coverage": report["incremental_code_coverage"],
                "static_delta_point_count": report["static_delta_point_count"],
                "instrumented_delta_point_count": report["instrumented_delta_point_count"],
                "unmatched_static_point_count": len(report["unmatched_static_point_ids"]),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0 if report["status"] == "PASS" else 2


def create_bpu_flush_scope_command(args: argparse.Namespace) -> int:
    scope = create_bpu_flush_scope(
        args.snapshot,
        args.modified_source,
        args.spec,
        args.output,
        args.delta_spec_output,
        feature_baseline_ref=args.feature_baseline_ref,
        modified_ref=args.modified_ref,
    )
    print(
        json.dumps(
            {
                "status": "PASS",
                "scope_id": scope["scope_id"],
                "output": str(args.output),
                "delta_spec": str(args.delta_spec_output),
                "source_file_count": len(scope["source_changes"]),
                "rtl_line_range_count": len(scope["rtl_line_ranges"]),
                "delta_point_count": len(scope["selected_delta_point_ids"]),
                "feature_count": len(scope["features"]),
                "mapping_status": scope["mapping_status"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def create_bpu_flush_strategy_scope_command(args: argparse.Namespace) -> int:
    scope = create_bpu_flush_strategy_scope(
        args.snapshot,
        args.modified_source,
        args.spec_dir,
        args.output,
        args.delta_spec_output,
        feature_baseline_ref=args.feature_baseline_ref,
        modified_ref=args.modified_ref,
    )
    print(
        json.dumps(
            {
                "status": "PASS",
                "scope_id": scope["scope_id"],
                "output": str(args.output),
                "delta_spec": str(args.delta_spec_output),
                "source_file_count": len(scope["source_selection"]),
                "rtl_line_range_count": len(scope["rtl_line_ranges"]),
                "delta_point_count": len(scope["selected_delta_point_ids"]),
                "feature_count": len(scope["features"]),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def approve_bpu_flush_strategy_scope_command(args: argparse.Namespace) -> int:
    approval = approve_bpu_flush_strategy_scope(
        args.snapshot,
        args.scope,
        args.spec,
        approver=args.approver,
        note=args.note,
    )
    print(json.dumps(approval, indent=2, ensure_ascii=False))
    return 0


def rescope_delta_coverage_command(args: argparse.Namespace) -> int:
    report = rescope_delta_coverage(
        args.snapshot,
        args.input_report,
        args.scope,
        args.spec,
        args.output,
        output_html=args.html,
        evidence_path=args.evidence,
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "signoff_status": report["signoff_status"],
                "output": str(args.output),
                "html": str(args.html) if args.html else None,
                "scope_id": report["verification_scope"]["scope_id"],
                "code_coverage": report["code_coverage"],
                "incremental_code_coverage": report["incremental_code_coverage"],
                "delta_line_count": len(report["delta_lines"]),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0 if report["status"] == "PASS" else 2


def source_identity_command(args: argparse.Namespace) -> int:
    baseline_harness_overlays: dict[str, str] = {}
    for raw in args.baseline_harness_overlay:
        try:
            path, sha256 = raw.rsplit("=", 1)
        except ValueError as exc:
            raise ValueError(
                "--baseline-harness-overlay must be PATH=SHA256"
            ) from exc
        path = Path(path).as_posix()
        if (
            not path
            or Path(path).is_absolute()
            or ".." in Path(path).parts
            or not path.startswith(("src/main/scala/", "src/main/resources/"))
        ):
            raise ValueError(
                "baseline harness overlay must be a relative src/main/scala or "
                "src/main/resources path"
            )
        if len(sha256) != 64 or any(char not in "0123456789abcdef" for char in sha256):
            raise ValueError("baseline harness overlay SHA256 must be 64 lowercase hex digits")
        if path in baseline_harness_overlays:
            raise ValueError(f"duplicate baseline harness overlay: {path}")
        baseline_harness_overlays[path] = sha256
    payload = create_source_identity(
        args.snapshot,
        args.baseline_source,
        args.modified_source,
        args.output,
        baseline_harness_overlays=baseline_harness_overlays,
    )
    print(
        json.dumps(
            {
                "status": payload["status"],
                "output": str(args.output),
                "baseline_head": payload["baseline"]["head"],
                "modified_head": payload["modified"]["head"],
                "errors": payload["errors"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0 if payload["status"] == "PASS" else 2


def audit_observability_command(args: argparse.Namespace) -> int:
    report = audit_observability(args.snapshot, args.spec, args.output)
    print(
        json.dumps(
            {
                "status": report["status"],
                "output": str(args.output),
                "summary": report["summary"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0 if report["status"] == "PASS" else 2


def create_evidence_template_command(args: argparse.Namespace) -> int:
    payload = create_evidence_template(
        args.snapshot,
        args.spec,
        args.output,
        run_id=args.run_id,
    )
    print(
        json.dumps(
            {
                "status": "PASS",
                "output": str(args.output),
                "run_id": payload["run_id"],
                "feature_count": len(payload["functional_features"]),
                "checker_count": len(payload["semantic_checkers"]),
                "invariant_count": len(payload["invariants"]),
            },
            indent=2,
        )
    )
    return 0


def validate_dynamic_evidence_command(args: argparse.Namespace) -> int:
    result = validate_dynamic_evidence(
        args.snapshot,
        args.spec,
        args.evidence,
        recompute=not args.no_recompute,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 2


def record_run_manifest_command(args: argparse.Namespace) -> int:
    payload = record_run_manifest(
        args.snapshot,
        args.output,
        run_id=args.run_id,
        coverage_dir=args.coverage_dir,
        functional_dir=args.functional_dir,
        state=args.state,
        pytest_rc=args.pytest_rc,
    )
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def create_test_baseline_command(args: argparse.Namespace) -> int:
    payload = create_test_baseline(
        args.repo,
        args.output,
        commit=args.commit,
        current_frontend=args.current_frontend,
    )
    print(
        json.dumps(
            {
                "status": "PASS",
                "output": str(args.output),
                "source_commit": payload["source_commit"],
                "file_count": payload["file_count"],
                "local_additions": payload["reconstruction"]["local_additions"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def classify_tests_command(args: argparse.Namespace) -> int:
    payload = classify_tests(args.baseline, args.current, args.output)
    print(
        json.dumps(
            {
                "status": "PASS",
                "output": str(args.output),
                "summary": payload["summary"],
                "test_file_summary": payload["test_file_summary"],
                "testcase_summary": payload["testcase_summary"],
                "test_count": len(payload["tests"]),
                "testcase_count": len(payload["testcases"]),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def build_strategy_evidence_command(args: argparse.Namespace) -> int:
    payload = build_strategy_evidence(
        args.snapshot,
        args.scope,
        args.spec,
        args.functional_dir,
        args.run_manifest,
        args.output,
    )
    validation = validate_scoped_strategy_evidence(
        args.snapshot, args.scope, args.spec, args.output
    )
    print(
        json.dumps(
            {
                "status": validation["status"],
                "output": str(args.output),
                "run_id": payload["run_id"],
                "functional_feature_count": len(payload["functional_features"]),
                "checker_count": len(payload["semantic_checkers"]),
                "invariant_count": len(payload["invariants"]),
                "errors": validation["errors"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0 if validation["status"] == "PASS" else 2


def validate_strategy_evidence_command(args: argparse.Namespace) -> int:
    result = validate_scoped_strategy_evidence(
        args.snapshot, args.scope, args.spec, args.evidence
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Frontend one-sided RTL delta workflow")
    subparsers = parser.add_subparsers(dest="command", required=True)

    snapshot = subparsers.add_parser("snapshot", help="hash builds and create candidate RTL delta")
    snapshot.add_argument("--baseline-build", type=Path, required=True)
    snapshot.add_argument("--modified-build", type=Path, required=True)
    snapshot.add_argument("--output", type=Path, required=True)
    snapshot.add_argument("--previous-snapshot", type=Path)
    snapshot.add_argument("--top-module", default="Frontend")
    snapshot.add_argument("--skip-structural-validation", action="store_true")
    snapshot.set_defaults(func=snapshot_command)

    approve = subparsers.add_parser("approve", help="approve an exact build-pair delta")
    approve.add_argument("--snapshot", type=Path, required=True)
    approve.add_argument("--approver", required=True)
    approve.add_argument("--note", default="")
    approve.set_defaults(func=approve_command)

    check = subparsers.add_parser("check", help="enforce approval and detect stale RTL")
    check.add_argument("--snapshot", type=Path, required=True)
    check.add_argument("--no-recompute", action="store_true")
    check.set_defaults(func=check_command)

    source_identity = subparsers.add_parser(
        "source-identity",
        help="bind the approved frozen RTL pair to exact baseline and modified source trees",
    )
    source_identity.add_argument("--snapshot", type=Path, required=True)
    source_identity.add_argument("--baseline-source", type=Path, required=True)
    source_identity.add_argument("--modified-source", type=Path, required=True)
    source_identity.add_argument("--output", type=Path, required=True)
    source_identity.add_argument(
        "--baseline-harness-overlay",
        action="append",
        default=[],
        metavar="PATH=SHA256",
        help="allow one exact untracked baseline verification-harness source file",
    )
    source_identity.set_defaults(func=source_identity_command)

    export_context = subparsers.add_parser(
        "export-agent-context", help="export approved static delta for UCAgent semantic analysis"
    )
    export_context.add_argument("--snapshot", type=Path, required=True)
    export_context.add_argument("--output", type=Path, required=True)
    export_context.set_defaults(func=export_agent_context_command)

    split_context = subparsers.add_parser(
        "split-agent-context", help="split approved context into bounded module chunks"
    )
    split_context.add_argument("--snapshot", type=Path, required=True)
    split_context.add_argument("--output-dir", type=Path, required=True)
    split_context.add_argument("--max-hunks", type=int, default=200)
    split_context.add_argument("--max-metadata-bytes", type=int, default=256 * 1024)
    split_context.set_defaults(func=split_agent_context_command)

    validate_spec = subparsers.add_parser(
        "validate-delta-spec", help="validate UCAgent semantic output against the approved delta"
    )
    validate_spec.add_argument("--snapshot", type=Path, required=True)
    validate_spec.add_argument("--spec", type=Path, required=True)
    validate_spec.add_argument("--no-recompute", action="store_true")
    validate_spec.set_defaults(func=validate_delta_spec_command)

    validate_partial = subparsers.add_parser(
        "validate-partial-spec", help="validate one UCAgent chunk result"
    )
    validate_partial.add_argument("--snapshot", type=Path, required=True)
    validate_partial.add_argument("--chunk", type=Path, required=True)
    validate_partial.add_argument("--spec", type=Path, required=True)
    validate_partial.add_argument("--no-recompute", action="store_true")
    validate_partial.set_defaults(func=validate_partial_spec_command)

    merge_partials = subparsers.add_parser(
        "merge-partial-specs", help="validate and deterministically merge all UCAgent chunk results"
    )
    merge_partials.add_argument("--snapshot", type=Path, required=True)
    merge_partials.add_argument("--partial", type=Path, action="append", default=[])
    merge_partials.add_argument("--partial-dir", type=Path)
    merge_partials.add_argument("--chunk-index", type=Path)
    merge_partials.add_argument("--output", type=Path, required=True)
    merge_partials.set_defaults(func=merge_partial_specs_command)

    reuse_partials = subparsers.add_parser(
        "reuse-unchanged-partials",
        help="reuse semantic partials only for exact unchanged chunk point sets",
    )
    reuse_partials.add_argument("--snapshot", type=Path, required=True)
    reuse_partials.add_argument("--previous-snapshot", type=Path, required=True)
    reuse_partials.add_argument("--previous-partial-dir", type=Path, required=True)
    reuse_partials.add_argument("--output-dir", type=Path, required=True)
    reuse_partials.set_defaults(func=reuse_partial_specs_command)

    recover_partials = subparsers.add_parser(
        "recover-missing-partials",
        help="copy valid UCAgent partials and mark missing chunks explicitly unresolved",
    )
    recover_partials.add_argument("--snapshot", type=Path, required=True)
    recover_partials.add_argument("--chunk-index", type=Path, required=True)
    recover_partials.add_argument("--source-dir", type=Path)
    recover_partials.add_argument("--output-dir", type=Path, required=True)
    recover_partials.add_argument("--reason", required=True)
    recover_partials.set_defaults(func=recover_missing_partials_command)

    extract_coverage = subparsers.add_parser(
        "extract-delta-coverage",
        help="extract modified-only incremental line/branch/expr/toggle points",
    )
    extract_coverage.add_argument("--snapshot", type=Path, required=True)
    extract_coverage.add_argument("--coverage", type=Path, action="append", default=[])
    extract_coverage.add_argument("--coverage-dir", type=Path)
    extract_coverage.add_argument(
        "--supplemental-coverage", type=Path, action="append", default=[]
    )
    extract_coverage.add_argument(
        "--supplemental-evidence", type=Path, action="append", default=[]
    )
    extract_coverage.add_argument("--functional-dir", type=Path)
    extract_coverage.add_argument("--spec", type=Path)
    extract_coverage.add_argument("--evidence", type=Path)
    extract_coverage.add_argument("--run-manifest", type=Path)
    extract_coverage.add_argument("--output", type=Path, required=True)
    extract_coverage.add_argument("--html", type=Path)
    extract_coverage.set_defaults(func=extract_delta_coverage_command)

    bpu_scope = subparsers.add_parser(
        "create-bpu-flush-scope",
        help="derive the SPEC 01 BPU-flush-only source and RTL verification scope",
    )
    bpu_scope.add_argument("--snapshot", type=Path, required=True)
    bpu_scope.add_argument("--modified-source", type=Path, required=True)
    bpu_scope.add_argument("--spec", type=Path, required=True)
    bpu_scope.add_argument("--feature-baseline-ref", required=True)
    bpu_scope.add_argument("--modified-ref", required=True)
    bpu_scope.add_argument("--output", type=Path, required=True)
    bpu_scope.add_argument("--delta-spec-output", type=Path, required=True)
    bpu_scope.set_defaults(func=create_bpu_flush_scope_command)

    bpu_strategy_scope = subparsers.add_parser(
        "create-bpu-flush-strategy-scope",
        help="derive the cumulative BPU flush scope from all SPEC documents and changed modules",
    )
    bpu_strategy_scope.add_argument("--snapshot", type=Path, required=True)
    bpu_strategy_scope.add_argument("--modified-source", type=Path, required=True)
    bpu_strategy_scope.add_argument("--spec-dir", type=Path, required=True)
    bpu_strategy_scope.add_argument("--feature-baseline-ref", required=True)
    bpu_strategy_scope.add_argument("--modified-ref", required=True)
    bpu_strategy_scope.add_argument("--output", type=Path, required=True)
    bpu_strategy_scope.add_argument("--delta-spec-output", type=Path, required=True)
    bpu_strategy_scope.set_defaults(func=create_bpu_flush_strategy_scope_command)

    approve_strategy_scope = subparsers.add_parser(
        "approve-bpu-flush-strategy-scope",
        help="approve a complete exact-source BPU flush strategy scope after review",
    )
    approve_strategy_scope.add_argument("--snapshot", type=Path, required=True)
    approve_strategy_scope.add_argument("--scope", type=Path, required=True)
    approve_strategy_scope.add_argument("--spec", type=Path, required=True)
    approve_strategy_scope.add_argument("--approver", required=True)
    approve_strategy_scope.add_argument("--note", default="")
    approve_strategy_scope.set_defaults(func=approve_bpu_flush_strategy_scope_command)

    rescope_coverage = subparsers.add_parser(
        "rescope-delta-coverage",
        help="filter an existing modified-only regression report through an approved feature scope",
    )
    rescope_coverage.add_argument("--snapshot", type=Path, required=True)
    rescope_coverage.add_argument("--input-report", type=Path, required=True)
    rescope_coverage.add_argument("--scope", type=Path, required=True)
    rescope_coverage.add_argument("--spec", type=Path, required=True)
    rescope_coverage.add_argument("--output", type=Path, required=True)
    rescope_coverage.add_argument("--html", type=Path)
    rescope_coverage.add_argument("--evidence", type=Path)
    rescope_coverage.set_defaults(func=rescope_delta_coverage_command)

    audit = subparsers.add_parser(
        "audit-observability",
        help="audit required feature/checker/assertion signals against the modified DUT",
    )
    audit.add_argument("--snapshot", type=Path, required=True)
    audit.add_argument("--spec", type=Path, required=True)
    audit.add_argument("--output", type=Path, required=True)
    audit.set_defaults(func=audit_observability_command)

    evidence_template = subparsers.add_parser(
        "create-evidence-template",
        help="create a build-bound modified-only dynamic evidence template",
    )
    evidence_template.add_argument("--snapshot", type=Path, required=True)
    evidence_template.add_argument("--spec", type=Path, required=True)
    evidence_template.add_argument("--run-id", required=True)
    evidence_template.add_argument("--output", type=Path, required=True)
    evidence_template.set_defaults(func=create_evidence_template_command)

    validate_evidence = subparsers.add_parser(
        "validate-dynamic-evidence",
        help="validate build binding and PASS/FAIL/VACUOUS dynamic results",
    )
    validate_evidence.add_argument("--snapshot", type=Path, required=True)
    validate_evidence.add_argument("--spec", type=Path, required=True)
    validate_evidence.add_argument("--evidence", type=Path, required=True)
    validate_evidence.add_argument("--no-recompute", action="store_true")
    validate_evidence.set_defaults(func=validate_dynamic_evidence_command)

    run_manifest = subparsers.add_parser(
        "record-run-manifest",
        help="record a modified-only regression run and bind its artifacts to the build",
    )
    run_manifest.add_argument("--snapshot", type=Path, required=True)
    run_manifest.add_argument("--output", type=Path, required=True)
    run_manifest.add_argument("--run-id", required=True)
    run_manifest.add_argument("--coverage-dir", type=Path, required=True)
    run_manifest.add_argument("--functional-dir", type=Path, required=True)
    run_manifest.add_argument("--state", choices=("RUNNING", "FINISHED"), required=True)
    run_manifest.add_argument("--pytest-rc", type=int)
    run_manifest.set_defaults(func=record_run_manifest_command)

    test_baseline = subparsers.add_parser(
        "create-test-baseline",
        help="reconstruct the pre-UCAgent Frontend source/test baseline",
    )
    test_baseline.add_argument("--repo", type=Path, required=True)
    test_baseline.add_argument("--output", type=Path, required=True)
    test_baseline.add_argument("--commit", default="9929d337370ecf41925bdbfccdb6864149449b0d")
    test_baseline.add_argument("--current-frontend", type=Path)
    test_baseline.set_defaults(func=create_test_baseline_command)

    test_catalog = subparsers.add_parser(
        "classify-tests",
        help="classify current verification files against the pre-UCAgent baseline",
    )
    test_catalog.add_argument("--baseline", type=Path, required=True)
    test_catalog.add_argument("--current", type=Path, required=True)
    test_catalog.add_argument("--output", type=Path, required=True)
    test_catalog.set_defaults(func=classify_tests_command)

    strategy_evidence = subparsers.add_parser(
        "build-bpu-flush-strategy-evidence",
        help="merge build-bound functional files and internal checker samples",
    )
    strategy_evidence.add_argument("--snapshot", type=Path, required=True)
    strategy_evidence.add_argument("--scope", type=Path, required=True)
    strategy_evidence.add_argument("--spec", type=Path, required=True)
    strategy_evidence.add_argument("--functional-dir", type=Path, required=True)
    strategy_evidence.add_argument("--run-manifest", type=Path, required=True)
    strategy_evidence.add_argument("--output", type=Path, required=True)
    strategy_evidence.set_defaults(func=build_strategy_evidence_command)

    validate_strategy_evidence = subparsers.add_parser(
        "validate-bpu-flush-strategy-evidence",
        help="validate scoped BPU flush dynamic evidence and non-vacuous PASS results",
    )
    validate_strategy_evidence.add_argument("--snapshot", type=Path, required=True)
    validate_strategy_evidence.add_argument("--scope", type=Path, required=True)
    validate_strategy_evidence.add_argument("--spec", type=Path, required=True)
    validate_strategy_evidence.add_argument("--evidence", type=Path, required=True)
    validate_strategy_evidence.set_defaults(func=validate_strategy_evidence_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        ApprovalError,
        DeltaSpecError,
        IdentityError,
        SourceIdentityError,
        OSError,
        ValueError,
    ) as exc:
        print(f"[frontend-delta][error] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
