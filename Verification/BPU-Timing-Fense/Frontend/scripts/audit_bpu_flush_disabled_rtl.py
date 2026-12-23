#!/usr/bin/env python3
"""Audit that HasBpuFlush=false RTL has no refresh-only structures."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


PATTERNS = {
    "flush_controller": re.compile(r"BpuFlushCtrl|flushState|activeFlushMask"),
    "context_flush_port": re.compile(r"io_contextFlush"),
    "bpu_flushing_port": re.compile(r"io_bpuFlushing"),
    "refresh_csr": re.compile(r"BPU_FLUSH_EN|UBTB_FLUSH_ENABLE|ABTB_FLUSH_ENABLE|MBTB_FLUSH_ENABLE"),
    "refresh_write_buffer": re.compile(r"contextFlush.*(?:write|flush)|(?:write|flush).*contextFlush"),
}

# Generated RTL need not retain the Scala CSR constant names or a particular
# WriteBuffer expression.  These three ports/instances are the stable proof
# that the enabled elaboration actually contains the refresh feature.
ENABLED_PATTERNS = {
    name: PATTERNS[name]
    for name in ("flush_controller", "context_flush_port", "bpu_flushing_port")
}


def _rtl_digest(rtl_dir: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(rtl_dir.glob("*.sv")):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _count_pattern(rtl_dir: Path, pattern: re.Pattern[str]) -> int:
    return sum(
        len(pattern.findall(path.read_text(encoding="utf-8", errors="ignore")))
        for path in rtl_dir.glob("*.sv")
    )


def audit(rtl_dir: Path, baseline_rtl_dir: Path | None = None) -> dict[str, object]:
    files = sorted(rtl_dir.glob("*.sv"))
    text = "\n".join(path.read_text(encoding="utf-8", errors="ignore") for path in files)
    checks = []
    for name, pattern in PATTERNS.items():
        matches = []
        for path in files:
            for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if pattern.search(line):
                    matches.append({"path": str(path), "line": line_no, "text": line.strip()})
        checks.append({"name": name, "status": "PASS" if not matches else "FAIL", "matches": matches[:40], "match_count": len(matches)})
    if baseline_rtl_dir is not None:
        extra_reset = re.compile(r"extra_reset|extraReset")
        disabled_count = _count_pattern(rtl_dir, extra_reset)
        baseline_count = _count_pattern(baseline_rtl_dir, extra_reset)
        checks.append(
            {
                "name": "no_incremental_extra_sram_reset",
                "status": "PASS" if disabled_count <= baseline_count else "FAIL",
                "disabled_count": disabled_count,
                "baseline_count": baseline_count,
                "match_count": max(0, disabled_count - baseline_count),
                "matches": [],
            }
        )
    return {
        "schema": "bpu-flush-disabled-rtl-audit/v1",
        "rtl_dir": str(rtl_dir.resolve()),
        "baseline_rtl_dir": None if baseline_rtl_dir is None else str(baseline_rtl_dir.resolve()),
        "file_count": len(files),
        "checks": checks,
        "status": "PASS" if all(item["status"] == "PASS" for item in checks) else "BLOCKED",
        "note": "This is a structural audit only; it does not run the disabled configuration.",
    }


def audit_dual_configuration(
    enabled_rtl_dir: Path,
    disabled_rtl_dir: Path,
    baseline_rtl_dir: Path | None = None,
) -> dict[str, object]:
    """Prove both elaborations, rather than treating a baseline as a build.

    The disabled artifact must be an independently elaborated
    ``HasBpuFlush=false`` RTL directory.  The enabled artifact is checked for
    the refresh structures that the disabled audit is expected to eliminate.
    """
    enabled_files = sorted(enabled_rtl_dir.glob("*.sv"))
    enabled_checks = []
    for name, pattern in ENABLED_PATTERNS.items():
        match_count = sum(
            len(pattern.findall(path.read_text(encoding="utf-8", errors="ignore")))
            for path in enabled_files
        )
        enabled_checks.append(
            {
                "name": name,
                "status": "PASS" if match_count > 0 else "FAIL",
                "match_count": match_count,
            }
        )
    enabled_digest = _rtl_digest(enabled_rtl_dir)
    disabled_digest = _rtl_digest(disabled_rtl_dir)
    distinct = {
        "name": "independent_enabled_disabled_elaboration",
        "status": (
            "PASS"
            if enabled_rtl_dir.resolve() != disabled_rtl_dir.resolve()
            and enabled_digest != disabled_digest
            else "FAIL"
        ),
        "enabled_sha256": enabled_digest,
        "disabled_sha256": disabled_digest,
    }
    disabled = audit(disabled_rtl_dir, baseline_rtl_dir)
    status = "PASS" if (
        all(check["status"] == "PASS" for check in enabled_checks)
        and distinct["status"] == "PASS"
        and disabled["status"] == "PASS"
    ) else "BLOCKED"
    return {
        "schema": "bpu-flush-dual-configuration-rtl-audit/v2",
        "enabled": {
            "rtl_dir": str(enabled_rtl_dir.resolve()),
            "file_count": len(enabled_files),
            "checks": enabled_checks,
            "sha256": enabled_digest,
        },
        "disabled": disabled,
        "checks": [distinct],
        "status": status,
        "note": (
            "Structural dual-elaboration audit only; dynamic disabled-mode "
            "behavior is outside this static checker."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rtl-dir", type=Path)
    parser.add_argument("--enabled-rtl-dir", type=Path)
    parser.add_argument("--disabled-rtl-dir", type=Path)
    parser.add_argument("--baseline-rtl-dir", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.enabled_rtl_dir is not None or args.disabled_rtl_dir is not None:
        if args.enabled_rtl_dir is None or args.disabled_rtl_dir is None:
            parser.error("--enabled-rtl-dir and --disabled-rtl-dir must be supplied together")
        result = audit_dual_configuration(
            args.enabled_rtl_dir, args.disabled_rtl_dir, args.baseline_rtl_dir
        )
    elif args.rtl_dir is not None:
        result = audit(args.rtl_dir, args.baseline_rtl_dir)
    else:
        parser.error("--rtl-dir or the enabled/disabled RTL pair is required")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "output": str(args.output), "checks": result["checks"]}, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
