#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
FRONTEND_ROOT = SCRIPT_DIR.parent
sys.path[:] = [
    entry
    for entry in sys.path
    if Path(entry or ".").resolve() != SCRIPT_DIR
]
if str(FRONTEND_ROOT) not in sys.path:
    sys.path.insert(0, str(FRONTEND_ROOT))

from ucagent_delta.test_review import build_bpu_refresh_test_review


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the reviewed BPU refresh test checklist")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--pytest-log", type=Path, action="append", required=True)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument("--output-markdown", type=Path, required=True)
    args = parser.parse_args()
    payload = build_bpu_refresh_test_review(
        args.catalog,
        args.pytest_log,
        args.scope,
        args.spec,
        args.evidence,
        args.output_json,
        args.output_markdown,
    )
    summary = payload["summary"]
    print(
        "reviewed={} dut_items={} harness_items={} removed_duplicates={}".format(
            summary["reviewed_test_functions"],
            summary["kept_dut_actual_items"],
            summary["kept_harness_actual_items"],
            summary["removed_duplicate_dut_items"],
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
