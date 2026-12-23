#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
FRONTEND_ROOT = SCRIPT_DIR.parent

# When this file is executed directly, Python places ``scripts/`` before the
# package root.  Its own ``ucagent_delta.py`` then shadows the sibling
# ``ucagent_delta/`` package and makes ``from ucagent_delta.cli`` fail.  Keep
# the public launcher path, but remove only this exact script directory.
sys.path[:] = [
    entry
    for entry in sys.path
    if Path(entry or ".").resolve() != SCRIPT_DIR
]
if str(FRONTEND_ROOT) not in sys.path:
    sys.path.insert(0, str(FRONTEND_ROOT))

from ucagent_delta.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
