"""Validation helpers for the frozen Frontend DUT source dependencies."""

from __future__ import annotations

import configparser
import subprocess
from pathlib import Path


ROCKET_CHIP_FORK_URL = "git@github.com:liuquanchen/rocket-chip.git"
ROCKET_CHIP_COMMIT = "a2df1a42399cfe2b343eeb5293796268dc2bc211"


class BuildProvenanceError(RuntimeError):
    """The source tree cannot be used for the approved Frontend DUT build."""


def _rocket_chip_url(source_root: Path) -> str:
    modules = source_root / ".gitmodules"
    if not modules.is_file():
        raise BuildProvenanceError(f"missing .gitmodules: {modules}")
    parser = configparser.ConfigParser()
    parser.read(modules, encoding="utf-8")
    section = 'submodule "rocket-chip"'
    if not parser.has_section(section):
        raise BuildProvenanceError(".gitmodules has no rocket-chip section")
    if parser.get(section, "path", fallback="") != "rocket-chip":
        raise BuildProvenanceError("rocket-chip submodule path is not rocket-chip")
    return parser.get(section, "url", fallback="")


def _git_head(repository: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode:
        detail = completed.stderr.strip() or "git rev-parse failed"
        raise BuildProvenanceError(f"cannot read rocket-chip HEAD: {detail}")
    return completed.stdout.strip()


def validate_rocket_chip_provenance(source_root: str | Path) -> dict[str, str]:
    """Require the stable FENCE.TIME-compatible rocket-chip fork and revision."""

    root = Path(source_root).expanduser().resolve()
    url = _rocket_chip_url(root)
    if url != ROCKET_CHIP_FORK_URL:
        raise BuildProvenanceError(
            "rocket-chip URL mismatch: "
            f"expected {ROCKET_CHIP_FORK_URL}, got {url or '<missing>'}"
        )
    head = _git_head(root / "rocket-chip")
    if head != ROCKET_CHIP_COMMIT:
        raise BuildProvenanceError(
            "rocket-chip HEAD mismatch: "
            f"expected {ROCKET_CHIP_COMMIT}, got {head or '<missing>'}"
        )
    return {
        "source_root": str(root),
        "rocket_chip_url": url,
        "rocket_chip_head": head,
    }
