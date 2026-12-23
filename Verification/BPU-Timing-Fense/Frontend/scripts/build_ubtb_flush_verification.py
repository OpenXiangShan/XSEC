#!/usr/bin/env python3
"""Elaborate the production uBTB with read-only exports and explicit parameters.

The selected frozen source tree receives a temporary test-only harness while
Mill runs. Production sources are never edited. A lock serializes harness use;
the temporary file is removed on success or failure. Cache keys cover Scala,
build definitions, harness and configuration; RTL hashes detect stale outputs.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

FRONTEND = Path(__file__).resolve().parents[1]
HARNESS = FRONTEND.parents[1] / "scala/xiangshan/frontend/bpu/MicroBtbFlushVerification.scala"


def fingerprint(source: Path, fast: bool, carry: bool) -> str:
    digest = hashlib.sha256(HARNESS.read_bytes())
    digest.update(Path(__file__).read_bytes())
    digest.update(json.dumps({"fast": fast, "carry": carry, "flush": True}).encode())
    # Includes main/test sources and local dependency source trees. Ignore Mill
    # output and generated verification harnesses, which are build artifacts.
    for directory, dirs, files in os.walk(source):
        dirs[:] = sorted(d for d in dirs if d not in {"out", ".git", "build", "target"}
                         and not d.startswith("build-"))
        for name in sorted(files):
            path = Path(directory) / name
            if name == HARNESS.name or not name.endswith((".scala", ".mill", ".sc")):
                continue
            digest.update(str(path.relative_to(source)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def build(source: Path, output: Path, *, fast: bool, carry: bool) -> Path:
    source, output = source.resolve(), output.resolve()
    assert (source / "src/main/scala/xiangshan/frontend/bpu/ubtb/MicroBtb.scala").is_file(), source
    assert HARNESS.is_file(), HARNESS
    output.mkdir(parents=True, exist_ok=True)
    lock_id = hashlib.sha256(str(source).encode()).hexdigest()[:16]
    with (Path(tempfile.gettempdir()) / f"ubtb-elaborate-{lock_id}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        identity = fingerprint(source, fast, carry)
        manifest = output / "bpu_function_build.json"
        if manifest.is_file():
            previous = json.loads(manifest.read_text())
            if previous.get("identity") == identity and all(
                (output / name).is_file() and hashlib.sha256((output / name).read_bytes()).hexdigest() == value
                for name, value in previous.get("rtl_sha256", {}).items()
            ) and previous.get("rtl_sha256"):
                return output
        destination = source / "src/test/scala/xiangshan/frontend/bpu" / HARNESS.name
        same = destination.resolve() == HARNESS.resolve()
        if not same and destination.exists():
            raise RuntimeError(f"Refusing to replace existing test harness: {destination}")
        if not same:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(HARNESS.read_bytes())
        command = ["mill", "-i", "xiangshan.test.runMain",
                   "xiangshan.frontend.bpu.MicroBtbFlushVerificationMain",
                   "--config", "DefaultConfig", "--num-cores", "1", "--issue", "E.b",
                   "--target-dir", str(output / "rtl"), "--target", "systemverilog", "--split-verilog", "--fpga-platform",
                   "--firtool-opt", "--disable-all-randomization --strip-debug-info --lowering-options=disallowPortDeclSharing"]
        try:
            env = dict(os.environ, TB_UBTB_ELAB_FAST=str(int(fast)), TB_UBTB_ELAB_CARRY=str(int(carry)))
            with (output / "elaboration.log").open("w") as log:
                subprocess.run(command, cwd=source, env=env, stdout=log,
                               stderr=subprocess.STDOUT, check=True, timeout=900)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"uBTB elaboration failed: {output / 'elaboration.log'}") from exc
        finally:
            if not same:
                destination.unlink()
        hashes = {str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted((output / "rtl").glob("*.sv"))}
        assert (output / "rtl/MicroBtbFlushVerification.sv").is_file()
        manifest.write_text(json.dumps({"source_root": str(source), "identity": identity,
            "parameters": {"UseFastTrain": fast, "EnableTargetFix": carry, "HasBpuFlush": True},
            "rtl_sha256": hashes, "command": command, "production_sources_modified": False,
            "harness_sha256": hashlib.sha256(HARNESS.read_bytes()).hexdigest()}, indent=2) + "\n")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--normal-train", action="store_true")
    parser.add_argument("--carry", action="store_true")
    args = parser.parse_args()
    print(build(args.source, args.output, fast=not args.normal_train, carry=args.carry))
