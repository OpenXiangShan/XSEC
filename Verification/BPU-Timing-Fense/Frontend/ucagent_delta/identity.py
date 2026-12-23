from __future__ import annotations

import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .normalize import module_names, normalized_sha256, read_text
from .schema import SCHEMA_VERSION, file_sha256, object_sha256, utc_now


RTL_SUFFIXES = {".sv", ".v", ".svh", ".vh"}
ARTIFACT_PATHS = (
    "rtl/filelist.f",
    "rtl/FrontendTop.fir",
    "pylib/Frontend/libUTFrontend.so",
    "pylib/Frontend/signals.json",
    "BUILD_MANIFEST.txt",
)


class IdentityError(RuntimeError):
    pass


def resolve_build_root(path: Path) -> tuple[Path, Path]:
    resolved = path.expanduser().resolve()
    if (resolved / "rtl").is_dir():
        return resolved, resolved / "rtl"
    if resolved.name == "rtl" and resolved.is_dir():
        return resolved.parent, resolved
    raise IdentityError(f"build root has no rtl directory: {resolved}")


def _filelist_sources(rtl_root: Path) -> list[Path]:
    filelist = rtl_root / "filelist.f"
    if not filelist.is_file():
        return []
    sources: list[Path] = []
    for raw_line in filelist.read_text(errors="replace").splitlines():
        line = raw_line.split("//", 1)[0].strip()
        if not line:
            continue
        for entry in shlex.split(line):
            if entry.startswith(("+", "-")):
                continue
            candidate = (rtl_root / entry).resolve()
            try:
                candidate.relative_to(rtl_root)
            except ValueError as exc:
                raise IdentityError(f"filelist entry escapes rtl root: {entry}") from exc
            if candidate.suffix.lower() in RTL_SUFFIXES and candidate.is_file():
                sources.append(candidate)
    return sources


def discover_rtl_sources(rtl_root: Path) -> list[Path]:
    sources = _filelist_sources(rtl_root)
    if not sources:
        sources = [
            path
            for path in rtl_root.rglob("*")
            if path.is_file() and path.suffix.lower() in RTL_SUFFIXES
        ]
    unique = {path.resolve(): path.resolve() for path in sources}
    return sorted(unique.values(), key=lambda path: path.relative_to(rtl_root).as_posix())


def _artifact_record(build_root: Path, relative: str) -> dict[str, Any] | None:
    path = build_root / relative
    if not path.is_file():
        return None
    return {
        "path": relative,
        "size": path.stat().st_size,
        "sha256": file_sha256(path),
    }


def _tool_version(command: str) -> str | None:
    executable = shutil.which(command)
    if not executable:
        return None
    completed = subprocess.run(
        [executable, "--version"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    first_line = completed.stdout.strip().splitlines()
    return first_line[0] if first_line else None


def snapshot_build(path: Path) -> dict[str, Any]:
    build_root, rtl_root = resolve_build_root(path)
    files: list[dict[str, Any]] = []
    module_set: set[str] = set()
    for source in discover_rtl_sources(rtl_root):
        text = read_text(source)
        relative = source.relative_to(build_root).as_posix()
        modules = module_names(text)
        module_set.update(modules)
        files.append(
            {
                "path": relative,
                "size": source.stat().st_size,
                "sha256": file_sha256(source),
                "normalized_sha256": normalized_sha256(text),
                "modules": modules,
            }
        )

    if not files:
        raise IdentityError(f"no RTL sources found under {rtl_root}")

    rtl_set_sha256 = object_sha256(
        [{"path": item["path"], "sha256": item["sha256"]} for item in files]
    )
    normalized_rtl_set_sha256 = object_sha256(
        [
            {"path": item["path"], "sha256": item["normalized_sha256"]}
            for item in files
        ]
    )
    artifacts = [
        record
        for relative in ARTIFACT_PATHS
        if (record := _artifact_record(build_root, relative)) is not None
    ]
    artifact_set_sha256 = object_sha256(
        [{"path": item["path"], "sha256": item["sha256"]} for item in artifacts]
    )
    build_id = object_sha256(
        {
            "rtl_set_sha256": rtl_set_sha256,
            "artifact_set_sha256": artifact_set_sha256,
        }
    )
    return {
        "schema": SCHEMA_VERSION,
        "created_at": utc_now(),
        "build_root": str(build_root),
        "rtl_root": str(rtl_root),
        "build_id": build_id,
        "rtl_set_sha256": rtl_set_sha256,
        "normalized_rtl_set_sha256": normalized_rtl_set_sha256,
        "artifact_set_sha256": artifact_set_sha256,
        "rtl_file_count": len(files),
        "module_count": len(module_set),
        "modules": sorted(module_set),
        "rtl_files": files,
        "artifacts": artifacts,
        "tools": {"verilator": _tool_version("verilator")},
    }


def validate_structure(build: dict[str, Any], *, top_module: str = "Frontend") -> dict[str, Any]:
    rtl_root = Path(str(build["rtl_root"]))
    filelist = rtl_root / "filelist.f"
    verilator = shutil.which("verilator")
    if not verilator:
        raise IdentityError("verilator is required for structural validation")
    if not filelist.is_file():
        raise IdentityError(f"structural validation requires {filelist}")

    with tempfile.TemporaryDirectory(prefix="frontend-delta-verilator-") as temp_dir:
        temp = Path(temp_dir)
        tree_path = temp / "tree.json"
        meta_path = temp / "tree.meta.json"
        command = [
            verilator,
            "--json-only",
            "--json-only-output",
            str(tree_path),
            "--json-only-meta-output",
            str(meta_path),
            "--top-module",
            top_module,
            "--bbox-sys",
            "--bbox-unsup",
            "--Wno-fatal",
            "-f",
            "filelist.f",
        ]
        completed = subprocess.run(
            command,
            cwd=rtl_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if completed.returncode != 0:
            raise IdentityError(
                f"Verilator structural validation failed for {rtl_root}:\n{completed.stdout}"
            )
        if not tree_path.is_file() or not meta_path.is_file():
            raise IdentityError("Verilator succeeded without producing JSON AST output")
        return {
            "status": "PASS",
            "backend": "verilator-json-ast",
            "top_module": top_module,
            "tool": build.get("tools", {}).get("verilator"),
            "tree_size": tree_path.stat().st_size,
            "meta_size": meta_path.stat().st_size,
            "stdout_tail": completed.stdout.strip().splitlines()[-4:],
        }
