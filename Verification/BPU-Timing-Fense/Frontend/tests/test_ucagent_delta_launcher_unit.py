from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_ucagent_delta_script_launcher_resolves_package_not_itself() -> None:
    frontend_root = Path(__file__).parents[1]
    launcher = frontend_root / "scripts" / "ucagent_delta.py"

    completed = subprocess.run(
        [sys.executable, str(launcher), "snapshot", "--help"],
        cwd=frontend_root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout
    assert "--baseline-build" in completed.stdout


def test_bpu_refresh_review_launcher_resolves_package_not_ucagent_script() -> None:
    frontend_root = Path(__file__).parents[1]
    launcher = frontend_root / "scripts" / "build_bpu_refresh_test_review.py"

    completed = subprocess.run(
        [sys.executable, str(launcher), "--help"],
        cwd=frontend_root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout
    assert "--output-markdown" in completed.stdout
