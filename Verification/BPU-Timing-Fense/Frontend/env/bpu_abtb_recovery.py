"""ABTB-21 real post-flush writes, PLRU updates and executed consistency checks.

The selected production RTL removed Chisel assertions. An isolated verification
copy restores the original condition/expression without changing functional RTL.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, instance_modules


ASSERTION_MONITOR = '''
  // Verification-only restoration of AheadBtbReplacer.scala's original check.
  reg [31:0] verification_abtb21_assert_checks;
  always @(posedge clock) begin
    if (reset)
      verification_abtb21_assert_checks <= 32'd0;
    else if (io_writeValid) begin
      verification_abtb21_assert_checks <= verification_abtb21_assert_checks + 32'd1;
      assert (replacerDiff)
        else $fatal(1, "writeReplacerGen's replaceWay doesn't match replacer!");
    end
  end
'''


def prepare_assertion_build(directory: Path):
    """Only add the missing original assertion/counter in a local RTL copy."""
    from .bpu_source_contracts import bpu_source, bpu_source_path
    source = bpu_source("abtb/AheadBtbReplacer.scala")
    assert re.search(r"when\(io\.writeValid\)\s*\{\s*assert\(\s*replacerDiff\s*,", source)
    assert "val replacerDiff = genReplaceWay === replacerWay" in source
    assert re.search(r"when\(contextFlush\)\s*\{\s*replacer.access\(flushSets, flushTouches\)\s*\}\.elsewhen\(readWriteConflict\)", source)
    state_source = bpu_source("replacer/ReplacerState.scala")
    clear = state_source.index("when(contextFlush) { states.foreach(_ := 0.U) }")
    assert state_source.index("io.write.foreach") < clear
    assert not re.search(r"states\([^)]*\)\s*:=", state_source[clear:])
    name, = instance_modules("AheadBtb", r"replacers_[0-3]")
    original = BUILD_ROOT / "rtl" / f"{name}.sv"
    text = original.read_text()
    assert "wire             replacerDiff = genReplaceWay == replacerWay;" in text
    assert text.count("endmodule") == 1 and "verification_abtb21_assert_checks" not in text
    # This artifact has no executable assertion. Do not claim --assert alone
    # resurrects a check which was removed before Verilator saw the module.
    native = bool(re.search(r"\bassert\s*\(|\$fatal|\$error", text))
    assert not native, "native RTL assertions now present: review restoration rather than duplicate them"
    build = directory / "assertion_build"
    rtl = build / "rtl"
    rtl.mkdir(parents=True, exist_ok=True)
    for path in (BUILD_ROOT / "rtl").glob("*.sv"):
        target = rtl / path.name
        if path == original:
            assert not target.is_symlink(), "refuse to write through production RTL symlink"
            target.write_text(text.replace("endmodule", ASSERTION_MONITOR + "\nendmodule"))
        elif not target.exists():
            target.symlink_to(path.resolve())
    for name_manifest in ("BUILD_MANIFEST.txt", "bpu_function_build.json"):
        path = BUILD_ROOT / name_manifest
        if path.exists() and not (build / name_manifest).exists():
            (build / name_manifest).symlink_to(path.resolve())
    (directory / "original_AheadBtbReplacer.sv").write_text(text)
    (directory / "assertion_monitor.sv.inc").write_text(ASSERTION_MONITOR)
    import difflib
    (directory / "assertion_restoration.patch").write_text("".join(difflib.unified_diff(
        text.splitlines(keepends=True), (rtl / original.name).read_text().splitlines(keepends=True),
        fromfile="production/AheadBtbReplacer.sv", tofile="verification/AheadBtbReplacer.sv")))
    binding = {"native_assertion_present": native, "verification_restoration": True,
               "condition": "!reset && io.writeValid", "expression": "replacerDiff", "comparison": "genReplaceWay == replacerWay",
               "functional_RTL_unchanged": True,
               "production_module": {"path": str(original), "sha256": hashlib.sha256(original.read_bytes()).hexdigest()},
               "verification_module": {"path": str(rtl / original.name), "sha256": hashlib.sha256((rtl / original.name).read_bytes()).hexdigest()},
               "priority_structure": {"functional_flush_after_normal_write": True, "shadow_flush_before_read_write": True},
               "original_scala": str(bpu_source_path("abtb/AheadBtbReplacer.scala"))}
    (directory / "assertion_binding.json").write_text(json.dumps(binding, indent=2) + "\n")
    return build


def recovery_observations():
    obs = {"observe_contextFlush": (1, "io_contextFlush"),
           "observe_bpuFlushing": (1, "io_bpuFlushing"),
           "observe_t0_fire": (1, "t0_fire")}
    for bank in range(4):
        r = f"replacers_{bank}."
        for key, signal, width in (("readValid", "io_readValid", 1),
                                    ("writeValid", "io_writeValid", 1),
                                    ("writeSetIdx", "io_writeSetIdx", 6),
                                    ("writeWayIdx", "io_writeWayIdx", 2),
                                    ("replaceSetIdx", "io_replaceSetIdx", 6),
                                    ("victim", "io_victimWayIdx", 2),
                                    ("gen_victim", "genReplaceWay", 2),
                                    ("shadow_victim", "replacerWay", 2),
                                    ("diff", "replacerDiff", 1),
                                    ("assert_checks", "verification_abtb21_assert_checks", 32),
                                    ("train_writeValid", "states.io_write_1_valid", 1),
                                    ("train_nextState", "states.io_write_1_bits_state", 3)):
            obs[f"observe_replacer{bank}_{key}"] = (width, r + signal)
        for row in range(64):
            obs[f"observe_replacer{bank}_state{row}"] = (3, r + f"states.states_{row}")
            obs[f"observe_replacer{bank}_shadow{row}"] = (3, r + f"state_vec_{row}")
        for key, signal, width in (("writeResp", "io_writeResp_valid", 1),
                                    ("setIdx", "io_writeResp_bits_setIdx", 6),
                                    ("wayIdx", "io_writeResp_bits_wayIdx", 2),
                                    ("dequeue_valid", "writeBuffer.io_read_0_valid", 1),
                                    ("dequeue_ready", "writeBuffer.io_read_0_ready", 1),
                                    ("sram_ready", "_sram_io_w_req_ready", 1)):
            obs[f"observe_bank{bank}_{key}"] = (width, f"banks_{bank}." + signal)
    return obs


def touch(state, way):
    # Four-way tree: bit2 selects the subtree; bit0=ways0/1, bit1=ways2/3.
    state = (state & 3) | ((1 - (way >> 1)) << 2)
    bit = 0 if way < 2 else 1
    return (state & ~(1 << bit)) | ((1 - (way & 1)) << bit)


def victim(state):
    high = (state >> 2) & 1
    return (high << 1) | ((state >> high) & 1)


def check_recovery(samples, cycles, t, end, row, expected_writes=2):
    before = samples[t][0]
    assert before["observe_contextFlush"] == 1 and before["observe_bpuFlushing"] == 1
    for bank in range(4):
        p = f"observe_replacer{bank}_"
        assert before[p + f"state{row}"] != 0
        assert before[p + f"state{row}"] == before[p + f"shadow{row}"]
    for tick in range(t, end):
        for phase, sample in zip(("before", "after"), samples[tick]):
            assert sample["observe_bpuFlushing"] == 1
            for bank in range(4):
                p = f"observe_replacer{bank}_"
                assert sample[p + "readValid"] == 0 and sample[p + "writeValid"] == 0
                assert sample[p + "assert_checks"] == before[p + "assert_checks"], "ABTB-21: assertion counted a gated write"
                if tick > t or phase == "after":
                    assert all(sample[p + f"state{r}"] == sample[p + f"shadow{r}"] == 0 for r in range(64))
    assert samples[end][0]["io_resetDone"] == 1 and samples[end][0]["observe_bpuFlushing"] == 0
    training = sum(s[0]["observe_t0_fire"] for s in samples[end:])
    assert training == expected_writes, "ABTB-21: missing post-release accepted training"
    records = []
    counts = [0] * 4
    for tick in range(end, len(samples)):
        pre, post = samples[tick]
        assert cycles[tick].get("io_contextFlush", 0) == 0
        assert pre["observe_contextFlush"] == 0 and pre["observe_bpuFlushing"] == 0
        for bank in range(4):
            p, b = f"observe_replacer{bank}_", f"observe_bank{bank}_"
            assert pre[p + "readValid"] == 0, "ABTB-21: isolate real training writes from read touches"
            wr = pre[p + "writeValid"]
            assert wr == pre[b + "writeResp"] == pre[p + "train_writeValid"], "ABTB-21: response did not reach real state write port"
            assert post[p + "assert_checks"] - pre[p + "assert_checks"] == wr, "ABTB-21: restored native assertion was not executed on write edge"
            if wr:
                assert pre[b + "dequeue_valid"] == pre[b + "dequeue_ready"] == pre[b + "sram_ready"] == 1
                assert pre[p + "writeSetIdx"] == pre[b + "setIdx"] == row
                way = pre[p + "writeWayIdx"]
                assert way == pre[b + "wayIdx"]
                assert pre[p + "replaceSetIdx"] == row, "ABTB-21: assertion queried the wrong set"
                old = pre[p + f"state{row}"]
                assert old == pre[p + f"shadow{row}"]
                nxt = touch(old, way)
                assert nxt != old, "ABTB-21: valid write did not exercise a state change"
                assert pre[p + "train_nextState"] == nxt
                assert post[p + f"state{row}"] == post[p + f"shadow{row}"] == nxt, "ABTB-21: state update missing/wrong after real write"
                assert pre[p + "diff"] == 1
                assert pre[p + "gen_victim"] == pre[p + "shadow_victim"] == pre[p + "victim"] == victim(old)
                assert post[p + "gen_victim"] == post[p + "shadow_victim"] == post[p + "victim"] == victim(nxt)
                records.append({"cycle": tick, "release_offset": tick-end, "bank": bank,
                                "set_idx": row, "way_idx": way, "state_before": old, "state_after": nxt,
                                "victim_before": victim(old), "victim_after": victim(nxt),
                                "writeResp": 1, "writeValid": 1, "state_writeValid": 1,
                                "replacerDiff": 1, "assert_count_before": pre[p + "assert_checks"],
                                "assert_count_after": post[p + "assert_checks"]})
                counts[bank] += 1
            for r in range(64):
                assert post[p + f"state{r}"] == post[p + f"shadow{r}"], "ABTB-21: functional/shadow state mismatch"
                if r != row:
                    assert post[p + f"state{r}"] == 0, "ABTB-21: unrelated set changed"
                elif not wr:
                    assert post[p + f"state{r}"] == pre[p + f"state{r}"], "ABTB-21: PLRU changed without a touch"
    assert counts == [expected_writes] * 4, f"ABTB-21: missing bank recovery writes {counts}"
    return {"status": "PASS", "point": "ABTB-21", "flush_cycle": t, "release_cycle": end,
            "target_set": row, "accepted_post_release_training": training,
            "actual_writes_per_bank": counts, "assertion_executions_after_release": sum(counts),
            "transitions": records, "functional_and_shadow_clear_and_recover": True}


def snapshot_recovery_sources(directory: Path):
    from . import bpu_rtl_dut
    root = Path(__file__).resolve().parents[6]
    files = [Path(__file__), Path(bpu_rtl_dut.__file__),
             Path(__file__).parent.parent / "tests/test_abtb_functions.py",
             Path(__file__).parent.parent / "tools/check_abtb_recovery_faults.py",
             root / "XiangShan-BPU/function-list/abtb.md",
             SOURCE_ROOT / "src/main/scala/xiangshan/frontend/bpu/abtb/AheadBtbReplacer.scala",
             SOURCE_ROOT / "src/main/scala/xiangshan/frontend/bpu/replacer/ReplacerState.scala"]
    snapshot = directory / "source_snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    from .bpu_abtb_source_rules import design_inputs
    files += [Path(__file__).parent / "bpu_abtb_source_rules.py", *design_inputs()]
    hashes = {}
    for path in files:
        data = path.read_bytes(); (snapshot / path.name).write_bytes(data)
        hashes[str(path)] = hashlib.sha256(data).hexdigest()
    modules = {}

    def visit(name):
        if name in modules:
            return
        path = BUILD_ROOT / "rtl" / f"{name}.sv"
        if not path.exists():
            return
        data = path.read_bytes()
        modules[name] = {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}
        for child in re.findall(rb"^  (\w+) \w+ \(", data, re.M):
            visit(child.decode())

    visit("AheadBtb")
    (directory / "source_binding.json").write_text(json.dumps({"source_sha256": hashes, "production_rtl": modules}, indent=2) + "\n")


def verify_vcs_assertion_failure(dut, cycles):
    """Trigger the restored assertion in the SAME native executable via UCLI.

    This is a deliberately failing, separate run. Its VDB is never registered
    as functional coverage. VCS can return zero for $fatal, so inspect both the
    assertion diagnostic and early termination instead of relying on exit code.
    """
    import shutil
    import subprocess
    from .bpu_rtl_dut import _module_environment
    output = dut.directory / 'assertion_negative'
    output.mkdir(exist_ok=True)
    script = output / 'force.ucli'
    script.write_text('force ModuleVcsHarness.wrapper.subject.replacers_0.replacerDiff 0\nrun\nquit\n')
    database = output / 'negative.vdb'
    assert not database.exists(), 'negative assertion probe must use a fresh database'
    shutil.copytree(dut.vcs_template, database)
    rows = '\n'.join(' '.join(f'{cycle.get(name, 0):x}' for name in dut.inputs) for cycle in cycles) + '\n'
    command = [str(dut.binary), '+vcs+initreg+0', '-ucli', '-do', str(script),
               '-cm', 'line', '-cm_dir', str(database), '-cm_name', 'expected_assertion_failure']
    result = subprocess.run(command, input=rows, text=True, capture_output=True,
                            timeout=60, env=_module_environment())
    (output / 'stdout.log').write_text(result.stdout)
    (output / 'stderr.log').write_text(result.stderr)
    samples = sum(line.startswith('XS_SAMPLE ') for line in result.stdout.splitlines())
    passed = ('Fatal:' in result.stdout and 'Offending' in result.stdout
              and "writeReplacerGen's replaceWay doesn't match replacer!" in result.stdout
              and samples < 2 * len(cycles))
    record = {'status': 'PASS' if passed else 'FAIL', 'expected_failure': True,
              'command': command, 'returncode': result.returncode,
              'normal_expected_samples': 2 * len(cycles), 'actual_samples': samples,
              'binary_sha256': hashlib.sha256(dut.binary.read_bytes()).hexdigest(),
              'forced_net': 'ModuleVcsHarness.wrapper.subject.replacers_0.replacerDiff',
              'negative_coverage_excluded': True}
    (output / 'result.json').write_text(json.dumps(record, indent=2) + '\n')
    assert passed, f'VCS assertion failure path was not triggered: {output}'
    return str(output / 'result.json')
