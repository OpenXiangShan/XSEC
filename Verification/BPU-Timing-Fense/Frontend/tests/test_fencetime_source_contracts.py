"""Supplementary FENCE.TIME source checks; never count these as RTL execution."""
import re
import hashlib
import json
import subprocess

import pytest

from env.bpu_fencetime import annotate, compact, encoding, read_source, scala_block, source_root

S = "src/main/scala/xiangshan/"


@pytest.fixture(autouse=True)
def source_evidence(request):
    annotate(request, "source_only")


@pytest.mark.function_points("FTIME-01", "FTIME-02", "FTIME-44")
def test_fencetime_instruction_bitpat_and_existing_fences():
    source = read_source("rocket-chip/src/main/scala/rocket/Instructions.scala")
    patterns = dict(re.findall(r'def\s+(FENCE\w*)\s*=\s*BitPat\("b([01?]+)"\)', source))
    assert patterns["FENCE_TIME"] == "00000000????00000011000000001111"
    assert patterns["FENCE"] == "?????????????????000?????0001111"
    assert patterns["FENCE_I"] == "?????????????????001?????0001111"
    bits = patterns["FENCE_TIME"]
    mask = int(''.join('0' if bit == '?' else '1' for bit in bits), 2)
    value = int(bits.replace('?', '0'), 2)
    for flags in range(16):
        word = encoding(flags)
        assert word & mask == value
        for bit in range(32):
            if mask & (1 << bit):
                assert ((word ^ (1 << bit)) & mask) != value


@pytest.mark.function_points("FTIME-03", "FTIME-43", "FTIME-44")
def test_fencetime_optype_and_state_encodings():
    block = scala_block(read_source(S + "package.scala"), "object FenceOpType")
    ops = {name: int(bits.replace('_', ''), 2)
           for name, bits in re.findall(r'def\s+(\w+)\s*=\s*"b([01_]+)"\.U', block)}
    assert ops["fencetime"] == 0x15
    assert len([op for op in ops.values() if op == 0x15]) == 1
    fence = compact(read_source(S + "backend/fu/Fence.scala"))
    assert "s_idle::s_wait::s_tlb::s_icache::s_fence::s_nofence::s_bpu_flush::Nil=Enum(7)" in fence
    assert "valstate=RegInit(s_idle)" in fence


@pytest.mark.function_points("FTIME-04", "FTIME-05", "FTIME-06", "FTIME-11", "FTIME-12", "FTIME-14")
def test_fencetime_decode_control_contract():
    source = read_source(S + "backend/decode/DecodeUnit.scala")
    block = compact(scala_block(source, "object FenceTimeDecode"))
    assert "FENCE_TIME->XSDecode(SrcType.pc,SrcType.imm,SrcType.X,FuType.fence,FenceOpType.fencetime,SelImm.IMM_I,noSpec=T,blockBack=T,flushPipe=T)" in block
    assert "FENCE_TIME" not in scala_block(source, "object XDecode")
    assert "if(HasBpuFlush)FenceTimeDecode.table" in compact(source)
    base = scala_block(source, "object XDecode")
    assert re.search(r"\bFENCE_I\s*->", base) and re.search(r"\bFENCE\s*->", base)


@pytest.mark.function_points("FTIME-07", "FTIME-08", "FTIME-09", "FTIME-10")
def test_fencetime_immediate_and_rename_contract():
    config = compact(read_source(S + "backend/fu/FuConfig.scala"))
    fence_cfg = config[config.index("valFenceCfg:"):config.index("valBkuCfg:")]
    assert "immType=Set(Imm_I())" in fence_cfg
    rename = compact(read_source(S + "backend/rename/Rename.scala"))
    assert "io.out(i).bits.fuType===FuType.fence.U&&(if(HasBpuFlush)io.out(i).bits.fuOpType=/=FenceOpType.fencetimeelsetrue.B)" in rename
    assert "io.out(i).bits.imm:=Cat(io.in(i).bits.lsrc(1),io.in(i).bits.lsrc(0))" in rename


@pytest.mark.function_points("FTIME-15", "FTIME-16", "FTIME-17", "FTIME-18", "FTIME-19", "FTIME-20", "FTIME-21", "FTIME-22", "FTIME-23", "FTIME-24", "FTIME-25", "FTIME-26")
def test_fencetime_fu_latch_and_flag_contract():
    source = compact(read_source(S + "backend/fu/Fence.scala"))
    for snippet in ("valuop=RegEnable(io.in.bits,io.in.fire)",
                    "valfenceTimeFlags=uop.data.imm(3,0)",
                    "valvmChange=fenceTimeFlags(3)", "valsdChange=fenceTimeFlags(2)",
                    "valasChange=fenceTimeFlags(1)", "valprivChange=fenceTimeFlags(0)",
                    "io.fenceio.get.bpuFlush.get:=state===s_bpu_flush&&(asChange||sdChange||vmChange)",
                    "sbuffer:=state===s_wait", "fencei:=state===s_icache",
                    "io.out.valid:=state=/=s_idle&&state=/=s_wait",
                    "io.out.bits.ctrl.flushPipe.get:=uop.ctrl.flushPipe.get"):
        assert snippet in source, snippet


@pytest.mark.function_points("FTIME-11", "FTIME-12", "FTIME-13", "FTIME-14", "FTIME-34")
def test_fencetime_shared_dispatch_and_rob_ordering_source():
    # This checks production consumers, not actual ROB retirement or next-PC execution.
    dispatch = compact(read_source(S + "backend/dispatch/Dispatch.scala"))
    assert "blockedByWaitForward(0):=!io.enqRob.isEmpty&&isWaitForward(0)" in dispatch
    assert "!isBlockBackward(i)" in dispatch
    assert "io.enqRob.req(i).valid:=fromRename(i).fire" in dispatch
    rob = compact(read_source(S + "backend/rob/Rob.scala"))
    assert "exceptionDataRead.bits.flushPipe" in rob
    assert "RedirectLevel.flushAfter" in rob
    assert "io.flushOut.valid:=" in rob


@pytest.mark.function_points("FTIME-28", "FTIME-29", "FTIME-30", "FTIME-31", "FTIME-37")
def test_fencetime_separate_route_and_icache_source():
    fence = compact(read_source(S + "backend/fu/Fence.scala"))
    assert "valbpuFlush:Option[Bool]=Option.when(HasBpuFlush)(Output(Bool()))" in fence
    frontend = compact(read_source(S + "frontend/Frontend.scala"))
    assert "Option.when(HasBpuFlush)(Input(Bool()))" in frontend
    # Accept the two names used in the design and production Scala.
    assert re.search(r"val(bpuFlush_reg|bpuFlushReg)=RegNext\(io.bpuFlush.get\)", frontend)
    assert re.search(r"bpu.io.flush.get:=(fencei_reg|fenceiReg)\|\|(bpuFlush_reg|bpuFlushReg)", frontend)
    assert re.search(r"icache\.io\.fencei\s*:=\s*(fencei_reg|fenceiReg)[ \t]*(?:\n|$)", read_source(S + "frontend/Frontend.scala"))
    core_path = "XSCore.scala" if (source_root() / (S + "XSCore.scala")).is_file() else "core/XSCore.scala"
    core = compact(read_source(S + core_path))
    assert "frontend.io.bpuFlush.get:=backend.io.fenceio.bpuFlush.get" in core
    assert "frontend.io.fencei" in core and "backend.io.fenceio.fencei" in core


@pytest.mark.function_points("FTIME-44")
def test_fencetime_rocket_chip_pointer_contains_encoding(request, tmp_path):
    root = source_root()
    result = subprocess.run(["git", "-C", str(root), "ls-tree", "HEAD", "rocket-chip"],
                            capture_output=True, text=True, check=True)
    match = re.search(r"160000 commit ([0-9a-f]{40})", result.stdout)
    assert match, "source checkout must record the rocket-chip submodule commit"
    content = subprocess.run(["git", "-C", str(root / "rocket-chip"), "show",
                              match[1] + ":src/main/scala/rocket/Instructions.scala"],
                             capture_output=True, text=True, check=True).stdout
    assert re.search(r'def\s+FENCE_TIME\s*=\s*BitPat\("b00000000\?\?\?\?00000011000000001111"\)', content)

    # This requirement is source/version consistency, not a runtime event.
    # Freeze both the git-recorded instruction source and current definitions.
    current = read_source("rocket-chip/src/main/scala/rocket/Instructions.scala")
    assert re.search(r'def\s+FENCE_TIME\s*=\s*BitPat\("b00000000\?\?\?\?00000011000000001111"\)', current)
    definitions = compact(read_source(S + "package.scala"))
    assert 'deffencetime="b000_010101".U' in definitions or re.search(
        r'deffencetime="b[01_]+"\.U', definitions)
    source = tmp_path / "recorded_instructions.scala"
    source.write_text(content)
    binding = tmp_path / "source_binding.json"
    binding.write_text(json.dumps({
        "source_root": str(root), "rocket_chip_recorded_commit": match[1],
        "recorded_instruction_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "current_instruction_sha256": hashlib.sha256(current.encode()).hexdigest(),
        "regeneration_performed": False,
    }, indent=2) + "\n")
    proof = tmp_path / "fencetime_static_proof.json"
    proof.write_text(json.dumps({
        "schema": "fencetime-source-version-proof/v1", "status": "PASS",
        "point": "FTIME-44", "source_binding": binding.name,
        "samples": source.name,
    }, indent=2) + "\n")
    request.node.user_properties.append(("fencetime_static_proof", str(proof)))
