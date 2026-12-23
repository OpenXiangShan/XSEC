"""BPU integration DUT with stimulus ports at the two BTB output boundaries.

Only a private copy of Bpu.sv is instrumented. Predictor output connections
are split into native/probe values; the consumer expressions, uRAS, RAS,
controller, mask dispatch and completion reduction remain production RTL.
This tests consumers of BTB predictions, not BTB lookup/training behavior.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, ModuleDut


def bpu_uras_dut(directory: Path) -> ModuleDut:
    rtl = directory / "build/rtl"
    rtl.mkdir(parents=True)
    original = BUILD_ROOT / "rtl/Bpu.sv"
    text = original.read_text()
    probes = {
        "_ubtb_io_prediction_bits_" + field: width
        for field, width in (("taken", 1), ("attribute_rasAction", 2),
                             ("attribute_branchType", 2), ("target_addr", 49),
                             ("cfiPosition", 5))
    }
    probes.update({
        "_abtb_io_prediction_0_" + field: width
        for field, width in (("valid", 1), ("bits_taken", 1),
                             ("bits_attribute_rasAction", 2),
                             ("bits_attribute_branchType", 2),
                             ("bits_target_addr", 49), ("bits_cfiPosition", 5))
    })
    probes["_abtb_io_predCtrl_jumpValidVec_0"] = 1
    declarations = ["input probe_enable"]
    for signal, width in probes.items():
        pin = "probe" + signal
        declarations.append(f"input [{width - 1}:0] {pin}")
        # Each selected wire must have one declaration and one child output
        # driver. Fail closed on an unfamiliar generated layout.
        declaration = re.compile(r"^(\s*wire\s+(?:\[\d+:\d+\]\s+)?)(" + re.escape(signal) + r");", re.M)
        text, count = declaration.subn(
            lambda m: f"{m[1]}{signal}_native;\n{m[1]}{signal} = probe_enable ? {pin} : {signal}_native;", text)
        assert count == 1, (signal, "declaration", count)
        driver = re.compile(r"(\.io_\w+\s*\(\s*)" + re.escape(signal) + r"(\s*\))")
        text, count = driver.subn(lambda m: m[1] + signal + "_native" + m[2], text)
        assert count == 1, (signal, "output driver", count)
    text, count = re.subn(r"\bmodule Bpu\(\s*", lambda _: "module Bpu(\n" + ",\n".join(declarations) + ",\n", text, count=1)
    assert count == 1
    (rtl / "Bpu.sv").write_text(text)
    for path in (BUILD_ROOT / "rtl").iterdir():
        if path.name != "Bpu.sv" and path.is_file():
            (rtl / path.name).symlink_to(path.resolve())
    observations = {
        "observe_" + name: (width, path)
        for name, width, path in (
            ("state", 2, "fc.flushState"), ("mask", 10, "_fc_io_activeFlushMask"),
            ("contextFlush", 1, "_fc_io_contextFlush"),
            ("bpuFlushing", 1, "_fc_io_bpuFlushing"),
            ("allDone", 1, "fc.io_resetDone"),
            ("urasDone", 1, "_uras_io_resetDone"),
            ("rasDone", 1, "_ras_io_resetDone"),
            ("urasFlush", 1, "uras.io_contextFlush"),
            ("rasFlush", 1, "ras.io_contextFlush"),
            ("urasWindow", 1, "uras.io_bpuFlushing"),
            ("rasWindow", 1, "ras.io_bpuFlushing"),
            ("urasFull", 49, "uras.io_fullRetAddr_addr"),
            ("effectiveFull", 49, "uras.fullRetAddr_addr"),
            ("rasTop", 49, "_ras_io_topRetAddr_addr"),
            ("urasValid", 1, "_uras_io_specOut_isCanUse"),
            ("urasTarget", 49, "_uras_io_specOut_retTarget_addr"),
            ("internalValid", 1, "uras.isCanUse"),
            ("internalTarget", 49, "uras.topRetAddr_addr"),
            ("predictionTarget", 49, "s1_prediction_target_addr"),
            ("predictionAction", 2, "s1_prediction_attribute_rasAction"),
            ("s1Fire", 1, "s1_fire"), ("override", 1, "s3_override"),
            ("sramReady", 1, "sramResetDone"),
        )
    }
    for name in ("s2_hasPush", "s2_hasPop", "s3_hasPush", "s3_hasPop",
                 "s2_retAddr_addr", "s3_retAddr_addr", "redirectDelay1"):
        observations["observe_" + name] = (49 if name.endswith("_addr") else 1, "uras." + name)
    provenance = {
        "method": "production BPU RTL with BTB output stimulus ports",
        "original": str(original.resolve()),
        "original_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
        "instrumented_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "boundaries": probes,
        "rtl_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted(rtl.glob("*.sv"))},
        "limit": "BTB lookup/training is outside this consumer integration test",
    }
    (directory / "instrumentation.json").write_text(json.dumps(provenance, indent=2) + "\n")
    # Bind this derived build before ModuleDut records its interface and first run.
    # The parent hashes and exact instrumentation remain independently auditable.
    parent_receipt = next((BUILD_ROOT / name for name in ('bpu_function_build.json', 'build-info.json')
                           if (BUILD_ROOT / name).is_file()), None)
    assert parent_receipt is not None, 'selected RTL build has no provenance receipt'
    receipt = json.loads(parent_receipt.read_text())
    if parent_receipt.name == 'build-info.json':
        assert receipt.get('status') == 'success'
        assert receipt.get('config') in ('BPUFlushConfig', 'BPUFlushDefaultOnConfig')
    else:
        assert receipt.get('parameters', {}).get('HasBpuFlush') is True
    manifest = {
        "source_root": str(SOURCE_ROOT),
        "parent_build": str(BUILD_ROOT),
        "parent_manifest_path": str(parent_receipt),
        "parent_manifest_sha256": hashlib.sha256(parent_receipt.read_bytes()).hexdigest(),
        "parameters": {"HasBpuFlush": True},
        "derivation": provenance,
        "production_sources_modified": False,
    }
    (rtl.parent / "bpu_function_build.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return ModuleDut("Bpu", directory, observations, build_root=rtl.parent)
