from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from .approval import require_approved_snapshot
from .evidence import (
    summarize_dynamic_evidence,
    validate_dynamic_evidence,
    validate_run_manifest,
)
from .report_model import (
    DEFAULT_THRESHOLDS,
    build_delta_line_model,
    build_delta_syntax_model,
    build_domain_coverage,
    build_delta_functional_model,
    build_invariant_model,
    build_scala_deltas,
    threshold_results,
)
from .schema import file_sha256, object_sha256, read_json, utc_now, write_json
from .scope import build_scoped_delta


FIELD_RE = re.compile(r"\x01([^\x02]+)\x02([^\x01]*)")
COVERAGE_KINDS = ("line", "branch", "expr", "toggle")


def _validate_supplemental_coverage(
    snapshot_dir: Path,
    coverage_paths: list[Path],
    evidence_paths: list[Path],
) -> dict[str, Any]:
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    modified = identity["modified"]
    errors: list[str] = []
    entries: list[dict[str, Any]] = []
    provided = {str(path.expanduser().resolve()) for path in coverage_paths}
    expected_rtl_hashes = {
        str(item["path"]): str(item["sha256"])
        for item in modified.get("rtl_files", [])
    }
    for evidence_path in evidence_paths:
        if not evidence_path.is_file():
            errors.append(f"missing-evidence:{evidence_path}")
            continue
        evidence = read_json(evidence_path)
        for key, value in {
            "schema": "frontend-ubtb-line-closure/v1",
            "pair_id": delta["pair_id"],
            "delta_sha256": delta["delta_sha256"],
            "modified_build_id": modified["build_id"],
            "modified_rtl_set_sha256": modified["rtl_set_sha256"],
            "rtl_mode": "EXACT_FROZEN_MODIFIED_MODULE",
            "baseline_dynamic_run": False,
        }.items():
            if evidence.get(key) != value:
                errors.append(f"{evidence_path.name}:binding:{key}")
        coverage_path = Path(str(evidence.get("coverage_path", ""))).expanduser().resolve()
        if str(coverage_path) not in provided:
            errors.append(f"{evidence_path.name}:coverage-not-provided")
        elif not coverage_path.is_file():
            errors.append(f"{evidence_path.name}:coverage-missing")
        elif file_sha256(coverage_path) != evidence.get("coverage_sha256"):
            errors.append(f"{evidence_path.name}:coverage-hash")
        for rtl_file in evidence.get("rtl_files", []):
            path = Path(str(rtl_file.get("path", ""))).expanduser().resolve()
            try:
                relative = "rtl/" + str(path.relative_to(Path(modified["rtl_root"])))
            except ValueError:
                errors.append(f"{evidence_path.name}:rtl-outside-build:{path}")
                continue
            expected_hash = expected_rtl_hashes.get(relative)
            if rtl_file.get("sha256") != expected_hash or not path.is_file():
                errors.append(f"{evidence_path.name}:rtl-hash:{relative}")
            elif file_sha256(path) != expected_hash:
                errors.append(f"{evidence_path.name}:stale-rtl:{relative}")
        counts = evidence.get("line_coverage_counts", {})
        if any(int(counts.get(key, 0)) <= 0 for key in evidence.get("required_hit", [])):
            errors.append(f"{evidence_path.name}:required-line-miss")
        unreachable = evidence.get("protocol_unreachable", {})
        if int(unreachable.get("count", -1)) != 0:
            errors.append(f"{evidence_path.name}:unreachable-point-hit")
        entries.append(
            {
                "evidence": str(evidence_path.resolve()),
                "coverage": str(coverage_path),
                "module": evidence.get("module"),
                "line_coverage_counts": counts,
                "protocol_unreachable": unreachable,
            }
        )
    if len(evidence_paths) != len(coverage_paths):
        errors.append("supplemental-coverage-evidence-count")
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "count": len(entries),
        "entries": entries,
        "errors": errors,
    }


def _coverage_policy(snapshot_dir: Path) -> dict[str, Any]:
    path = snapshot_dir / "coverage_policy.json"
    default_path = Path(__file__).resolve().parent / "config/coverage_policy.json"
    payload = read_json(path) if path.is_file() else read_json(default_path)
    thresholds = dict(DEFAULT_THRESHOLDS)
    thresholds.update(payload.get("thresholds", {}))
    waivers = payload.get("waivers", [])
    valid_waivers = [
        waiver
        for waiver in waivers
        if waiver.get("reason") and waiver.get("approver")
    ]
    signoff_kinds = [
        str(kind)
        for kind in payload.get("signoff_kinds", ["line"])
        if str(kind) in COVERAGE_KINDS
    ]
    if not signoff_kinds:
        signoff_kinds = ["line"]
    return {
        "path": str(path),
        "status": "PRESENT" if path.is_file() else "DEFAULT_CONFIG",
        "thresholds": thresholds,
        "signoff_kinds": signoff_kinds,
        "waivers": valid_waivers,
        "invalid_waiver_count": len(waivers) - len(valid_waivers),
        "feature_review": payload.get(
            "feature_review",
            {"status": "AWAITING_REVIEW", "approved_feature_ids": []},
        ),
    }


def _coverage_relpath(source: str) -> str | None:
    marker = "/rtl/"
    if marker not in source:
        return None
    return "rtl/" + source.split(marker, 1)[1]


@lru_cache(maxsize=None)
def _resolve_coverage_rtl_root(root: str) -> str:
    """Resolve one coverage RTL root once, rather than once per point.

    Full-Frontend Verilator files repeat the same root in millions of coverage
    records.  On NFS, repeatedly resolving that path dominates report time.
    """
    return str(Path(root).expanduser().resolve())


def _coverage_rtl_root(source: str) -> str:
    """Normalize the RTL root embedded in a Verilator coverage source path."""
    root = source.split("/rtl/", 1)[0] + "/rtl"
    return _resolve_coverage_rtl_root(root)


def _statement_range(value: str) -> dict[str, int] | None:
    match = re.fullmatch(r"(\d+)(?:-(\d+))?", value.strip())
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2) or start)
    return {"start": min(start, end), "end": max(start, end)}


def _load_delta_ranges(delta: dict[str, Any]) -> tuple[dict[str, dict[int, list[str]]], set[str]]:
    line_map: dict[str, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    point_ids: set[str] = set()
    for point in delta.get("delta_points", []):
        if not point.get("eligible_for_coverage_mapping"):
            continue
        modified = point.get("modified_lines")
        if not modified:
            continue
        path = str(point["path"])
        point_id = str(point["point_id"])
        point_ids.add(point_id)
        start = int(modified["start"])
        end = int(modified["end"])
        for line in range(start, end + 1):
            line_map[path][line].append(point_id)
    return line_map, point_ids


def _iter_coverage_points(paths: Iterable[Path]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    points: dict[str, dict[str, Any]] = {}
    rtl_roots: set[str] = set()
    for path in paths:
        with path.open("r", errors="ignore") as stream:
            for raw in stream:
                if not raw.startswith("C "):
                    continue
                try:
                    key, count_text = raw.rstrip("\n").rsplit(" ", 1)
                    count = int(count_text)
                except (ValueError, IndexError):
                    continue
                fields = {name: value.rstrip("'") for name, value in FIELD_RE.findall(key)}
                source = fields.get("f", "")
                relpath = _coverage_relpath(source)
                if relpath is None:
                    continue
                source_root = _coverage_rtl_root(source)
                rtl_roots.add(source_root)
                item = points.setdefault(
                    key,
                    {
                        "fields": fields,
                        "count": 0,
                        "coverage_files": [],
                    },
                )
                item["count"] += count
                if str(path) not in item["coverage_files"]:
                    item["coverage_files"].append(str(path))
    return points, rtl_roots


def _coverage_point_signature(fields: dict[str, str]) -> tuple[str, ...]:
    return (
        str(_coverage_relpath(fields.get("f", "")) or ""),
        str(fields.get("l", "")),
        str(fields.get("t", "")),
        str(fields.get("o", fields.get("v", ""))),
        str(fields.get("S", "")),
    )


def _dedupe_persisted_syntax_points(
    points: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collapse repeated unit references without re-adding source counts."""
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for point in points:
        statement_range = point.get("statement_range") or {}
        key = (
            str(point.get("coverage_point_id", "")),
            str(point.get("path", "")),
            int(point.get("line", 0)),
            str(point.get("kind", "")),
            str(point.get("description", "")),
            str(point.get("branch_arm", "")),
            int(statement_range.get("start", 0)),
            int(statement_range.get("end", 0)),
        )
        current = unique.get(key)
        if current is None or int(point.get("count", 0)) > int(current.get("count", 0)):
            unique[key] = point
    return list(unique.values())


def _merge_supplemental_point_counts(
    base: dict[str, dict[str, Any]],
    supplemental: dict[str, dict[str, Any]],
) -> dict[str, int]:
    by_signature: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for item in base.values():
        by_signature[_coverage_point_signature(item["fields"])].append(item)
    matched = 0
    ignored = 0
    for item in supplemental.values():
        targets = by_signature.get(_coverage_point_signature(item["fields"]), [])
        if not targets:
            ignored += 1
            continue
        # A supplemental module run provides source-point evidence. Add its
        # count to every identical base source point only when the base report
        # already contains that point; never create a new denominator entry.
        for target in targets:
            target["count"] += int(item["count"])
            target["coverage_files"].extend(
                path
                for path in item.get("coverage_files", [])
                if path not in target["coverage_files"]
            )
        matched += 1
    return {"matched": matched, "ignored": ignored}


def _functional_summary(
    directory: Path | None,
    *,
    expected_pair_id: str,
    expected_modified_build_id: str,
) -> dict[str, Any] | None:
    if directory is None:
        return None
    files = sorted(directory.glob("*.funcov.json"))
    definitions: dict[str, dict[str, Any]] = {}
    hit_keys: set[str] = set()
    bindings: list[dict[str, Any]] = []
    for path in files:
        payload = read_json(path)
        binding = payload.get("run_binding")
        bindings.append(binding if isinstance(binding, dict) else {})
        for definition in payload.get("definitions", []):
            group = str(definition.get("coverage_group", ""))
            name = str(definition.get("bin_name", ""))
            if group and name:
                definitions[f"{group}::{name}"] = definition
        for key, value in payload.get("hits", {}).items():
            if isinstance(value, dict) and int(value.get("hits", 0)) > 0:
                hit_keys.add(str(key))
    groups: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "hit": 0})
    for key in definitions:
        group = key.split("::", 1)[0]
        groups[group]["total"] += 1
        if key in hit_keys:
            groups[group]["hit"] += 1
    rows = []
    bins_by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for group in sorted(groups):
        total = groups[group]["total"]
        hit = groups[group]["hit"]
        rows.append(
            {
                "coverage_group": group,
                "total": total,
                "hit": hit,
                "miss": total - hit,
                "pct": (100.0 * hit / total) if total else 0.0,
            }
        )
    for key, definition in sorted(definitions.items()):
        group, name = key.split("::", 1)
        bins_by_group[group].append(
            {
                "bin_id": str(definition.get("bin_id", "")),
                "bin_name": name,
                "hit": key in hit_keys,
                "coverage_type": str(definition.get("coverage_type", "")),
                "mapped_path": str(definition.get("mapped_path", "")),
                "sample_event": str(definition.get("sample_event", "")),
                "observe_object": str(definition.get("observe_object", "")),
                "hit_rule": str(definition.get("hit_rule", "")),
                "suggested_testcase": str(definition.get("suggested_testcase", "")),
            }
        )
    for row in rows:
        row["bins"] = bins_by_group[str(row["coverage_group"])]
    total = sum(row["total"] for row in rows)
    hit = sum(row["hit"] for row in rows)
    exact_binding_count = sum(
        binding.get("pair_id") == expected_pair_id
        and binding.get("modified_build_id") == expected_modified_build_id
        and binding.get("baseline_dynamic_run") is False
        for binding in bindings
    )
    if files and exact_binding_count == len(files):
        binding_status = "BOUND_TO_MODIFIED_BUILD"
    elif any(binding for binding in bindings):
        binding_status = "STALE_OR_MIXED_BUILD"
    else:
        binding_status = "INPUT_NOT_BUILD_BOUND"
    return {
        "status": binding_status,
        "directory": str(directory),
        "file_count": len(files),
        "bound_file_count": exact_binding_count,
        "run_ids": sorted(
            {
                str(binding.get("run_id"))
                for binding in bindings
                if binding.get("run_id") is not None
            }
        ),
        "total": total,
        "hit": hit,
        "miss": total - hit,
        "pct": (100.0 * hit / total) if total else 0.0,
        "groups": rows,
    }


def _pytest_run_summary(run_manifest_path: Path | None) -> dict[str, Any] | None:
    if run_manifest_path is None:
        return None
    log_path = run_manifest_path.parent / "pytest.log"
    if not log_path.is_file():
        log_path = run_manifest_path.parent / "logs/pytest.log"
    if not log_path.is_file():
        return None
    tail = log_path.read_text(encoding="utf-8", errors="ignore")[-16384:]
    match = re.search(
        r"=+\s*(?P<body>[^\n=]*?)\s+in (?P<duration>[^=\n]+?)\s*=+",
        tail,
    )
    if match is None:
        return {"status": "UNPARSED", "log": str(log_path.resolve())}
    counts = {
        name: int(count)
        for count, name in re.findall(r"(\d+) ([a-z_]+)", match.group("body"))
    }
    passed = counts.get("passed", 0)
    skipped = counts.get("skipped", 0)
    failed = counts.get("failed", 0)
    validation_failed = counts.get("rtl_validation_failed", 0)
    return {
        "status": "PASS" if failed == 0 and validation_failed == 0 else "FAIL",
        "passed": passed,
        "skipped": skipped,
        "failed": failed,
        "rtl_implementation_blocked": counts.get("rtl_implementation_blocked", 0),
        "rtl_observability_blocked": counts.get("rtl_observability_blocked", 0),
        "rtl_stimulus_blocked": counts.get("rtl_stimulus_blocked", 0),
        "rtl_validation_failed": validation_failed,
        "total": sum(counts.values()),
        "duration": match.group("duration").strip(),
        "log": str(log_path.resolve()),
    }


def _pytest_log_entries(
    test_catalog: dict[str, Any] | None,
    pytest_log: Path | None,
) -> list[dict[str, Any]]:
    if not test_catalog or pytest_log is None or not pytest_log.is_file():
        return []
    source_by_test = {
        str(row.get("testcase_id", "")): row
        for row in test_catalog.get("testcases", [])
    }
    text = pytest_log.read_text(encoding="utf-8", errors="ignore")
    pattern = re.compile(
        r"^(?:src/test/python/Frontend/)?(?P<path>tests/[^\s:]+\.py)"
        r"(?P<nodes>(?:::.+?))(?:\s+(?P<outcome>PASSED|SKIPPED|FAILED|RTL_IMPLEMENTATION_BLOCKED|RTL_OBSERVABILITY_BLOCKED|RTL_STIMULUS_BLOCKED|RTL_VALIDATION_FAILED))?\s*$"
    )

    entries: list[dict[str, Any]] = []

    def record(path: str, nodes_text: str, outcome_text: str) -> None:
        nodes = [
            part
            for part in nodes_text.split("::")
            if part
        ]
        normalized_name = ".".join(part.split("[", 1)[0] for part in nodes)
        testcase_id = f"{path}::{normalized_name}"
        source = source_by_test.get(testcase_id)
        entries.append(
            {
                "path": path,
                "name": ".".join(nodes),
                "normalized_name": normalized_name,
                "testcase_id": testcase_id,
                "outcome": outcome_text,
                "source_status": None if source is None else str(source.get("status", "UNKNOWN")),
                "source_label": None if source is None else str(source.get("source_label", "")),
                "purpose": None if source is None else str(source.get("purpose", "")),
                "review": None if source is None else source.get("review"),
            }
        )

    pending: tuple[str, str] | None = None
    for raw_line in text.splitlines():
        match = pattern.match(raw_line)
        if match is not None:
            pending = (match.group("path"), match.group("nodes"))
            if match.group("outcome"):
                record(*pending, match.group("outcome"))
                pending = None
            continue
        outcome = raw_line.strip()
        if pending is not None and outcome in {
            "PASSED",
            "SKIPPED",
            "FAILED",
            "RTL_IMPLEMENTATION_BLOCKED",
            "RTL_OBSERVABILITY_BLOCKED",
            "RTL_STIMULUS_BLOCKED",
            "RTL_VALIDATION_FAILED",
        }:
            record(*pending, outcome)
            pending = None

    reasons = {
        (match.group("predictor"), match.group("status")): match.group("reason")
        for match in re.finditer(
            r"^(?P<predictor>[^:\n]+): "
            r"(?P<status>RTL_IMPLEMENTATION_BLOCKED|RTL_OBSERVABILITY_BLOCKED|RTL_STIMULUS_BLOCKED|RTL_VALIDATION_FAILED)"
            r" - (?P<reason>.+)$",
            text,
            re.MULTILINE,
        )
    }
    for entry in entries:
        parameter = re.search(r"\[([^\]]+)\]$", str(entry.get("name", "")))
        if parameter is None:
            continue
        reason = reasons.get((parameter.group(1), str(entry.get("outcome", ""))))
        if reason:
            entry["reason"] = reason

    return entries


def _pytest_item_source_summary(
    test_catalog: dict[str, Any] | None,
    pytest_log: Path | None,
) -> dict[str, Any] | None:
    if not test_catalog or pytest_log is None or not pytest_log.is_file():
        return None
    summary = {
        status: {"passed": 0, "skipped": 0, "failed": 0, "total": 0}
        for status in ("ORIGINAL", "MODIFIED", "NEW")
    }
    unmatched: list[str] = []
    for entry in _pytest_log_entries(test_catalog, pytest_log):
        status = entry.get("source_status")
        if status not in summary:
            unmatched.append(str(entry.get("testcase_id", "")))
            continue
        outcome = str(entry.get("outcome", "")).lower()
        if outcome not in {"passed", "skipped", "failed"}:
            continue
        summary[status][outcome] += 1
        summary[status]["total"] += 1
    return {
        "definition": "PYTEST_PARAMETERIZED_ITEMS_BY_TEST_FUNCTION_ORIGIN",
        "summary": summary,
        "total": sum(item["total"] for item in summary.values()),
        "unmatched": sorted(set(unmatched)),
        "log": str(pytest_log.resolve()),
    }


def extract_delta_coverage(
    snapshot_dir: Path,
    coverage_paths: list[Path],
    output_json: Path,
    *,
    output_html: Path | None = None,
    functional_dir: Path | None = None,
    spec_path: Path | None = None,
    evidence_path: Path | None = None,
    run_manifest_path: Path | None = None,
    supplemental_coverage_paths: list[Path] | None = None,
    supplemental_evidence_paths: list[Path] | None = None,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir)
    base_coverage_paths = list(coverage_paths)
    supplemental_coverage_paths = list(supplemental_coverage_paths or [])
    supplemental_evidence_paths = list(supplemental_evidence_paths or [])
    supplemental_validation = _validate_supplemental_coverage(
        snapshot_dir,
        supplemental_coverage_paths,
        supplemental_evidence_paths,
    )
    if supplemental_validation["status"] != "PASS":
        raise ValueError(
            "invalid supplemental coverage: "
            + "; ".join(supplemental_validation["errors"])
        )
    coverage_paths = base_coverage_paths + supplemental_coverage_paths
    if not coverage_paths:
        raise ValueError("at least one coverage .dat file is required")
    for path in coverage_paths:
        if not path.is_file() or path.suffix != ".dat":
            raise ValueError(f"coverage input is not a .dat file: {path}")

    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    expected_rtl_root = str(Path(str(identity["modified"]["rtl_root"])).resolve())
    run_manifest_validation = None
    if run_manifest_path is not None:
        run_manifest_validation = validate_run_manifest(
            snapshot_dir,
            run_manifest_path,
            base_coverage_paths,
            functional_dir,
        )
    points, rtl_roots = _iter_coverage_points(base_coverage_paths)
    supplemental_points, _ = _iter_coverage_points(supplemental_coverage_paths)
    supplemental_point_merge = _merge_supplemental_point_counts(
        points, supplemental_points
    )
    foreign_roots = sorted(root for root in rtl_roots if root != expected_rtl_root)
    line_map, static_point_ids = _load_delta_ranges(delta)
    policy = _coverage_policy(snapshot_dir)
    waived_coverage_ids = {
        str(waiver.get("target_id"))
        for waiver in policy["waivers"]
        if waiver.get("target_type") == "coverage_point"
    }

    rows: list[dict[str, Any]] = []
    syntax_evidence_points: list[dict[str, Any]] = []
    branch_span_evidence: list[dict[str, Any]] = []
    matched_point_ids: set[str] = set()
    for item in points.values():
        fields = item["fields"]
        kind = str(fields.get("t", ""))
        if kind not in COVERAGE_KINDS:
            continue
        relpath = _coverage_relpath(str(fields.get("f", "")))
        if relpath is None:
            continue
        try:
            line = int(fields.get("l", ""))
        except ValueError:
            continue
        hit = int(item["count"]) > 0
        description = fields.get("o", fields.get("v", ""))
        coverage_point_id = "CP_" + object_sha256(
            {
                "path": relpath,
                "line": line,
                "kind": kind,
                "description": description,
            }
        )[:20]
        statement_range = _statement_range(str(fields.get("S", "")))
        source = str(fields.get("f", ""))
        source_root = _coverage_rtl_root(source)
        evidence_row = {
            "coverage_point_id": coverage_point_id,
            "kind": kind,
            "path": relpath,
            "line": line,
            "hit": hit,
            "count": int(item["count"]),
            "waived": coverage_point_id in waived_coverage_ids,
            "description": description,
            "statement_range": statement_range,
            "branch_arm": str(fields.get("o", "")) if kind == "branch" else None,
        }
        if source_root == expected_rtl_root and relpath in line_map:
            # Complete syntax units can extend beyond the literal diff lines.
            # Preserve native points for every changed RTL file, then associate
            # only the smallest relevant unit in report_model.
            syntax_evidence_points.append(evidence_row)
        if kind == "branch" and statement_range is not None and source_root == expected_rtl_root:
            branch_span_evidence.append(
                {
                    "coverage_point_id": coverage_point_id,
                    "kind": kind,
                    "path": relpath,
                    "line": line,
                    "hit": hit,
                    "count": int(item["count"]),
                    "statement_range": statement_range,
                    "branch_arm": str(fields.get("o", "")),
                }
            )
        point_ids = sorted(set(line_map.get(relpath, {}).get(line, [])))
        if not point_ids:
            continue
        matched_point_ids.update(point_ids)
        rows.append(evidence_row | {"point_ids": point_ids})
    metrics = {kind: {"hit": 0, "total": 0, "miss": 0, "pct": 0.0} for kind in COVERAGE_KINDS}
    for row in rows:
        if row["waived"]:
            continue
        metric = metrics[row["kind"]]
        metric["total"] += 1
        metric["hit"] += int(row["hit"])
    for metric in metrics.values():
        metric["miss"] = metric["total"] - metric["hit"]
        metric["pct"] = 100.0 * metric["hit"] / metric["total"] if metric["total"] else 0.0

    spec = read_json(spec_path) if spec_path and spec_path.is_file() else None
    feature_count = sum(len(group.get("features", [])) for group in (spec or {}).get("feature_groups", []))
    checker_count = sum(
        len(feature.get("semantic_checkers", []))
        for group in (spec or {}).get("feature_groups", [])
        for feature in group.get("features", [])
    )
    invariant_count = len((spec or {}).get("invariants", []))
    evidence = None
    evidence_validation = None
    dynamic_summary = None
    if evidence_path is not None:
        if spec_path is None or not spec_path.is_file():
            raise ValueError("--evidence requires an existing --spec")
        evidence_validation = validate_dynamic_evidence(
            snapshot_dir,
            spec_path,
            evidence_path,
            recompute=False,
        )
        evidence = read_json(evidence_path)
        dynamic_summary = summarize_dynamic_evidence(evidence)
    functional_summary = _functional_summary(
        functional_dir,
        expected_pair_id=delta["pair_id"],
        expected_modified_build_id=identity["modified"]["build_id"],
    )
    function_point_coverage = None
    if functional_dir is not None and (functional_dir / "function_points.json").is_file():
        from .function_points import load_report
        function_point_coverage = load_report(
            functional_dir / "function_points.json", pair_id=delta["pair_id"],
            modified_build_id=identity["modified"]["build_id"],
            run_id=read_json(run_manifest_path)["run_id"] if run_manifest_path else None,
        )
    semantic_status = "NOT_RUN"
    invariant_status = "NOT_RUN"
    if evidence_validation is not None:
        semantic_status = evidence_validation["status"]
        invariant_status = evidence_validation["status"]
    baseline_rtl_root = Path(str(identity["baseline"]["rtl_root"]))
    modified_rtl_root = Path(expected_rtl_root)
    delta_line_model = build_delta_line_model(
        delta,
        rows,
        modified_rtl_root,
        baseline_rtl_root,
        branch_span_evidence=branch_span_evidence,
    )
    syntax_model = build_delta_syntax_model(
        delta,
        syntax_evidence_points,
        modified_rtl_root,
    )
    domain_coverage = build_domain_coverage(delta_line_model["lines"], rows)
    threshold_gate = threshold_results(metrics, policy["thresholds"])
    threshold_gate["incremental_code"] = {
        "threshold": float(policy["thresholds"].get("line", 95.0)),
        "actual": float(syntax_model["coverage"]["pct"]),
        "status": (
            "PASS"
            if syntax_model["coverage"]["total"]
            and syntax_model["coverage"]["pct"] >= float(policy["thresholds"].get("line", 95.0))
            else "FAIL"
        ),
    }
    source_identity_path = snapshot_dir / "source_identity.json"
    source_identity = read_json(source_identity_path) if source_identity_path.is_file() else None
    scala_deltas: list[dict[str, Any]] = []
    if source_identity is not None:
        scala_deltas = build_scala_deltas(
            delta,
            Path(str(source_identity["baseline"]["root"])),
            Path(str(source_identity["modified"]["root"])),
        )
    delta_functional_model = build_delta_functional_model(spec, evidence, policy)
    invariant_model = build_invariant_model(spec, evidence)
    report: dict[str, Any] = {
        "schema": "frontend-delta-coverage/v3",
        "created_at": utc_now(),
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "baseline_dynamic_run": False,
        "coverage_inputs": [str(path.resolve()) for path in coverage_paths],
        "supplemental_coverage": supplemental_validation,
        "supplemental_point_merge": supplemental_point_merge,
        "modified_rtl_root": expected_rtl_root,
        "foreign_rtl_roots": foreign_roots,
        "status": "BLOCKED_MIXED_BUILD" if foreign_roots else "PASS",
        "static_delta_point_count": len(static_point_ids),
        "instrumented_delta_point_count": len(matched_point_ids),
        "branch_span_evidence_count": len(branch_span_evidence),
        "unmatched_static_point_ids": sorted(static_point_ids - matched_point_ids),
        "code_coverage": metrics,
        "incremental_code_coverage": syntax_model["coverage"],
        "coverage_policy": policy,
        "coverage_thresholds": threshold_gate,
        "functional_coverage": functional_summary,
        "function_point_coverage": function_point_coverage,
        "delta_functional_features": (
            None
            if dynamic_summary is None
            else dynamic_summary["functional_features"]
        ),
        "delta_functional_model": delta_functional_model,
        "semantic_checkers": {
            "status": semantic_status,
            "feature_count": feature_count,
            "checker_count": checker_count,
            "results": None if dynamic_summary is None else dynamic_summary["semantic_checkers"],
        },
        "invariants": {
            "status": invariant_status,
            "count": invariant_count,
            "results": None if dynamic_summary is None else dynamic_summary["invariants"],
            "items": invariant_model,
        },
        "dynamic_evidence": {
            "path": None if evidence_path is None else str(evidence_path.resolve()),
            "validation": evidence_validation,
            "run_id": None if dynamic_summary is None else dynamic_summary["run_id"],
        },
        "run_manifest": {
            "path": None if run_manifest_path is None else str(run_manifest_path.resolve()),
            "validation": run_manifest_validation,
        },
        "test_run_summary": _pytest_run_summary(run_manifest_path),
        "source_identity": source_identity,
        "delta_lines": delta_line_model["lines"],
        "delta_line_summary": delta_line_model["summary"],
        "delta_syntax_units": syntax_model["units"],
        "delta_syntax_lines": syntax_model["lines"],
        "delta_syntax_summary": syntax_model["summary"],
        "structural_changes": syntax_model["structural_changes"],
        "continuous_dataflow_changes": syntax_model["continuous_dataflow_changes"],
        "initialization_changes": syntax_model["initialization_changes"],
        "syntax_classification_summary": syntax_model["classification_summary"],
        "syntax_parser": syntax_model["parser"],
        "deleted_rtl": delta_line_model["deletions"],
        "excluded_rtl_delta": delta_line_model["exclusions"],
        "domain_coverage": domain_coverage,
        "scala_deltas": scala_deltas,
        "points": sorted(rows, key=lambda row: (row["path"], row["line"], row["kind"], row["description"])),
    }
    report["module_coverage"] = _module_coverage(rows)
    report["source_lines"] = _source_line_map(rows, expected_rtl_root)
    no_reliable_evidence = int(
        syntax_model["coverage"].get("no_reliable_evidence", 0)
    )
    thresholds_failed = [
        kind
        for kind in policy.get("signoff_kinds", ["line"])
        if threshold_gate.get(
            "incremental_code" if kind == "line" else kind, {}
        ).get("status") != "PASS"
    ]
    if foreign_roots:
        report["signoff_status"] = "BLOCKED_MIXED_BUILD"
    elif source_identity is not None and source_identity.get("status") != "PASS":
        report["signoff_status"] = "BLOCKED_SOURCE_IDENTITY"
    elif source_identity is not None and policy["feature_review"].get("status") != "APPROVED":
        report["signoff_status"] = "BLOCKED_FEATURE_REVIEW"
    elif source_identity is None:
        # Temporary/unit-test snapshots predate source identity; preserve their
        # dynamic-evidence status while production snapshots remain gated above.
        report["signoff_status"] = "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
    elif policy["invalid_waiver_count"]:
        report["signoff_status"] = "BLOCKED_INVALID_WAIVER"
    elif no_reliable_evidence:
        report["signoff_status"] = "BLOCKED_UNINSTRUMENTED_DELTA"
    elif run_manifest_validation is not None and run_manifest_validation["status"] != "PASS":
        report["signoff_status"] = "BLOCKED_INVALID_RUN_MANIFEST"
    elif run_manifest_path is None:
        report["signoff_status"] = "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
    elif evidence_validation is None:
        report["signoff_status"] = "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
    elif evidence_validation["status"] != "PASS":
        report["signoff_status"] = "BLOCKED_INVALID_DYNAMIC_EVIDENCE"
    else:
        feature_results = dynamic_summary["functional_features"]
        checker_results = dynamic_summary["semantic_checkers"]
        invariant_results = dynamic_summary["invariants"]
        if checker_results.get("FAIL", 0) or invariant_results.get("FAIL", 0):
            report["signoff_status"] = "FAIL_DYNAMIC_CHECK"
        elif (
            set(feature_results) - {"HIT"}
            or set(checker_results) - {"PASS"}
            or set(invariant_results) - {"PASS"}
        ):
            report["signoff_status"] = "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
        elif delta_functional_model and delta_functional_model["unapproved_feature_ids"]:
            report["signoff_status"] = "BLOCKED_FEATURE_REVIEW"
        elif report["unmatched_static_point_ids"]:
            report["signoff_status"] = "BLOCKED_UNMAPPED_STATIC_DELTA"
        elif thresholds_failed:
            report["signoff_status"] = "BLOCKED_COVERAGE_THRESHOLD"
        elif functional_summary and functional_summary["status"] != "BOUND_TO_MODIFIED_BUILD":
            report["signoff_status"] = "BLOCKED_FUNCTIONAL_INPUT_BINDING"
        else:
            report["signoff_status"] = "READY_FOR_SIGNOFF_REVIEW"
    write_json(output_json, report)
    if output_html is not None:
        _write_html(output_html, report)
    return report


def _filter_functional_summary(
    functional: dict[str, Any] | None,
    coverage_groups: set[str],
) -> dict[str, Any] | None:
    if not functional:
        return None
    result = dict(functional)
    groups = [
        group
        for group in functional.get("groups", [])
        if str(group.get("coverage_group", "")) in coverage_groups
    ]
    hit = sum(int(group.get("hit", 0)) for group in groups)
    total = sum(int(group.get("total", 0)) for group in groups)
    result.update(
        {
            "groups": groups,
            "hit": hit,
            "total": total,
            "miss": total - hit,
            "pct": 100.0 * hit / total if total else 0.0,
            "scope_filter": sorted(coverage_groups),
        }
    )
    return result


def rescope_delta_coverage(
    snapshot_dir: Path,
    input_report_path: Path,
    scope_path: Path,
    spec_path: Path,
    output_json: Path,
    *,
    output_html: Path | None = None,
    evidence_path: Path | None = None,
) -> dict[str, Any]:
    """Rebuild a report from an existing run without re-reading every .dat file."""
    require_approved_snapshot(snapshot_dir)
    delta = read_json(snapshot_dir / "rtl_delta.json")
    identity = read_json(snapshot_dir / "build_identity.json")
    source_identity_path = snapshot_dir / "source_identity.json"
    source_identity = read_json(source_identity_path) if source_identity_path.is_file() else None
    input_report = read_json(input_report_path)
    scope = read_json(scope_path)
    spec = read_json(spec_path)
    expected = {
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
    }
    for name, value in expected.items():
        if input_report.get(name) != value:
            raise ValueError(f"input report {name} mismatch")
        if name in scope and scope.get(name) != value:
            raise ValueError(f"scope {name} mismatch")
    if spec.get("pair_id") != delta["pair_id"] or spec.get("delta_sha256") != delta["delta_sha256"]:
        raise ValueError("scoped delta spec is not bound to this snapshot")

    scoped_delta = build_scoped_delta(delta, scope)
    selected_locations = {
        (str(row["path"]), line)
        for row in scope.get("rtl_line_ranges", [])
        for line in range(int(row["start"]), int(row["end"]) + 1)
    }
    selected_ids = set(map(str, scope.get("selected_delta_point_ids", [])))
    points = []
    matched_ids: set[str] = set()
    for point in input_report.get("points", []):
        location = (str(point.get("path", "")), int(point.get("line", 0)))
        if location not in selected_locations:
            continue
        row = dict(point)
        row["point_ids"] = sorted(selected_ids.intersection(map(str, point.get("point_ids", []))))
        if not row["point_ids"]:
            continue
        matched_ids.update(row["point_ids"])
        points.append(row)

    metrics = {kind: {"hit": 0, "total": 0, "miss": 0, "pct": 0.0} for kind in COVERAGE_KINDS}
    for row in points:
        if row.get("waived"):
            continue
        metric = metrics[str(row["kind"])]
        metric["total"] += 1
        metric["hit"] += int(bool(row.get("hit")))
    for metric in metrics.values():
        metric["miss"] = metric["total"] - metric["hit"]
        metric["pct"] = 100.0 * metric["hit"] / metric["total"] if metric["total"] else 0.0

    modified_rtl_root = Path(str(identity["modified"]["rtl_root"]))
    baseline_rtl_root = Path(str(identity["baseline"]["rtl_root"]))
    line_model = build_delta_line_model(
        scoped_delta,
        points,
        modified_rtl_root,
        baseline_rtl_root,
    )
    scoped_syntax_points: list[dict[str, Any]] = []
    for unit in input_report.get("delta_syntax_units", []):
        if not selected_ids.intersection(map(str, unit.get("point_ids", []))):
            continue
        evidence = unit.get("evidence", {})
        for key in (
            "points",
            "direct_line_points",
            "controlling_branch_points",
            "expression_points",
            "toggle_points",
        ):
            scoped_syntax_points.extend(
                point for point in evidence.get(key, []) if isinstance(point, dict)
            )
    syntax_model = build_delta_syntax_model(
        scoped_delta,
        _dedupe_persisted_syntax_points(scoped_syntax_points) or points,
        modified_rtl_root,
    )
    if scope.get("scope_id") == "SPEC01_BPU_FLUSH":
        for row in line_model["lines"]:
            row["domain"] = "BPU/Flush"
        for row in line_model["deletions"]:
            row["domain"] = "BPU/Flush"
        for row in syntax_model["lines"]:
            row["domain"] = "BPU/Flush"
        for unit in syntax_model["units"]:
            unit["domain"] = "BPU/Flush"
    domains = build_domain_coverage(line_model["lines"], points)
    policy = dict(input_report.get("coverage_policy") or _coverage_policy(snapshot_dir))
    policy["feature_review"] = dict(scope.get("feature_review", {}))
    thresholds = threshold_results(metrics, policy.get("thresholds", DEFAULT_THRESHOLDS))
    thresholds["incremental_code"] = {
        "threshold": float(policy.get("thresholds", DEFAULT_THRESHOLDS).get("line", 95.0)),
        "actual": float(syntax_model["coverage"]["pct"]),
        "status": (
            "PASS"
            if syntax_model["coverage"]["total"]
            and syntax_model["coverage"]["pct"]
            >= float(policy.get("thresholds", DEFAULT_THRESHOLDS).get("line", 95.0))
            else "FAIL"
        ),
    }
    evidence = None
    evidence_validation = None
    dynamic_summary = None
    if evidence_path is not None:
        from .strategy_evidence import validate_scoped_strategy_evidence

        evidence_validation = validate_scoped_strategy_evidence(
            snapshot_dir, scope_path, spec_path, evidence_path
        )
        if evidence_validation["status"] != "PASS":
            raise ValueError("invalid scoped strategy evidence: " + "; ".join(evidence_validation["errors"]))
        evidence = read_json(evidence_path)
        dynamic_summary = summarize_dynamic_evidence(evidence)
    functional_model = build_delta_functional_model(spec, evidence, policy)
    invariant_model = build_invariant_model(spec, evidence)
    feature_count = sum(len(group.get("features", [])) for group in spec.get("feature_groups", []))
    checker_count = sum(
        len(feature.get("semantic_checkers", []))
        for group in spec.get("feature_groups", [])
        for feature in group.get("features", [])
    )
    functional = (
        _filter_functional_summary(input_report.get("functional_coverage"), {"bpu_context_flush_flow"})
        if scope.get("scope_id") == "SPEC01_BPU_FLUSH"
        else input_report.get("functional_coverage")
    )
    catalog_path = snapshot_dir.parent.parent / "test_baselines" / "current_test_catalog.json"
    test_catalog = read_json(catalog_path) if catalog_path.is_file() else None
    test_review_path = snapshot_dir / "bpu_refresh_test_review.json"
    bpu_refresh_test_review = (
        read_json(test_review_path) if test_review_path.is_file() else None
    )
    run_log = (input_report.get("test_run_summary") or {}).get("log")
    test_item_source_summary = _pytest_item_source_summary(
        test_catalog,
        Path(str(run_log)) if run_log else None,
    )
    compile_audit_path = snapshot_dir / "bpu_flush_disabled_rtl_audit.json"
    compile_audit = read_json(compile_audit_path) if compile_audit_path.is_file() else None
    observability_audit_path = snapshot_dir / "observability_audit.json"
    observability_audit = (
        read_json(observability_audit_path)
        if observability_audit_path.is_file()
        else None
    )
    report_scope = dict(scope)
    if observability_audit is not None:
        report_scope["ucagent_observability_audit"] = observability_audit
    report_scope["supplemental_coverage"] = input_report.get(
        "supplemental_coverage",
        {"status": "PASS", "count": 0, "entries": [], "errors": []},
    )
    report: dict[str, Any] = {
        "schema": "frontend-delta-coverage/v3",
        "created_at": utc_now(),
        **expected,
        "baseline_dynamic_run": False,
        "coverage_inputs": list(input_report.get("coverage_inputs", [])),
        "modified_rtl_root": str(modified_rtl_root),
        "foreign_rtl_roots": list(input_report.get("foreign_rtl_roots", [])),
        "status": str(input_report.get("status", "PASS")),
        "static_delta_point_count": len(selected_ids),
        "instrumented_delta_point_count": len(matched_ids),
        "unmatched_static_point_ids": sorted(selected_ids - matched_ids),
        "code_coverage": metrics,
        "incremental_code_coverage": syntax_model["coverage"],
        "coverage_policy": policy,
        "coverage_thresholds": thresholds,
        "functional_coverage": functional,
        "delta_functional_features": None,
        "delta_functional_model": functional_model,
        "semantic_checkers": {
            "status": "NOT_RUN" if evidence_validation is None else evidence_validation["status"],
            "feature_count": feature_count,
            "checker_count": checker_count,
            "results": None if dynamic_summary is None else dynamic_summary["semantic_checkers"],
        },
        "invariants": {
            "status": "NOT_RUN" if evidence_validation is None else evidence_validation["status"],
            "count": len(spec.get("invariants", [])),
            "results": None if dynamic_summary is None else dynamic_summary["invariants"],
            "items": invariant_model,
        },
        "dynamic_evidence": {
            "path": None if evidence_path is None else str(evidence_path.resolve()),
            "validation": evidence_validation,
            "run_id": None if dynamic_summary is None else dynamic_summary["run_id"],
        },
        "run_manifest": input_report.get("run_manifest", {}),
        "test_run_summary": input_report.get("test_run_summary"),
        "test_catalog": test_catalog,
        "test_item_source_summary": test_item_source_summary,
        "bpu_refresh_test_review": bpu_refresh_test_review,
        "compile_switch_audit": compile_audit,
        "source_identity": source_identity,
        "verification_scope": report_scope,
        "delta_lines": line_model["lines"],
        "delta_line_summary": line_model["summary"],
        "delta_syntax_units": syntax_model["units"],
        "delta_syntax_lines": syntax_model["lines"],
        "delta_syntax_summary": syntax_model["summary"],
        "structural_changes": syntax_model["structural_changes"],
        "continuous_dataflow_changes": syntax_model["continuous_dataflow_changes"],
        "initialization_changes": syntax_model["initialization_changes"],
        "syntax_classification_summary": syntax_model["classification_summary"],
        "syntax_parser": syntax_model["parser"],
        "deleted_rtl": line_model["deletions"],
        "excluded_rtl_delta": line_model["exclusions"],
        "domain_coverage": domains,
        "scala_deltas": list(scope.get("source_deltas", [])),
        "points": sorted(points, key=lambda row: (row["path"], row["line"], row["kind"], row.get("description", ""))),
    }
    for supplemental_entry in (
        report_scope.get("supplemental_coverage", {}).get("entries", [])
    ):
        unreachable = supplemental_entry.get("protocol_unreachable", {})
        point_name = str(unreachable.get("point", ""))
        match = re.fullmatch(r"(\d+):(if|else|elsif)", point_name)
        if match is None or int(unreachable.get("count", -1)) != 0:
            continue
        for point in report["points"]:
            if (
                point.get("path") == "rtl/MicroBtb.sv"
                and int(point.get("line", 0)) == int(match.group(1))
                and point.get("kind") == "line"
                and point.get("description") == match.group(2)
            ):
                point["reachability"] = "UNREACHABLE_BY_PROTOCOL"
                point["reachability_reason"] = str(unreachable.get("reason", ""))
    report["module_coverage"] = _module_coverage(points)
    report["source_lines"] = _source_line_map(points, str(modified_rtl_root))
    implementation_audit = scope.get("implementation_audit", [])
    if scope.get("mapping_status") != "EXACT_SAME_BASELINE_RTL":
        report["signoff_status"] = "BLOCKED_SCOPE_MAPPING"
    elif any(
        item.get("status") in {"SPEC_MISMATCH", "SPEC_INCONSISTENCY"}
        for item in implementation_audit
    ):
        report["signoff_status"] = "BLOCKED_SPEC_IMPLEMENTATION_MISMATCH"
    elif evidence_validation is None:
        report["signoff_status"] = "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
    elif any(
        row.get("status") == "FAIL"
        for row in evidence.get("semantic_checkers", []) + evidence.get("invariants", [])
    ):
        report["signoff_status"] = "FAIL_DYNAMIC_CHECK"
    elif any(
        row.get("status") != "PASS"
        for row in evidence.get("semantic_checkers", []) + evidence.get("invariants", [])
    ) or any(row.get("status") != "HIT" for row in evidence.get("functional_features", [])):
        report["signoff_status"] = "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE"
    elif any(
        thresholds.get("incremental_code" if kind == "line" else kind, {}).get("status") != "PASS"
        for kind in policy.get("signoff_kinds", ["line"])
    ):
        report["signoff_status"] = "BLOCKED_COVERAGE_THRESHOLD"
    elif scope.get("scope_id") == "BPU_FLUSH_STRATEGY" and (
        compile_audit is None or compile_audit.get("status") != "PASS"
    ):
        report["signoff_status"] = "BLOCKED_COMPILE_SWITCH_AUDIT"
    else:
        report["signoff_status"] = "READY_FOR_SIGNOFF_REVIEW"
    blockers = []
    if scope.get("mapping_status") != "EXACT_SAME_BASELINE_RTL":
        blockers.append("BLOCKED_SCOPE_MAPPING")
    if any(item.get("status") in {"SPEC_MISMATCH", "SPEC_INCONSISTENCY"} for item in implementation_audit):
        blockers.append("BLOCKED_SPEC_IMPLEMENTATION_MISMATCH")
    if evidence_validation is None or any(
        row.get("status") != "PASS"
        for row in (evidence or {}).get("semantic_checkers", []) + (evidence or {}).get("invariants", [])
    ) or any(row.get("status") != "HIT" for row in (evidence or {}).get("functional_features", [])):
        blockers.append("BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE")
    if any(
        thresholds.get("incremental_code" if kind == "line" else kind, {}).get("status") != "PASS"
        for kind in policy.get("signoff_kinds", ["line"])
    ):
        blockers.append("BLOCKED_COVERAGE_THRESHOLD")
    if scope.get("scope_id") == "BPU_FLUSH_STRATEGY" and (
        compile_audit is None or compile_audit.get("status") != "PASS"
    ):
        blockers.append("BLOCKED_COMPILE_SWITCH_AUDIT")
    report["signoff_blockers"] = list(dict.fromkeys(blockers))
    write_json(output_json, report)
    if output_html is not None:
        _write_html(output_html, report)
    return report


def _status_class(value: Any) -> str:
    normalized = str(value).upper()
    if normalized in {"PASS", "HIT", "READY_FOR_SIGNOFF_REVIEW", "BOUND_TO_MODIFIED_BUILD"}:
        return "ok"
    if normalized in {"FAIL", "FAIL_DYNAMIC_CHECK", "BLOCKED_MIXED_BUILD"}:
        return "bad"
    if normalized.startswith("BLOCKED"):
        return "warn"
    if normalized in {"MISS", "PARTIAL", "VACUOUS", "NOT_OBSERVABLE"}:
        return "warn"
    return "neutral"


def _badge(value: Any, *, label: str | None = None) -> str:
    text = str(value)
    return '<span class="badge {}">{}</span>'.format(
        _status_class(text), html.escape(label if label is not None else text)
    )


def _status_breakdown(summary: dict[str, int] | None) -> str:
    if not summary:
        return _badge("NOT_PROVIDED")
    parts = []
    for status, count in sorted(summary.items()):
        parts.append(
            '<span class="breakdown-item">{} <strong>{}</strong></span>'.format(
                _badge(status), count
            )
        )
    return "".join(parts)


def _coverage_metric(hit: int, total: int) -> dict[str, Any]:
    """Return one stable metric shape for both the JSON report and the UI."""
    return {
        "hit": int(hit),
        "total": int(total),
        "miss": int(total - hit),
        "pct": (100.0 * hit / total) if total else 0.0,
    }


def _module_coverage(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate mapped delta points by RTL file for the hierarchical report."""
    modules: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: {"hit": 0, "total": 0})
    )
    for row in rows:
        path = str(row.get("path", "<unknown>"))
        kind = str(row.get("kind", ""))
        if kind not in COVERAGE_KINDS:
            continue
        modules[path][kind]["total"] += 1
        modules[path][kind]["hit"] += int(bool(row.get("hit")))

    result: list[dict[str, Any]] = []
    for path in sorted(modules):
        metrics = {
            kind: _coverage_metric(
                modules[path][kind]["hit"], modules[path][kind]["total"]
            )
            for kind in COVERAGE_KINDS
        }
        hit = sum(metric["hit"] for metric in metrics.values())
        total = sum(metric["total"] for metric in metrics.values())
        result.append(
            {
                "path": path,
                "name": Path(path).name,
                "directory": str(Path(path).parent),
                "metrics": metrics,
                "overall": _coverage_metric(hit, total),
            }
        )
    return result


def _source_line_map(rows: list[dict[str, Any]], rtl_root: str) -> dict[str, dict[str, str]]:
    """Load only source lines referenced by mapped points for in-browser inspection."""
    grouped: dict[str, set[int]] = defaultdict(set)
    for row in rows:
        try:
            grouped[str(row["path"])].add(int(row["line"]))
        except (KeyError, TypeError, ValueError):
            continue

    root = Path(rtl_root)
    result: dict[str, dict[str, str]] = {}
    for relpath, line_numbers in grouped.items():
        source_path = root.parent / relpath
        try:
            lines = source_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        context_lines = {
            context_line
            for line in line_numbers
            for context_line in range(max(1, line - 3), min(len(lines), line + 3) + 1)
        }
        result[relpath] = {
            str(line): lines[line - 1] for line in sorted(context_lines)
        }
    return result


def _write_html_legacy(path: Path, report: dict[str, Any]) -> None:
    """Write a self-contained Chinese coverage dashboard.

    The HTML deliberately keeps all filtering client-side: the report can be
    copied to another machine and opened without a backend or a database.
    """
    functional = report.get("functional_coverage")
    functional_groups = [] if not functional else functional.get("groups", [])
    semantic = report["semantic_checkers"]
    invariants = report["invariants"]
    evidence_validation = (report.get("dynamic_evidence") or {}).get("validation") or {}
    manifest_validation = (report.get("run_manifest") or {}).get("validation") or {}
    run_id = manifest_validation.get("run_id") or (report.get("dynamic_evidence") or {}).get("run_id") or "-"
    signoff = str(report.get("signoff_status", "UNKNOWN"))
    points = report.get("points", [])
    modules = report.get("module_coverage") or _module_coverage(points)
    source_lines = report.get("source_lines") or _source_line_map(
        points, str(report.get("modified_rtl_root", ""))
    )

    status_labels = {
        "PASS": "通过",
        "HIT": "已覆盖",
        "MISS": "未覆盖",
        "PARTIAL": "部分覆盖",
        "FAIL": "失败",
        "NOT_RUN": "未运行",
        "NOT_PROVIDED": "未提供",
        "NOT_OBSERVABLE": "不可观测",
        "VACUOUS": "空通过",
        "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "动态证据不完整",
        "BLOCKED_UNMAPPED_STATIC_DELTA": "存在未映射增量点",
        "BLOCKED_FUNCTIONAL_INPUT_BINDING": "功能覆盖输入未绑定",
        "FAIL_DYNAMIC_CHECK": "动态检查失败",
        "BLOCKED_MIXED_BUILD": "混入多个 RTL 构建",
        "READY_FOR_SIGNOFF_REVIEW": "可进入签核复核",
        "BOUND_TO_MODIFIED_BUILD": "已绑定修改版 DUT",
        "UNKNOWN": "未知",
    }
    signoff_reason = {
        "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "功能点、语义 checker 或不变性断言仍缺少修改版 DUT 的动态证据。",
        "BLOCKED_UNMAPPED_STATIC_DELTA": "部分静态增量点尚未映射到修改版 RTL 覆盖点。",
        "BLOCKED_FUNCTIONAL_INPUT_BINDING": "功能覆盖输入没有绑定到本轮修改版构建。",
        "FAIL_DYNAMIC_CHECK": "语义 checker 或不变性断言报告失败。",
        "BLOCKED_MIXED_BUILD": "覆盖率输入包含多个 RTL 构建。",
    }.get(signoff, "请查看下方详细覆盖率和证据。")
    kind_labels = {"line": "行", "branch": "分支", "expr": "表达式", "toggle": "翻转"}

    def label(value: Any) -> str:
        return status_labels.get(str(value), str(value))

    def badge(value: Any, text: str | None = None) -> str:
        return _badge(value, label=text or label(value))

    def metric_card(kind: str) -> str:
        metric = report["code_coverage"][kind]
        pct = float(metric["pct"])
        return (
            '<article class="metric-card"><div class="metric-title"><span>{}</span>'
            '<strong>{:.2f}%</strong></div><div class="metric-bar"><i style="width:{:.2f}%"></i></div>'
            '<div class="metric-meta"><span>已覆盖 {}</span><span>未覆盖 {}</span><span>共 {}</span></div></article>'
        ).format(kind_labels[kind], pct, pct, metric["hit"], metric["miss"], metric["total"])

    def breakdown(summary: dict[str, int] | None) -> str:
        if not summary:
            return badge("NOT_PROVIDED")
        return "".join(
            '<span class="breakdown-item">{} <b>{}</b></span>'.format(
                badge(status), count
            )
            for status, count in sorted(summary.items())
        )

    functional_summary = "未提供"
    if functional:
        functional_summary = "{}/{} ({:.2f}%)".format(
            functional["hit"], functional["total"], functional["pct"]
        )
    delta_feature_summary = report.get("delta_functional_features") or {}
    dynamic_complete = (
        semantic.get("results") == {"PASS": semantic.get("checker_count", 0)}
        and invariants.get("results") == {"PASS": invariants.get("count", 0)}
    )
    json_for_script = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    point_payload = json_for_script(points)
    module_payload = json_for_script(modules)
    source_payload = json_for_script(source_lines)
    functional_payload = json_for_script(functional_groups)

    document = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Frontend 增量覆盖率报告</title>
<style>
:root{--ink:#17212b;--muted:#607080;--line:#cfd8df;--paper:#edf1f4;--panel:#fff;--blue:#1769aa;--green:#13a538;--red:#e34848;--amber:#b7791f;--shadow:0 2px 8px rgba(20,35,50,.08)}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.45 "Segoe UI",Arial,sans-serif}main{max-width:1800px;margin:auto;padding:22px 28px 54px}h1{font-size:27px;margin:0 0 5px}h2{font-size:18px;margin:0 0 13px}h3{font-size:15px;margin:0 0 9px}p{margin:0 0 10px}code{font:12px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;overflow-wrap:anywhere}.muted,.note{color:var(--muted)}.note{font-size:12px}
.hero,.panel,.metric-card{background:var(--panel);border:1px solid var(--line);box-shadow:var(--shadow)}.hero{padding:21px 24px;margin-bottom:16px;border-left:5px solid var(--blue)}.hero-row{display:flex;justify-content:space-between;gap:20px}.hero-status{text-align:right;min-width:245px}.status-reason{color:var(--muted);font-size:12px;margin-top:8px}.eyebrow{color:var(--muted);font-size:11px;font-weight:700;letter-spacing:.08em}.meta-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:16px}.meta-item{border-top:1px solid var(--line);padding-top:8px;min-width:0}.meta-label{color:var(--muted);font-size:11px;font-weight:700}.meta-value{margin-top:4px;overflow-wrap:anywhere}
.badge{display:inline-flex;align-items:center;min-height:21px;padding:2px 7px;border:1px solid currentColor;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap}.badge.ok{color:#087a2c;background:#ecf9ef}.badge.bad{color:#b42318;background:#fff0ef}.badge.warn{color:#986515;background:#fff8e7}.badge.neutral{color:#5b6875;background:#f0f3f5}.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:16px}.metric-card{padding:14px 16px}.metric-title{display:flex;justify-content:space-between;align-items:baseline;color:var(--muted);font-size:12px;font-weight:700}.metric-title strong{font-size:21px;color:var(--ink)}.metric-bar,.bar{height:9px;background:#e4e9ed;overflow:hidden;border-radius:2px}.metric-bar{margin:10px 0 8px}.metric-bar i,.bar i{display:block;height:100%;background:var(--green);border-radius:2px}.metric-meta{display:flex;justify-content:space-between;color:var(--muted);font-size:11px}
.gate-grid{display:grid;grid-template-columns:1.1fr 1fr;gap:16px;margin-bottom:16px}.panel{padding:18px;margin-bottom:16px}.gate-panel{border-top:4px solid var(--amber)}.gate-list{display:grid;gap:8px}.gate-row{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #e8edf0;padding-bottom:8px}.gate-row:last-child{border-bottom:0;padding-bottom:0}.breakdown{display:flex;flex-wrap:wrap;gap:7px}.breakdown-item{display:inline-flex;align-items:center;gap:4px;color:var(--muted);font-size:12px}
.tabs{display:flex;gap:3px;border-bottom:1px solid var(--line);margin:0 0 16px;overflow:auto}.tab{border:0;background:transparent;color:var(--muted);padding:10px 15px;font:600 13px inherit;cursor:pointer;border-bottom:3px solid transparent;white-space:nowrap}.tab:hover,.tab.active{color:var(--blue);border-bottom-color:var(--blue)}.tab-panel{display:none}.tab-panel.active{display:block}
.section-head{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;margin-bottom:13px}.section-head h2{margin-bottom:3px}
.table-wrap{border:1px solid var(--line);overflow:auto;max-height:700px;background:#fff}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border-bottom:1px solid #e5eaee;padding:8px 9px;text-align:left;vertical-align:middle;white-space:nowrap}th{position:sticky;top:0;background:#e9eef2;color:#455362;font-size:11px;z-index:2}tr:hover td{background:#f6fafc}.tree-grid{border:1px solid var(--line);overflow:auto;max-height:700px;background:#fff}.tree-header{position:sticky;top:0;background:#e9eef2;color:#455362;font-size:11px;font-weight:700;z-index:2}.tree-name{display:flex;align-items:center;gap:7px;min-width:310px}.tree-folder>summary,.tree-module>summary{list-style:none;cursor:pointer}.tree-folder>summary::-webkit-details-marker,.tree-module>summary::-webkit-details-marker{display:none}.tree-folder>summary:before,.tree-module>summary:before{content:"+";display:inline-grid;place-items:center;width:17px;height:17px;border:1px solid #9aa9b4;color:#5e6d79;font-weight:700;margin-right:5px}.tree-folder[open]>summary:before,.tree-module[open]>summary:before{content:"-"}.tree-folder>summary{background:#f3f6f8;font-weight:700}.tree-module>summary{background:#fff}.tree-folder>summary:hover,.tree-module>summary:hover{background:#f4f9fd}.tree-row{display:grid;grid-template-columns:minmax(310px,1.6fr) repeat(5,minmax(125px,1fr));align-items:center;gap:6px;padding:8px 9px;border-bottom:1px solid #e5eaee;min-width:980px}.tree-module>summary .tree-name{padding-left:19px;font-weight:600}.tree-detail{padding:14px 18px 16px 45px;background:#fafcfd;border-bottom:1px solid var(--line)}.metric-cell{display:grid;grid-template-columns:75px auto;align-items:center;gap:7px;min-width:120px}.metric-cell .bar{height:8px}.metric-cell .pct{font-weight:700;text-align:right}.metric-cell small{grid-column:1 / -1;color:var(--muted);font-size:10px}.na{color:#9aa7b1}.module-note{margin-bottom:9px}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:11px}.toolbar input,.toolbar select{height:33px;border:1px solid #bfcbd4;background:#fff;padding:0 8px;color:var(--ink);font:13px inherit}.toolbar input{min-width:260px;flex:1}.toolbar label{color:var(--muted);font-size:12px}.page-info{color:var(--muted);font-size:12px;margin-left:auto}.pager{display:flex;gap:6px;align-items:center;margin-top:10px}.pager button,.link-button{border:1px solid #b9c6cf;background:#fff;padding:6px 10px;cursor:pointer;color:var(--ink)}.pager button:disabled{opacity:.45;cursor:not-allowed}.empty{padding:25px;text-align:center;color:var(--muted)}.footnote{color:var(--muted);font-size:12px;margin-top:11px}.point-button{border:0;background:transparent;color:var(--blue);cursor:pointer;text-align:left;padding:0;font:inherit}.point-button:hover{text-decoration:underline}.point-detail{margin-top:14px;border:1px solid var(--line);background:#fff;padding:14px}.detail-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-bottom:11px}.detail-item{border-top:1px solid #e8edf0;padding-top:6px}.detail-item span{display:block;color:var(--muted);font-size:11px}.source-line{display:grid;grid-template-columns:58px 1fr;gap:9px;padding:9px;background:#f8fafb;border-left:4px solid var(--green)}.source-line.miss{border-left-color:var(--red)}.source-line .lineno{color:var(--muted);text-align:right}.source-line code{white-space:pre-wrap;color:#25313b}.functional-progress{display:flex;align-items:center;gap:8px}.functional-progress .bar{width:95px;height:8px}.functional-progress .bar i{background:var(--blue)}
@media(max-width:1050px){main{padding:16px 12px 40px}.hero-row,.gate-grid{display:block}.hero-status{text-align:left;margin-top:13px}.meta-grid,.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.tree-row{grid-template-columns:minmax(250px,1.5fr) repeat(5,minmax(110px,1fr))}.table-wrap{max-height:620px}}@media(max-width:620px){.meta-grid,.metric-grid{grid-template-columns:1fr}h1{font-size:23px}.toolbar input{min-width:100%}.page-info{margin-left:0}.detail-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style><style>.legend{display:flex;flex-wrap:wrap;gap:12px;margin-top:8px}</style></head><body><main>
<header class="hero"><div class="hero-row"><div><div class="eyebrow">UCAgent 单边增量验证报告</div><h1>Frontend 增量覆盖率</h1><p class="muted">baseline 仅用于静态差分；所有动态覆盖率和检查结果均来自修改版 DUT。</p></div><div class="hero-status"><div>__SIGNOFF_BADGE__</div><div class="status-reason">__SIGNOFF_REASON__</div></div></div><div class="meta-grid"><div class="meta-item"><div class="meta-label">提取状态</div><div class="meta-value">__EXTRACTION_BADGE__</div></div><div class="meta-item"><div class="meta-label">回归批次</div><div class="meta-value"><code>__RUN_ID__</code></div></div><div class="meta-item"><div class="meta-label">baseline / modified 配对</div><div class="meta-value"><code>__PAIR_ID__</code></div></div><div class="meta-item"><div class="meta-label">修改版构建</div><div class="meta-value"><code>__BUILD_ID__</code></div></div></div></header>
<!-- Incremental code coverage: modified RTL only. --><section><div class="metric-grid">__METRIC_CARDS__</div></section>
<section class="gate-grid"><article class="panel gate-panel"><h2>签核门禁</h2><p class="note">“报告生成成功”不等于验证已完成。</p><div class="gate-list"><div class="gate-row"><span>baseline 动态运行</span>__BASELINE_BADGE__</div><div class="gate-row"><span>回归清单</span>__MANIFEST_BADGE__</div><div class="gate-row"><span>动态证据格式</span>__EVIDENCE_BADGE__</div><div class="gate-row"><span>未映射静态增量点</span>__UNMATCHED_BADGE__</div></div></article><article class="panel"><h2>覆盖率摘要</h2><div class="gate-list"><div class="gate-row"><span>原有功能覆盖</span><strong>__FUNCTIONAL_SUMMARY__</strong></div><div class="gate-row"><span>增量功能点</span><span class="breakdown">__FEATURE_BREAKDOWN__</span></div><div class="gate-row"><span>语义 checker</span><span class="breakdown">__SEMANTIC_BREAKDOWN__</span></div><div class="gate-row"><span>不变性断言</span><span class="breakdown">__INVARIANT_BREAKDOWN__</span></div></div></article></section>
<nav class="tabs" aria-label="报告栏目"><button class="tab active" data-tab="overview">总览</button><button class="tab" data-tab="modules">增量模块覆盖率</button><button class="tab" data-tab="functional">功能覆盖率</button><button class="tab" data-tab="evidence">语义检查与断言</button></nav>
<section class="tab-panel active" id="tab-overview"><article class="panel"><h2>本轮报告范围</h2><div class="gate-list"><div class="gate-row"><span>功能覆盖 bin</span>__FUNCTIONAL_BADGE__</div><div class="gate-row"><span>增量 RTL 分母</span><strong>__STATIC_COUNT__ 个静态点 / __INSTRUMENTED_COUNT__ 个已插桩点</strong></div><div class="gate-row"><span>未映射静态点</span>__UNMATCHED_BADGE__</div><div class="gate-row"><span>动态语义证据</span>__DYNAMIC_BADGE__</div></div><p class="footnote">本报告不会执行 baseline DUT；代码覆盖率分母来自 baseline 与 modified 的静态差异，命中数据只来自 modified DUT。</p></article></section>
<section class="tab-panel" id="tab-modules"><article class="panel"><div class="section-head"><div><h2>增量 RTL 模块树</h2><span class="note">展开模块后，可直接查看全部或未覆盖的行、分支、表达式、翻转点。</span></div><span class="note">__MODULE_COUNT__ 个文件 / __POINT_COUNT__ 个覆盖点</span></div><div class="tree-grid"><div class="tree-row tree-header"><span>模块 / 文件</span><span>综合</span><span>行</span><span>分支</span><span>表达式</span><span>翻转</span></div><div id="moduleTree"></div></div><section class="point-detail" id="modulePointPanel"><h3>覆盖点详情</h3><p class="note">请先展开并选择一个 RTL 模块。</p></section></article></section>
<section class="tab-panel" id="tab-functional"><article class="panel"><div class="section-head"><div><h2>功能覆盖率</h2><span class="note">功能点“发生过”不代表语义正确，正确性请结合 checker 和断言查看。</span></div><span class="note">__FUNCTIONAL_COUNT_TEXT__</span></div><div class="table-wrap"><table><thead><tr><th>覆盖组</th><th>已覆盖</th><th>未覆盖</th><th>总数</th><th>状态</th><th>覆盖率</th></tr></thead><tbody id="functionalBody"></tbody></table></div></article></section>
<section class="tab-panel" id="tab-evidence"><div class="gate-grid"><article class="panel"><div class="section-head"><div><h2>语义 checker</h2><span class="note">__SEMANTIC_FEATURE_COUNT__ 个功能 / __SEMANTIC_CHECKER_COUNT__ 个 checker</span></div></div><p class="note">格式校验：__EVIDENCE_BADGE__；实际执行结果：</p><div class="breakdown">__SEMANTIC_BREAKDOWN__</div></article><article class="panel"><div class="section-head"><div><h2>不变性断言</h2><span class="note">__INVARIANT_COUNT__ 个断言</span></div></div><p class="note">格式校验：__EVIDENCE_BADGE__；实际执行结果：</p><div class="breakdown">__INVARIANT_BREAKDOWN__</div></article></div><article class="panel"><h2>结果解释</h2><p class="note">证据格式 PASS 只说明 JSON 完整且绑定正确，不会把 NOT_RUN 自动变成 PASS。每个 checker 仍需记录 attempt/pass/fail；从未触发的断言应标记为 VACUOUS。</p></article></section>
<section class="panel" id="pointPanel"><div class="section-head"><div><h2>覆盖点明细</h2><span class="note">可按模块、覆盖类型、状态和关键字筛选；点击具体点查看源码行。</span></div><span class="note" id="pointInfo"></span></div><div class="toolbar"><label for="moduleFilter">模块</label><select id="moduleFilter"><option value="">全部模块</option></select><label for="kindFilter">类型</label><select id="kindFilter"><option value="">全部</option><option value="line">行</option><option value="branch">分支</option><option value="expr">表达式</option><option value="toggle">翻转</option></select><label for="statusFilter">状态</label><select id="statusFilter"><option value="">全部</option><option value="HIT">已覆盖</option><option value="MISS">未覆盖</option></select><input id="pathFilter" type="search" placeholder="搜索路径、行号、增量点 ID 或描述"><span class="page-info" id="pageInfo"></span></div><div class="table-wrap"><table><thead><tr><th>类型</th><th>RTL 文件</th><th>行</th><th>状态</th><th>命中次数</th><th>增量点 ID</th><th>描述 / 信号</th></tr></thead><tbody id="pointBody"></tbody></table><div class="empty" id="emptyPoints" hidden>没有匹配的覆盖点。</div></div><div class="pager"><button id="prevPage" type="button">上一页</button><span id="pageLabel"></span><button id="nextPage" type="button">下一页</button></div><div class="point-detail" id="pointInspector"><h3>源码定位</h3><p class="note">点击上方覆盖点后，这里会显示命中状态、增量点、源码行和描述。</p></div></section>
<script id="points-data" type="application/json">__POINT_PAYLOAD__</script><script id="modules-data" type="application/json">__MODULE_PAYLOAD__</script><script id="source-data" type="application/json">__SOURCE_PAYLOAD__</script><script id="functional-data" type="application/json">__FUNCTIONAL_PAYLOAD__</script>
<script>
(() => {
  const points = JSON.parse(document.getElementById('points-data').textContent || '[]');
  const modules = JSON.parse(document.getElementById('modules-data').textContent || '[]');
  const sources = JSON.parse(document.getElementById('source-data').textContent || '{}');
  const functional = JSON.parse(document.getElementById('functional-data').textContent || '[]');
  const labels = {line:'行', branch:'分支', expr:'表达式', toggle:'翻转', HIT:'已覆盖', MISS:'未覆盖', PASS:'通过', PARTIAL:'部分覆盖', NOT_RUN:'未运行', NOT_OBSERVABLE:'不可观测', VACUOUS:'空通过'};
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const metric = m => {
    if (!m || !m.total) return '<span class="na">--</span>';
    const pct = Number(m.pct || 0);
    return `<div class="metric-cell"><div class="bar"><i style="width:${Math.min(100, Math.max(0, pct)).toFixed(2)}%"></i></div><span class="pct">${pct.toFixed(2)}%</span><small>${m.hit} / ${m.total}（已覆盖 / 总数）</small></div>`;
  };
  const aggregate = list => {
    const out = {hit:0,total:0};
    list.forEach(m => { out.hit += Number(m?.hit || 0); out.total += Number(m?.total || 0); });
    out.miss = out.total - out.hit; out.pct = out.total ? out.hit * 100 / out.total : 0; return out;
  };
  const tabs = [...document.querySelectorAll('.tab')];
  tabs.forEach(tab => tab.addEventListener('click', () => {
    tabs.forEach(item => item.classList.toggle('active', item === tab));
    document.querySelectorAll('.tab-panel').forEach(panel => panel.classList.toggle('active', panel.id === 'tab-' + tab.dataset.tab));
  }));
  const moduleTree = document.getElementById('moduleTree');
  const moduleFilter = document.getElementById('moduleFilter');
  const modulePointPanel = document.getElementById('modulePointPanel');
  const dirs = [...new Set(modules.map(m => m.directory || '.'))].sort();
  const folderRows = dirs.map(dir => {
    const children = modules.filter(m => (m.directory || '.') === dir);
    const overall = aggregate(children.map(m => m.overall));
    const kinds = ['line','branch','expr','toggle'].map(kind => aggregate(children.map(m => m.metrics[kind])));
    const childHtml = children.map(m => `<details class="tree-module" data-module="${esc(m.path)}"><summary class="tree-row"><span class="tree-name"><span>${esc(m.name)}</span></span>${metric(m.overall)}${metric(m.metrics.line)}${metric(m.metrics.branch)}${metric(m.metrics.expr)}${metric(m.metrics.toggle)}</summary><div class="tree-detail"><div class="toolbar module-tools"><span class="note">查看：</span><button class="link-button" data-module-action="all" data-module="${esc(m.path)}">全部覆盖点</button><button class="link-button" data-module-action="miss" data-module="${esc(m.path)}">全部未覆盖</button><button class="link-button" data-module-action="line-miss" data-module="${esc(m.path)}">未覆盖行</button><button class="link-button" data-module-action="branch-miss" data-module="${esc(m.path)}">未覆盖分支</button><button class="link-button" data-module-action="expr-miss" data-module="${esc(m.path)}">未覆盖表达式</button><button class="link-button" data-module-action="toggle-miss" data-module="${esc(m.path)}">未覆盖翻转</button></div></div></details>`).join('');
    return `<details class="tree-folder" open><summary class="tree-row"><span class="tree-name"><span>${esc(dir)}</span><small class="muted">${children.length} 个文件</small></span>${metric(overall)}${metric(kinds[0])}${metric(kinds[1])}${metric(kinds[2])}${metric(kinds[3])}</summary>${childHtml}</details>`;
  }).join('');
  moduleTree.innerHTML = folderRows || '<div class="empty">没有映射到覆盖率的增量 RTL 文件。</div>';
  modules.forEach(m => { const option = document.createElement('option'); option.value = m.path; option.textContent = m.path; moduleFilter.appendChild(option); });
  const kind = document.getElementById('kindFilter');
  const status = document.getElementById('statusFilter');
  const search = document.getElementById('pathFilter');
  const body = document.getElementById('pointBody');
  const empty = document.getElementById('emptyPoints');
  const info = document.getElementById('pointInfo');
  const pageInfo = document.getElementById('pageInfo');
  const pageLabel = document.getElementById('pageLabel');
  const prev = document.getElementById('prevPage');
  const next = document.getElementById('nextPage');
  const inspector = document.getElementById('pointInspector');
  const pageSize = 100;
  let page = 1;
  function filteredEntries() {
    const needle = search.value.trim().toLowerCase();
    return points.map((row, index) => ({row, index})).filter(({row}) => {
      const text = [row.kind,row.path,row.line,row.description,(row.point_ids || []).join(' ')].join(' ').toLowerCase();
      return (!moduleFilter.value || row.path === moduleFilter.value) && (!kind.value || row.kind === kind.value) && (!status.value || (row.hit ? 'HIT' : 'MISS') === status.value) && (!needle || text.includes(needle));
    });
  }
  function renderPoints() {
    const filtered = filteredEntries();
    const pages = Math.max(1, Math.ceil(filtered.length / pageSize)); page = Math.min(page, pages);
    const start = (page - 1) * pageSize; const visible = filtered.slice(start, start + pageSize);
    body.innerHTML = visible.map(({row,index}) => `<tr><td>${esc(labels[row.kind] || row.kind)}</td><td><code>${esc(row.path)}</code></td><td>${esc(row.line)}</td><td><button class="point-button" data-point-index="${index}">${row.hit ? '<span class="badge ok">已覆盖</span>' : '<span class="badge warn">未覆盖</span>'}</button></td><td>${esc(row.count)}</td><td><code>${esc((row.point_ids || []).join(', '))}</code></td><td><button class="point-button" data-point-index="${index}">${esc(row.description || '-')}</button></td></tr>`).join('');
    empty.hidden = visible.length !== 0; info.textContent = `${filtered.length} 个匹配 / ${points.length} 个已插桩覆盖点`; pageInfo.textContent = `第 ${page} / ${pages} 页`; pageLabel.textContent = `${visible.length ? start + 1 : 0}-${Math.min(start + pageSize, filtered.length)}`; prev.disabled = page <= 1; next.disabled = page >= pages;
  }
  function inspect(index) {
    const row = points[index]; if (!row) return;
    const fileLines = sources[row.path] || {}; const target = Number(row.line);
    const source = Array.from({length:7}, (_,i) => target - 3 + i).filter(line => fileLines[String(line)] !== undefined).map(line => `<div class="source-line ${line === target && !row.hit ? 'miss' : ''}" style="border-left-color:${line === target ? (row.hit ? 'var(--green)' : 'var(--red)') : '#c8d2d9'}"><span class="lineno">${line}</span><code>${esc(fileLines[String(line)])}</code></div>`).join('') || '<p class="note">当前构建中找不到对应源码行。</p>';
    inspector.innerHTML = `<h3>${row.hit ? '已覆盖' : '未覆盖'}：${esc(labels[row.kind] || row.kind)} 覆盖点</h3><div class="detail-grid"><div class="detail-item"><span>RTL 文件</span><code>${esc(row.path)}</code></div><div class="detail-item"><span>源码行</span>${esc(row.line)}</div><div class="detail-item"><span>命中次数</span>${esc(row.count)}</div><div class="detail-item"><span>增量点 ID</span><code>${esc((row.point_ids || []).join(', '))}</code></div></div>${source}<p class="note" style="margin-top:10px">覆盖点描述：${esc(row.description || '-')}</p>`;
  }
  body.addEventListener('click', event => { const button = event.target.closest('[data-point-index]'); if (button) inspect(Number(button.dataset.pointIndex)); });
  [moduleFilter,kind,status,search].forEach(control => control.addEventListener('input', () => { page = 1; renderPoints(); }));
  prev.addEventListener('click', () => { page = Math.max(1, page - 1); renderPoints(); }); next.addEventListener('click', () => { page += 1; renderPoints(); });
  moduleTree.addEventListener('click', event => { const button = event.target.closest('[data-module-action]'); if (!button) return; event.preventDefault(); moduleFilter.value = button.dataset.module; const action = button.dataset.moduleAction; kind.value = action.includes('-') ? action.split('-')[0] : ''; status.value = action === 'all' ? '' : 'MISS'; page = 1; renderPoints(); modulePointPanel.innerHTML = `<h3>已选择模块：<code>${esc(button.dataset.module)}</code></h3><p class="note">下方“覆盖点明细”已按所选类型和状态筛选，可点击具体点查看源码。</p>`; document.getElementById('pointPanel').scrollIntoView({behavior:'smooth',block:'start'}); });
  const functionalBody = document.getElementById('functionalBody');
  functionalBody.innerHTML = functional.map((group,index) => { const pct = Number(group.pct || 0); const state = group.miss === 0 ? 'HIT' : (group.hit ? 'PARTIAL' : 'MISS'); return `<tr><td><button class="point-button" data-functional-index="${index}"><code>${esc(group.coverage_group)}</code></button></td><td>${group.hit}</td><td>${group.miss}</td><td>${group.total}</td><td>${state === 'HIT' ? '<span class="badge ok">已覆盖</span>' : state === 'PARTIAL' ? '<span class="badge warn">部分覆盖</span>' : '<span class="badge warn">未覆盖</span>'}</td><td><div class="functional-progress"><div class="bar"><i style="width:${pct.toFixed(2)}%"></i></div><strong>${pct.toFixed(2)}%</strong></div></td></tr><tr id="functional-detail-${index}" hidden><td colspan="6"></td></tr>`; }).join('') || '<tr><td colspan="6" class="empty">没有功能覆盖率输入。</td></tr>';
  functionalBody.addEventListener('click', event => { const button = event.target.closest('[data-functional-index]'); if (!button) return; const index = Number(button.dataset.functionalIndex); const group = functional[index]; const row = document.getElementById(`functional-detail-${index}`); const bins = group.bins || []; row.hidden = !row.hidden; if (row.hidden) return; row.cells[0].innerHTML = `<div class="table-wrap" style="max-height:360px"><table><thead><tr><th>bin</th><th>状态</th><th>覆盖类型</th><th>采样事件 / 命中规则</th><th>建议测试</th></tr></thead><tbody>${bins.map(bin => `<tr><td><code>${esc(bin.bin_id)} / ${esc(bin.bin_name)}</code><br><span class="note">${esc(bin.mapped_path)}</span></td><td>${bin.hit ? '<span class="badge ok">已覆盖</span>' : '<span class="badge warn">未覆盖</span>'}</td><td>${esc(bin.coverage_type || '-')}</td><td><span>${esc(bin.sample_event || '-')}</span><br><span class="note">${esc(bin.hit_rule || '-')}</span></td><td><code>${esc(bin.suggested_testcase || '-')}</code></td></tr>`).join('')}</tbody></table></div>`; });
  renderPoints();
})();
</script></main></body></html>
"""
    replacements = {
        "__SIGNOFF_BADGE__": badge(signoff),
        "__SIGNOFF_REASON__": html.escape(signoff_reason),
        "__EXTRACTION_BADGE__": badge(report.get("status", "UNKNOWN")),
        "__RUN_ID__": html.escape(str(run_id)),
        "__PAIR_ID__": html.escape(str(report["pair_id"])),
        "__BUILD_ID__": html.escape(str(report["modified_build_id"])),
        "__BASELINE_BADGE__": badge("PASS", "未运行（仅静态差分）") if report.get("baseline_dynamic_run") is False else badge("FAIL", "已运行"),
        "__MANIFEST_BADGE__": badge(manifest_validation.get("status", "NOT_PROVIDED")),
        "__EVIDENCE_BADGE__": badge(evidence_validation.get("status", "NOT_PROVIDED")),
        "__UNMATCHED_BADGE__": badge("PASS", "0 个") if not report["unmatched_static_point_ids"] else badge("BLOCKED", f"{len(report['unmatched_static_point_ids'])} 个"),
        "__DYNAMIC_BADGE__": badge("PASS", "完整") if dynamic_complete else badge("NOT_RUN", "不完整"),
        "__METRIC_CARDS__": "".join(metric_card(kind) for kind in COVERAGE_KINDS),
        "__FUNCTIONAL_SUMMARY__": html.escape(functional_summary),
        "__FEATURE_BREAKDOWN__": breakdown(delta_feature_summary),
        "__SEMANTIC_BREAKDOWN__": breakdown(semantic.get("results")),
        "__INVARIANT_BREAKDOWN__": breakdown(invariants.get("results")),
        "__FUNCTIONAL_BADGE__": badge("BOUND_TO_MODIFIED_BUILD") if functional and functional.get("status") == "BOUND_TO_MODIFIED_BUILD" else badge("NOT_PROVIDED"),
        "__STATIC_COUNT__": str(report["static_delta_point_count"]),
        "__INSTRUMENTED_COUNT__": str(report["instrumented_delta_point_count"]),
        "__MODULE_COUNT__": str(len(modules)),
        "__POINT_COUNT__": str(len(points)),
        "__FUNCTIONAL_COUNT_TEXT__": (f"{len(functional_groups)} 个覆盖组 / {functional['total']} 个 bin" if functional else "没有功能覆盖率输入"),
        "__SEMANTIC_FEATURE_COUNT__": str(semantic["feature_count"]),
        "__SEMANTIC_CHECKER_COUNT__": str(semantic["checker_count"]),
        "__INVARIANT_COUNT__": str(invariants["count"]),
        "__POINT_PAYLOAD__": point_payload,
        "__MODULE_PAYLOAD__": module_payload,
        "__SOURCE_PAYLOAD__": source_payload,
        "__FUNCTIONAL_PAYLOAD__": functional_payload,
    }
    for token, value in replacements.items():
        document = document.replace(token, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")


def _write_html_multimetric_legacy(path: Path, report: dict[str, Any]) -> None:
    """Write the v2 incremental-only report used for formal review."""
    semantic = report.get("semantic_checkers", {})
    invariants = report.get("invariants", {})
    scope = report.get("verification_scope") or {}
    evidence_validation = (report.get("dynamic_evidence") or {}).get("validation") or {}
    manifest_validation = (report.get("run_manifest") or {}).get("validation") or {}
    run_id = manifest_validation.get("run_id") or (report.get("dynamic_evidence") or {}).get("run_id") or "-"
    functional_model = report.get("delta_functional_model") or {
        "groups": [], "summary": {}, "verified": 0, "total": 0, "pct": 0.0,
        "candidate_count": 0, "review_status": "AWAITING_REVIEW", "unapproved_feature_ids": [],
    }
    status_labels = {
        "PASS": "通过", "FAIL": "失败", "HIT": "已激活", "MISS": "未激活",
        "NOT_RUN": "未运行", "VACUOUS": "空通过", "NOT_OBSERVABLE": "不可观测",
        "VERIFIED": "验证完成", "INCOMPLETE": "证据不完整", "FAILED": "checker 失败",
        "WAIVED": "已豁免", "APPROVED": "已审核", "AWAITING_REVIEW": "待审核",
        "COVERED": "已覆盖", "UNCOVERED": "未完全覆盖", "UNINSTRUMENTED": "无原生行覆盖点",
        "N/A": "不适用", "BLOCKED_SOURCE_IDENTITY": "源码身份阻塞",
        "BLOCKED_FEATURE_REVIEW": "功能点待审核", "BLOCKED_UNINSTRUMENTED_DELTA": "存在未插桩增量行",
        "BLOCKED_COVERAGE_THRESHOLD": "覆盖率未达阈值", "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "动态证据不完整",
        "BLOCKED_INVALID_RUN_MANIFEST": "回归清单无效", "BLOCKED_INVALID_DYNAMIC_EVIDENCE": "动态证据无效",
        "BLOCKED_UNMAPPED_STATIC_DELTA": "静态点未映射", "READY_FOR_SIGNOFF_REVIEW": "可进入签核复核",
        "BLOCKED_SCOPE_MAPPING": "专项 RTL 映射待精确化",
        "BLOCKED_SPEC_IMPLEMENTATION_MISMATCH": "规格与实现描述不一致",
        "BLOCKED_COMPILE_SWITCH_AUDIT": "编译开关关闭配置结构审计未通过",
    }
    kind_labels = {"line": "原生行点", "branch": "分支点", "expr": "表达式点", "toggle": "翻转点"}
    signoff = str(report.get("signoff_status", "UNKNOWN"))
    signoff_reason = {
        "BLOCKED_SOURCE_IDENTITY": "冻结 RTL 与权威源码身份未同时通过校验。",
        "BLOCKED_FEATURE_REVIEW": "UCAgent 候选功能点尚未完成正式人工审核。",
        "BLOCKED_UNINSTRUMENTED_DELTA": "存在理论可执行但没有覆盖插桩的增量 RTL 行。",
        "BLOCKED_COVERAGE_THRESHOLD": "至少一类增量覆盖率未达到配置阈值。",
        "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "功能激活、checker 或断言仍缺少 modified DUT 证据。",
        "BLOCKED_SCOPE_MAPPING": "源码专项范围已经锁定，但还缺少同源码基线、同配置生成的 RTL 来建立最终精确分母。",
        "BLOCKED_SPEC_IMPLEMENTATION_MISMATCH": "RTL-SPEC 内部描述或规格要求与当前实现不一致，需先完成设计复核。",
        "BLOCKED_COMPILE_SWITCH_AUDIT": "HasBpuFlush=false 的关闭配置 RTL 尚未通过结构消除审计。",
    }.get(signoff, "请查看详细差异和动态证据。")

    def esc(value: Any) -> str:
        return html.escape(str(value if value is not None else ""))

    def label(value: Any) -> str:
        return status_labels.get(str(value), str(value))

    def badge(value: Any, text: str | None = None) -> str:
        return _badge(value, label=text or label(value))

    def metric(kind: str) -> str:
        item = report["code_coverage"][kind]
        pct = float(item["pct"])
        threshold = report.get("coverage_thresholds", {}).get(kind, {}).get("threshold", "-")
        state = report.get("coverage_thresholds", {}).get(kind, {}).get("status", "FAIL")
        return (
            '<article class="metric"><div class="metric-title"><span>{}</span><strong>{:.2f}%</strong></div>'
            '<div class="metric-bar"><i style="width:{:.2f}%"></i></div>'
            '<div class="metric-meta"><span>命中点 {}</span><span>未命中点 {}</span><span>阈值 {}%</span></div>{}</article>'
        ).format(kind_labels[kind], pct, pct, item["hit"], item["miss"], threshold, badge(state))

    def json_script(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    payloads = {
        "__LINES__": json_script(report.get("delta_lines", [])),
        "__POINTS__": json_script(report.get("points", [])),
        "__DOMAINS__": json_script(report.get("domain_coverage", [])),
        "__FUNCTIONS__": json_script(
            functional_model
            | {"invariants": report.get("invariants", {}).get("items", [])}
        ),
        "__SCALA__": json_script(report.get("scala_deltas", [])),
        "__DELETIONS__": json_script(report.get("deleted_rtl", [])),
        "__SCOPE__": json_script(scope),
        "__TEST_CATALOG__": json_script(
            (report.get("test_catalog") or {})
            | {"item_source_summary": report.get("test_item_source_summary")}
        ),
        "__TEST_REVIEW__": json_script(
            report.get("bpu_refresh_test_review") or {}
        ),
        "__COMPILE_AUDIT__": json_script(report.get("compile_switch_audit") or {}),
    }
    document = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__REPORT_TITLE__</title><style>
:root{--ink:#19232d;--muted:#617181;--line:#cbd6de;--paper:#eef2f5;--panel:#fff;--blue:#1769aa;--green:#0aa537;--red:#c62828;--yellow:#b7791f;--gray:#7b8791;--shadow:0 2px 8px rgba(22,32,42,.08)}*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.45 "Segoe UI",Arial,sans-serif}main{max-width:1900px;margin:auto;padding:20px 26px 55px}h1{font-size:27px;margin:0 0 5px}h2{font-size:18px;margin:0 0 12px}h3{font-size:15px;margin:0 0 9px}.muted,.note{color:var(--muted)}.note{font-size:12px}code{font:12px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;overflow-wrap:anywhere}.hero,.panel,.metric{background:var(--panel);border:1px solid var(--line);box-shadow:var(--shadow)}.hero{padding:20px 23px;margin-bottom:15px;border-left:5px solid var(--blue)}.hero-row{display:flex;justify-content:space-between;gap:18px}.hero-status{text-align:right;min-width:250px}.status-reason{font-size:12px;color:var(--muted);margin-top:7px}.meta-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:16px}.meta-item{border-top:1px solid var(--line);padding-top:7px;min-width:0}.meta-label{color:var(--muted);font-size:11px;font-weight:700}.meta-value{margin-top:3px;overflow-wrap:anywhere}.badge{display:inline-flex;align-items:center;min-height:21px;padding:2px 7px;border:1px solid currentColor;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap}.badge.ok{color:#087a2c;background:#ecf9ef}.badge.bad{color:#b42318;background:#fff0ef}.badge.warn{color:#986515;background:#fff8e7}.badge.neutral{color:#5b6875;background:#f0f3f5}.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:11px;margin-bottom:15px}.metric{padding:13px 15px}.metric-title{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;font-weight:700}.metric-title strong{font-size:21px;color:var(--ink)}.metric-bar,.bar{height:8px;background:#e5eaee;overflow:hidden;border-radius:2px}.metric-bar{margin:9px 0 7px}.metric-bar i,.bar i{display:block;height:100%;background:var(--green)}.metric-meta{display:flex;justify-content:space-between;color:var(--muted);font-size:11px;margin-bottom:8px}.gate-grid{display:grid;grid-template-columns:1.2fr 1fr;gap:15px;margin-bottom:15px}.panel{padding:17px;margin-bottom:15px}.gate-panel{border-top:4px solid var(--yellow)}.gate-list{display:grid;gap:8px}.gate-row{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #e8edf0;padding-bottom:7px}.gate-row:last-child{border-bottom:0;padding-bottom:0}.tabs{display:flex;gap:3px;border-bottom:1px solid var(--line);margin-bottom:15px;overflow:auto}.tab{border:0;background:transparent;padding:10px 14px;color:var(--muted);font:600 13px inherit;cursor:pointer;border-bottom:3px solid transparent;white-space:nowrap}.tab.active,.tab:hover{color:var(--blue);border-bottom-color:var(--blue)}.tab-panel{display:none}.tab-panel.active{display:block}.section-head{display:flex;justify-content:space-between;gap:14px;align-items:flex-start;margin-bottom:12px}.tree{border:1px solid var(--line);background:#fff;overflow:auto;max-height:700px}.tree-head,.tree-row{display:grid;grid-template-columns:minmax(300px,1.7fr) repeat(5,minmax(120px,1fr));gap:7px;align-items:center;min-width:980px;padding:8px 10px}.tree-head{position:sticky;top:0;background:#e8eef2;color:#475664;font-size:11px;font-weight:700;z-index:3}.tree-folder{border-bottom:1px solid #dfe6eb}.tree-folder summary,.tree-module summary{list-style:none;cursor:pointer}.tree-folder summary::-webkit-details-marker,.tree-module summary::-webkit-details-marker{display:none}.tree-folder summary:before,.tree-module summary:before{content:"+";display:inline-grid;place-items:center;width:17px;height:17px;border:1px solid #9aa9b4;color:#5e6d79;font-weight:700;margin-right:5px}.tree-folder[open]>summary:before,.tree-module[open]>summary:before{content:"-"}.tree-folder>summary{background:#f3f6f8;font-weight:700}.tree-module>summary{background:#fff}.tree-folder>summary:hover,.tree-module>summary:hover{background:#f5f9fc}.tree-name{display:flex;align-items:center;gap:7px;min-width:300px}.tree-module>summary .tree-name{padding-left:19px;font-weight:600}.tree-detail{padding:9px 18px 12px 44px;background:#fafcfd;border-bottom:1px solid var(--line)}.cell{display:grid;grid-template-columns:72px auto;gap:6px;align-items:center;min-width:120px}.cell .bar{height:8px}.cell .pct{text-align:right;font-weight:700}.cell small{grid-column:1/-1;color:var(--muted);font-size:10px}.na{color:#9ba7af}.button{border:1px solid #b9c6cf;background:#fff;color:var(--ink);padding:5px 8px;cursor:pointer;font:12px inherit}.button:hover{border-color:var(--blue);color:var(--blue)}.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px}.toolbar select,.toolbar input{height:32px;border:1px solid #bcc8d1;background:#fff;padding:0 8px;font:13px inherit;color:var(--ink)}.toolbar input{min-width:270px;flex:1}.table-wrap{border:1px solid var(--line);overflow:auto;max-height:700px;background:#fff}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border-bottom:1px solid #e4eaee;padding:8px 9px;text-align:left;vertical-align:top;white-space:nowrap}th{position:sticky;top:0;background:#e8eef2;color:#475664;font-size:11px;z-index:2}tr:hover td{background:#f7fafc}.diff-row td:first-child{border-left:5px solid var(--gray)}.diff-row.covered td:first-child{border-left-color:var(--green)}.diff-row.uncovered td:first-child{border-left-color:var(--red)}.diff-code{white-space:pre;min-width:540px;font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}.diff-row.covered .diff-code{background:#edfaef}.diff-row.uncovered .diff-code{background:#fff0f0}.diff-row.other .diff-code{background:#eef1f3;color:#687782}.type-status{display:flex;gap:5px;flex-wrap:wrap}.status-dot{display:inline-flex;align-items:center;gap:4px;font-size:11px}.status-dot i{width:10px;height:10px;display:inline-block;border-radius:1px;background:var(--gray)}.status-dot.ok i{background:var(--green)}.status-dot.bad i{background:var(--red)}.status-dot.warn i{background:var(--yellow)}.status-dot.na i{background:var(--gray)}.detail{padding:12px 14px;background:#fbfcfd;border-bottom:1px solid var(--line)}.detail-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px;margin-bottom:9px}.detail-item{border-top:1px solid #e5eaee;padding-top:5px}.detail-item span{display:block;color:var(--muted);font-size:11px}.codebox{white-space:pre-wrap;background:#f6f8f9;padding:9px;border-left:4px solid var(--blue);font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}.codebox.deleted{border-left-color:var(--red);background:#fff2f1}.empty{padding:25px;text-align:center;color:var(--muted)}.pager{display:flex;align-items:center;gap:7px;margin-top:10px}.pager span{color:var(--muted);font-size:12px}.reference{margin-top:14px}.reference summary{cursor:pointer;color:var(--muted);font-size:12px}@media(max-width:1000px){main{padding:15px 11px 40px}.hero-row,.gate-grid{display:block}.hero-status{text-align:left;margin-top:12px}.meta-grid,.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:620px){.meta-grid,.metric-grid{grid-template-columns:1fr}h1{font-size:23px}.toolbar input{min-width:100%}.detail-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
/* Keep the disclosure control out of the six-column metric grid. */
.metric-grid{grid-template-columns:repeat(5,minmax(0,1fr))}
.tree-folder summary,.tree-module summary{position:relative}
.tree-folder summary:before,.tree-module summary:before{position:absolute;top:50%;transform:translateY(-50%);margin-right:0}
.tree-folder>summary:before{left:10px}.tree-module>summary:before{left:29px}
.tree-folder>summary .tree-name{padding-left:26px}.tree-module>summary .tree-name{padding-left:45px}
.diff-code .button{display:block;width:100%;padding:0;border:0;background:transparent;color:inherit;text-align:left;font:inherit}
.diff-code .button:hover{border:0;background:transparent;color:inherit}
@media(max-width:1050px){.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:620px){.metric-grid{grid-template-columns:1fr}}
</style></head><body><main>
<header class="hero"><div class="hero-row"><div><div class="muted" style="font-size:11px;font-weight:700">UCAgent 单边增量验证报告</div><h1>__REPORT_TITLE__</h1><p class="muted">__REPORT_DESCRIPTION__</p></div><div class="hero-status"><div>__SIGNOFF__</div><div class="status-reason">__SIGNOFF_REASON__</div><div class="status-reason">全部门禁：__SIGNOFF_BLOCKERS__</div></div></div><div class="meta-grid"><div class="meta-item"><div class="meta-label">回归批次</div><div class="meta-value"><code>__RUN_ID__</code></div></div><div class="meta-item"><div class="meta-label">验证范围</div><div class="meta-value"><code>__SCOPE_ID__</code></div></div><div class="meta-item"><div class="meta-label">modified 构建</div><div class="meta-value"><code>__BUILD_ID__</code></div></div><div class="meta-item"><div class="meta-label">源码身份</div><div class="meta-value">__SOURCE_STATUS__</div></div></div></header>
<section class="metric-grid">__METRICS__</section>
<section class="gate-grid"><article class="panel gate-panel"><h2>增量签核门禁</h2><div class="gate-list"><div class="gate-row"><span>baseline 动态运行</span><span class="badge ok">未运行（仅静态差分）</span></div><div class="gate-row"><span>静态增量点</span><strong>__STATIC_COUNT__ 个</strong></div><div class="gate-row"><span>已映射覆盖点</span><strong>__INSTRUMENTED_COUNT__ 个</strong></div><div class="gate-row"><span>原生 line point 分母</span><strong>__LINE_POINT_SUMMARY__</strong></div><div class="gate-row"><span>差异 RTL 行</span><strong>__DELTA_LINE_COUNT__ 行</strong></div><div class="gate-row"><span>源码行颜色</span><strong>__LINE_COLOR_SUMMARY__</strong></div><div class="gate-row"><span>无原生 line point 的灰色行</span><span>__GRAY_LINE_SUMMARY__</span></div><div class="gate-row"><span>源码身份</span>__SOURCE_GATE__</div></div></article><article class="panel"><h2>增量功能验证</h2><div class="gate-list"><div class="gate-row"><span>正式功能覆盖</span><strong>__FUNCTIONAL_PCT__</strong></div><div class="gate-row"><span>候选功能点</span><span>__FUNCTIONAL_CANDIDATES__</span></div><div class="gate-row"><span>已验证 / 不完整 / 失败 / 豁免</span><span>__FUNCTIONAL_BREAKDOWN__</span></div><div class="gate-row"><span>审核状态</span>__FEATURE_REVIEW__</div></div></article></section>
<nav class="tabs"><button class="tab active" data-tab="domains">功能域增量代码</button><button class="tab" data-tab="functions">增量功能点</button><button class="tab" data-tab="scope">范围与实现审计</button><button class="tab" data-tab="scala">Scala/Chisel 差异</button><button class="tab" data-tab="deleted">删除代码与影响</button><button class="tab" data-tab="evidence">checker 与断言</button><button class="tab" data-tab="tests">测试来源</button></nav>
<section class="tab-panel active" id="tab-domains"><article class="panel"><div class="section-head"><div><h2>__RTL_TREE_TITLE__</h2><span class="note">源码颜色严格依据 Verilator 原生增量 line coverage point：一行的原生 line points 全部命中为绿色，存在未命中 point 为红色，没有原生 line point 的其他行统一显示灰色。原生 point 分母与着色源码行数是两个不同口径。</span><div class="legend"><span class="status-dot ok"><i></i>绿色 原生行覆盖点全部命中</span><span class="status-dot bad"><i></i>红色 存在未命中的原生行覆盖点</span><span class="status-dot"><i></i>灰色 没有原生行覆盖点</span></div></div><span class="note">__DOMAIN_COUNT__ 个功能域 / __DELTA_LINE_COUNT__ 行</span></div><div class="tree"><div class="tree-head"><span>功能域 / 模块</span><span>全部指标（旧版）</span><span>行 point</span><span>分支 point</span><span>表达式 point</span><span>翻转 point</span></div><div id="domainTree"></div></div><div id="domainInspector" class="detail"><h3>差异代码详情</h3><p class="note">展开功能域和模块后，点击“查看差异行”进入明细。</p></div></article></section>
<section class="tab-panel" id="tab-functions"><article class="panel"><div class="section-head"><div><h2>增量功能点</h2><span class="note">候选功能点必须人工审核后进入正式分母；绿色=激活且 checker 通过，黄色=证据不完整，红色=未激活或 checker 失败。</span></div><span class="note">正式分母 __FUNCTIONAL_TOTAL__ 个</span></div><div id="functionGroups"></div></article></section>
<section class="tab-panel" id="tab-scope"><article class="panel"><h2>SPEC 范围与实现审计</h2><p class="note" id="scopeSummary"></p><div id="scopeBody"></div></article></section>
<section class="tab-panel" id="tab-scala"><article class="panel"><h2>Scala/Chisel 差异关联</h2><p class="note">本页只显示差异和关联 RTL，不对 Scala/Chisel 行本身着红绿覆盖色。</p><div id="scalaBody"></div></article></section>
<section class="tab-panel" id="tab-deleted"><article class="panel"><h2>删除代码与影响分析</h2><p class="note">删除代码不进入动态覆盖率分母；如存在行为约束，应在 checker/断言页关联验证。</p><div id="deletedBody"></div></article></section>
<section class="tab-panel" id="tab-evidence"><article class="panel"><h2>语义 checker 与不变性断言</h2><div class="gate-grid"><div><h3>Semantic checker</h3><div class="type-status">__SEMANTIC_BREAKDOWN__</div></div><div><h3>不变性断言</h3><div class="type-status">__INVARIANT_BREAKDOWN__</div></div></div><div id="evidenceBody"></div></article></section>
<section class="tab-panel" id="tab-tests"><article class="panel"><h2>测试来源与本轮清单</h2><p class="note">来源标签基于 UCAgent 接入前 Frontend 基线和当前文件哈希；原有测试、修改测试和新增测试分开显示。</p><div id="testCatalogBody"></div></article></section>
<section class="panel" id="linePanel"><div class="section-head"><div><h2>增量 RTL 行明细</h2><span class="note">只列出 modified 侧新增/替换差异行；绿色和红色只由 Verilator 原生 line point 决定，其他行统一为灰色。</span></div><span class="note" id="lineInfo"></span></div><div class="toolbar"><label>功能域</label><select id="domainFilter"><option value="">全部</option></select><label>状态</label><select id="lineStatus"><option value="">全部</option><option value="COVERED">绿色 原生点已命中</option><option value="UNCOVERED">红色 原生点未命中</option><option value="OTHER">灰色 无原生行覆盖点</option></select><input id="lineSearch" type="search" placeholder="搜索 RTL 文件、行号、源码或增量点 ID"><span id="linePageInfo" class="note"></span></div><div class="table-wrap"><table><thead><tr><th>状态</th><th>类型</th><th>RTL 文件</th><th>行</th><th>modified 差异代码</th><th>覆盖点</th><th>关联源码</th></tr></thead><tbody id="lineBody"></tbody></table><div class="empty" id="lineEmpty" hidden>没有匹配的差异行。</div></div><div class="pager"><button class="button" id="linePrev">上一页</button><span id="linePage"></span><button class="button" id="lineNext">下一页</button></div><div id="lineInspector" class="detail"><h3>源码定位与覆盖点详情</h3><p class="note">点击某条差异行查看 Verilator 原生 line/branch/expr/toggle point 的命中情况。</p></div></section>
<script id="lines-data" type="application/json">__LINES__</script><script id="points-data" type="application/json">__POINTS__</script><script id="domains-data" type="application/json">__DOMAINS__</script><script id="functions-data" type="application/json">__FUNCTIONS__</script><script id="scope-data" type="application/json">__SCOPE__</script><script id="scala-data" type="application/json">__SCALA__</script><script id="deleted-data" type="application/json">__DELETIONS__</script><script id="test-catalog-data" type="application/json">__TEST_CATALOG__</script><script id="compile-audit-data" type="application/json">__COMPILE_AUDIT__</script><script>
(() => { const lines=JSON.parse(document.getElementById('lines-data').textContent||'[]'), points=JSON.parse(document.getElementById('points-data').textContent||'[]'), domains=JSON.parse(document.getElementById('domains-data').textContent||'[]'), functions=JSON.parse(document.getElementById('functions-data').textContent||'{}'), scope=JSON.parse(document.getElementById('scope-data').textContent||'{}'), scala=JSON.parse(document.getElementById('scala-data').textContent||'[]'), deleted=JSON.parse(document.getElementById('deleted-data').textContent||'[]'), testCatalog=JSON.parse(document.getElementById('test-catalog-data').textContent||'{}'), compileAudit=JSON.parse(document.getElementById('compile-audit-data').textContent||'{}');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])), labels={line:'行',branch:'分支',expr:'表达式',toggle:'翻转'}, statusText={COVERED:'原生行覆盖点全部命中',UNCOVERED:'原生行覆盖未完全命中',UNINSTRUMENTED:'无原生行覆盖点','N/A':'无原生行覆盖点',VERIFIED:'验证完成',INCOMPLETE:'证据不完整',FAILED:'checker 失败',WAIVED:'已豁免',RTL_OBSERVABILITY_BLOCKED:'RTL 可观测性阻塞',RTL_STIMULUS_BLOCKED:'RTL 激励环境阻塞',HIT:'已激活',MISS:'未激活',PASS:'通过',FAIL:'失败',NOT_RUN:'未运行',VACUOUS:'空通过'};
const metric=m=>{if(!m||!m.total)return '<span class="na">--</span>';let p=Number(m.hit)*100/Number(m.total);return `<div class="cell"><div class="bar"><i style="width:${Math.min(100,p).toFixed(2)}%"></i></div><span class="pct">${p.toFixed(2)}%</span><small>${m.hit}/${m.total}（已覆盖/总数）</small></div>`};
const lineClass=s=>s==='COVERED'?'covered':s==='UNCOVERED'?'uncovered':'other'; const dot=(m,k)=>{if(!m||!m.total)return `<span class="status-dot na"><i></i>${labels[k]} N/A</span>`;return `<span class="status-dot ${m.hit===m.total?'ok':'bad'}"><i></i>${labels[k]} ${m.hit}/${m.total}</span>`}; const evidenceText=r=>{let e=r.execution_evidence||{};if(e.classification==='DIRECT_LINE_COVERAGE')return 'Verilator 原生 line coverage point';if(e.classification==='BRANCH_RANGE_EXECUTED')return '辅助信息：分支范围命中；不参与行颜色和原生行覆盖率';if(e.classification==='BRANCH_RANGE_NOT_EXECUTED')return '辅助信息：分支范围未命中；不参与行颜色和原生行覆盖率';if(e.classification==='INDIRECT_COVERAGE_EVIDENCE')return `辅助信息：${(e.corroborating_hit_kinds||[]).map(k=>labels[k]).join('、')} point 命中；不参与行颜色和原生行覆盖率`;return '没有 Verilator 原生 line coverage point'};
const tabs=[...document.querySelectorAll('.tab')];tabs.forEach(t=>t.addEventListener('click',()=>{tabs.forEach(x=>x.classList.toggle('active',x===t));document.querySelectorAll('.tab-panel').forEach(p=>p.classList.toggle('active',p.id==='tab-'+t.dataset.tab))}));
const domainSelect=document.getElementById('domainFilter');domains.forEach(d=>{let o=document.createElement('option');o.value=d.domain;o.textContent=d.domain;domainSelect.appendChild(o)});
function domainHtml(){const grouped={};domains.forEach(d=>grouped[d.domain]=d);return Object.keys(grouped).sort().map(domain=>{const d=grouped[domain], moduleRows=d.modules.map(m=>{let v=m.line_status_counts||m.visual_status_counts||{},green=v.COVERED||0,red=v.UNCOVERED||0,gray=(v.UNINSTRUMENTED||0)+(v['N/A']||0);return `<details class="tree-module" data-domain="${esc(domain)}" data-module="${esc(m.module)}"><summary class="tree-row"><span class="tree-name">${esc(m.module)} <small class="muted">${m.delta_line_count} 行</small></span>${metric({hit:Object.values(m.metrics).reduce((a,x)=>a+x.hit,0),total:Object.values(m.metrics).reduce((a,x)=>a+x.total,0),pct:0})}${metric(m.metrics.line)}${metric(m.metrics.branch)}${metric(m.metrics.expr)}${metric(m.metrics.toggle)}</summary><div class="tree-detail"><button class="button" data-open-lines="${esc(domain)}" data-open-module="${esc(m.module)}">查看该模块差异行</button><span class="note"> 绿色 ${green} / 红色 ${red} / 灰色 ${gray}</span></div></details>`}).join('');return `<details class="tree-folder" open><summary class="tree-row"><span class="tree-name">${esc(domain)} <small class="muted">${d.delta_line_count} 行</small></span>${metric({hit:0,total:0})}${metric(d.metrics.line)}${metric(d.metrics.branch)}${metric(d.metrics.expr)}${metric(d.metrics.toggle)}</summary>${moduleRows}</details>`}).join('')||'<div class="empty">没有差异 RTL 行。</div>'}document.getElementById('domainTree').innerHTML=domainHtml();
const domainInspector=document.getElementById('domainInspector');document.getElementById('domainTree').addEventListener('click',e=>{let b=e.target.closest('[data-open-lines]');if(!b)return;e.preventDefault();domainSelect.value=b.dataset.openLines;lineSearch.value=b.dataset.openModule;lineStatus.value='';renderLines();domainInspector.innerHTML=`<h3>已选择：${esc(b.dataset.openLines)} / ${esc(b.dataset.openModule)}</h3><p class="note">下方增量 RTL 行明细已按功能域和模块筛选。</p>`;document.getElementById('linePanel').scrollIntoView({behavior:'smooth',block:'start'})});
const domainFilter=document.getElementById('domainFilter'), lineStatus=document.getElementById('lineStatus'), lineSearch=document.getElementById('lineSearch'), lineBody=document.getElementById('lineBody'), lineEmpty=document.getElementById('lineEmpty'), lineInfo=document.getElementById('lineInfo'), linePageInfo=document.getElementById('linePageInfo'), linePage=document.getElementById('linePage'), prev=document.getElementById('linePrev'), next=document.getElementById('lineNext'), inspector=document.getElementById('lineInspector');let page=1;const pageSize=100;
function filtered(){let q=lineSearch.value.trim().toLowerCase();return lines.map((row,i)=>({row,i})).filter(x=>{let r=x.row,text=[r.domain,r.module,r.path,r.line,r.text,(r.point_ids||[]).join(' ')].join(' ').toLowerCase(),s=r.display_status;let statusMatch=!lineStatus.value||s===lineStatus.value||(lineStatus.value==='OTHER'&&!['COVERED','UNCOVERED'].includes(s));return(!domainFilter.value||r.domain===domainFilter.value)&&statusMatch&&(!q||text.includes(q))})}function renderLines(){let f=filtered(),pages=Math.max(1,Math.ceil(f.length/pageSize));page=Math.min(page,pages);let start=(page-1)*pageSize,v=f.slice(start,start+pageSize);lineBody.innerHTML=v.map(x=>{let r=x.row,s=r.display_status,badgeClass=s==='COVERED'?'ok':s==='UNCOVERED'?'bad':'neutral';return `<tr class="diff-row ${lineClass(s)}"><td><span class="badge ${badgeClass}">${esc(statusText[s]||s)}</span></td><td><div class="type-status">${dot(r.metrics.line,'line')}${dot(r.metrics.branch,'branch')}${dot(r.metrics.expr,'expr')}${dot(r.metrics.toggle,'toggle')}</div></td><td><code>${esc(r.path)}</code></td><td>${r.line}</td><td class="diff-code"><button class="button" data-line-index="${x.i}">${esc(r.text||'（源码行不可用）')}</button></td><td>${r.coverage_point_count} 个</td><td>${r.source_mappings?.length? r.source_mappings.map(m=>`<code>${esc(m.source)}:${esc(m.line)}</code>`).join('<br>'):'<span class="na">未映射</span>'}</td></tr>`}).join('');lineEmpty.hidden=!!v.length;lineInfo.textContent=`${f.length} 个匹配 / ${lines.length} 条差异行`;linePageInfo.textContent=`第 ${page}/${pages} 页`;linePage.textContent=`${v.length?start+1:0}-${Math.min(start+pageSize,f.length)}`;prev.disabled=page<=1;next.disabled=page>=pages}
function inspect(index){let r=lines[index];if(!r)return;let p=r.metrics,s=r.display_status,pointRows=points.filter(x=>x.path===r.path&&Number(x.line)===Number(r.line));inspector.innerHTML=`<h3>${esc(r.path)}:${r.line} ${esc(statusText[s]||s)}</h3><div class="detail-grid"><div class="detail-item"><span>原生行覆盖状态</span>${esc(statusText[s]||s)}</div><div class="detail-item"><span>辅助证据</span>${esc(evidenceText(r))}</div><div class="detail-item"><span>修改类型</span>${esc((r.change_kinds||[]).join(', '))}</div><div class="detail-item"><span>增量点 ID</span><code>${esc((r.point_ids||[]).join(', '))}</code></div><div class="detail-item"><span>源码映射</span>${r.source_mappings?.length?'已映射':'未映射'}</div></div><div class="type-status">${dot(p.line,'line')}${dot(p.branch,'branch')}${dot(p.expr,'expr')}${dot(p.toggle,'toggle')}</div><div class="codebox">${esc(r.text||'（源码行不可用）')}</div><h3 style="margin-top:12px">原生覆盖点</h3>${pointRows.length?`<table><thead><tr><th>类型</th><th>状态</th><th>命中次数</th><th>描述</th></tr></thead><tbody>${pointRows.map(x=>`<tr><td>${esc(labels[x.kind]||x.kind)}</td><td>${x.hit?'<span class="badge ok">已覆盖</span>':'<span class="badge bad">未覆盖</span>'}</td><td>${x.count}</td><td><code>${esc(x.description||'-')}</code></td></tr>`).join('')}</tbody></table>`:'<p class="note">该行没有 Verilator 原生覆盖点，因此显示为灰色。</p>'}`}
lineBody.addEventListener('click',e=>{let b=e.target.closest('[data-line-index]');if(b)inspect(Number(b.dataset.lineIndex))});[domainFilter,lineStatus,lineSearch].forEach(x=>x.addEventListener('input',()=>{page=1;renderLines()}));prev.addEventListener('click',()=>{page=Math.max(1,page-1);renderLines()});next.addEventListener('click',()=>{page++;renderLines()});renderLines();
function functionHtml(){return(functions.groups||[]).map(g=>`<details class="panel"><summary><strong>${esc(g.title)}</strong> <span class="note">${g.features.length} 个正式功能点</span></summary><div class="table-wrap"><table><thead><tr><th>功能点与规格依据</th><th>审核</th><th>激活</th><th>最终状态</th><th>语义 checker / 设立原因</th><th>增量点</th></tr></thead><tbody>${g.features.map(f=>`<tr><td><strong>${esc(f.fc_id)}</strong><br><span>${esc(f.title)}</span><br><span class="note">${esc(f.spec_section||'-')}；发生条件：${esc((f.occurrence||{}).event||'-')}</span><br><code>${esc(f.source_path||'语义功能点')}</code><br><span class="note">SPEC：${esc((f.spec_documents||[]).join('、')||'-')}；RTL映射：${esc(f.coverage_mapping_status||'-')}</span></td><td>${f.review_status==='APPROVED'?'<span class="badge ok">已审核</span>':'<span class="badge warn">待审核</span>'}</td><td>${esc(statusText[f.occurrence_status]||f.occurrence_status)}（${f.occurrence_count}）</td><td>${badgeFor(f.final_status)}${f.block_status?`<br><span class="note">原因：${esc((f.blocker_reasons||[]).join('；')||'未提供')}</span>`:''}</td><td>${f.checkers.map(c=>`<code>${esc(c.checker_id)}</code> ${esc(statusText[c.status]||c.status)}（${c.attempts}/${c.passes}/${c.failures}）<br><span class="note">${esc(c.pass_condition)}</span>`).join('<br>')||'-'}</td><td><code>${esc(f.delta_point_ids.join(', '))}</code></td></tr>`).join('')}</tbody></table></div></details>`).join('')||'<div class="empty">没有增量功能点规格。</div>';}
function badgeFor(s){return`<span class="badge ${s==='VERIFIED'?'ok':s==='FAILED'?'bad':s==='WAIVED'?'neutral':'warn'}">${esc(statusText[s]||s)}</span>`}document.getElementById('functionGroups').innerHTML=functionHtml();
const auditStatus=s=>s==='IMPLEMENTED'?'<span class="badge ok">已实现</span>':s==='INFRASTRUCTURE'?'<span class="badge ok">基础通路</span>':s==='SPEC_MISMATCH'?'<span class="badge bad">规格不一致</span>':s==='SPEC_INCONSISTENCY'?'<span class="badge bad">文档内部不一致</span>':s==='PLACEHOLDER'?'<span class="badge warn">占位实现</span>':s==='PARTIAL_IMPLEMENTATION'?'<span class="badge warn">部分实现</span>':`<span class="badge neutral">${esc(s)}</span>`;
document.getElementById('scopeSummary').textContent=scope.mapping_note||scope.description||'未提供专项范围。';
document.getElementById('scopeBody').innerHTML=scope.scope_id?`<div class="gate-grid"><div><h3>权威输入</h3><div class="gate-list"><div class="gate-row"><span>范围 ID</span><code>${esc(scope.scope_id)}</code></div><div class="gate-row"><span>SPEC commit</span><code>${esc((scope.spec||{}).repository_commit||'-')}</code></div><div class="gate-row"><span>特性源码 baseline</span><code>${esc((scope.feature_source_baseline||{}).ref||'-')}</code></div><div class="gate-row"><span>modified 源码</span><code>${esc((scope.modified_source||{}).ref||'-')}</code></div><div class="gate-row"><span>baseline 动态运行</span><strong>否</strong></div></div></div><div><h3>边界</h3><div class="gate-list"><div class="gate-row"><span>主范围</span><span>${esc((scope.scope_boundary||{}).primary||'-')}</span></div><div class="gate-row"><span>SPEC 外部并集</span><span>${esc((scope.scope_boundary||{}).external_union||'-')}</span></div><div class="gate-row"><span>排除范围</span><span>${esc((scope.scope_boundary||{}).excluded||(scope.scope_boundary||{}).excluded_from_primary_denominator||'-')}</span></div></div></div></div><h3>修改模块与 SPEC 关联</h3><div class="table-wrap"><table><thead><tr><th>源码</th><th>纳入原因</th><th>设计文档</th></tr></thead><tbody>${(scope.source_selection||[]).map(x=>`<tr><td><code>${esc(x.path)}</code></td><td>${esc(x.reason)}</td><td>${esc((x.spec_documents||[]).join('、')||'文档未覆盖，待确认')}</td></tr>`).join('')}</tbody></table></div>${(scope.implementation_audit||[]).length?`<h3 style="margin-top:14px">实现状态</h3><div class="table-wrap"><table><thead><tr><th>检查项</th><th>状态</th><th>SPEC 要求</th><th>当前实现</th><th>证据</th></tr></thead><tbody>${scope.implementation_audit.map(x=>`<tr><td>${esc(x.item)}</td><td>${auditStatus(x.status)}</td><td>${esc(x.spec_requirement)}</td><td>${esc(x.implementation)}</td><td><code>${esc(x.evidence)}</code></td></tr>`).join('')}</tbody></table></div>`:''}`:'<div class="empty">没有专项范围输入。</div>';
if((scope.observability_audit||[]).length){document.getElementById('scopeBody').insertAdjacentHTML('beforeend',`<h3 style="margin-top:14px">动态可观测性</h3><div class="table-wrap"><table><thead><tr><th>信号/语义</th><th>状态</th><th>读取方式或待办</th></tr></thead><tbody>${scope.observability_audit.map(x=>`<tr><td><code>${esc(x.signal)}</code></td><td>${x.status==='INTERNAL_BOUND'?'<span class="badge ok">内部信号已绑定</span>':'<span class="badge warn">当前不可观测</span>'}</td><td>${esc(x.method)}</td></tr>`).join('')}</tbody></table></div>`)}
if(compileAudit.status){document.getElementById('scopeBody').insertAdjacentHTML('beforeend',`<h3 style="margin-top:14px">HasBpuFlush=false 结构审计</h3><p class="note">只生成关闭配置 RTL 做静态审计，不运行关闭版 DUT。目录：<code>${esc(compileAudit.rtl_dir)}</code></p><div class="table-wrap"><table><thead><tr><th>检查项</th><th>结果</th><th>残留匹配</th></tr></thead><tbody>${(compileAudit.checks||[]).map(x=>`<tr><td><code>${esc(x.name)}</code></td><td>${x.status==='PASS'?'<span class="badge ok">通过</span>':'<span class="badge bad">阻塞</span>'}</td><td>${Number(x.match_count||0)}</td></tr>`).join('')}</tbody></table></div>`)}
document.getElementById('scalaBody').innerHTML=scala.map(x=>`<details class="panel"><summary><code>${esc(x.path)}</code> <span class="note">${esc(x.domain)} / 关联 ${x.rtl_paths.length} 个 RTL 文件</span></summary>${x.hunks.map(h=>`<div class="codebox">${h.baseline_lines.length?'<span class="note">baseline</span>\n'+esc(h.baseline_lines.join('\n')):''}${h.modified_lines.length?'\n<span class="note">modified</span>\n'+esc(h.modified_lines.join('\n')):''}</div>`).join('<hr>')}<p class="note">RTL：${esc(x.rtl_paths.join(', '))}</p></details>`).join('')||'<div class="empty">没有可关联的 Scala/Chisel 差异。</div>';
document.getElementById('deletedBody').innerHTML=deleted.map(x=>`<details class="panel"><summary><code>${esc(x.path)}:${x.start}-${x.end}</code> <span class="note">${esc(x.domain)} / ${esc(x.point_id)}</span></summary><div class="codebox deleted">${esc(x.lines.map(l=>`${l.line}: ${l.text}`).join('\n'))}</div><p class="note">删除代码不计入动态覆盖率分母；需要通过 checker/断言确认删除后的行为约束。</p></details>`).join('')||'<div class="empty">没有删除差异。</div>';
  document.getElementById('evidenceBody').innerHTML=`<h3>不变性断言明细</h3>${(JSON.parse(document.getElementById('functions-data').textContent||'{}').invariants||[]).map(x=>`<div class="gate-row"><span><code>${esc(x.assertion_id)}</code> ${esc(x.property)}</span>${badgeFor(x.status)}</div>`).join('')||'<p class="note">断言明细请从 delta_spec/evidence 查看。</p>'}`;
  const catalogRows=(testCatalog.tests||[]), testcaseRows=(testCatalog.testcases||[]), catalogSummary=testCatalog.testcase_summary||testCatalog.test_file_summary||{};
  document.getElementById('testCatalogBody').innerHTML=`<p class="note">以下数量按 Python 测试函数定义统计；一个参数化函数按一项计算，实际展开用例数以 pytest 回归结果为准。</p><div class="gate-list"><div class="gate-row"><span>原有测试函数</span><strong>${catalogSummary.ORIGINAL||0}</strong></div><div class="gate-row"><span>修改测试函数</span><strong>${catalogSummary.MODIFIED||0}</strong></div><div class="gate-row"><span>新增测试函数</span><strong>${catalogSummary.NEW||0}</strong></div></div><h3 style="margin-top:14px">测试函数</h3><div class="table-wrap"><table><thead><tr><th>来源</th><th>测试函数</th><th>文件</th></tr></thead><tbody>${testcaseRows.map(x=>`<tr><td>${esc(x.source_label||x.status)}</td><td><code>${esc(x.name)}</code></td><td><code>${esc(x.path)}</code></td></tr>`).join('')}</tbody></table></div><details class="reference"><summary>查看测试文件级分类（${catalogRows.length} 个文件）</summary><div class="table-wrap" style="margin-top:10px"><table><thead><tr><th>来源</th><th>测试文件</th><th>当前文件哈希</th></tr></thead><tbody>${catalogRows.map(x=>`<tr><td>${esc(x.source_label||x.status)}</td><td><code>${esc(x.path)}</code></td><td><code>${esc(x.sha256)}</code></td></tr>`).join('')}</tbody></table></div></details>`;
})();</script></main></body></html>'''
    replacements = {
        "__SIGNOFF__": badge(signoff), "__SIGNOFF_REASON__": esc(signoff_reason),
        "__SIGNOFF_BLOCKERS__": " ".join(
            badge(item) for item in report.get("signoff_blockers", [])
        ) or badge("PASS"),
        "__REPORT_TITLE__": esc(scope.get("title") or "Frontend 增量覆盖率"),
        "__REPORT_DESCRIPTION__": esc(
            scope.get("description")
            or "首页只展示 baseline 与 modified 静态差分得到的增量代码；baseline 不运行，动态数据只来自 modified DUT。"
        ),
        "__RTL_TREE_TITLE__": esc(
            "BPU flush 专项增量 RTL 模块树" if scope else "Frontend 增量 RTL 模块树"
        ),
        "__SCOPE_ID__": esc(scope.get("scope_id") or report.get("pair_id")),
        "__RUN_ID__": esc(run_id), "__PAIR_ID__": esc(report.get("pair_id")),
        "__BUILD_ID__": esc(report.get("modified_build_id")),
        "__SOURCE_STATUS__": badge("PASS" if (report.get("source_identity") or {}).get("status") == "PASS" else "BLOCKED_SOURCE_IDENTITY"),
        "__SOURCE_GATE__": badge("PASS" if (report.get("source_identity") or {}).get("status") == "PASS" else "BLOCKED_SOURCE_IDENTITY"),
        "__METRICS__": "".join(metric(kind) for kind in COVERAGE_KINDS),
        "__STATIC_COUNT__": esc(report.get("static_delta_point_count", 0)),
        "__INSTRUMENTED_COUNT__": esc(report.get("instrumented_delta_point_count", 0)),
        "__DELTA_LINE_COUNT__": esc(len(report.get("delta_lines", []))),
        "__LINE_POINT_SUMMARY__": "{} 命中 / {} 未命中 / {} 总数".format(
            report.get("code_coverage", {}).get("line", {}).get("hit", 0),
            report.get("code_coverage", {}).get("line", {}).get("miss", 0),
            report.get("code_coverage", {}).get("line", {}).get("total", 0),
        ),
        "__LINE_COLOR_SUMMARY__": "绿色 {} / 红色 {} / 灰色 {}".format(
            report.get("delta_line_summary", {}).get("COVERED", 0),
            report.get("delta_line_summary", {}).get("UNCOVERED", 0),
            report.get("delta_line_summary", {}).get("UNINSTRUMENTED", 0)
            + report.get("delta_line_summary", {}).get("N/A", 0),
        ),
        "__GRAY_LINE_SUMMARY__": "{} 行（可执行 {} / 非执行 {}）".format(
            report.get("delta_line_summary", {}).get("UNINSTRUMENTED", 0)
            + report.get("delta_line_summary", {}).get("N/A", 0),
            report.get("delta_line_summary", {}).get("UNINSTRUMENTED", 0),
            report.get("delta_line_summary", {}).get("N/A", 0),
        ),
        "__FUNCTIONAL_PCT__": f"{functional_model.get('verified', 0)}/{functional_model.get('total', 0)} ({functional_model.get('pct', 0.0):.2f}%)",
        "__FUNCTIONAL_CANDIDATES__": esc(functional_model.get("candidate_count", 0)),
        "__FUNCTIONAL_TOTAL__": esc(functional_model.get("total", 0)),
        "__FUNCTIONAL_BREAKDOWN__": " / ".join(f"{label}: {functional_model.get('summary', {}).get(key, 0)}" for key, label in (("VERIFIED", "完成"), ("INCOMPLETE", "不完整"), ("FAILED", "失败"), ("WAIVED", "豁免"))),
        "__FEATURE_REVIEW__": badge("PASS", "已审核") if functional_model.get("review_status") == "APPROVED" else badge("BLOCKED_FEATURE_REVIEW", "待审核"),
        "__DOMAIN_COUNT__": esc(len(report.get("domain_coverage", []))),
        "__SEMANTIC_BREAKDOWN__": _status_breakdown(semantic.get("results")),
        "__INVARIANT_BREAKDOWN__": _status_breakdown(invariants.get("results")),
    }
    for token, value in {**payloads, **replacements}.items():
        document = document.replace(token, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")


def _write_html_line_legacy(path: Path, report: dict[str, Any]) -> None:
    """Write a line-coverage-first incremental RTL source report."""
    scope = report.get("verification_scope") or {}
    functional_model = report.get("delta_functional_model") or {
        "groups": [], "summary": {}, "verified": 0, "total": 0, "pct": 0.0,
        "candidate_count": 0, "review_status": "AWAITING_REVIEW",
    }
    semantic = report.get("semantic_checkers") or {}
    invariants = report.get("invariants") or {}
    manifest_validation = (report.get("run_manifest") or {}).get("validation") or {}
    run_id = manifest_validation.get("run_id") or (report.get("dynamic_evidence") or {}).get("run_id") or "-"
    signoff = str(report.get("signoff_status", "UNKNOWN"))
    status_labels = {
        "PASS": "通过", "FAIL": "失败", "HIT": "已激活", "MISS": "未激活",
        "NOT_RUN": "未运行", "VACUOUS": "空通过", "NOT_OBSERVABLE": "不可观测",
        "VERIFIED": "验证完成", "INCOMPLETE": "证据不完整", "FAILED": "checker 失败",
        "WAIVED": "已豁免", "COVERED": "已覆盖", "UNCOVERED": "未覆盖",
        "UNINSTRUMENTED": "无原生行点", "N/A": "无原生行点",
        "BLOCKED_SPEC_IMPLEMENTATION_MISMATCH": "规格与实现描述不一致",
        "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "动态证据不完整",
        "BLOCKED_COVERAGE_THRESHOLD": "行覆盖率未达阈值",
        "BLOCKED_COMPILE_SWITCH_AUDIT": "编译开关结构审计未通过",
        "BLOCKED_SCOPE_MAPPING": "增量 RTL 映射待确认",
        "READY_FOR_SIGNOFF_REVIEW": "可进入签核复核",
        "ACTION_REQUIRED": "仍需补充可观测性",
    }

    def esc(value: Any) -> str:
        return html.escape(str(value if value is not None else ""))

    def label(value: Any) -> str:
        return status_labels.get(str(value), str(value))

    def badge(value: Any, text: str | None = None) -> str:
        return _badge(value, label=text or label(value))

    def json_script(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    line_metric = report.get("code_coverage", {}).get("line", {})
    line_threshold = report.get("coverage_thresholds", {}).get("line", {})
    line_summary = report.get("delta_line_summary", {})
    auxiliary = []
    for kind, title in (("branch", "分支"), ("expr", "表达式"), ("toggle", "翻转")):
        item = report.get("code_coverage", {}).get(kind, {})
        auxiliary.append(
            '<div class="aux-metric"><span>{}</span><strong>{:.2f}%</strong><code>{}/{}</code></div>'.format(
                title, float(item.get("pct", 0.0)), int(item.get("hit", 0)), int(item.get("total", 0))
            )
        )
    line_points = [point for point in report.get("points", []) if point.get("kind") == "line"]
    payloads = {
        "__LINES__": json_script(report.get("delta_lines", [])),
        "__LINE_POINTS__": json_script(line_points),
        "__FUNCTIONS__": json_script(functional_model | {"invariants": invariants.get("items", [])}),
        "__SCOPE__": json_script(scope),
        "__SCALA__": json_script(report.get("scala_deltas", [])),
        "__DELETIONS__": json_script(report.get("deleted_rtl", [])),
        "__TEST_CATALOG__": json_script(report.get("test_catalog") or {}),
        "__COMPILE_AUDIT__": json_script(report.get("compile_switch_audit") or {}),
    }
    document = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__REPORT_TITLE__</title><style>
:root{--ink:#18212b;--muted:#62707c;--border:#cbd4dc;--paper:#edf1f4;--panel:#fff;--blue:#1769aa;--green:#16753a;--green-bg:#e4f4e8;--red:#ad2445;--red-bg:#fde7ec;--gutter:#f2f4f6;--warning:#936312;--shadow:0 1px 5px rgba(20,30,40,.08)}*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.45 "Segoe UI",Arial,sans-serif}main{max-width:1900px;margin:auto;padding:18px 22px 48px}h1{font-size:25px;margin:0 0 4px;letter-spacing:0}h2{font-size:17px;margin:0}h3{font-size:14px;margin:0 0 8px}code{font:12px/1.45 ui-monospace,SFMono-Regular,Consolas,monospace}.muted,.note{color:var(--muted)}.note{font-size:12px}.hero,.panel,.line-summary,.source-workbench{background:var(--panel);border:1px solid var(--border);box-shadow:var(--shadow)}.hero{padding:17px 20px;border-left:5px solid var(--blue);margin-bottom:12px}.hero-row{display:flex;justify-content:space-between;gap:18px}.hero-status{text-align:right;max-width:640px}.status-reason{font-size:12px;color:var(--muted);margin-top:6px}.meta-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:13px}.meta-item{border-top:1px solid #dfe5ea;padding-top:6px;min-width:0}.meta-label{font-size:11px;color:var(--muted);font-weight:700}.meta-value{overflow-wrap:anywhere}.badge{display:inline-flex;align-items:center;min-height:21px;padding:2px 7px;border:1px solid currentColor;border-radius:3px;font-size:11px;font-weight:700}.badge.ok{color:#087a2c;background:#edf8ef}.badge.bad{color:#b42318;background:#fff0ef}.badge.warn{color:#8a5c10;background:#fff8e7}.badge.neutral{color:#596773;background:#f0f3f5}.line-summary{display:grid;grid-template-columns:minmax(280px,1.2fr) minmax(300px,2fr) minmax(220px,1fr);gap:20px;align-items:center;padding:15px 18px;margin-bottom:12px}.line-number strong{display:block;font-size:31px;line-height:1.1}.line-number span{font-size:12px;color:var(--muted)}.progress{height:12px;background:#e1e6ea;border:1px solid #d1d9df}.progress i{display:block;height:100%;background:var(--green)}.line-counts{display:flex;justify-content:space-between;margin-top:7px;font-size:12px;color:var(--muted)}.line-colors{display:grid;gap:5px;font-size:12px}.legend-item{display:flex;align-items:center;gap:7px}.swatch{width:14px;height:14px;border:1px solid #aeb8c0;background:#fff}.swatch.covered{background:var(--green-bg);border-color:var(--green)}.swatch.uncovered{background:var(--red-bg);border-color:var(--red)}.auxiliary{margin:0 0 12px;background:#fff;border:1px solid var(--border);padding:10px 14px}.auxiliary summary{cursor:pointer;font-weight:700}.aux-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:10px}.aux-metric{display:grid;grid-template-columns:1fr auto;gap:3px;border-left:3px solid #91a0ac;padding:7px 9px;background:#f5f7f8}.aux-metric code{grid-column:1/-1;color:var(--muted)}.tabs{display:flex;gap:2px;border-bottom:1px solid var(--border);margin-bottom:12px;overflow:auto}.tab{border:0;background:transparent;padding:9px 13px;color:var(--muted);font:600 13px inherit;cursor:pointer;border-bottom:3px solid transparent;white-space:nowrap}.tab.active,.tab:hover{color:var(--blue);border-bottom-color:var(--blue)}.tab-panel{display:none}.tab-panel.active{display:block}.source-workbench{display:grid;grid-template-columns:330px minmax(0,1fr);height:min(76vh,900px);min-height:620px;overflow:hidden}.file-pane{border-right:1px solid var(--border);display:flex;flex-direction:column;min-width:0}.pane-head{padding:12px;border-bottom:1px solid var(--border);background:#f4f6f8}.pane-head input,.source-toolbar input,.source-toolbar select{width:100%;height:32px;border:1px solid #b9c4cc;background:#fff;padding:0 8px;font:13px inherit;color:var(--ink)}.file-tree{overflow:auto;flex:1}.domain-label{position:sticky;top:0;padding:6px 10px;background:#e6ebef;border-bottom:1px solid #cbd4dc;color:#4d5b67;font-size:11px;font-weight:700;z-index:2}.file-item{display:block;width:100%;border:0;border-bottom:1px solid #e2e7eb;background:#fff;padding:9px 10px;text-align:left;color:var(--ink);cursor:pointer}.file-item:hover,.file-item.active{background:#eaf3fa}.file-item.active{box-shadow:inset 4px 0 var(--blue)}.file-title{display:flex;justify-content:space-between;gap:8px;font-weight:700}.file-path{display:block;color:var(--muted);font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin:2px 0 5px}.file-meter{height:5px;background:#e2e7ea}.file-meter i{display:block;height:100%;background:var(--green)}.file-stats{display:flex;justify-content:space-between;color:var(--muted);font-size:10px;margin-top:4px}.source-pane{display:flex;flex-direction:column;min-width:0}.source-header{padding:11px 13px;border-bottom:1px solid var(--border);background:#f7f8f9}.source-header strong{display:block;overflow-wrap:anywhere}.source-toolbar{display:grid;grid-template-columns:180px minmax(220px,1fr) auto;gap:8px;margin-top:8px}.source-toolbar .summary{align-self:center;color:var(--muted);font-size:11px;white-space:nowrap}.source-view{overflow:auto;flex:1;background:#fff;font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}.source-line{display:grid;grid-template-columns:5px 76px 64px minmax(680px,1fr);width:100%;min-height:23px;border:0;border-bottom:1px solid #eef1f3;padding:0;background:#fff;color:var(--ink);text-align:left;font:inherit;cursor:pointer}.source-line:hover{filter:brightness(.98)}.source-line.covered{background:var(--green-bg)}.source-line.uncovered{background:var(--red-bg)}.coverage-mark{background:#c8d0d6}.source-line.covered .coverage-mark{background:var(--green)}.source-line.uncovered .coverage-mark{background:var(--red)}.hit-count,.line-no{padding:2px 8px;text-align:right;border-right:1px solid #dce2e7;user-select:none}.hit-count{font-weight:700;color:#6c7882;background:rgba(245,247,248,.7)}.source-line.covered .hit-count{color:var(--green)}.source-line.uncovered .hit-count{color:var(--red)}.line-no{color:#73808b;background:rgba(242,244,246,.72)}.source-code{padding:2px 10px;white-space:pre;overflow:visible}.source-gap{display:grid;grid-template-columns:5px 76px 64px minmax(680px,1fr);height:23px;color:#82909a;background:#f4f6f7;border-bottom:1px solid #e0e5e9}.source-gap span:last-child{padding:2px 10px}.line-detail{border-top:1px solid var(--border);padding:10px 13px;background:#fafbfc;max-height:210px;overflow:auto}.point-table{width:100%;border-collapse:collapse;font-size:11px}.point-table th,.point-table td{padding:5px 7px;border-bottom:1px solid #e0e5e9;text-align:left}.panel{padding:15px;margin-bottom:12px}.section-head{display:flex;justify-content:space-between;gap:12px;margin-bottom:10px}.feature-group{border-top:1px solid var(--border);padding:9px 0}.feature-group>summary{cursor:pointer;font-weight:700;margin-bottom:8px}.table-wrap{overflow:auto;max-height:700px;border:1px solid var(--border)}table{border-collapse:collapse;width:100%;font-size:12px}th,td{padding:7px 8px;border-bottom:1px solid #e3e8eb;text-align:left;vertical-align:top;white-space:nowrap}th{position:sticky;top:0;background:#e8edf1;color:#47545f;z-index:2}.gate-list{display:grid;gap:7px}.gate-row{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #e6ebee;padding-bottom:6px}.codebox{white-space:pre-wrap;background:#f5f7f8;padding:9px;border-left:4px solid var(--blue);font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}.empty{padding:22px;text-align:center;color:var(--muted)}@media(max-width:1100px){main{padding:12px}.hero-row{display:block}.hero-status{text-align:left;margin-top:10px}.meta-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.line-summary{grid-template-columns:1fr}.source-workbench{grid-template-columns:260px minmax(0,1fr)}}@media(max-width:760px){.meta-grid,.aux-grid{grid-template-columns:1fr}.source-workbench{display:block;height:auto}.file-pane{height:300px;border-right:0;border-bottom:1px solid var(--border)}.source-pane{height:680px}.source-toolbar{grid-template-columns:1fr}.source-line,.source-gap{grid-template-columns:5px 68px 54px minmax(560px,1fr)}}
/* Let nested flex children shrink so wheel events reach the scroll panes. */
.file-pane,.source-pane{min-height:0;overflow:hidden}
.pane-head,.source-header,.line-detail{flex:none}
.file-tree,.source-view{flex:1 1 0;min-height:0;overflow:auto;overscroll-behavior:contain;scrollbar-gutter:stable}
</style></head><body><main>
<header class="hero"><div class="hero-row"><div><div class="note">UCAgent 单边增量验证报告</div><h1>__REPORT_TITLE__</h1><p class="muted">baseline 仅用于定义增量范围；行覆盖数据只来自 modified DUT。</p></div><div class="hero-status">__SIGNOFF__<div class="status-reason">__SIGNOFF_REASON__</div><div class="status-reason">__SIGNOFF_BLOCKERS__</div></div></div><div class="meta-grid"><div class="meta-item"><div class="meta-label">回归批次</div><code>__RUN_ID__</code></div><div class="meta-item"><div class="meta-label">验证范围</div><code>__SCOPE_ID__</code></div><div class="meta-item"><div class="meta-label">modified 构建</div><code>__BUILD_ID__</code></div><div class="meta-item"><div class="meta-label">源码身份</div>__SOURCE_STATUS__</div></div></header>
<section class="line-summary"><div class="line-number"><span>增量 RTL 原生行覆盖率</span><strong>__LINE_PCT__%</strong><span>__LINE_HIT__ / __LINE_TOTAL__ line points</span></div><div><div class="progress"><i style="width:__LINE_PCT__%"></i></div><div class="line-counts"><span>已覆盖 __LINE_HIT__</span><span>未覆盖 __LINE_MISS__</span><span>阈值 __LINE_THRESHOLD__%</span></div></div><div class="line-colors"><div class="legend-item"><i class="swatch covered"></i><span>已覆盖行 __GREEN_LINES__</span></div><div class="legend-item"><i class="swatch uncovered"></i><span>未覆盖行 __RED_LINES__</span></div><div class="legend-item"><i class="swatch"></i><span>无原生 line point __GRAY_LINES__</span></div></div></section>
<details class="auxiliary"><summary>辅助覆盖指标</summary><div class="aux-grid">__AUXILIARY__</div></details>
<nav class="tabs"><button class="tab active" data-tab="lines">RTL 行覆盖源码</button><button class="tab" data-tab="functions">功能覆盖</button><button class="tab" data-tab="evidence">checker 与断言</button><button class="tab" data-tab="scope">范围审计</button><button class="tab" data-tab="scala">Scala/Chisel 差异</button><button class="tab" data-tab="deleted">删除代码</button><button class="tab" data-tab="tests">测试来源</button></nav>
<section class="tab-panel active" id="tab-lines"><div class="source-workbench"><aside class="file-pane"><div class="pane-head"><h2>增量 RTL 文件</h2><input id="fileSearch" type="search" placeholder="筛选文件"></div><div class="file-tree" id="fileTree"></div></aside><section class="source-pane"><header class="source-header"><strong id="sourceTitle">-</strong><span class="note" id="sourceStats"></span><div class="source-toolbar"><select id="lineStatus"><option value="">全部增量行</option><option value="UNCOVERED">未覆盖行</option><option value="COVERED">已覆盖行</option><option value="NO_POINT">无原生 line point</option></select><input id="lineSearch" type="search" placeholder="筛选行号或代码"><span class="summary" id="visibleSummary"></span></div></header><div class="source-view" id="sourceView"></div><div class="line-detail" id="lineDetail"><span class="note">行覆盖点明细</span></div></section></div></section>
<section class="tab-panel" id="tab-functions"><article class="panel"><div class="section-head"><h2>增量功能覆盖</h2><strong>__FUNCTIONAL_PCT__</strong></div><div id="functionGroups"></div></article></section>
<section class="tab-panel" id="tab-evidence"><article class="panel"><div class="section-head"><h2>语义 checker 与不变性断言</h2><span>checker __SEMANTIC_BREAKDOWN__ / 断言 __INVARIANT_BREAKDOWN__</span></div><div id="evidenceBody"></div></article></section>
<section class="tab-panel" id="tab-scope"><article class="panel"><h2>SPEC 范围与实现审计</h2>__OBSERVABILITY_AUDIT__<div id="scopeBody"></div></article></section>
<section class="tab-panel" id="tab-scala"><article class="panel"><h2>Scala/Chisel 差异关联</h2><div id="scalaBody"></div></article></section>
<section class="tab-panel" id="tab-deleted"><article class="panel"><h2>删除代码与影响</h2><div id="deletedBody"></div></article></section>
<section class="tab-panel" id="tab-tests"><article class="panel"><h2>测试来源</h2><div id="testCatalogBody"></div></article></section>
<script id="lines-data" type="application/json">__LINES__</script><script id="line-points-data" type="application/json">__LINE_POINTS__</script><script id="functions-data" type="application/json">__FUNCTIONS__</script><script id="scope-data" type="application/json">__SCOPE__</script><script id="scala-data" type="application/json">__SCALA__</script><script id="deleted-data" type="application/json">__DELETIONS__</script><script id="test-catalog-data" type="application/json">__TEST_CATALOG__</script><script id="compile-audit-data" type="application/json">__COMPILE_AUDIT__</script><script>
(()=>{const get=id=>JSON.parse(document.getElementById(id).textContent||'{}'),lines=get('lines-data'),linePoints=get('line-points-data'),functions=get('functions-data'),scope=get('scope-data'),scala=get('scala-data'),deleted=get('deleted-data'),testCatalog=get('test-catalog-data'),compileAudit=get('compile-audit-data');const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pointKey=(p)=>`${p.path}:${Number(p.line)}`,pointsByLine=new Map;linePoints.forEach(p=>{let k=pointKey(p);if(!pointsByLine.has(k))pointsByLine.set(k,[]);pointsByLine.get(k).push(p)});const pointsFor=r=>pointsByLine.get(`${r.path}:${Number(r.line)}`)||[];const rowClass=r=>r.display_status==='COVERED'?'covered':r.display_status==='UNCOVERED'?'uncovered':'no-point';const rowCount=r=>{let p=pointsFor(r);return p.length?Math.min(...p.map(x=>Number(x.count||0))):null};
const grouped=new Map;lines.forEach((r,i)=>{if(!grouped.has(r.path))grouped.set(r.path,{path:r.path,module:r.module,domain:r.domain,rows:[]});grouped.get(r.path).rows.push({...r,_index:i})});const files=[...grouped.values()].map(f=>{let hit=f.rows.reduce((n,r)=>n+Number(r.metrics.line.hit||0),0),total=f.rows.reduce((n,r)=>n+Number(r.metrics.line.total||0),0),green=f.rows.filter(r=>r.display_status==='COVERED').length,red=f.rows.filter(r=>r.display_status==='UNCOVERED').length;return{...f,hit,total,miss:total-hit,pct:total?100*hit/total:0,green,red,gray:f.rows.length-green-red}}).sort((a,b)=>b.miss-a.miss||a.path.localeCompare(b.path));let selected=files[0]?.path||'',statusFilter='',textFilter='';
function renderFileTree(){let q=document.getElementById('fileSearch').value.trim().toLowerCase(),visible=files.filter(f=>!q||`${f.path} ${f.module} ${f.domain}`.toLowerCase().includes(q)),domains=[...new Set(visible.map(f=>f.domain))].sort();document.getElementById('fileTree').innerHTML=domains.map(d=>`<div class="domain-label">${esc(d)}</div>${visible.filter(f=>f.domain===d).map(f=>`<button class="file-item ${f.path===selected?'active':''}" data-file="${esc(f.path)}"><span class="file-title"><span>${esc(f.module)}</span><span>${f.total?f.pct.toFixed(2)+'%':'--'}</span></span><code class="file-path">${esc(f.path)}</code><span class="file-meter"><i style="width:${f.pct.toFixed(2)}%"></i></span><span class="file-stats"><span>行点 ${f.hit}/${f.total}</span><span>绿 ${f.green} / 红 ${f.red} / 白 ${f.gray}</span></span></button>`).join('')}`).join('')||'<div class="empty">没有匹配文件</div>'}
function filteredRows(){let file=files.find(f=>f.path===selected);if(!file)return[];return file.rows.filter(r=>(!statusFilter||(statusFilter==='NO_POINT'?!['COVERED','UNCOVERED'].includes(r.display_status):r.display_status===statusFilter))&&(!textFilter||`${r.line} ${r.text}`.toLowerCase().includes(textFilter)))}
function renderSource(){let file=files.find(f=>f.path===selected);if(!file){document.getElementById('sourceView').innerHTML='<div class="empty">没有增量 RTL 行</div>';return}let rows=filteredRows(),html='',previous=null;rows.forEach(r=>{if(previous!==null&&Number(r.line)>previous+1)html+=`<div class="source-gap"><i></i><span></span><span></span><span>... ${Number(r.line)-previous-1} 行非增量代码 ...</span></div>`;let count=rowCount(r),prefix=count===null?'-':`%${String(count).padStart(6,'0')}`;html+=`<button class="source-line ${rowClass(r)}" data-line-index="${r._index}" title="${esc(r.path)}:${r.line}"><i class="coverage-mark"></i><span class="hit-count">${prefix}</span><span class="line-no">${r.line}</span><code class="source-code">${esc(r.text||' ')}</code></button>`;previous=Number(r.line)});document.getElementById('sourceView').innerHTML=html||'<div class="empty">该筛选条件没有增量行</div>';document.getElementById('sourceTitle').textContent=file.path;document.getElementById('sourceStats').textContent=`原生行点 ${file.hit}/${file.total} (${file.pct.toFixed(2)}%) · 已覆盖行 ${file.green} · 未覆盖行 ${file.red} · 无 line point ${file.gray}`;document.getElementById('visibleSummary').textContent=`显示 ${rows.length}/${file.rows.length} 行`}
function inspect(index){let r=lines[index],p=pointsFor(r),count=rowCount(r),state=r.display_status==='COVERED'?'已覆盖':r.display_status==='UNCOVERED'?'未覆盖':'无原生 line point';document.getElementById('lineDetail').innerHTML=`<h3>${esc(r.path)}:${r.line} · ${state} · ${count===null?'-':'最小命中 '+count}</h3><div class="codebox">${esc(r.text||' ')}</div>${p.length?`<table class="point-table"><thead><tr><th>状态</th><th>命中次数</th><th>Verilator line point</th><th>可达性审计</th></tr></thead><tbody>${p.map(x=>`<tr><td>${Number(x.count)>0?'已覆盖':'未覆盖'}</td><td>${Number(x.count||0)}</td><td><code>${esc(x.description||x.coverage_point_id||'-')}</code></td><td>${x.reachability==='UNREACHABLE_BY_PROTOCOL'?'<span class="badge warn">协议不可达</span><br><span class="note">'+esc(x.reachability_reason)+'</span>':'-'}</td></tr>`).join('')}</tbody></table>`:'<p class="note">该增量 RTL 行没有 Verilator 原生 line coverage point。</p>'}`}
document.getElementById('fileTree').addEventListener('click',e=>{let b=e.target.closest('[data-file]');if(!b)return;selected=b.dataset.file;renderFileTree();renderSource()});document.getElementById('sourceView').addEventListener('click',e=>{let b=e.target.closest('[data-line-index]');if(b)inspect(Number(b.dataset.lineIndex))});document.getElementById('fileSearch').addEventListener('input',renderFileTree);document.getElementById('lineStatus').addEventListener('change',e=>{statusFilter=e.target.value;renderSource()});document.getElementById('lineSearch').addEventListener('input',e=>{textFilter=e.target.value.trim().toLowerCase();renderSource()});
const tabs=[...document.querySelectorAll('.tab')];tabs.forEach(t=>t.addEventListener('click',()=>{tabs.forEach(x=>x.classList.toggle('active',x===t));document.querySelectorAll('.tab-panel').forEach(p=>p.classList.toggle('active',p.id==='tab-'+t.dataset.tab))}));
const statusText={VERIFIED:'验证完成',INCOMPLETE:'证据不完整',FAILED:'checker 失败',RTL_OBSERVABILITY_BLOCKED:'RTL 可观测性阻塞',RTL_STIMULUS_BLOCKED:'RTL 激励环境阻塞',PASS:'通过',FAIL:'失败',VACUOUS:'空通过',HIT:'已激活',NOT_RUN:'未运行'};const badge=s=>`<span class="badge ${s==='VERIFIED'||s==='PASS'?'ok':s==='FAILED'||s==='FAIL'?'bad':'warn'}">${esc(statusText[s]||s)}</span>`;document.getElementById('functionGroups').innerHTML=(functions.groups||[]).map((g,index)=>`<details class="feature-group" ${index===0?'open':''}><summary>${esc(g.title)} · ${g.features.length} 个功能点</summary><div class="table-wrap"><table><thead><tr><th>功能点</th><th>状态</th><th>激活证据</th><th>语义 checker</th></tr></thead><tbody>${g.features.map(f=>`<tr><td><code>${esc(f.fc_id)}</code><br>${esc(f.title)}${f.expectation?`<br><span class="note">预期：${esc(f.expectation)}</span>`:''}${(f.proofs||[]).map(p=>`<br><a href="${esc(p)}">查看证明</a>`).join('')}</td><td>${badge(f.final_status)}${f.block_status?`<br><span class="note">原因：${esc((f.blocker_reasons||[]).join('；')||'未提供')}</span>`:''}</td><td>${f.occurrence_count} 次<br><span class="note">${esc((f.evidence_conditions||[]).join('；')||'尚无完整语义证据')}</span><br><span class="note">测试：${esc((f.tests||[]).join('、')||'-')}</span></td><td>${f.checkers.map(c=>`<code>${esc(c.checker_id)}</code> ${badge(c.status)} (${c.attempts}/${c.passes}/${c.failures})<br><span class="note">${esc(c.pass_condition)}</span>`).join('<br>')||'-'}</td></tr>`).join('')}</tbody></table></div></details>`).join('')||'<div class="empty">没有功能点</div>';
document.getElementById('evidenceBody').innerHTML=(functions.invariants||[]).map(x=>`<div class="gate-row"><span><code>${esc(x.assertion_id)}</code> ${esc(x.property)}<br><span class="note">触发条件：${esc(x.attempt_condition)}</span></span><span>${badge(x.status)} <code>${x.attempts}/${x.passes}/${x.failures}</code></span></div>`).join('')||'<div class="empty">没有断言</div>';const auditStatus=s=>s==='IMPLEMENTED'||s==='INFRASTRUCTURE'?'<span class="badge ok">已实现</span>':s==='SPEC_MISMATCH'||s==='SPEC_INCONSISTENCY'?'<span class="badge bad">规格不一致</span>':'<span class="badge warn">'+esc(s)+'</span>';
document.getElementById('scopeBody').innerHTML=`<div class="gate-list"><div class="gate-row"><span>SPEC commit</span><code>${esc((scope.spec||{}).repository_commit||'-')}</code></div><div class="gate-row"><span>baseline</span><code>${esc((scope.feature_source_baseline||{}).ref||'-')}</code></div><div class="gate-row"><span>modified</span><code>${esc((scope.modified_source||{}).ref||'-')}</code></div><div class="gate-row"><span>baseline 动态运行</span><strong>否</strong></div><div class="gate-row"><span>HasBpuFlush=false 结构审计</span>${compileAudit.status==='PASS'?'<span class="badge ok">通过</span>':'<span class="badge warn">未完成</span>'}</div></div>${(scope.implementation_audit||[]).length?`<div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>检查项</th><th>状态</th><th>当前实现</th><th>证据</th></tr></thead><tbody>${scope.implementation_audit.map(x=>`<tr><td>${esc(x.item)}</td><td>${auditStatus(x.status)}</td><td>${esc(x.implementation)}</td><td><code>${esc(x.evidence)}</code></td></tr>`).join('')}</tbody></table></div>`:''}`;const supplemental=scope.supplemental_coverage||{};if(Number(supplemental.count||0)>0){document.getElementById('scopeBody').insertAdjacentHTML('beforeend',`<h3 style="margin-top:14px">生产模块定向补充覆盖</h3><p class="note">补充数据只接受与当前 pair、modified build、RTL set 和 RTL 文件哈希完全一致的生产模块仿真；不会替代 full-Frontend 功能 checker。</p><div class="table-wrap"><table><thead><tr><th>模块</th><th>验证</th><th>命中行点</th><th>协议不可达</th></tr></thead><tbody>${(supplemental.entries||[]).map(x=>`<tr><td>${esc(x.module)}</td><td>${badge(supplemental.status)}</td><td>${Object.entries(x.line_coverage_counts||{}).map(([k,v])=>`<code>${esc(k)}=${v}</code>`).join('<br>')}</td><td><code>${esc((x.protocol_unreachable||{}).point||'-')}</code> count=${Number((x.protocol_unreachable||{}).count||0)}<br><span class="note">${esc((x.protocol_unreachable||{}).reason||'')}</span></td></tr>`).join('')}</tbody></table></div>`)}
const modelReview=scope.ucagent_model_review||{},normalization=scope.rtl_diff_normalization||{};if(modelReview.status){const reviewBadge=s=>s==='ACCEPTED'?'<span class="badge ok">模型接受</span>':s==='BLOCKED_PLACEHOLDER_IMPLEMENTATION'?'<span class="badge bad">占位阻塞</span>':'<span class="badge warn">模型接受，证据待补</span>';document.getElementById('scopeBody').insertAdjacentHTML('beforeend',`<h3 style="margin-top:14px">UCAgent 功能模型人工复核</h3><div class="gate-list"><div class="gate-row"><span>合并原则</span><code>${esc(modelReview.policy)}</code></div><div class="gate-row"><span>复核结论</span><span>${esc(modelReview.merge_decision||'-')}</span></div><div class="gate-row"><span>功能点</span><strong>${modelReview.original_file_derived_feature_count} → ${modelReview.consolidated_feature_count}</strong></div><div class="gate-row"><span>源码 / RTL点 / 断言</span><strong>${modelReview.source_file_count} / ${modelReview.delta_point_count} / ${modelReview.invariant_count}</strong></div><div class="gate-row"><span>临时编号差分</span><span>严格 ${normalization.strict_modified_units||0} / 正式归一化 ${normalization.normalized_modified_units||0} / 排除纯编号噪声 ${normalization.suppressed_modified_units||0}</span></div><div class="gate-row"><span>独立逻辑锥审计</span><span>结构影响 ${normalization.structural_cone_modified_units||0} / 传递影响 ${normalization.structural_extra_modified_units||0}（只审计，不扩充正式行分母）</span></div></div><div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>功能点</th><th>人工复核处置</th><th>原因</th><th>源码</th><th>RTL点</th></tr></thead><tbody>${(modelReview.features||[]).map(x=>`<tr><td><code>${esc(x.fc_id)}</code><br>${esc(x.title)}</td><td>${reviewBadge(x.disposition)}</td><td>${esc(x.rationale)}</td><td>${(x.source_paths||[]).map(p=>`<code>${esc(p)}</code>`).join('<br>')||'语义点'}</td><td>${x.delta_point_count}</td></tr>`).join('')}</tbody></table></div>`)}
document.getElementById('scalaBody').innerHTML=scala.map(x=>`<details><summary><code>${esc(x.path)}</code></summary>${x.hunks.map(h=>`<div class="codebox">${esc(h.modified_lines.join('\n'))}</div>`).join('')}</details>`).join('')||'<div class="empty">没有 Scala 差异</div>';document.getElementById('deletedBody').innerHTML=deleted.map(x=>`<details><summary><code>${esc(x.path)}:${x.start}-${x.end}</code></summary><div class="codebox">${esc(x.lines.map(l=>`${l.line}: ${l.text}`).join('\n'))}</div></details>`).join('')||'<div class="empty">没有删除代码</div>';
const cases=testCatalog.testcases||[],summary=testCatalog.testcase_summary||{};document.getElementById('testCatalogBody').innerHTML=`<div class="gate-list"><div class="gate-row"><span>原有测试函数</span><strong>${summary.ORIGINAL||0}</strong></div><div class="gate-row"><span>修改测试函数</span><strong>${summary.MODIFIED||0}</strong></div><div class="gate-row"><span>新增测试函数</span><strong>${summary.NEW||0}</strong></div></div><div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>来源</th><th>测试函数</th><th>文件</th></tr></thead><tbody>${cases.map(x=>`<tr><td>${esc(x.source_label||x.status)}</td><td><code>${esc(x.name)}</code></td><td><code>${esc(x.path)}</code></td></tr>`).join('')}</tbody></table></div>`;renderFileTree();renderSource()})();
</script></main></body></html>'''
    signoff_reason = {
        "BLOCKED_SPEC_IMPLEMENTATION_MISMATCH": "RTL-SPEC 与当前实现描述仍有不一致。",
        "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "功能点、checker 或断言仍缺少 modified DUT 证据。",
        "BLOCKED_COVERAGE_THRESHOLD": "增量 RTL 原生行覆盖率未达到签核阈值。",
    }.get(signoff, "请查看签核门禁。")
    observability = scope.get("ucagent_observability_audit") or {}
    observability_html = ""
    if observability:
        summary = observability.get("summary", {})
        readiness_labels = {
            "DIRECTLY_OBSERVABLE": "DUT 信号可直接观测",
            "STATICALLY_OBSERVABLE": "静态结构可审计",
            "NEEDS_SIGNAL_DEFINITION": "尚未定义所需信号",
            "NEEDS_SIGNAL_MAPPING": "所需信号尚未映射",
            "NEEDS_INTERNAL_BIND": "需要内部信号绑定",
            "NEEDS_CHECKER_INSTRUMENTATION": "需要 checker 插桩",
            "BLOCKED_NOT_OBSERVABLE": "不可观测",
            "BLOCKED_UNKNOWN": "可观测性未知",
        }
        summary_text = " / ".join(
            f"{esc(readiness_labels.get(key, key))}: {int(value)}"
            for key, value in sorted(summary.items())
        ) or "无审计条目"
        state = str(observability.get("status", "ACTION_REQUIRED"))
        observability_html = (
            '<div class="gate-row" style="margin:10px 0"><span>UCAgent 动态可观测性审计</span>'
            f'{badge("PASS" if state == "PASS" else "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE", label(state))}</div>'
            f'<p class="note">{summary_text}</p>'
        )
    replacements = {
        "__REPORT_TITLE__": esc((scope.get("title") or "Frontend 增量覆盖率") + " - RTL 行覆盖率"),
        "__SIGNOFF__": badge(signoff),
        "__SIGNOFF_REASON__": esc(signoff_reason),
        "__SIGNOFF_BLOCKERS__": " ".join(badge(item) for item in report.get("signoff_blockers", [])),
        "__RUN_ID__": esc(run_id),
        "__SCOPE_ID__": esc(scope.get("scope_id") or report.get("pair_id")),
        "__BUILD_ID__": esc(report.get("modified_build_id")),
        "__SOURCE_STATUS__": badge("PASS" if (report.get("source_identity") or {}).get("status") == "PASS" else "BLOCKED_SOURCE_IDENTITY"),
        "__LINE_PCT__": f"{float(line_metric.get('pct', 0.0)):.2f}",
        "__LINE_HIT__": str(int(line_metric.get("hit", 0))),
        "__LINE_MISS__": str(int(line_metric.get("miss", 0))),
        "__LINE_TOTAL__": str(int(line_metric.get("total", 0))),
        "__LINE_THRESHOLD__": str(line_threshold.get("threshold", "-")),
        "__GREEN_LINES__": str(int(line_summary.get("COVERED", 0))),
        "__RED_LINES__": str(int(line_summary.get("UNCOVERED", 0))),
        "__GRAY_LINES__": str(int(line_summary.get("UNINSTRUMENTED", 0)) + int(line_summary.get("N/A", 0))),
        "__AUXILIARY__": "".join(auxiliary),
        "__OBSERVABILITY_AUDIT__": observability_html,
        "__FUNCTIONAL_PCT__": f"{functional_model.get('verified', 0)}/{functional_model.get('total', 0)} ({functional_model.get('pct', 0.0):.2f}%)",
        "__SEMANTIC_BREAKDOWN__": esc(semantic.get("results")),
        "__INVARIANT_BREAKDOWN__": esc(invariants.get("results")),
    }
    for token, value in {**payloads, **replacements}.items():
        document = document.replace(token, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")


def _write_html(path: Path, report: dict[str, Any]) -> None:
    """Write the syntax-unit-first incremental coverage dashboard."""
    scope = report.get("verification_scope") or {}
    functional = report.get("delta_functional_model") or {
        "groups": [], "summary": {}, "verified": 0, "total": 0, "pct": 0.0,
        "candidate_count": 0, "review_status": "AWAITING_REVIEW",
    }
    documented = report.get("function_point_coverage")
    if not report.get("delta_functional_model") and documented is not None:
        from .function_points import display_model
        functional = display_model(documented)
    documented_mode = functional.get("basis") == "DOCUMENTED_FUNCTION_POINT_TESTS"
    functional_available = bool(functional.get("total"))
    functional_label = "ABTB功能点测试覆盖率" if documented_mode else "增量功能覆盖率"
    functional_denominator = "文档功能点" if documented_mode else "已审核功能职责"
    functional_note = (functional.get("note") if documented_mode else
                       "功能职责与代码语法单元分别计量；只有功能发生且对应 checker 通过才记为 VERIFIED。")
    if not functional_available:
        functional_note = "未接入有效功能覆盖模型或审核分母；不表示功能覆盖率为0%。"
    events = report.get("functional_coverage") or {}
    invariants = report.get("invariants") or {}
    semantic = report.get("semantic_checkers") or {}
    incremental = report.get("incremental_code_coverage") or {
        **report.get("code_coverage", {}).get("line", {}),
        "partial": 0,
        "uncovered": report.get("code_coverage", {}).get("line", {}).get("miss", 0),
        "no_reliable_evidence": 0,
        "structural_change_count": 0,
        "parser_status": "LEGACY_LINE_MODEL",
    }
    native = report.get("code_coverage") or {}
    run_summary = report.get("test_run_summary") or {}
    manifest_validation = (report.get("run_manifest") or {}).get("validation") or {}
    run_id = (
        manifest_validation.get("run_id")
        or (report.get("dynamic_evidence") or {}).get("run_id")
        or "-"
    )
    signoff = str(report.get("signoff_status", "UNKNOWN"))

    def esc(value: Any) -> str:
        return html.escape(str(value if value is not None else ""))

    def json_script(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    def badge(value: Any, label: str | None = None) -> str:
        return _badge(value, label=label)

    def metric_text(metric: dict[str, Any]) -> str:
        return "{}/{} ({:.2f}%)".format(
            int(metric.get("hit", 0)),
            int(metric.get("total", 0)),
            float(metric.get("pct", 0.0)),
        )

    signoff_reason = {
        "BLOCKED_SPEC_IMPLEMENTATION_MISMATCH": "RTL-SPEC 阶段描述与当前实现仍有不一致。",
        "BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE": "增量签核证据尚不完整；功能点测试结果见功能覆盖页。",
        "BLOCKED_COVERAGE_THRESHOLD": "正式增量代码覆盖率未达到门槛。",
        "READY_FOR_SIGNOFF_REVIEW": "覆盖与语义门禁均可进入签核复核。",
    }.get(signoff, "请结合下方门禁和证据明细复核。")
    pytest_text = (
        f"{int(run_summary.get('passed', 0))} passed / "
        f"{int(run_summary.get('skipped', 0))} skipped"
        if run_summary.get("passed") is not None
        else "未解析"
    )
    line_metric = native.get("line", {})
    payloads = {
        "__UNITS__": json_script(report.get("delta_syntax_units", [])),
        "__STRUCTURAL__": json_script(report.get("structural_changes", [])),
        "__DATAFLOW__": json_script(report.get("continuous_dataflow_changes", [])),
        "__INITIALIZATION__": json_script(report.get("initialization_changes", [])),
        "__CLASSIFICATION__": json_script(
            report.get("syntax_classification_summary") or {}
        ),
        "__FUNCTIONS__": json_script(functional | {"invariants": invariants.get("items", [])}),
        "__SCOPE__": json_script(scope),
        "__TEST_CATALOG__": json_script(
            (report.get("test_catalog") or {})
            | {"item_source_summary": report.get("test_item_source_summary")}
        ),
        "__TEST_REVIEW__": json_script(
            report.get("bpu_refresh_test_review") or {}
        ),
        "__NATIVE__": json_script(native),
        "__PARSER__": json_script(report.get("syntax_parser") or {}),
        "__RUN_SUMMARY__": json_script(run_summary),
    }
    document = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__REPORT_TITLE__</title><style>
:root{--ink:#18212b;--muted:#61707d;--border:#cbd4dc;--paper:#edf1f4;--panel:#fff;--blue:#1769aa;--green:#16753a;--green-bg:#e4f4e8;--red:#ad2445;--red-bg:#fde7ec;--yellow:#97670e;--yellow-bg:#fff2c7;--gray-bg:#f0f3f5;--shadow:0 1px 5px rgba(20,30,40,.08)}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.45 "Segoe UI",Arial,sans-serif}main{max-width:1900px;margin:auto;padding:18px 22px 48px}h1{font-size:25px;margin:0 0 4px;letter-spacing:0}h2{font-size:17px;margin:0}h3{font-size:14px;margin:0 0 8px}p{margin:0 0 8px}code{font:12px/1.45 ui-monospace,SFMono-Regular,Consolas,monospace}.muted,.note{color:var(--muted)}.note{font-size:12px}.hero,.panel,.metric,.workbench{background:var(--panel);border:1px solid var(--border);box-shadow:var(--shadow);border-radius:4px}.hero{padding:17px 20px;border-left:5px solid var(--blue);margin-bottom:12px}.hero-row{display:flex;justify-content:space-between;gap:18px}.hero-status{text-align:right;max-width:700px}.status-reason{font-size:12px;color:var(--muted);margin-top:6px}.meta-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:13px}.meta-item{border-top:1px solid #dfe5ea;padding-top:6px;min-width:0}.meta-label{font-size:11px;color:var(--muted);font-weight:700}.meta-value{overflow-wrap:anywhere}.badge{display:inline-flex;align-items:center;min-height:21px;padding:2px 7px;border:1px solid currentColor;border-radius:3px;font-size:11px;font-weight:700}.badge.ok{color:#087a2c;background:#edf8ef}.badge.bad{color:#b42318;background:#fff0ef}.badge.warn{color:#8a5c10;background:#fff8e7}.badge.neutral{color:#596773;background:#f0f3f5}
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:12px}.metric{padding:13px 15px;min-width:0}.metric-label{font-size:11px;color:var(--muted);font-weight:700}.metric-value{font-size:25px;font-weight:750;line-height:1.2;margin:3px 0}.metric-detail{font-size:11px;color:var(--muted)}.bar{height:8px;background:#e0e6ea;margin:8px 0 5px;overflow:hidden}.bar i{display:block;height:100%;background:var(--green)}.evidence-strip{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:1px;background:var(--border);border:1px solid var(--border);margin-bottom:12px}.evidence-cell{background:#fff;padding:8px 12px;display:flex;justify-content:space-between;gap:8px}.evidence-cell span{color:var(--muted);font-size:11px}.tabs{display:flex;gap:2px;border-bottom:1px solid var(--border);margin-bottom:12px;overflow:auto}.tab{border:0;background:transparent;padding:9px 13px;color:var(--muted);font:600 13px inherit;cursor:pointer;border-bottom:3px solid transparent;white-space:nowrap}.tab.active,.tab:hover{color:var(--blue);border-bottom-color:var(--blue)}.tab-panel{display:none}.tab-panel.active{display:block}.panel{padding:15px;margin-bottom:12px}.section-head{display:flex;justify-content:space-between;gap:12px;margin-bottom:10px}.workbench{display:grid;grid-template-columns:330px minmax(0,1fr);height:min(78vh,940px);min-height:650px;overflow:hidden}.file-pane{border-right:1px solid var(--border);display:flex;flex-direction:column;min-width:0;min-height:0}.pane-head{padding:12px;border-bottom:1px solid var(--border);background:#f4f6f8}.pane-head input,.toolbar input,.toolbar select{width:100%;height:32px;border:1px solid #b9c4cc;background:#fff;padding:0 8px;font:13px inherit;color:var(--ink)}.file-tree{overflow:auto;flex:1;min-height:0}.domain-label{position:sticky;top:0;padding:6px 10px;background:#e6ebef;border-bottom:1px solid #cbd4dc;color:#4d5b67;font-size:11px;font-weight:700;z-index:2}.file-item{display:block;width:100%;border:0;border-bottom:1px solid #e2e7eb;background:#fff;padding:9px 10px;text-align:left;color:var(--ink);cursor:pointer}.file-item:hover,.file-item.active{background:#eaf3fa}.file-item.active{box-shadow:inset 4px 0 var(--blue)}.file-title,.file-stats{display:flex;justify-content:space-between;gap:8px}.file-title{font-weight:700}.file-path{display:block;color:var(--muted);font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin:2px 0 5px}.file-stats{color:var(--muted);font-size:10px}.unit-pane{display:flex;flex-direction:column;min-width:0;min-height:0}.unit-header{padding:11px 13px;border-bottom:1px solid var(--border);background:#f7f8f9}.toolbar{display:grid;grid-template-columns:160px 170px minmax(220px,1fr) auto;gap:8px;margin-top:8px}.toolbar .summary{align-self:center;color:var(--muted);font-size:11px;white-space:nowrap}.unit-list{overflow:auto;flex:1;min-height:0;background:#fff;padding:10px}.unit{border:1px solid var(--border);margin-bottom:9px;background:#fff;border-left-width:5px}.unit.covered{border-left-color:var(--green)}.unit.partial{border-left-color:var(--yellow)}.unit.uncovered{border-left-color:var(--red)}.unit.no-evidence{border-left-color:#788794}.unit-head{display:flex;justify-content:space-between;gap:12px;padding:8px 10px;border-bottom:1px solid #e4e8eb;background:#f8f9fa}.unit-title{font-weight:700}.unit-meta{font-size:11px;color:var(--muted)}.unit-status{white-space:nowrap}.source-lines{font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;overflow:auto}.source-line{display:grid;grid-template-columns:5px 58px 24px minmax(680px,1fr);min-height:23px;border-bottom:1px solid #eef1f3}.source-line.changed{background:#eef6fb}.syntax-mark{background:#c8d0d6}.unit.covered .syntax-mark{background:var(--green)}.unit.partial .syntax-mark{background:var(--yellow)}.unit.uncovered .syntax-mark{background:var(--red)}.line-no,.change-mark{padding:2px 7px;text-align:right;border-right:1px solid #dce2e7;color:#72808b;background:rgba(242,244,246,.72);user-select:none}.change-mark{padding-left:2px;padding-right:5px;color:var(--blue);font-weight:700}.source-code{padding:2px 9px;white-space:pre}.unit-foot{padding:8px 10px;font-size:11px}.arms{display:flex;gap:5px;flex-wrap:wrap}.arm{border:1px solid var(--border);padding:2px 6px;background:#f5f7f8}.arm.hit{color:var(--green);border-color:#8abb9a;background:var(--green-bg)}.arm.miss{color:var(--red);border-color:#d9a0ad;background:var(--red-bg)}details.context{margin-top:7px}details.context summary{cursor:pointer;color:var(--blue)}.context-code{max-height:260px;overflow:auto;background:#f4f6f7;border:1px solid var(--border);padding:6px;margin-top:5px;white-space:pre;font:11px/1.45 ui-monospace,SFMono-Regular,Consolas,monospace}
.table-wrap{overflow:auto;max-height:720px;border:1px solid var(--border)}table{border-collapse:collapse;width:100%;font-size:12px}th,td{padding:7px 8px;border-bottom:1px solid #e3e8eb;text-align:left;vertical-align:top}th{position:sticky;top:0;background:#e8edf1;color:#47545f;z-index:2}.gate-list{display:grid;gap:7px}.gate-row{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #e6ebee;padding-bottom:6px}.codebox{white-space:pre-wrap;background:#f5f7f8;padding:9px;border-left:4px solid var(--blue);font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}.empty{padding:22px;text-align:center;color:var(--muted)}.structural-item{border-bottom:1px solid var(--border);padding:9px 0}.structural-item:last-child{border-bottom:0}.breakdown{display:flex;gap:7px;flex-wrap:wrap;margin:8px 0}.test-filter{max-width:480px;margin-bottom:10px;width:100%;height:32px;border:1px solid #b9c4cc;padding:0 8px}.classification-toolbar{display:grid;grid-template-columns:220px minmax(260px,1fr) auto;gap:8px;margin:10px 0}.classification-toolbar input,.classification-toolbar select{height:32px;border:1px solid #b9c4cc;background:#fff;padding:0 8px;font:13px inherit}.classification-toolbar span{align-self:center;color:var(--muted);font-size:11px;white-space:nowrap}.classification-code{max-width:620px;white-space:pre-wrap;word-break:break-word}
@media(max-width:1100px){main{padding:12px}.hero-row{display:block}.hero-status{text-align:left;margin-top:10px}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.meta-grid,.evidence-strip{grid-template-columns:repeat(2,minmax(0,1fr))}.workbench{grid-template-columns:270px minmax(0,1fr)}}@media(max-width:760px){.metrics,.meta-grid,.evidence-strip{grid-template-columns:1fr}.workbench{display:block;height:auto}.file-pane{height:300px;border-right:0;border-bottom:1px solid var(--border)}.unit-pane{height:720px}.toolbar{grid-template-columns:1fr}.source-line{grid-template-columns:5px 52px 22px minmax(560px,1fr)}}
</style></head><body><main>
<header class="hero"><div class="hero-row"><div><div class="note">UCAgent modified-DUT 单边增量验证</div><h1>__REPORT_TITLE__</h1><p class="muted">正式代码指标按完整运行期可执行 SystemVerilog 语法单元计算；持续组合数据流、initial 初始化和结构变更单独审计。功能覆盖保持独立，原生 Verilator 点只作为证据明细。功能证据批次：<code>__EVIDENCE_RUN_ID__</code></p></div><div class="hero-status">__SIGNOFF__<div class="status-reason">__SIGNOFF_REASON__</div><div class="status-reason">__BLOCKERS__</div></div></div><div class="meta-grid"><div class="meta-item"><div class="meta-label">代码覆盖完整回归批次</div><code>__RUN_ID__</code></div><div class="meta-item"><div class="meta-label">验证范围</div><code>__SCOPE_ID__</code></div><div class="meta-item"><div class="meta-label">pair / delta</div><div class="meta-value"><code>__PAIR_SHORT__ / __DELTA_SHORT__</code></div></div><div class="meta-item"><div class="meta-label">modified build</div><code>__BUILD_SHORT__</code></div></div></header>
<section class="metrics"><article class="metric"><div class="metric-label">正式增量代码覆盖率</div><div class="metric-value">__INC_PCT__%</div><div class="bar"><i style="width:__INC_PCT__%"></i></div><div class="metric-detail">__INC_HIT__ / __INC_TOTAL__ 完整运行期可执行语法单元</div></article><article class="metric"><div class="metric-label">__FUNC_LABEL__</div><div class="metric-value">__FUNC_VALUE__</div><div class="bar"><i style="width:__FUNC_PCT__%"></i></div><div class="metric-detail">__FUNC_SUMMARY__</div></article><article class="metric"><div class="metric-label">代码覆盖完整回归</div><div class="metric-value">__PYTEST_TEXT__</div><div class="metric-detail">__PYTEST_DURATION__ · baseline 动态运行：否</div></article><article class="metric"><div class="metric-label">原生 Verilator 行证据</div><div class="metric-value">__LINE_PCT__%</div><div class="metric-detail">__LINE_HIT__ / __LINE_TOTAL__ line points，仅供审计</div></article></section>
<section class="evidence-strip"><div class="evidence-cell"><span>动态语法单元状态</span><strong>绿 __COVERED__ / 黄 __PARTIAL__ / 红 __UNCOVERED__ / 灰 __NO_EVIDENCE__</strong></div><div class="evidence-cell"><span>原生 branch</span><strong>__BRANCH__</strong></div><div class="evidence-cell"><span>原生 expression</span><strong>__EXPR__</strong></div><div class="evidence-cell"><span>原生 toggle</span><strong>__TOGGLE__</strong></div></section>
<nav class="tabs"><button class="tab active" data-tab="syntax">动态增量代码</button><button class="tab" data-tab="functions">功能覆盖</button><button class="tab" data-tab="structural">分类与静态审计</button><button class="tab" data-tab="audit">证据与门禁</button><button class="tab" data-tab="tests">测试来源</button></nav>
<section class="tab-panel active" id="tab-syntax"><div class="workbench"><aside class="file-pane"><div class="pane-head"><h2>增量 RTL 文件</h2><input id="fileSearch" type="search" placeholder="筛选文件或功能域"></div><div class="file-tree" id="fileTree"></div></aside><section class="unit-pane"><header class="unit-header"><strong id="unitTitle">-</strong><div class="toolbar"><select id="statusFilter"><option value="">全部状态</option><option value="COVERED">绿色 已覆盖</option><option value="PARTIAL">黄色 部分覆盖</option><option value="UNCOVERED">红色 未覆盖</option><option value="NO_RELIABLE_EVIDENCE">灰色 缺少可靠证据</option></select><select id="kindFilter"><option value="">全部语法类型</option><option value="DECISION">决策</option><option value="ASSIGNMENT">赋值</option><option value="ASSERTION">断言</option><option value="COVER">cover</option></select><input id="unitSearch" type="search" placeholder="搜索行号、源码或增量点 ID"><span class="summary" id="unitSummary"></span></div></header><div class="unit-list" id="unitList"></div></section></div></section>
<section class="tab-panel" id="tab-functions"><article class="panel"><div class="section-head"><h2>__FUNC_LABEL__</h2><strong>__FUNC_SUMMARY__</strong></div><p class="note">__FUNC_NOTE__</p><p class="note">__EVENT_SUMMARY__</p><div id="functionGroups"></div></article></section>
<section class="tab-panel" id="tab-structural"><article class="panel"><div class="section-head"><h2>非动态分母分类与静态审计</h2><span>数据流 __DATAFLOW_COUNT__ / 初始化 __INITIALIZATION_COUNT__ / 增量结构变更 __STRUCTURAL_COUNT__</span></div><p class="note">持续组合数据流没有离散的“执行一次”事件；initial 初始化不代表运行期功能路径；端口、参数、例化和声明属于结构变更。三类均单独审计，不进入动态代码覆盖率分母。</p><div class="breakdown"><span class="badge neutral">动态可执行 __DYNAMIC_COUNT__</span><span class="badge neutral">持续组合数据流 __DATAFLOW_COUNT__</span><span class="badge neutral">initial 初始化 __INITIALIZATION_COUNT__</span><span class="badge neutral">结构变更 __STRUCTURAL_COUNT__</span></div><div class="classification-toolbar"><select id="classificationFilter"><option value="">全部非动态分类</option><option value="CONTINUOUS_DATAFLOW">持续组合数据流</option><option value="INITIALIZATION_ONLY">initial 初始化</option><option value="STRUCTURAL">结构变更</option></select><input id="classificationSearch" type="search" placeholder="筛选文件、行号、类型或源码"><span id="classificationCount"></span></div><div id="structuralBody"></div></article></section>
<section class="tab-panel" id="tab-audit"><article class="panel"><h2>证据身份与签核门禁</h2><div id="auditBody"></div></article></section>
<section class="tab-panel" id="tab-tests"><article class="panel"><div class="section-head"><h2>BPU 刷新策略测试清单</h2><span id="reviewSummary"></span></div><p class="note">先按测试文件分组，再列实际测试 item、结果和作用。只有真实驱动 Frontend DUT 并检查刷新状态或刷新后行为的用例计作刷新策略证据；API/FakeDUT/observer 单测单独展示。</p><input class="test-filter" id="testSearch" type="search" placeholder="筛选测试文件、测试项或作用"><div id="testBody"></div></article></section>
<script id="units-data" type="application/json">__UNITS__</script><script id="structural-data" type="application/json">__STRUCTURAL__</script><script id="dataflow-data" type="application/json">__DATAFLOW__</script><script id="initialization-data" type="application/json">__INITIALIZATION__</script><script id="classification-data" type="application/json">__CLASSIFICATION__</script><script id="functions-data" type="application/json">__FUNCTIONS__</script><script id="scope-data" type="application/json">__SCOPE__</script><script id="tests-data" type="application/json">__TEST_CATALOG__</script><script id="test-review-data" type="application/json">__TEST_REVIEW__</script><script id="native-data" type="application/json">__NATIVE__</script><script id="parser-data" type="application/json">__PARSER__</script><script id="run-data" type="application/json">__RUN_SUMMARY__</script><script>
(()=>{const read=id=>JSON.parse(document.getElementById(id).textContent||'{}'),allUnits=read('units-data'),units=allUnits.filter(u=>u.included_in_denominator),structural=read('structural-data'),dataflow=read('dataflow-data'),initialization=read('initialization-data'),classification=read('classification-data'),functions=read('functions-data'),scope=read('scope-data'),tests=read('tests-data'),testReview=read('test-review-data'),native=read('native-data'),parser=read('parser-data'),run=read('run-data');const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const statusLabel={COVERED:'已覆盖',PARTIAL:'部分覆盖',UNCOVERED:'未覆盖',NO_RELIABLE_EVIDENCE:'缺少可靠证据',VERIFIED:'验证完成',INCOMPLETE:'证据不完整',FAILED:'checker 失败',BLOCKED_IMPLEMENTATION:'实现阻塞',RTL_IMPLEMENTATION_BLOCKED:'RTL 实现阻塞',RTL_OBSERVABILITY_BLOCKED:'RTL 可观测性阻塞',RTL_STIMULUS_BLOCKED:'RTL 激励环境阻塞',RTL_VALIDATION_FAILED:'RTL 验证失败',PASS:'通过',PASSED:'通过',FAIL:'失败',VACUOUS:'空通过',HIT:'已激活',NOT_RUN:'未运行'},kindLabel={DECISION:'决策',ASSIGNMENT:'赋值语句',ASSERTION:'断言',COVER:'cover'};const statusClass=s=>s==='COVERED'?'covered':s==='PARTIAL'?'partial':s==='UNCOVERED'?'uncovered':'no-evidence';const badge=s=>`<span class="badge ${s==='COVERED'||s==='VERIFIED'||s==='PASS'||s==='PASSED'?'ok':s==='UNCOVERED'||s==='FAILED'||s==='FAIL'||s==='RTL_VALIDATION_FAILED'?'bad':s==='PARTIAL'||s==='INCOMPLETE'||s==='VACUOUS'||s==='BLOCKED_IMPLEMENTATION'||s==='RTL_IMPLEMENTATION_BLOCKED'||s==='RTL_OBSERVABILITY_BLOCKED'||s==='RTL_STIMULUS_BLOCKED'?'warn':'neutral'}">${esc(statusLabel[s]||s)}</span>`;
const grouped=new Map;units.forEach(u=>{if(!grouped.has(u.path))grouped.set(u.path,{path:u.path,module:u.module,domain:u.domain,units:[]});grouped.get(u.path).units.push(u)});const files=[...grouped.values()].map(f=>{let covered=f.units.filter(u=>u.status==='COVERED').length,partial=f.units.filter(u=>u.status==='PARTIAL').length,uncovered=f.units.filter(u=>u.status==='UNCOVERED').length,noEvidence=f.units.filter(u=>u.status==='NO_RELIABLE_EVIDENCE').length,total=f.units.length;return{...f,covered,partial,uncovered,noEvidence,total,pct:total?100*covered/total:0}}).sort((a,b)=>(b.uncovered+b.noEvidence+b.partial)-(a.uncovered+a.noEvidence+a.partial)||a.path.localeCompare(b.path));let selected=files[0]?.path||'',statusFilter='',kindFilter='',unitQuery='';
function renderFiles(){let q=document.getElementById('fileSearch').value.trim().toLowerCase(),visible=files.filter(f=>!q||`${f.path} ${f.domain} ${f.module}`.toLowerCase().includes(q)),domains=[...new Set(visible.map(f=>f.domain))].sort();document.getElementById('fileTree').innerHTML=domains.map(d=>`<div class="domain-label">${esc(d)}</div>${visible.filter(f=>f.domain===d).map(f=>`<button class="file-item ${f.path===selected?'active':''}" data-file="${esc(f.path)}"><span class="file-title"><span>${esc(f.module)}</span><span>${f.pct.toFixed(2)}%</span></span><code class="file-path">${esc(f.path)}</code><span class="file-stats"><span>覆盖 ${f.covered}/${f.total}</span><span>黄 ${f.partial} / 红 ${f.uncovered} / 灰 ${f.noEvidence}</span></span></button>`).join('')}`).join('')||'<div class="empty">没有匹配文件</div>'}
function unitMatches(u){let text=[u.path,u.start,u.end,u.kind,u.decision_kind,(u.point_ids||[]).join(' '),(u.lines||[]).map(x=>x.text).join(' ')].join(' ').toLowerCase();return(!statusFilter||u.status===statusFilter)&&(!kindFilter||u.kind===kindFilter)&&(!unitQuery||text.includes(unitQuery))}
function evidenceHtml(u){let e=u.evidence||{},points=e.points||[],arms=u.arms||[],evidenceLabel={line:'原生行',branch:'原生分支',expr:'原生表达式',control:'最近控制范围'},armHtml=arms.length?`<div class="arms">${arms.map(a=>`<span class="arm ${a.status==='COVERED'?'hit':'miss'}">${esc(a.name)} · ${a.status==='COVERED'?'命中 '+a.count:'未命中'}</span>`).join('')}</div>`:'',pointText=points.length?`${esc(evidenceLabel[e.primary_kind]||e.primary_kind)}证据 ${points.filter(p=>p.hit).length}/${points.filter(p=>!p.waived).length}`:'无 line/branch/expression 或最近控制范围可靠证据',context=(u.context_lines||[]);let contextHtml=context.length?`<details class="context"><summary>查看未修改分支体上下文（不重复计入分母）</summary><div class="context-code">${context.map(x=>`${String(x.line).padStart(5)}  ${x.changed?'+':' '} ${x.text}`).map(esc).join('\n')}${u.context_truncated?'\n... 上下文已截断 ...':''}</div></details>`:'';return `<div class="unit-foot"><strong>${pointText}</strong> · toggle ${e.toggle_points?.length||0} 个（仅辅助）${armHtml}${contextHtml}</div>`}
function renderUnits(){let file=files.find(f=>f.path===selected);if(!file){document.getElementById('unitList').innerHTML='<div class="empty">没有增量可执行语法单元</div>';return}let visible=file.units.filter(unitMatches);document.getElementById('unitTitle').textContent=file.path;document.getElementById('unitSummary').textContent=`显示 ${visible.length}/${file.total} 个语法单元`;document.getElementById('unitList').innerHTML=visible.map(u=>`<article class="unit ${statusClass(u.status)}"><header class="unit-head"><div><div class="unit-title">${esc(kindLabel[u.kind]||u.kind)} ${u.decision_kind?'· '+esc(u.decision_kind):''} · ${u.start}${u.end!==u.start?'-'+u.end:''}</div><div class="unit-meta"><code>${esc(u.unit_id)}</code> · 修改行 ${esc((u.changed_lines||[]).join(', '))}</div></div><div class="unit-status">${badge(u.status)}</div></header><div class="source-lines">${(u.lines||[]).map(x=>`<div class="source-line ${x.changed?'changed':''}"><i class="syntax-mark"></i><span class="line-no">${x.line}</span><span class="change-mark">${x.changed?'+':''}</span><code class="source-code">${esc(x.text||' ')}</code></div>`).join('')}</div>${evidenceHtml(u)}</article>`).join('')||'<div class="empty">该筛选条件没有语法单元</div>'}
document.getElementById('fileTree').addEventListener('click',e=>{let b=e.target.closest('[data-file]');if(!b)return;selected=b.dataset.file;renderFiles();renderUnits()});document.getElementById('fileSearch').addEventListener('input',renderFiles);document.getElementById('statusFilter').addEventListener('change',e=>{statusFilter=e.target.value;renderUnits()});document.getElementById('kindFilter').addEventListener('change',e=>{kindFilter=e.target.value;renderUnits()});document.getElementById('unitSearch').addEventListener('input',e=>{unitQuery=e.target.value.trim().toLowerCase();renderUnits()});
document.querySelectorAll('.tab').forEach(t=>t.addEventListener('click',()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===t));document.querySelectorAll('.tab-panel').forEach(p=>p.classList.toggle('active',p.id==='tab-'+t.dataset.tab))}));
document.getElementById('functionGroups').innerHTML=(functions.groups||[]).map((g,i)=>`<details ${i===0?'open':''}><summary><strong>${esc(g.title)}</strong> · ${g.features.length} 个职责</summary><div class="table-wrap"><table><thead><tr><th>功能职责</th><th>最终状态</th><th>发生证据</th><th>语义 checker</th></tr></thead><tbody>${g.features.map(f=>`<tr><td><code>${esc(f.fc_id)}</code><br>${esc(f.title)}${f.expectation?`<br><span class="note">预期：${esc(f.expectation)}</span>`:''}${(f.proofs||[]).map(p=>`<br><a href="${esc(p)}">查看证明</a>`).join('')}</td><td>${badge(f.final_status)}${f.block_status?`<br><span class="note">原因：${esc((f.blocker_reasons||[]).join('；')||'未提供')}</span>`:''}</td><td>${f.occurrence_count} 次<br><span class="note">测试：${esc((f.tests||[]).join('、')||'-')}</span></td><td>${(f.checkers||[]).map(c=>`<code>${esc(c.checker_id)}</code> ${badge(c.status)} ${c.attempts}/${c.passes}/${c.failures}<br><span class="note">${esc(c.pass_condition)}</span>`).join('<br>')||'-'}</td></tr>`).join('')}</tbody></table></div></details>`).join('')||'<div class="empty">没有功能覆盖模型</div>';
const excluded=[...dataflow,...initialization,...structural],categoryLabel={CONTINUOUS_DATAFLOW:'持续组合数据流',INITIALIZATION_ONLY:'initial 初始化',STRUCTURAL:'结构变更'};function renderClassification(){let category=document.getElementById('classificationFilter').value,q=document.getElementById('classificationSearch').value.trim().toLowerCase(),visible=excluded.filter(u=>{let text=[u.path,u.start,u.end,u.ast_tag,u.structural_kind,u.classification_reason,(u.lines||[]).map(x=>x.text).join(' ')].join(' ').toLowerCase();return(!category||u.coverage_category===category)&&(!q||text.includes(q))});document.getElementById('classificationCount').textContent=`显示 ${visible.length}/${excluded.length} 项`;document.getElementById('structuralBody').innerHTML=`<div class="table-wrap"><table><thead><tr><th>分类</th><th>RTL 位置</th><th>语法/证据</th><th>分类理由</th><th>完整代码</th></tr></thead><tbody>${visible.map(u=>`<tr><td>${esc(categoryLabel[u.coverage_category]||u.coverage_category)}<br><code>${esc(u.structural_kind||u.kind)}</code></td><td><code>${esc(u.path)}:${u.start}${u.end!==u.start?'-'+u.end:''}</code><br><span class="note">修改行 ${esc((u.changed_lines||[]).join(', '))}</span></td><td>${esc(statusLabel[u.evidence_status]||u.evidence_status||'-')}<br><code>${esc(u.ast_tag||'-')}</code></td><td>${esc(u.classification_reason||'-')}</td><td><code class="classification-code">${(u.lines||[]).map(x=>`${x.line}: ${x.text}`).map(esc).join('\n')}</code></td></tr>`).join('')}</tbody></table></div>`}document.getElementById('classificationFilter').addEventListener('change',renderClassification);document.getElementById('classificationSearch').addEventListener('input',renderClassification);
const metric=m=>m&&m.total?`${m.hit}/${m.total} (${Number(m.pct||0).toFixed(2)}%)`:'N/A',supp=scope.supplemental_coverage||{},classificationText=Object.entries(classification).map(([k,v])=>`${categoryLabel[k]||k} ${v.count||0}`).join(' · ');document.getElementById('auditBody').innerHTML=`<div class="gate-list"><div class="gate-row"><span>正式统计定义</span><code>COMPLETE_DYNAMIC_EXECUTABLE_SYSTEMVERILOG_SYNTAX_UNITS</code></div><div class="gate-row"><span>语法分类</span><strong>${esc(classificationText)}</strong></div><div class="gate-row"><span>语法解析后端</span><strong>${esc(parser.status||'UNKNOWN')} · ${esc(parser.files?.[0]?.backend||'-')}</strong></div><div class="gate-row"><span>原生 line / branch / expr / toggle</span><strong>${metric(native.line)} · ${metric(native.branch)} · ${metric(native.expr)} · ${metric(native.toggle)}</strong></div><div class="gate-row"><span>baseline 动态运行</span><strong>否</strong></div><div class="gate-row"><span>modified-DUT pytest</span><strong>${run.passed??'-'} passed / ${run.skipped??'-'} skipped / ${run.failed??'-'} failed</strong></div><div class="gate-row"><span>范围映射</span><strong>${esc(scope.mapping_status||'-')}</strong></div><div class="gate-row"><span>生产模块补充覆盖</span><strong>${Number(supp.count||0)} 份 · ${esc(supp.status||'未提供')}</strong></div><div class="gate-row"><span>功能模型审核</span><strong>${esc((scope.feature_review||{}).status||'-')}</strong></div></div><h3 style="margin-top:14px">实现审计</h3><div class="table-wrap"><table><thead><tr><th>检查项</th><th>状态</th><th>当前实现</th><th>证据</th></tr></thead><tbody>${(scope.implementation_audit||[]).map(x=>`<tr><td>${esc(x.item)}</td><td>${badge(x.status)}</td><td>${esc(x.implementation)}</td><td><code>${esc(x.evidence)}</code></td></tr>`).join('')}</tbody></table></div>`;
const reviewTests=testReview.tests||[],decisionTitle={KEEP:'真实 DUT 刷新策略测试',KEEP_HARNESS_ONLY:'环境/API/observer 单元测试（不计功能证据）',KEEP_RTL_IMPLEMENTATION_BLOCKED:'完整 Frontend 刷新契约（RTL_IMPLEMENTATION_BLOCKED）',EXCLUDE_FROM_BPU_REFRESH_SCOPE:'已从刷新策略清单排除'};function renderTests(){let q=document.getElementById('testSearch').value.trim().toLowerCase(),selected=reviewTests.filter(x=>x.decision!=='EXCLUDE_FROM_BPU_REFRESH_SCOPE'&&(!q||`${x.path} ${x.name} ${x.purpose}`.toLowerCase().includes(q))),sections=['KEEP','KEEP_HARNESS_ONLY','KEEP_RTL_IMPLEMENTATION_BLOCKED'].map(decision=>{let rows=selected.filter(x=>x.decision===decision),files=[...new Set(rows.map(x=>x.path))].sort();if(!rows.length)return'';return `<h3>${decisionTitle[decision]}</h3>${files.map(path=>{let fileRows=rows.filter(x=>x.path===path),items=fileRows.flatMap(x=>(x.actual_items||[]).map(item=>({...item,purpose:x.purpose,evidence:x.evidence})));return `<details open><summary><code>${esc(path)}</code> · ${items.length} item</summary><div class="table-wrap"><table><thead><tr><th>测试</th><th>结果</th><th>功能/作用</th><th>证据边界/失败原因</th></tr></thead><tbody>${items.map(item=>`<tr><td><code>${esc(item.name)}</code></td><td>${badge(item.outcome)}</td><td>${esc(item.purpose)}</td><td>${esc(item.evidence)}${item.reason?`<br><strong>原因：</strong>${esc(item.reason)}`:''}</td></tr>`).join('')}</tbody></table></div></details>`}).join('')}`}).join('');let excluded=reviewTests.filter(x=>x.decision==='EXCLUDE_FROM_BPU_REFRESH_SCOPE'),excludedFiles=[...new Set(excluded.map(x=>x.path))],reviewSummary=testReview.summary||{};document.getElementById('reviewSummary').textContent=`真实 DUT ${reviewSummary.kept_dut_actual_items||0} / harness ${reviewSummary.kept_harness_actual_items||0} / RTL_IMPLEMENTATION_BLOCKED ${reviewSummary.rtl_implementation_blocked_actual_items||0} item`;document.getElementById('testBody').innerHTML=sections+`<details><summary>${decisionTitle.EXCLUDE_FROM_BPU_REFRESH_SCOPE} · ${excluded.length} 函数 / ${excludedFiles.length} 文件</summary><p class="note">包括普通 BPU 预测压力测试、backend model 和 UCAgent 覆盖/证据工具测试；这些测试可以继续执行，但不计作刷新策略功能证据。</p></details>`}document.getElementById('testSearch').addEventListener('input',renderTests);renderFiles();renderUnits();renderClassification();renderTests()})();
</script></main></body></html>'''
    replacements = {
        "__REPORT_TITLE__": esc((scope.get("title") or "Frontend 增量覆盖率") + " - 增量代码覆盖率"),
        "__SIGNOFF__": badge(signoff),
        "__SIGNOFF_REASON__": esc(signoff_reason),
        "__BLOCKERS__": " ".join(badge(item) for item in report.get("signoff_blockers", [])) or badge("PASS"),
        "__RUN_ID__": esc(run_id),
        "__EVIDENCE_RUN_ID__": esc(
            (report.get("dynamic_evidence") or {}).get("run_id") or functional.get("run_id") or "-"
        ),
        "__SCOPE_ID__": esc(scope.get("scope_id") or report.get("pair_id")),
        "__PAIR_SHORT__": esc(str(report.get("pair_id", ""))[:12]),
        "__DELTA_SHORT__": esc(str(report.get("delta_sha256", ""))[:12]),
        "__BUILD_SHORT__": esc(str(report.get("modified_build_id", ""))[:16]),
        "__INC_PCT__": f"{float(incremental.get('pct', 0.0)):.2f}",
        "__INC_HIT__": str(int(incremental.get("hit", 0))),
        "__INC_TOTAL__": str(int(incremental.get("total", 0))),
        "__FUNC_LABEL__": esc(functional_label),
        "__FUNC_VALUE__": f"{float(functional.get('pct', 0.0)):.2f}%" if functional_available else "未接入",
        "__FUNC_SUMMARY__": (f"{functional.get('verified', 0)} / {functional.get('total', 0)} {functional_denominator}"
                               if functional_available else "暂无有效统计分母"),
        "__FUNC_NOTE__": esc(functional_note),
        "__EVENT_SUMMARY__": esc(
            f"Frontend事件bin：{metric_text(events)}；构建绑定：{events.get('status', 'NOT_RUN')}。此统计与文档功能点分别计量。"
            if events else "未提供Frontend事件bin。"
        ),
        "__FUNC_PCT__": f"{float(functional.get('pct', 0.0)):.2f}",
        "__FUNC_HIT__": str(int(functional.get("verified", 0))),
        "__FUNC_TOTAL__": str(int(functional.get("total", 0))),
        "__PYTEST_TEXT__": esc(pytest_text),
        "__PYTEST_DURATION__": esc(run_summary.get("duration", "-")),
        "__LINE_PCT__": f"{float(line_metric.get('pct', 0.0)):.2f}",
        "__LINE_HIT__": str(int(line_metric.get("hit", 0))),
        "__LINE_TOTAL__": str(int(line_metric.get("total", 0))),
        "__COVERED__": str(int(report.get("delta_syntax_summary", {}).get("COVERED", 0))),
        "__PARTIAL__": str(int(report.get("delta_syntax_summary", {}).get("PARTIAL", 0))),
        "__UNCOVERED__": str(int(report.get("delta_syntax_summary", {}).get("UNCOVERED", 0))),
        "__NO_EVIDENCE__": str(int(report.get("delta_syntax_summary", {}).get("NO_RELIABLE_EVIDENCE", 0))),
        "__BRANCH__": esc(metric_text(native.get("branch", {}))),
        "__EXPR__": esc(metric_text(native.get("expr", {}))),
        "__TOGGLE__": esc(metric_text(native.get("toggle", {}))),
        "__STRUCTURAL_COUNT__": str(len(report.get("structural_changes", []))),
        "__DATAFLOW_COUNT__": str(
            len(report.get("continuous_dataflow_changes", []))
        ),
        "__INITIALIZATION_COUNT__": str(
            len(report.get("initialization_changes", []))
        ),
        "__DYNAMIC_COUNT__": str(
            int(
                (report.get("syntax_classification_summary") or {})
                .get("DYNAMIC_EXECUTABLE", {})
                .get("count", 0)
            )
        ),
    }
    for token, value in {**payloads, **replacements}.items():
        document = document.replace(token, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")
