from __future__ import annotations

import re
from fnmatch import fnmatchcase
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from .agent_context import DeltaSpecError, validate_delta_spec
from .approval import require_approved_snapshot
from .schema import read_json, utc_now, write_json


AUDIT_SCHEMA = "frontend-delta-observability-audit/v1"
EVIDENCE_SCHEMA = "frontend-delta-dynamic-evidence/v1"
RUN_MANIFEST_SCHEMA = "frontend-delta-run-manifest/v1"
RESULT_STATUSES = {"PASS", "FAIL", "VACUOUS", "NOT_RUN", "UNKNOWN"}
FEATURE_STATUSES = {"HIT", "MISS", "NOT_OBSERVABLE", "NOT_RUN", "UNKNOWN"}


def _flatten_signal_paths(value: Any, prefix: tuple[str, ...] = ()) -> Iterable[str]:
    if not isinstance(value, dict):
        return
    if value.get("_") is True and "Pin" in value:
        yield ".".join(prefix)
        return
    for key, child in value.items():
        if key == "_":
            continue
        yield from _flatten_signal_paths(child, prefix + (str(key),))


def _signal_key(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_$]+", "_", value).strip("_")


def _direct_signal_keys(signals_path: Path) -> set[str]:
    if not signals_path.is_file():
        return set()
    payload = read_json(signals_path)
    result: set[str] = set()
    for path in _flatten_signal_paths(payload):
        normalized = _signal_key(path)
        result.add(normalized.lower())
        parts = [part for part in re.split(r"[._]+", path) if part]
        for width in range(1, min(5, len(parts)) + 1):
            result.add(_signal_key("_".join(parts[-width:])).lower())
    return result


def _retained_signal_keys(offset_path: Path) -> set[str]:
    """Read Verilator retained hierarchy names used by GetInternalSignal."""
    if not offset_path.is_file():
        return set()
    result: set[str] = set()
    with offset_path.open(encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            match = re.match(r"\s*-\s+name:\s+(.+?)\s*$", line)
            if match is None:
                continue
            path = match.group(1).strip().strip('"\'')
            normalized = _signal_key(path)
            result.add(normalized.lower())
            parts = [part for part in re.split(r"[._]+", path) if part]
            for width in range(1, min(4, len(parts)) + 1):
                result.add(_signal_key("_".join(parts[-width:])).lower())
    return result


def _matches_signal_key(pattern: str, candidates: set[str]) -> bool:
    normalized = _signal_key(pattern)
    if not normalized:
        return False
    lowered = normalized.lower()
    if lowered in candidates:
        return True
    wildcard = "*" in pattern or "?" in pattern
    return wildcard and any(fnmatchcase(candidate, lowered) for candidate in candidates)


def _signal_audit(
    required_signals: Iterable[Any],
    *,
    direct_keys: set[str],
    rtl_text: str,
) -> list[dict[str, str]]:
    rtl_tokens = {
        token.lower()
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_$]*", rtl_text)
    }
    rows: list[dict[str, str]] = []
    for raw in required_signals:
        signal = str(raw).strip()
        key = _signal_key(signal)
        if _matches_signal_key(signal, direct_keys):
            status = "DIRECT_DUT_PORT"
        elif key.lower() in rtl_tokens or signal.lower() in rtl_tokens:
            status = "RTL_INTERNAL_REQUIRES_BIND"
        else:
            status = "UNRESOLVED"
        rows.append({"signal": signal, "status": status})
    return rows


def _read_feature_rtl(
    feature: dict[str, Any],
    *,
    point_paths: dict[str, str],
    rtl_root: Path,
) -> tuple[list[str], str]:
    paths = sorted(
        {
            point_paths[point_id]
            for point_id in map(str, feature.get("delta_point_ids", []))
            if point_id in point_paths
        }
    )
    texts: list[str] = []
    for relative in paths:
        relative_path = Path(relative)
        if relative_path.parts and relative_path.parts[0] == "rtl":
            relative_path = Path(*relative_path.parts[1:])
        path = rtl_root / relative_path
        if path.is_file():
            texts.append(path.read_text(encoding="utf-8", errors="ignore"))
    return paths, "\n".join(texts)


def _readiness(declared: str, signal_rows: list[dict[str, str]]) -> str:
    if declared == "STATIC_ONLY":
        return "STATICALLY_OBSERVABLE"
    if declared == "NOT_OBSERVABLE":
        return "BLOCKED_NOT_OBSERVABLE"
    if declared == "UNKNOWN":
        return "BLOCKED_UNKNOWN"
    if not signal_rows:
        return "NEEDS_SIGNAL_DEFINITION"
    statuses = {row["status"] for row in signal_rows}
    if "UNRESOLVED" in statuses:
        return "NEEDS_SIGNAL_MAPPING"
    if "RTL_INTERNAL_REQUIRES_BIND" in statuses:
        return "NEEDS_INTERNAL_BIND"
    return "DIRECTLY_OBSERVABLE"


def audit_observability(
    snapshot_dir: Path,
    spec_path: Path,
    output_path: Path,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir)
    validation = validate_delta_spec(snapshot_dir, spec_path, recompute=False)
    if validation["status"] != "PASS":
        raise DeltaSpecError("cannot audit invalid delta spec: " + "; ".join(validation["errors"]))

    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    spec = read_json(spec_path)
    rtl_root = Path(str(identity["modified"]["rtl_root"]))
    signals_path = Path(str(identity["modified"]["build_root"])) / "pylib/Frontend/signals.json"
    offset_path = Path(str(identity["modified"]["build_root"])) / "pylib/Frontend/Frontend_offset.yaml"
    direct_keys = _direct_signal_keys(signals_path) | _retained_signal_keys(offset_path)
    point_paths = {
        str(point["point_id"]): str(point["path"])
        for point in delta.get("delta_points", [])
    }

    features: list[dict[str, Any]] = []
    checkers: list[dict[str, Any]] = []
    for group in spec.get("feature_groups", []):
        for feature in group.get("features", []):
            declared = str(feature.get("observability", "UNKNOWN"))
            rtl_paths, rtl_text = _read_feature_rtl(
                feature,
                point_paths=point_paths,
                rtl_root=rtl_root,
            )
            occurrence = feature.get("occurrence", {})
            occurrence_signals = _signal_audit(
                occurrence.get("signals", []),
                direct_keys=direct_keys,
                rtl_text=rtl_text,
            )
            checker_readiness: list[str] = []
            for checker in feature.get("semantic_checkers", []):
                signal_rows = _signal_audit(
                    checker.get("required_signals", []),
                    direct_keys=direct_keys,
                    rtl_text=rtl_text,
                )
                readiness = _readiness(declared, signal_rows)
                checker_readiness.append(readiness)
                checkers.append(
                    {
                        "checker_id": str(checker.get("checker_id", "")),
                        "fc_id": str(feature.get("fc_id", "")),
                        "layer": str(checker.get("layer", "")),
                        "readiness": readiness,
                        "signals": signal_rows,
                    }
                )
            all_signals = occurrence_signals + [
                signal
                for checker in checkers
                if checker["fc_id"] == str(feature.get("fc_id", ""))
                for signal in checker["signals"]
            ]
            feature_readiness = _readiness(declared, all_signals)
            if checker_readiness and feature_readiness == "DIRECTLY_OBSERVABLE":
                if any(item != "DIRECTLY_OBSERVABLE" for item in checker_readiness):
                    feature_readiness = "NEEDS_CHECKER_INSTRUMENTATION"
            features.append(
                {
                    "fc_id": str(feature.get("fc_id", "")),
                    "declared_observability": declared,
                    "readiness": feature_readiness,
                    "rtl_paths": rtl_paths,
                    "occurrence_signals": occurrence_signals,
                }
            )

    invariants: list[dict[str, Any]] = []
    all_rtl_text = ""
    for path in sorted(rtl_root.glob("*.sv")):
        all_rtl_text += path.read_text(encoding="utf-8", errors="ignore") + "\n"
    for invariant in spec.get("invariants", []):
        signal_rows = _signal_audit(
            invariant.get("required_signals", []),
            direct_keys=direct_keys,
            rtl_text=all_rtl_text,
        )
        invariants.append(
            {
                "assertion_id": str(invariant.get("assertion_id", "")),
                "scope": str(invariant.get("scope", "")),
                "readiness": _readiness("OBSERVABLE", signal_rows),
                "signals": signal_rows,
            }
        )

    readiness_counts = Counter(
        item["readiness"] for item in features + checkers + invariants
    )
    report = {
        "schema": AUDIT_SCHEMA,
        "created_at": utc_now(),
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "status": (
            "PASS"
            if readiness_counts
            and set(readiness_counts).issubset(
                {"DIRECTLY_OBSERVABLE", "STATICALLY_OBSERVABLE"}
            )
            else "ACTION_REQUIRED"
        ),
        "signals_source": str(signals_path),
        "signals_sources": [str(signals_path), str(offset_path)],
        "summary": dict(sorted(readiness_counts.items())),
        "features": features,
        "semantic_checkers": checkers,
        "invariants": invariants,
    }
    write_json(output_path, report)
    return report


def create_evidence_template(
    snapshot_dir: Path,
    spec_path: Path,
    output_path: Path,
    *,
    run_id: str,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir)
    validation = validate_delta_spec(snapshot_dir, spec_path, recompute=False)
    if validation["status"] != "PASS":
        raise DeltaSpecError("cannot create evidence for invalid delta spec")
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    spec = read_json(spec_path)
    features = []
    checkers = []
    for group in spec.get("feature_groups", []):
        for feature in group.get("features", []):
            fc_id = str(feature["fc_id"])
            features.append(
                {
                    "fc_id": fc_id,
                    "status": "NOT_RUN",
                    "occurrence_count": 0,
                    "tests": [],
                    "evidence": [],
                }
            )
            for checker in feature.get("semantic_checkers", []):
                checkers.append(
                    {
                        "checker_id": str(checker["checker_id"]),
                        "fc_id": fc_id,
                        "status": "NOT_RUN",
                        "attempts": 0,
                        "passes": 0,
                        "failures": 0,
                        "tests": [],
                        "evidence": [],
                    }
                )
    invariants = [
        {
            "assertion_id": str(invariant["assertion_id"]),
            "status": "NOT_RUN",
            "attempts": 0,
            "passes": 0,
            "failures": 0,
            "tests": [],
            "evidence": [],
        }
        for invariant in spec.get("invariants", [])
    ]
    payload = {
        "schema": EVIDENCE_SCHEMA,
        "created_at": utc_now(),
        "run_id": run_id,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "baseline_dynamic_run": False,
        "functional_features": features,
        "semantic_checkers": checkers,
        "invariants": invariants,
    }
    write_json(output_path, payload)
    return payload


def _id_set(items: Iterable[dict[str, Any]], key: str) -> tuple[set[str], list[str]]:
    values = [str(item.get(key, "")) for item in items]
    duplicates = sorted(value for value, count in Counter(values).items() if count > 1)
    return set(values), duplicates


def _validate_result_row(row: dict[str, Any], id_key: str) -> list[str]:
    result_id = str(row.get(id_key, ""))
    status = str(row.get("status", ""))
    errors: list[str] = []
    if status not in RESULT_STATUSES:
        return [f"invalid-status:{result_id}:{status}"]
    try:
        attempts = int(row.get("attempts", 0))
        passes = int(row.get("passes", 0))
        failures = int(row.get("failures", 0))
    except (TypeError, ValueError):
        return [f"invalid-count:{result_id}"]
    if min(attempts, passes, failures) < 0 or passes + failures > attempts:
        errors.append(f"inconsistent-counts:{result_id}")
    if status == "PASS" and (attempts == 0 or passes == 0 or failures != 0):
        errors.append(f"invalid-pass:{result_id}")
    if status == "FAIL" and (attempts == 0 or failures == 0):
        errors.append(f"invalid-fail:{result_id}")
    if status == "VACUOUS" and attempts != 0:
        errors.append(f"invalid-vacuous:{result_id}")
    if status == "NOT_RUN" and any((attempts, passes, failures)):
        errors.append(f"invalid-not-run:{result_id}")
    return errors


def validate_dynamic_evidence(
    snapshot_dir: Path,
    spec_path: Path,
    evidence_path: Path,
    *,
    recompute: bool = True,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir, recompute=recompute)
    spec_validation = validate_delta_spec(snapshot_dir, spec_path, recompute=False)
    if spec_validation["status"] != "PASS":
        raise DeltaSpecError("cannot validate evidence against invalid delta spec")
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    spec = read_json(spec_path)
    evidence = read_json(evidence_path)
    errors: list[str] = []
    expected_binding = {
        "schema": EVIDENCE_SCHEMA,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "baseline_dynamic_run": False,
    }
    for key, expected in expected_binding.items():
        if evidence.get(key) != expected:
            errors.append(f"binding:{key}")

    expected_features: set[str] = set()
    expected_checkers: set[str] = set()
    for group in spec.get("feature_groups", []):
        for feature in group.get("features", []):
            expected_features.add(str(feature.get("fc_id", "")))
            expected_checkers.update(
                str(checker.get("checker_id", ""))
                for checker in feature.get("semantic_checkers", [])
            )
    expected_invariants = {
        str(item.get("assertion_id", "")) for item in spec.get("invariants", [])
    }

    features = evidence.get("functional_features", [])
    checkers = evidence.get("semantic_checkers", [])
    invariants = evidence.get("invariants", [])
    actual_features, duplicate_features = _id_set(features, "fc_id")
    actual_checkers, duplicate_checkers = _id_set(checkers, "checker_id")
    actual_invariants, duplicate_invariants = _id_set(invariants, "assertion_id")
    for label, expected, actual, duplicates in (
        ("feature", expected_features, actual_features, duplicate_features),
        ("checker", expected_checkers, actual_checkers, duplicate_checkers),
        ("invariant", expected_invariants, actual_invariants, duplicate_invariants),
    ):
        if duplicates:
            errors.append(f"duplicate-{label}:{','.join(duplicates[:10])}")
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        if missing:
            errors.append(f"missing-{label}:{len(missing)}")
        if unexpected:
            errors.append(f"unexpected-{label}:{len(unexpected)}")

    for row in features:
        fc_id = str(row.get("fc_id", ""))
        status = str(row.get("status", ""))
        if status not in FEATURE_STATUSES:
            errors.append(f"invalid-feature-status:{fc_id}:{status}")
            continue
        try:
            occurrences = int(row.get("occurrence_count", 0))
        except (TypeError, ValueError):
            errors.append(f"invalid-occurrence-count:{fc_id}")
            continue
        if occurrences < 0:
            errors.append(f"invalid-occurrence-count:{fc_id}")
        if status == "HIT" and occurrences == 0:
            errors.append(f"hit-without-occurrence:{fc_id}")
        if status in {"MISS", "NOT_RUN"} and occurrences != 0:
            errors.append(f"nonhit-with-occurrence:{fc_id}")
    for row in checkers:
        errors.extend(_validate_result_row(row, "checker_id"))
    for row in invariants:
        errors.extend(_validate_result_row(row, "assertion_id"))

    return {
        "status": "PASS" if not errors else "BLOCKED",
        "run_id": evidence.get("run_id"),
        "pair_id": delta["pair_id"],
        "feature_count": len(actual_features),
        "checker_count": len(actual_checkers),
        "invariant_count": len(actual_invariants),
        "errors": errors,
    }


def summarize_dynamic_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    def summary(items: Iterable[dict[str, Any]]) -> dict[str, int]:
        return dict(sorted(Counter(str(item.get("status", "UNKNOWN")) for item in items).items()))

    return {
        "run_id": evidence.get("run_id"),
        "functional_features": summary(evidence.get("functional_features", [])),
        "semantic_checkers": summary(evidence.get("semantic_checkers", [])),
        "invariants": summary(evidence.get("invariants", [])),
    }


def record_run_manifest(
    snapshot_dir: Path,
    output_path: Path,
    *,
    run_id: str,
    coverage_dir: Path,
    functional_dir: Path,
    state: str,
    pytest_rc: int | None = None,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir)
    if state not in {"RUNNING", "FINISHED"}:
        raise ValueError(f"invalid run state: {state}")
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    existing = read_json(output_path) if output_path.is_file() else None
    binding = {
        "schema": RUN_MANIFEST_SCHEMA,
        "run_id": run_id,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "modified_rtl_set_sha256": identity["modified"]["rtl_set_sha256"],
        "baseline_dynamic_run": False,
        "coverage_dir": str(coverage_dir.expanduser().resolve()),
        "functional_dir": str(functional_dir.expanduser().resolve()),
    }
    if existing:
        for key, value in binding.items():
            if existing.get(key) != value:
                raise ValueError(f"run manifest binding changed: {key}")
    if state == "FINISHED" and pytest_rc is None:
        raise ValueError("FINISHED run manifest requires pytest_rc")
    payload = {
        **binding,
        "state": state,
        "started_at": existing.get("started_at", utc_now()) if existing else utc_now(),
        "finished_at": utc_now() if state == "FINISHED" else None,
        "pytest_rc": pytest_rc if state == "FINISHED" else None,
    }
    write_json(output_path, payload)
    return payload


def validate_run_manifest(
    snapshot_dir: Path,
    manifest_path: Path,
    coverage_paths: Iterable[Path],
    functional_dir: Path | None,
) -> dict[str, Any]:
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    manifest = read_json(manifest_path)
    errors: list[str] = []
    expected = {
        "schema": RUN_MANIFEST_SCHEMA,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "modified_rtl_set_sha256": identity["modified"]["rtl_set_sha256"],
        "baseline_dynamic_run": False,
        "state": "FINISHED",
        "pytest_rc": 0,
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            errors.append(f"binding:{key}")
    coverage_root = Path(str(manifest.get("coverage_dir", ""))).expanduser().resolve()
    for path in coverage_paths:
        try:
            path.expanduser().resolve().relative_to(coverage_root)
        except ValueError:
            errors.append(f"coverage-outside-run:{path}")
    if functional_dir is not None:
        expected_functional = Path(str(manifest.get("functional_dir", ""))).expanduser().resolve()
        if functional_dir.expanduser().resolve() != expected_functional:
            errors.append("functional-dir-outside-run")
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "run_id": manifest.get("run_id"),
        "errors": errors,
    }
