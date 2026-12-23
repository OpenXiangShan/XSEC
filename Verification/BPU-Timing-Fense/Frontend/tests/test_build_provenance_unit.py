from __future__ import annotations

from pathlib import Path

import pytest

from env import build_provenance


def _write_modules(root: Path, url: str) -> None:
    (root / ".gitmodules").write_text(
        '[submodule "rocket-chip"]\n'
        "\tpath = rocket-chip\n"
        f"\turl = {url}\n",
        encoding="utf-8",
    )


def test_rocket_chip_provenance_accepts_approved_fork_and_exact_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_modules(tmp_path, build_provenance.ROCKET_CHIP_FORK_URL)
    monkeypatch.setattr(
        build_provenance,
        "_git_head",
        lambda _repository: build_provenance.ROCKET_CHIP_COMMIT,
    )

    result = build_provenance.validate_rocket_chip_provenance(tmp_path)

    assert result["rocket_chip_url"] == build_provenance.ROCKET_CHIP_FORK_URL
    assert result["rocket_chip_head"] == build_provenance.ROCKET_CHIP_COMMIT


def test_rocket_chip_provenance_rejects_unapproved_url(tmp_path: Path) -> None:
    _write_modules(tmp_path, "https://github.com/OpenXiangShan/rocket-chip.git")

    with pytest.raises(build_provenance.BuildProvenanceError, match="URL mismatch"):
        build_provenance.validate_rocket_chip_provenance(tmp_path)


def test_rocket_chip_provenance_rejects_newer_fork_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_modules(tmp_path, build_provenance.ROCKET_CHIP_FORK_URL)
    monkeypatch.setattr(build_provenance, "_git_head", lambda _repository: "f" * 40)

    with pytest.raises(build_provenance.BuildProvenanceError, match="HEAD mismatch"):
        build_provenance.validate_rocket_chip_provenance(tmp_path)
