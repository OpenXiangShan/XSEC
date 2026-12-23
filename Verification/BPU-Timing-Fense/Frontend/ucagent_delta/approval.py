from __future__ import annotations

from pathlib import Path
from typing import Any

from .diff import build_rtl_delta
from .identity import snapshot_build
from .schema import SCHEMA_VERSION, file_sha256, read_json, utc_now, write_json


class ApprovalError(RuntimeError):
    pass


def _snapshot_files(snapshot_dir: Path) -> tuple[Path, Path, Path]:
    return (
        snapshot_dir / "build_identity.json",
        snapshot_dir / "rtl_delta.json",
        snapshot_dir / "diff_approval.json",
    )


def approve_snapshot(snapshot_dir: Path, *, approver: str, note: str = "") -> dict[str, Any]:
    if not approver.strip():
        raise ApprovalError("approver must be non-empty")
    identity_path, delta_path, approval_path = _snapshot_files(snapshot_dir)
    if not identity_path.is_file() or not delta_path.is_file():
        raise ApprovalError(f"incomplete snapshot: {snapshot_dir}")
    identity = read_json(identity_path)
    delta = read_json(delta_path)
    current_baseline = snapshot_build(Path(str(identity["baseline"]["build_root"])))
    current_modified = snapshot_build(Path(str(identity["modified"]["build_root"])))
    if current_baseline["build_id"] != identity["baseline"]["build_id"]:
        raise ApprovalError("baseline build changed after the candidate snapshot was created")
    if current_modified["build_id"] != identity["modified"]["build_id"]:
        raise ApprovalError("modified build changed after the candidate snapshot was created")
    current_delta = build_rtl_delta(current_baseline, current_modified)
    if current_delta["delta_sha256"] != delta["delta_sha256"]:
        raise ApprovalError("RTL delta changed after the candidate snapshot was created")
    preflight_path = snapshot_dir / "preflight.json"
    preflight = read_json(preflight_path) if preflight_path.is_file() else {}
    structural = preflight.get("structural_validation", {})
    if structural and any(item.get("status") != "PASS" for item in structural.values()):
        raise ApprovalError("cannot approve a snapshot with failed structural validation")
    approval = {
        "schema": SCHEMA_VERSION,
        "approved_at": utc_now(),
        "approver": approver.strip(),
        "note": note,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "delta_file_sha256": file_sha256(delta_path),
        "baseline_build_id": identity["baseline"]["build_id"],
        "modified_build_id": identity["modified"]["build_id"],
        "policy": "approval-is-bound-to-exact-build-pair-and-delta",
    }
    if approval_path.exists():
        existing = read_json(approval_path)
        binding_keys = (
            "approver",
            "note",
            "pair_id",
            "delta_sha256",
            "delta_file_sha256",
            "baseline_build_id",
            "modified_build_id",
        )
        if any(existing.get(key) != approval.get(key) for key in binding_keys):
            raise ApprovalError(f"approval already exists and will not be overwritten: {approval_path}")
        return existing
    write_json(approval_path, approval)
    return approval


def verify_snapshot(snapshot_dir: Path, *, recompute: bool = True) -> dict[str, Any]:
    identity_path, delta_path, approval_path = _snapshot_files(snapshot_dir)
    errors: list[str] = []
    for required in (identity_path, delta_path, approval_path):
        if not required.is_file():
            errors.append(f"missing:{required.name}")
    if errors:
        return {"status": "BLOCKED", "errors": errors}

    identity = read_json(identity_path)
    delta = read_json(delta_path)
    approval = read_json(approval_path)
    expected = {
        "pair_id": delta.get("pair_id"),
        "delta_sha256": delta.get("delta_sha256"),
        "baseline_build_id": identity.get("baseline", {}).get("build_id"),
        "modified_build_id": identity.get("modified", {}).get("build_id"),
    }
    for key, value in expected.items():
        if approval.get(key) != value:
            errors.append(f"approval-mismatch:{key}")
    if approval.get("delta_file_sha256") != file_sha256(delta_path):
        errors.append("approval-mismatch:delta_file_sha256")

    current: dict[str, Any] | None = None
    if recompute and not errors:
        baseline = snapshot_build(Path(str(identity["baseline"]["build_root"])))
        modified = snapshot_build(Path(str(identity["modified"]["build_root"])))
        current = build_rtl_delta(baseline, modified)
        if baseline["build_id"] != identity["baseline"]["build_id"]:
            errors.append("stale:baseline_build_id")
        if modified["build_id"] != identity["modified"]["build_id"]:
            errors.append("stale:modified_build_id")
        if current["delta_sha256"] != delta["delta_sha256"]:
            errors.append("stale:delta_sha256")

    return {
        "status": "PASS" if not errors else "BLOCKED",
        "pair_id": delta.get("pair_id"),
        "approved_by": approval.get("approver"),
        "recomputed": recompute,
        "errors": errors,
    }


def require_approved_snapshot(
    snapshot_dir: Path,
    *,
    recompute: bool = True,
) -> dict[str, Any]:
    result = verify_snapshot(snapshot_dir, recompute=recompute)
    if result["status"] != "PASS":
        raise ApprovalError(f"snapshot is not approved and current: {result['errors']}")
    return result
