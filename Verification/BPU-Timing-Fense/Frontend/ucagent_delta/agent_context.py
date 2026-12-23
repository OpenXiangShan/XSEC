from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .approval import require_approved_snapshot
from .schema import file_sha256, read_json, utc_now, write_json


AGENT_CONTEXT_SCHEMA = "frontend-delta-agent-context/v1"
DELTA_SPEC_SCHEMA = "frontend-delta-spec/v1"
PARTIAL_SPEC_SCHEMA = "frontend-delta-partial-spec/v1"


class DeltaSpecError(RuntimeError):
    pass


def build_agent_context(snapshot_dir: Path) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir)
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    impact = read_json(snapshot_dir / "impact.json")
    points = [
        {
            "point_id": item["point_id"],
            "path": item["path"],
            "modules": item["modules"],
            "baseline_lines": item["baseline_lines"],
            "modified_lines": item["modified_lines"],
            "change_kind": item["change_kind"],
            "source_mappings": item["source_mappings"],
            "before_units": item["before_units"],
            "after_units": item["after_units"],
        }
        for item in delta["delta_points"]
        if item["eligible_for_coverage_mapping"]
    ]
    return {
        "schema": AGENT_CONTEXT_SCHEMA,
        "created_at": utc_now(),
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "baseline": {
            "mode": "STATIC_ONLY",
            "build_id": identity["baseline"]["build_id"],
            "rtl_set_sha256": identity["baseline"]["rtl_set_sha256"],
            "must_not_run": True,
            "must_not_produce_coverage": True,
        },
        "modified": {
            "mode": "ONLY_DYNAMIC_DUT",
            "build_id": identity["modified"]["build_id"],
            "rtl_set_sha256": identity["modified"]["rtl_set_sha256"],
            "build_root": identity["modified"]["build_root"],
        },
        "analysis_contract": {
            "semantic_source": "AUTO_INFER_FROM_FROZEN_RTL_DIFF_ONLY",
            "ambiguous_change_status": "UNKNOWN",
            "unknown_blocks_signoff": True,
            "not_observable_blocks_signoff": True,
            "occurrence_is_not_correctness": True,
            "feature_requires_semantic_checker": True,
            "checker_requires_attempt": True,
            "zero_attempt_status": "VACUOUS",
            "critical_feature_requires_internal_and_external_checker": True,
            "generated_tests_may_run_modified_only": True,
        },
        "required_output_schema": DELTA_SPEC_SCHEMA,
        "coverage_mapping_hunks": points,
        "impact": impact,
    }


def export_agent_context(snapshot_dir: Path, output_path: Path) -> dict[str, Any]:
    context = build_agent_context(snapshot_dir)
    write_json(output_path, context)
    return context


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "unknown"


def split_agent_context(
    snapshot_dir: Path,
    output_dir: Path,
    *,
    max_hunks: int = 200,
    max_metadata_bytes: int = 256 * 1024,
) -> dict[str, Any]:
    if max_hunks <= 0 or max_metadata_bytes <= 0:
        raise ValueError("chunk limits must be positive")
    context = build_agent_context(snapshot_dir)
    identity = read_json(snapshot_dir / "build_identity.json")
    output_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir = output_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for point in context["coverage_mapping_hunks"]:
        module = str(point.get("modules", ["unknown"])[0] or "unknown")
        compact = {
            "point_id": point["point_id"],
            "path": point["path"],
            "module": module,
            "change_kind": point["change_kind"],
            "baseline_lines": point.get("baseline_lines"),
            "modified_lines": point.get("modified_lines"),
            "source_mappings": point["source_mappings"],
        }
        grouped.setdefault(module, []).append(compact)

    chunk_records: list[dict[str, Any]] = []
    sequence = 0
    for module in sorted(grouped):
        points = sorted(
            grouped[module],
            key=lambda item: (
                item["path"],
                (item.get("modified_lines") or item.get("baseline_lines") or {}).get("start", 0),
                item["point_id"],
            ),
        )
        current: list[dict[str, Any]] = []
        current_size = 0
        module_chunks: list[list[dict[str, Any]]] = []
        for point in points:
            point_size = len(json.dumps(point, ensure_ascii=True, separators=(",", ":")))
            if current and (len(current) >= max_hunks or current_size + point_size > max_metadata_bytes):
                module_chunks.append(current)
                current = []
                current_size = 0
            current.append(point)
            current_size += point_size
        if current:
            module_chunks.append(current)

        for module_index, chunk_points in enumerate(module_chunks, 1):
            sequence += 1
            chunk_name = f"{sequence:04d}_{_safe_name(module)}_{module_index:03d}.json"
            chunk_path = chunks_dir / chunk_name
            payload = {
                "schema": "frontend-delta-agent-chunk/v1",
                "pair_id": context["pair_id"],
                "delta_sha256": context["delta_sha256"],
                "chunk_id": chunk_name.removesuffix(".json"),
                "module": module,
                "baseline_mode": "STATIC_ONLY",
                "modified_mode": "ONLY_DYNAMIC_DUT",
                "baseline_rtl_root": str(Path(identity["baseline"]["build_root"]) / "rtl"),
                "modified_rtl_root": str(Path(identity["modified"]["build_root"]) / "rtl"),
                "analysis_contract": context["analysis_contract"],
                "hunks": chunk_points,
                "output_contract": {
                    "each_hunk_exactly_once": True,
                    "ambiguous_hunk": "unresolved_delta_point_ids",
                    "occurrence_requires_semantic_checker": True,
                    "baseline_must_not_run": True,
                },
            }
            write_json(chunk_path, payload)
            chunk_records.append(
                {
                    "chunk_id": payload["chunk_id"],
                    "module": module,
                    "path": str(chunk_path.relative_to(output_dir)),
                    "sha256": file_sha256(chunk_path),
                    "hunk_count": len(chunk_points),
                    "point_ids": [item["point_id"] for item in chunk_points],
                }
            )

    index = {
        "schema": "frontend-delta-agent-chunk-index/v1",
        "created_at": utc_now(),
        "pair_id": context["pair_id"],
        "delta_sha256": context["delta_sha256"],
        "chunk_count": len(chunk_records),
        "hunk_count": sum(item["hunk_count"] for item in chunk_records),
        "chunks": chunk_records,
    }
    write_json(output_dir / "chunk_index.json", index)
    return index


def validate_delta_spec(
    snapshot_dir: Path,
    spec_path: Path,
    *,
    recompute: bool = True,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir, recompute=recompute)
    delta = read_json(snapshot_dir / "rtl_delta.json")
    spec = read_json(spec_path)
    errors: list[str] = []
    if spec.get("schema") != DELTA_SPEC_SCHEMA:
        errors.append("schema")
    if spec.get("pair_id") != delta["pair_id"]:
        errors.append("pair_id")
    if spec.get("delta_sha256") != delta["delta_sha256"]:
        errors.append("delta_sha256")

    expected_points = {
        item["point_id"]
        for item in delta["delta_points"]
        if item["eligible_for_coverage_mapping"]
    }
    assigned: list[str] = []
    feature_ids: set[str] = set()
    for group in spec.get("feature_groups", []):
        for feature in group.get("features", []):
            feature_id = str(feature.get("fc_id", ""))
            if not feature_id or feature_id in feature_ids:
                errors.append(f"invalid-or-duplicate-feature:{feature_id}")
            feature_ids.add(feature_id)
            if not feature.get("occurrence"):
                errors.append(f"missing-occurrence:{feature_id}")
            if not feature.get("semantic_checkers"):
                errors.append(f"missing-semantic-checker:{feature_id}")
            assigned.extend(str(value) for value in feature.get("delta_point_ids", []))
    unresolved = [str(value) for value in spec.get("unresolved_delta_point_ids", [])]
    observed = assigned + unresolved
    duplicate_points = sorted(point for point, count in Counter(observed).items() if count > 1)
    if duplicate_points:
        errors.append(f"duplicate-point-assignments:{','.join(duplicate_points[:10])}")
    missing = sorted(expected_points - set(observed))
    unexpected = sorted(set(observed) - expected_points)
    if missing:
        errors.append(f"unassigned-points:{len(missing)}")
    if unexpected:
        errors.append(f"unexpected-points:{len(unexpected)}")
    for invariant in spec.get("invariants", []):
        assertion_id = str(invariant.get("assertion_id", ""))
        if not assertion_id:
            errors.append("invariant-missing-assertion-id")
        if not invariant.get("attempt_condition"):
            errors.append(f"invariant-missing-attempt-condition:{assertion_id}")
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "pair_id": delta["pair_id"],
        "expected_point_count": len(expected_points),
        "assigned_point_count": len(set(assigned)),
        "unresolved_point_count": len(set(unresolved)),
        "errors": errors,
    }


def validate_partial_spec(
    snapshot_dir: Path,
    chunk_path: Path,
    spec_path: Path,
    *,
    recompute: bool = True,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir, recompute=recompute)
    chunk = read_json(chunk_path)
    spec = read_json(spec_path)
    return _validate_partial_payload(chunk, spec)


def _validate_partial_payload(chunk: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    for key in ("pair_id", "delta_sha256", "chunk_id"):
        if spec.get(key) != chunk.get(key):
            errors.append(key)
    if spec.get("schema") != PARTIAL_SPEC_SCHEMA:
        errors.append("schema")

    expected = {str(item["point_id"]) for item in chunk.get("hunks", [])}
    assigned: list[str] = []
    feature_ids: set[str] = set()
    checker_ids: set[str] = set()
    for group in spec.get("feature_groups", []):
        for feature in group.get("features", []):
            feature_id = str(feature.get("fc_id", ""))
            if not feature_id or feature_id in feature_ids:
                errors.append(f"invalid-or-duplicate-feature:{feature_id}")
            feature_ids.add(feature_id)
            if not feature.get("occurrence"):
                errors.append(f"missing-occurrence:{feature_id}")
            checkers = feature.get("semantic_checkers", [])
            if not checkers:
                errors.append(f"missing-semantic-checker:{feature_id}")
            layers: set[str] = set()
            for checker in checkers:
                checker_id = str(checker.get("checker_id", ""))
                if not checker_id or checker_id in checker_ids:
                    errors.append(f"invalid-or-duplicate-checker:{checker_id}")
                checker_ids.add(checker_id)
                layers.add(str(checker.get("layer", "")))
                if not checker.get("attempt_condition"):
                    errors.append(f"checker-missing-attempt-condition:{checker_id}")
                if not checker.get("pass_condition"):
                    errors.append(f"checker-missing-pass-condition:{checker_id}")
            if feature.get("critical", True):
                required_layers = {"INTERNAL_PROTOCOL", "EXTERNAL_BEHAVIOR"}
                if not required_layers.issubset(layers) and feature.get("observability") not in {
                    "NOT_OBSERVABLE",
                    "UNKNOWN",
                }:
                    errors.append(f"critical-feature-missing-checker-layer:{feature_id}")
            assigned.extend(str(value) for value in feature.get("delta_point_ids", []))

    unresolved = [str(value) for value in spec.get("unresolved_delta_point_ids", [])]
    observed = assigned + unresolved
    duplicate_points = sorted(point for point, count in Counter(observed).items() if count > 1)
    missing = sorted(expected - set(observed))
    unexpected = sorted(set(observed) - expected)
    if duplicate_points:
        errors.append(f"duplicate-point-assignments:{','.join(duplicate_points[:10])}")
    if missing:
        errors.append(f"unassigned-points:{len(missing)}")
    if unexpected:
        errors.append(f"unexpected-points:{len(unexpected)}")
    for invariant in spec.get("invariants", []):
        assertion_id = str(invariant.get("assertion_id", ""))
        if not assertion_id:
            errors.append("invariant-missing-assertion-id")
        if not invariant.get("attempt_condition"):
            errors.append(f"invariant-missing-attempt-condition:{assertion_id}")
        if not invariant.get("property"):
            errors.append(f"invariant-missing-property:{assertion_id}")
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "chunk_id": chunk.get("chunk_id"),
        "expected_point_count": len(expected),
        "assigned_point_count": len(set(assigned)),
        "unresolved_point_count": len(set(unresolved)),
        "feature_count": len(feature_ids),
        "checker_count": len(checker_ids),
        "errors": errors,
    }


def merge_partial_specs(
    snapshot_dir: Path,
    partial_paths: list[Path],
    output_path: Path,
    *,
    chunk_index_path: Path | None = None,
) -> dict[str, Any]:
    """Merge validated UCAgent chunk outputs into one deterministic delta spec."""
    require_approved_snapshot(snapshot_dir)
    if not partial_paths:
        raise DeltaSpecError("no partial specs supplied")

    index_path = (
        chunk_index_path.expanduser().resolve()
        if chunk_index_path is not None
        else snapshot_dir / "agent_chunks" / "chunk_index.json"
    )
    index = read_json(index_path)
    chunk_records = {str(item["chunk_id"]): item for item in index.get("chunks", [])}
    if not chunk_records:
        raise DeltaSpecError(f"chunk index has no chunks: {index_path}")

    errors: list[str] = []
    seen_chunks: set[str] = set()
    feature_groups: list[dict[str, Any]] = []
    invariants: list[dict[str, Any]] = []
    unresolved: list[str] = []
    assigned_points: list[str] = []

    for partial_path in sorted({Path(path).expanduser().resolve() for path in partial_paths}):
        try:
            spec = read_json(partial_path)
        except (OSError, ValueError) as exc:
            errors.append(f"read-partial:{partial_path}:{exc}")
            continue
        chunk_id = str(spec.get("chunk_id", ""))
        if chunk_id not in chunk_records:
            errors.append(f"unknown-chunk:{chunk_id or '<missing>'}:{partial_path}")
            continue
        if chunk_id in seen_chunks:
            errors.append(f"duplicate-chunk:{chunk_id}")
            continue
        seen_chunks.add(chunk_id)
        chunk_path = index_path.parent / str(chunk_records[chunk_id]["path"])
        if not chunk_path.is_file():
            errors.append(f"missing-chunk-file:{chunk_id}:{chunk_path}")
            continue
        chunk = read_json(chunk_path)
        result = _validate_partial_payload(chunk, spec)
        if result["status"] != "PASS":
            errors.extend(f"{chunk_id}:{item}" for item in result["errors"])
            continue
        feature_groups.extend(spec.get("feature_groups", []))
        invariants.extend(spec.get("invariants", []))
        unresolved.extend(str(item) for item in spec.get("unresolved_delta_point_ids", []))
        for group in spec.get("feature_groups", []):
            for feature in group.get("features", []):
                assigned_points.extend(str(item) for item in feature.get("delta_point_ids", []))

    missing_chunks = sorted(set(chunk_records) - seen_chunks)
    if missing_chunks:
        errors.append(f"missing-chunks:{len(missing_chunks)}:{','.join(missing_chunks[:10])}")
    duplicate_points = sorted(
        point for point, count in Counter(assigned_points + unresolved).items() if count > 1
    )
    if duplicate_points:
        errors.append(f"duplicate-point-assignments:{','.join(duplicate_points[:10])}")
    if errors:
        raise DeltaSpecError("; ".join(errors))

    delta = read_json(snapshot_dir / "rtl_delta.json")
    merged = {
        "schema": DELTA_SPEC_SCHEMA,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "feature_groups": feature_groups,
        "invariants": invariants,
        "unresolved_delta_point_ids": sorted(set(unresolved)),
    }
    output_path = output_path.expanduser().resolve()
    write_json(output_path, merged)
    result = validate_delta_spec(snapshot_dir, output_path, recompute=False)
    if result["status"] != "PASS":
        raise DeltaSpecError("merged delta spec failed validation: " + "; ".join(result["errors"]))
    return {
        "status": "PASS",
        "output": str(output_path),
        "chunk_count": len(seen_chunks),
        "feature_count": sum(len(group.get("features", [])) for group in feature_groups),
        "invariant_count": len(invariants),
        "unresolved_point_count": len(set(unresolved)),
        "assigned_point_count": len(set(assigned_points)),
    }


def fill_missing_partial_specs(
    snapshot_dir: Path,
    chunk_index_path: Path,
    source_dir: Path | None,
    output_dir: Path,
    *,
    reason: str,
) -> dict[str, Any]:
    """Copy valid partials and mark missing chunks explicitly unresolved.

    This is a recovery path for interrupted UCAgent jobs. It never invents a
    feature or checker: every missing point remains unresolved and the
    provenance is recorded for signoff blocking.
    """
    require_approved_snapshot(snapshot_dir)
    index = read_json(chunk_index_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    source_dir = source_dir.expanduser().resolve() if source_dir else None
    created: list[str] = []
    copied: list[str] = []
    errors: list[str] = []
    for record in index.get("chunks", []):
        chunk_id = str(record["chunk_id"])
        chunk_path = chunk_index_path.parent / str(record["path"])
        source = source_dir / chunk_id / "partial_spec.json" if source_dir else None
        target = output_dir / chunk_id / "partial_spec.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        spec: dict[str, Any] | None = None
        if source and source.is_file():
            try:
                candidate = read_json(source)
                result = _validate_partial_payload(read_json(chunk_path), candidate)
                if result["status"] == "PASS":
                    spec = candidate
                    copied.append(chunk_id)
            except (OSError, ValueError) as exc:
                errors.append(f"{chunk_id}:source:{exc}")
        if spec is None:
            chunk = read_json(chunk_path)
            delta = read_json(snapshot_dir / "rtl_delta.json")
            spec = {
                "schema": PARTIAL_SPEC_SCHEMA,
                "pair_id": delta["pair_id"],
                "delta_sha256": delta["delta_sha256"],
                "chunk_id": chunk_id,
                "feature_groups": [],
                "invariants": [],
                "unresolved_delta_point_ids": [
                    str(item["point_id"]) for item in chunk.get("hunks", [])
                ],
                "analysis_status": "UCAgent_NOT_COMPLETED",
                "analysis_source": "STATIC_FALLBACK_UNRESOLVED",
                "analysis_reason": reason,
            }
            created.append(chunk_id)
        try:
            write_json(target, spec)
            result = _validate_partial_payload(read_json(chunk_path), spec)
            if result["status"] != "PASS":
                errors.extend(f"{chunk_id}:{item}" for item in result["errors"])
        except (OSError, ValueError) as exc:
            errors.append(f"{chunk_id}:write:{exc}")

    manifest = {
        "schema": "frontend-delta-partial-recovery/v1",
        "created_at": utc_now(),
        "chunk_index": str(chunk_index_path.resolve()),
        "source_dir": None if source_dir is None else str(source_dir),
        "output_dir": str(output_dir.resolve()),
        "reason": reason,
        "copied_valid_ucagent_chunks": copied,
        "created_unresolved_chunks": created,
        "errors": errors,
        "signoff_blocking": bool(created or errors),
    }
    write_json(output_dir / "recovery_manifest.json", manifest)
    if errors:
        raise DeltaSpecError("partial recovery failed: " + "; ".join(errors))
    return {
        "status": "PASS",
        "copied_valid_ucagent_chunks": len(copied),
        "created_unresolved_chunks": len(created),
        "output_dir": str(output_dir.resolve()),
        "manifest": str((output_dir / "recovery_manifest.json").resolve()),
    }


def reuse_unchanged_partial_specs(
    snapshot_dir: Path,
    previous_snapshot_dir: Path,
    previous_partial_dir: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Reuse only partials whose complete static point set is unchanged.

    A changed modified build never reuses dynamic results. This helper only
    copies semantic descriptions for exact chunk point-set matches; rebased,
    added, removed, split, or merged chunks remain pending UCAgent analysis.
    """
    require_approved_snapshot(snapshot_dir)
    require_approved_snapshot(previous_snapshot_dir)
    current_index = read_json(snapshot_dir / "agent_chunks" / "chunk_index.json")
    previous_index = read_json(previous_snapshot_dir / "agent_chunks" / "chunk_index.json")
    current_delta = read_json(snapshot_dir / "rtl_delta.json")
    previous_by_points: dict[frozenset[str], list[dict[str, Any]]] = {}
    for record in previous_index.get("chunks", []):
        previous_by_points.setdefault(
            frozenset(map(str, record.get("point_ids", []))), []
        ).append(record)

    output_dir.mkdir(parents=True, exist_ok=True)
    reused: list[dict[str, str]] = []
    pending: list[str] = []
    errors: list[str] = []
    for current in current_index.get("chunks", []):
        current_id = str(current["chunk_id"])
        candidates = previous_by_points.get(
            frozenset(map(str, current.get("point_ids", []))), []
        )
        if len(candidates) != 1:
            pending.append(current_id)
            continue
        previous = candidates[0]
        previous_id = str(previous["chunk_id"])
        source = previous_partial_dir / previous_id / "partial_spec.json"
        if not source.is_file():
            pending.append(current_id)
            continue
        try:
            spec = read_json(source)
            spec["pair_id"] = current_delta["pair_id"]
            spec["delta_sha256"] = current_delta["delta_sha256"]
            spec["chunk_id"] = current_id
            chunk_path = snapshot_dir / "agent_chunks" / str(current["path"])
            result = _validate_partial_payload(read_json(chunk_path), spec)
            if result["status"] != "PASS":
                errors.extend(f"{current_id}:{item}" for item in result["errors"])
                pending.append(current_id)
                continue
            target = output_dir / current_id / "partial_spec.json"
            write_json(target, spec)
            reused.append(
                {
                    "current_chunk_id": current_id,
                    "previous_chunk_id": previous_id,
                    "point_set": "EXACT",
                }
            )
        except (OSError, ValueError) as exc:
            errors.append(f"{current_id}:{exc}")
            pending.append(current_id)

    result = {
        "schema": "frontend-delta-semantic-reuse/v1",
        "created_at": utc_now(),
        "current_pair_id": read_json(snapshot_dir / "rtl_delta.json")["pair_id"],
        "previous_pair_id": read_json(previous_snapshot_dir / "rtl_delta.json")["pair_id"],
        "dynamic_results_reusable": False,
        "reused_chunks": reused,
        "pending_chunks": sorted(pending),
        "errors": errors,
    }
    write_json(output_dir / "reuse_manifest.json", result)
    if errors:
        raise DeltaSpecError("semantic reuse encountered errors: " + "; ".join(errors))
    return result
