from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any

from .schema import file_sha256, object_sha256, read_json, utc_now, write_json


SOURCE_IDENTITY_SCHEMA = "frontend-delta-source-identity/v1"
_COMMIT_RE = re.compile(r"\b[0-9a-f]{40}\b")
_SOURCE_LOCATOR_RE = re.compile(r"@\[(.*?\.scala)\s+\d+:\d+\]")


class SourceIdentityError(RuntimeError):
    pass


def _git(root: Path, *args: str, check: bool = True) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and completed.returncode != 0:
        raise SourceIdentityError(
            f"git {' '.join(args)} failed for {root}: {completed.stderr.strip()}"
        )
    return completed.stdout


def _source_untracked_files(root: Path) -> list[dict[str, Any]]:
    output = _git(
        root,
        "ls-files",
        "--others",
        "--exclude-standard",
        "--",
        "src/main/scala",
        "src/main/resources",
    )
    rows = []
    for relative in sorted(line for line in output.splitlines() if line):
        path = root / relative
        if path.is_file():
            rows.append(
                {
                    "path": relative,
                    "size": path.stat().st_size,
                    "sha256": file_sha256(path),
                }
            )
    return rows


def _nested_repo(root: Path, relative: str) -> dict[str, Any] | None:
    path = root / relative
    if not path.is_dir() or not (path / ".git").exists():
        return None
    status = _git(path, "status", "--porcelain=v1", "--untracked-files=no")
    return {
        "path": relative,
        "head": _git(path, "rev-parse", "HEAD").strip(),
        "tracked_dirty": bool(status.strip()),
        "tracked_status": status.splitlines(),
        "tracked_patch_sha256": hashlib.sha256(
            _git(path, "diff", "--binary", "HEAD", "--", ".").encode()
        ).hexdigest(),
    }


def snapshot_source_tree(root: Path) -> dict[str, Any]:
    root = root.expanduser().resolve()
    if not (root / ".git").exists():
        raise SourceIdentityError(f"source root is not a Git worktree: {root}")
    tracked_status = _git(root, "status", "--porcelain=v1", "--untracked-files=no")
    tracked_patch = _git(root, "diff", "--binary", "HEAD", "--", ".")
    untracked_sources = _source_untracked_files(root)
    nested = [
        item
        for relative in ("XiangShan-BPU",)
        if (item := _nested_repo(root, relative)) is not None
    ]
    patch_identity = {
        "tracked_patch_sha256": hashlib.sha256(tracked_patch.encode()).hexdigest(),
        "untracked_sources": untracked_sources,
        "nested_repositories": nested,
    }
    return {
        "root": str(root),
        "head": _git(root, "rev-parse", "HEAD").strip(),
        "branch": _git(root, "branch", "--show-current").strip() or None,
        "tracked_dirty": bool(tracked_status.strip()),
        "tracked_status": tracked_status.splitlines(),
        "tracked_patch_sha256": patch_identity["tracked_patch_sha256"],
        "untracked_source_files": untracked_sources,
        "nested_repositories": nested,
        "worktree_patch_sha256": object_sha256(patch_identity),
    }


def _dominant_firrtl_source_root(firrtl_path: Path) -> dict[str, Any]:
    counts: dict[str, int] = {}
    if not firrtl_path.is_file():
        return {"path": None, "locator_count": 0, "status": "MISSING_FIRRTL"}
    with firrtl_path.open(encoding="utf-8", errors="ignore") as stream:
        for raw in stream:
            match = _SOURCE_LOCATOR_RE.search(raw)
            if not match or "/src/main/scala/" not in match.group(1):
                continue
            prefix = match.group(1).split("/src/main/scala/", 1)[0]
            if prefix and not prefix.startswith("/"):
                prefix = "/" + prefix
            counts[prefix] = counts.get(prefix, 0) + 1
    if not counts:
        return {"path": None, "locator_count": 0, "status": "NO_SOURCE_LOCATORS"}
    source_root, count = max(counts.items(), key=lambda item: item[1])
    return {
        "path": source_root,
        "locator_count": count,
        "status": "PRESENT",
        "roots": [
            {"path": path, "locator_count": locator_count}
            for path, locator_count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0])
            )
        ],
    }


def _build_declared_commits(build_root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    manifest = build_root / "BUILD_MANIFEST.txt"
    if manifest.is_file():
        for raw in manifest.read_text(errors="ignore").splitlines():
            if ":" not in raw:
                continue
            name, value = raw.split(":", 1)
            match = _COMMIT_RE.search(value)
            if match:
                result[name.strip()] = match.group(0)
    top = build_root / "rtl/FrontendTop.sv"
    if top.is_file():
        first_lines = "\n".join(top.read_text(errors="ignore").splitlines()[:5])
        match = _COMMIT_RE.search(first_lines)
        if match:
            result.setdefault("XiangShan", match.group(0))
    return result


def _side_validation(
    source: dict[str, Any],
    build: dict[str, Any],
    *,
    require_clean: bool,
    allowed_untracked_sources: dict[str, str] | None = None,
) -> dict[str, Any]:
    build_root = Path(str(build["build_root"]))
    locators = _dominant_firrtl_source_root(build_root / "rtl/FrontendTop.fir")
    declared = _build_declared_commits(build_root)
    errors: list[str] = []
    warnings: list[str] = []
    allowed_untracked_sources = allowed_untracked_sources or {}
    actual_untracked_sources = {
        str(item["path"]): str(item["sha256"])
        for item in source.get("untracked_source_files", [])
    }
    verified_overlays: list[dict[str, str]] = []
    source_locator_count = next(
        (
            int(item["locator_count"])
            for item in locators.get("roots", [])
            if item.get("path") == source["root"]
        ),
        0,
    )
    if source_locator_count <= 0:
        errors.append("firrtl-source-root-mismatch")
    expected_head = declared.get("XiangShan")
    if expected_head and expected_head != source["head"]:
        errors.append("xiangshan-commit-mismatch")
    if not expected_head:
        warnings.append("build-does-not-declare-xiangshan-commit")
    if require_clean and source["tracked_dirty"]:
        errors.append("baseline-tracked-worktree-dirty")
    overlay_errors = []
    for path, expected_sha256 in sorted(allowed_untracked_sources.items()):
        actual_sha256 = actual_untracked_sources.get(path)
        if actual_sha256 is None:
            overlay_errors.append(f"missing:{path}")
        elif actual_sha256 != expected_sha256:
            overlay_errors.append(f"sha256-mismatch:{path}")
        else:
            verified_overlays.append(
                {
                    "path": path,
                    "sha256": actual_sha256,
                    "purpose": "VERIFICATION_HARNESS_OVERLAY",
                }
            )
    unexpected_untracked = sorted(
        set(actual_untracked_sources) - set(allowed_untracked_sources)
    )
    if require_clean and (unexpected_untracked or overlay_errors):
        errors.append("baseline-source-untracked-files")
    if require_clean and any(
        item.get("tracked_dirty") for item in source.get("nested_repositories", [])
    ):
        errors.append("baseline-nested-repository-dirty")

    declared_bpu = declared.get("XiangShan-BPU")
    nested_bpu = next(
        (item for item in source.get("nested_repositories", []) if item["path"] == "XiangShan-BPU"),
        None,
    )
    if declared_bpu and (nested_bpu is None or nested_bpu.get("head") != declared_bpu):
        errors.append("xiangshan-bpu-commit-mismatch")
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "require_clean": require_clean,
        "firrtl_source_root": locators
        | {"validated_source_root_locator_count": source_locator_count},
        "build_declared_commits": declared,
        "errors": errors,
        "warnings": warnings,
        "verified_harness_overlays": verified_overlays,
        "unexpected_untracked_sources": unexpected_untracked,
        "harness_overlay_errors": overlay_errors,
    }


def create_source_identity(
    snapshot_dir: Path,
    baseline_source: Path,
    modified_source: Path,
    output_path: Path,
    *,
    baseline_harness_overlays: dict[str, str] | None = None,
) -> dict[str, Any]:
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    baseline = snapshot_source_tree(baseline_source)
    modified = snapshot_source_tree(modified_source)
    baseline_validation = _side_validation(
        baseline,
        identity["baseline"],
        require_clean=True,
        allowed_untracked_sources=baseline_harness_overlays,
    )
    modified_validation = _side_validation(
        modified, identity["modified"], require_clean=False
    )
    errors = [
        f"baseline:{error}" for error in baseline_validation["errors"]
    ] + [f"modified:{error}" for error in modified_validation["errors"]]
    payload = {
        "schema": SOURCE_IDENTITY_SCHEMA,
        "created_at": utc_now(),
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "baseline_build_id": identity["baseline"]["build_id"],
        "modified_build_id": identity["modified"]["build_id"],
        "policy": {
            "baseline": "CLEAN_GIT_COMMIT_PLUS_HASHED_HARNESS_OVERLAY",
            "modified": "COMMIT_PLUS_WORKTREE_PATCH_ALLOWED",
            "frozen_rtl": "REUSE_AND_VERIFY_IDENTITY",
        },
        "baseline": baseline | {"validation": baseline_validation},
        "modified": modified | {"validation": modified_validation},
        "status": "PASS" if not errors else "BLOCKED",
        "errors": errors,
    }
    write_json(output_path, payload)
    return payload
