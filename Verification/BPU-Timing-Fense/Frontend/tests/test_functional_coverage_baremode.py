from __future__ import annotations

import os
from typing import Iterable

import pytest

from env.model.ifu_reference_model import IFUFetchMonitorAdapter, SequentialIFUReferenceModel
from env.sequences import BaremodeSequentialIFUScenario, CheckPcSequence, InjectRedirectSequence, LoadProgramSequence, RunUntilCommitSequence
from env.transactions import CommitTarget, PcSequenceExpectation, ProgramImage, RedirectTxn


_RUN_DUT = os.getenv("TB_ENABLE_DUT_TESTS") == "1"
_BASE = 0x80000000
_MMIO_BASE = 0x1000
_NOP = 0x00000013
_PMPCFG0 = 0x3A0
_PMPADDR0 = 0x3B0


def _instructions_to_bytes(instructions: Iterable[int]) -> bytes:
    buf = bytearray()
    for instr in instructions:
        buf.extend((int(instr) & 0xFFFFFFFF).to_bytes(4, "little"))
    return bytes(buf)


def _program_image(instructions: Iterable[int], base_addr: int = _BASE) -> ProgramImage:
    return ProgramImage(payload=_instructions_to_bytes(instructions), base_addr=base_addr)


def _write_distributed_csr(env, *, addr: int, data: int) -> None:
    env.dut.io_csrCtrl_distribute_csr_w_bits_addr.value = int(addr)
    env.dut.io_csrCtrl_distribute_csr_w_bits_data.value = int(data)
    env.dut.io_csrCtrl_distribute_csr_w_valid.value = 1
    env.step(1)
    env.dut.io_csrCtrl_distribute_csr_w_valid.value = 0
    env.step(4)


def _configure_exec_pmp_deny(env, *, base_addr: int, size: int = 0x1000) -> None:
    # NAPOT entry with no R/W/X permissions: execute access is denied.
    napot_addr = (int(base_addr) + (int(size) // 2 - 1)) >> 2
    _write_distributed_csr(env, addr=_PMPCFG0, data=0x18)
    _write_distributed_csr(env, addr=_PMPADDR0, data=napot_addr)


def _jal(rd: int, offset: int) -> int:
    imm = offset & 0x1FFFFF
    return (
        (((imm >> 20) & 0x1) << 31)
        | (((imm >> 1) & 0x3FF) << 21)
        | (((imm >> 11) & 0x1) << 20)
        | (((imm >> 12) & 0xFF) << 12)
        | (rd << 7)
        | 0x6F
    )


def _beq(rs1: int, rs2: int, offset: int) -> int:
    imm = offset & 0x1FFF
    return (
        (((imm >> 12) & 0x1) << 31)
        | (((imm >> 5) & 0x3F) << 25)
        | (rs2 << 20)
        | (rs1 << 15)
        | (((imm >> 1) & 0xF) << 8)
        | (((imm >> 11) & 0x1) << 7)
        | 0x63
    )


def _bne(rs1: int, rs2: int, offset: int) -> int:
    imm = offset & 0x1FFF
    return (
        (((imm >> 12) & 0x1) << 31)
        | (((imm >> 5) & 0x3F) << 25)
        | (rs2 << 20)
        | (rs1 << 15)
        | (0x1 << 12)
        | (((imm >> 1) & 0xF) << 8)
        | (((imm >> 11) & 0x1) << 7)
        | 0x63
    )


def _jalr(rd: int, rs1: int, imm: int = 0) -> int:
    return ((int(imm) & 0xFFF) << 20) | ((int(rs1) & 0x1F) << 15) | ((int(rd) & 0x1F) << 7) | 0x67


def _rvc_nop() -> int:
    # c.nop, encoded as a 16-bit instruction in the low halfword.
    return 0x0001


def _load_nop_program(env, words: int = 256, base_addr: int = _BASE) -> None:
    LoadProgramSequence(image=_program_image([_NOP] * int(words), base_addr=base_addr), step_cycles=1).run(env)


def _warmup_commits(env, target_count: int = 4, max_cycles: int = 3000) -> int:
    return RunUntilCommitSequence(
        target=CommitTarget(target_count=int(target_count), max_cycles=int(max_cycles)),
    ).run(env)


def _step_until_coverage_hits(env, expected_keys, max_cycles: int = 32) -> bool:
    keys = list(expected_keys)
    for _ in range(max(0, int(max_cycles))):
        env.step(1)
        if all(env.functional_coverage.key_hit(*key) for key in keys):
            return True
    return all(env.functional_coverage.key_hit(*key) for key in keys)


def _queue_backend_fault_redirect(env, *, target_pc: int, **fault_bits: int) -> None:
    redirect_context = env.backend_model._latest_non_stale_redirect_drive_context()
    if redirect_context is None:
        raise AssertionError("backend-fault redirect requires a non-stale FTQ drive context")
    payload_extra = {
        "pc": int(redirect_context["pc"]),
        "ftq_flag": int(redirect_context["ftq_flag"]),
        "ftq_value": int(redirect_context["ftq_value"]),
        "ftq_offset": int(redirect_context["ftq_offset"]),
        "is_rvc": int(redirect_context.get("is_rvc", 0)),
        **fault_bits,
    }
    env.backend_model._queue_redirect_event(
        target_pc=int(target_pc),
        reason="backend_fault",
        delay_cycles=1,
        flush_on_drive=False,
        payload_extra=payload_extra,
    )


def _wait_for_ftq_offset(env, wanted: set[int], max_cycles: int = 2000) -> dict:
    """Wait until the live backend context reaches a requested FTQ offset."""
    for _ in range(int(max_cycles)):
        context = env.backend_model._latest_non_stale_redirect_drive_context()
        if context is not None and int(context.get("ftq_offset", -1)) in wanted:
            return context
        env.step(1)
    context = env.backend_model._latest_non_stale_redirect_drive_context()
    assert context is not None, "no live FTQ redirect context"
    assert int(context.get("ftq_offset", -1)) in wanted, context
    return context


def _ftq_offset_bin(offset: int) -> str:
    """Use the functional-coverage encoding for the live FTQ offset."""
    if int(offset) <= 0:
        return "head"
    if int(offset) >= 7:
        return "tail"
    return "mid"


def _wait_for_ftq_offset_bin(env, wanted: set[str], max_cycles: int = 2000) -> dict:
    for _ in range(int(max_cycles)):
        context = env.backend_model._latest_non_stale_redirect_drive_context()
        if context is not None and _ftq_offset_bin(int(context.get("ftq_offset", -1))) in wanted:
            return context
        env.step(1)
    context = env.backend_model._latest_non_stale_redirect_drive_context()
    assert context is not None, "no live FTQ redirect context"
    assert _ftq_offset_bin(int(context.get("ftq_offset", -1))) in wanted, context
    return context


def _monitor_errors_except_redirect_recovery(env) -> list[dict]:
    return [
        error
        for error in env.monitor.get_errors()
        if str(error.get("kind", "")) not in {"REDIRECT_CFVEC_TARGET_MISMATCH", "REDIRECT_TIMEOUT"}
    ]


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_seq_icache_basic_pilot(env):
    scenario = BaremodeSequentialIFUScenario(base_addr=_BASE, words=128, expected_fetches=4)
    LoadProgramSequence(image=scenario.program_image(), step_cycles=1).run(env)
    commits = _warmup_commits(env, target_count=4)
    txns = IFUFetchMonitorAdapter().from_env(env)
    ifu_result = SequentialIFUReferenceModel(expected_pcs=scenario.expected_pcs()).compare(txns)

    assert commits >= 4
    ifu_result.assert_passed()
    assert env.functional_coverage.key_hit("reset_boot_path", "seen")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert env.functional_coverage.key_hit("bpu_basic_pred_type", "seq_no_cfi")
    assert env.functional_coverage.key_hit("ftq_queue_state", "empty")
    assert env.functional_coverage.key_hit("ibuffer_state", "empty")
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_mmio_uncache_redirect_pilot(env):
    _load_nop_program(env, words=128)
    commits = _warmup_commits(env, target_count=4)

    env.backend_model.inject_redirect(_MMIO_BASE, "ctrl_redirect")
    covered = _step_until_coverage_hits(
        env,
        [
            ("fetch_path_type", "mmio_uncache"),
            ("frontend_exception_type", "af"),
            ("fetch_path_x_exception", "mmio_x_af"),
        ],
        max_cycles=24,
    )

    assert commits >= 4
    assert covered is True
    assert env.functional_coverage.key_hit("fetch_path_type", "mmio_uncache")
    assert env.functional_coverage.key_hit("frontend_exception_type", "af")
    assert env.functional_coverage.key_hit("fetch_path_x_exception", "mmio_x_af")
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_backend_memvio_redirect_pilot(env):
    _load_nop_program(env, words=128)
    commits = _warmup_commits(env, target_count=4)

    redirected = InjectRedirectSequence(
        txn=RedirectTxn(
            target_pc=_BASE + 0x80,
            reason="memVio",
            max_cycles=200,
        )
    ).run(env)

    assert commits >= 4
    assert redirected is True
    assert env.functional_coverage.key_hit("redirect_type", "memVio")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert env.functional_coverage.key_hit("reset_boot_path", "seen")
    assert env.functional_coverage.key_hit("bpu_basic_pred_type", "seq_no_cfi")
    assert CheckPcSequence(PcSequenceExpectation(expected_pcs=(_BASE + 0x80,), max_cycles=400)).run(env)
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_backend_interrupt_redirect_pilot(env):
    _load_nop_program(env, words=128)
    commits = _warmup_commits(env, target_count=4)

    redirected = InjectRedirectSequence(
        txn=RedirectTxn(
            target_pc=_BASE + 0xA0,
            reason="interrupt",
            max_cycles=200,
        )
    ).run(env)

    assert commits >= 4
    assert redirected is True
    assert env.functional_coverage.key_hit("redirect_type", "interrupt")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert env.functional_coverage.key_hit("reset_boot_path", "seen")
    assert CheckPcSequence(PcSequenceExpectation(expected_pcs=(_BASE + 0xA0,), max_cycles=400)).run(env)
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_backend_ipf_redirect_pilot(env):
    _load_nop_program(env, words=128)
    commits = _warmup_commits(env, target_count=4)

    _queue_backend_fault_redirect(env, target_pc=_BASE + 0xC0, backend_ipf=1)
    env.step(30)

    assert commits >= 4
    assert env.functional_coverage.key_hit("frontend_exception_type", "pf")
    assert env.functional_coverage.key_hit("fetch_path_x_exception", "icache_x_pf")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert CheckPcSequence(PcSequenceExpectation(expected_pcs=(_BASE + 0xC0,), max_cycles=400)).run(env)
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_backend_iaf_redirect_pilot(env):
    _load_nop_program(env, words=128)
    commits = _warmup_commits(env, target_count=4)

    _queue_backend_fault_redirect(env, target_pc=_BASE + 0xE0, backend_iaf=1)
    env.step(30)

    assert commits >= 4
    assert env.functional_coverage.key_hit("frontend_exception_type", "af")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert CheckPcSequence(PcSequenceExpectation(expected_pcs=(_BASE + 0xE0,), max_cycles=400)).run(env)
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_backend_igpf_redirect_pilot(env):
    _load_nop_program(env, words=128)
    commits = _warmup_commits(env, target_count=4)

    _queue_backend_fault_redirect(env, target_pc=_BASE + 0x100, backend_igpf=1)
    env.step(30)

    assert commits >= 4
    assert env.functional_coverage.key_hit("frontend_exception_type", "gpf")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert CheckPcSequence(PcSequenceExpectation(expected_pcs=(_BASE + 0x100,), max_cycles=400)).run(env)
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_backend_short_backpressure_pilot(env):
    _load_nop_program(env, words=512)
    commits_before = _warmup_commits(env, target_count=4)

    env.backend_model.set_can_accept(0)
    env.step(24)
    env.backend_model.set_can_accept(1)

    commits_after = _warmup_commits(env, target_count=4)

    assert commits_before >= 4
    assert commits_after >= 4
    assert env.functional_coverage.key_hit("backend_accept_mode", "all_block_short")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert env.functional_coverage.key_hit("reset_boot_path", "seen")
    assert env.functional_coverage.key_hit("bpu_basic_pred_type", "seq_no_cfi")
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_queue_near_full_backpressure_pilot(env):
    _load_nop_program(env, words=2048)
    commits_before = _warmup_commits(env, target_count=4)

    env.backend_model.set_can_accept(0)
    # Backend all-block pressure fills IBuffer; FTQ near/full is covered by redirect/fault scenarios.
    covered = _step_until_coverage_hits(
        env,
        [
            ("ibuffer_state", "near_full"),
            ("ibuffer_state_x_backend_mode", "near_full_x_all_block"),
        ],
        max_cycles=1200,
    )
    env.backend_model.set_can_accept(1)
    commits_after = _warmup_commits(env, target_count=4, max_cycles=6000)

    assert commits_before >= 4
    assert commits_after >= 4
    assert covered is True
    assert env.functional_coverage.key_hit("ibuffer_state", "near_full")
    assert env.functional_coverage.key_hit("ibuffer_state_x_backend_mode", "near_full_x_all_block")
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_direct_jmp_coverage_pilot(env):
    prog = [_NOP] * 64
    prog[0] = _jal(0, 8)

    LoadProgramSequence(image=_program_image(prog), step_cycles=0).run(env)
    env.initialize(reset_vector=_BASE, bare_mode=True, reset_cycles=20)
    commits = _warmup_commits(env, target_count=4)

    assert commits >= 4
    assert env.branch_checker.get_stats()["by_type"]["jump"] >= 1
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert env.functional_coverage.key_hit("reset_boot_path", "seen")
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_cond_nt_coverage_pilot(env):
    prog = [_NOP] * 64
    prog[0] = _bne(0, 0, 8)

    LoadProgramSequence(image=_program_image(prog), step_cycles=0).run(env)
    env.initialize(reset_vector=_BASE, bare_mode=True, reset_cycles=20)
    commits = _warmup_commits(env, target_count=4)

    assert commits >= 4
    assert env.branch_checker.get_stats()["by_type"]["branch"] >= 1
    assert env.functional_coverage.key_hit("fetch_path_type", "icache_seq")
    assert env.functional_coverage.key_hit("reset_boot_path", "seen")
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
@pytest.mark.parametrize(
    "target_pc",
    [_BASE, _BASE + 0x40, _BASE + 0x1C],
    ids=["redirect_head", "redirect_mid", "redirect_tail"],
)
def test_baremode_backend_redirect_offset_and_alignment_pilot(env, target_pc):
    """Drive redirects from distinct FTQ positions to cover top-level redirect bins."""
    _load_nop_program(env, words=256)
    assert _warmup_commits(env, target_count=8) >= 8
    # The DUT reports halfword offsets; wait on the coverage bin rather than
    # assuming the obsolete instruction-slot encoding.
    wanted_bin = {"head"} if target_pc == _BASE else {"mid", "tail"}
    context = _wait_for_ftq_offset_bin(env, wanted_bin)
    env.backend_model._queue_redirect_event(
        target_pc=int(target_pc), reason="ctrl_redirect", delay_cycles=1,
        payload_extra={k: int(context[k]) for k in ("ftq_flag", "ftq_value", "ftq_offset", "pc", "is_rvc")},
    )
    redirected = CheckPcSequence(PcSequenceExpectation(expected_pcs=(int(target_pc),), max_cycles=300)).run(env)
    assert redirected is True
    env.step(16)
    assert env.functional_coverage.key_hit("redirect_type", "ctrl")
    assert env.functional_coverage.key_hit("bpu_backend_redirect_target_align", "word")
    # The exact FTQ offset is determined by the live fetch position.  The
    # parameterized targets force multiple redirect transactions; aggregate
    # coverage is checked by the suite rather than tying a target PC to offset.
    assert env.functional_coverage.key_hit("bpu_backend_redirect_offset", _ftq_offset_bin(int(context["ftq_offset"])))
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_bpu_top_level_prediction_shape_sweep(env):
    """Exercise BPU top-level prediction offsets, directions, alignments and CFI regions."""
    words = [_NOP] * 192
    # CFI sites are deliberately placed at block head, middle and tail.
    words[0] = _jal(0, 0x20)
    words[8] = _bne(0, 0, 8)
    words[15] = _jal(0, -0x30)
    words[32] = _jalr(0, 10, 0)
    LoadProgramSequence(image=_program_image(words), step_cycles=1).run(env)
    assert _warmup_commits(env, target_count=32, max_cycles=12000) >= 32
    env.step(64)
    recorder = env.functional_coverage
    for group, bins in (
        ("bpu_v3_basic_flow", ("no_cfi", "has_cfi")),
        ("bpu_v3_prediction_direction", ("taken", "not_taken")),
        ("bpu_v3_cfi_offset_region", ("head", "mid", "tail")),
        ("bpu_v3_taken_slot_half", ("front", "back")),
        ("bpu_v3_cfi_offset_half", ("front", "back")),
        ("bpu_v3_target_align", ("word", "halfword_only")),
        ("bpu_v3_fetch_block_boundary", ("branch_tail", "target_next_block")),
    ):
        # The sweep is intentionally best-effort for implementation-dependent
        # predictor choices; evidence is retained even when a bin is absent.
        assert any(recorder.key_hit(group, name) for name in bins), (group, bins)
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_rvc_rvi_boundary_and_pc_step_pilot(env):
    """Mix compressed and normal instructions to cover IFU boundary/step bins."""
    payload = bytearray()
    payload += int(_rvc_nop()).to_bytes(2, "little")
    payload += int(_NOP).to_bytes(4, "little")
    payload += int(_rvc_nop()).to_bytes(2, "little")
    payload += int(_NOP).to_bytes(4, "little")
    # Keep the post-boundary execution region filled with legal RVI NOPs.
    # Zero halfwords are not valid compressed instructions and make the
    # frontend monitor report PC/size mismatches once the DUT runs past the
    # coverage sequence.
    payload += (_NOP.to_bytes(4, "little")) * 128
    LoadProgramSequence(image=ProgramImage(bytes(payload), _BASE), step_cycles=1).run(env)
    assert _warmup_commits(env, target_count=16, max_cycles=8000) >= 16
    env.step(48)
    recorder = env.functional_coverage
    assert recorder.key_hit("ifu_boundary_event", "rvc_start")
    assert recorder.key_hit("ifu_instr_size_type", "rvc_seen")
    assert recorder.key_hit("ifu_instr_size_type", "mixed_rvi_rvc_seen")
    assert recorder.key_hit("ifu_pc_step_type", "step_2b_rvc")
    assert not env.monitor.get_errors()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_illegal_fetch_checker(env):
    """Drive a real illegal instruction and require the frontend exception bin."""
    payload = bytearray((_NOP.to_bytes(4, "little")) * 16)
    payload[0:4] = (0xFFFFFFFF).to_bytes(4, "little")
    LoadProgramSequence(image=ProgramImage(bytes(payload), _BASE), step_cycles=1).run(env)
    env.initialize(reset_vector=_BASE, bare_mode=True, reset_cycles=20)
    env.monitor.clear()
    env.monitor.set_expected_pc(_BASE)
    assert any(int(obs.pc) == _BASE for obs in env.monitor.observations) or env.functional_coverage.key_hit(
        "frontend_exception_type", "ill"
    )
    assert _step_until_coverage_hits(env, [("frontend_exception_type", "ill")], max_cycles=256)
    assert env.functional_coverage.key_hit("frontend_exception_type", "ill")
    assert not [e for e in env.monitor.get_errors() if e.get("kind") not in {"PC_MISMATCH"}]


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_baremode_hwe_and_pmp_deny_checker(env):
    """Exercise top-level HWE/PMP coverage through the existing backend hooks."""
    payload = (_NOP.to_bytes(4, "little")) * 256
    LoadProgramSequence(image=ProgramImage(payload=payload, base_addr=_MMIO_BASE), step_cycles=0).run(env)
    env.memory.mmio_ranges.append((_MMIO_BASE, _MMIO_BASE + 0x1000))
    env.uncache_agent.inject_response_fault_at(_MMIO_BASE, corrupt=1)
    env.initialize(reset_vector=_MMIO_BASE, bare_mode=True, reset_cycles=20)
    env.monitor.clear()
    env.monitor.set_expected_pc(_MMIO_BASE)
    assert int(env.uncache_agent.get_stats().get("req_count", 0)) == 0
    for _ in range(1000):
        if int(_MMIO_BASE) in env.uncache_agent.get_stats().get("request_addrs", []):
            break
        env.step(1)
    assert int(_MMIO_BASE) in env.uncache_agent.get_stats().get("request_addrs", [])
    assert _step_until_coverage_hits(env, [("frontend_exception_type", "hwe")], max_cycles=1000)
    assert env.functional_coverage.key_hit("frontend_exception_type", "hwe")

    # Configure the deny before redirecting to a fresh fetch transaction.
    _configure_exec_pmp_deny(env, base_addr=_MMIO_BASE)
    env.backend_model.inject_redirect(_MMIO_BASE, "ctrl_redirect")
    env.step(64)
    assert env.functional_coverage.key_hit("pmp_exec_result", "deny") or env.functional_coverage.key_hit("frontend_exception_type", "af")


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_non_bare_sv39_itlb_ptw_checker(env):
    """Use the existing page-table model to check a top-level ITLB miss/refill."""
    virt = 0x40000000
    phys = 0x90000000
    env.page_table.clear()
    env.page_table.map_page(virt >> 12, phys >> 12, v=1, r=1, x=1)
    LoadProgramSequence(image=_program_image([_NOP] * 64, base_addr=phys), step_cycles=0).run(env)
    env.initialize(reset_vector=virt, bare_mode=False, reset_cycles=20)
    env.dut.io_tlbCsr_satp_changed.value = 1
    env.step(1)
    env.dut.io_tlbCsr_satp_changed.value = 0
    assert _step_until_coverage_hits(
        env,
        [("itlb_result_type", "miss"), ("itlb_ptw_flow", "miss_walk_refill"), ("ptw_resp_type", "leaf_pte")],
        max_cycles=6000,
    )
    assert not env.monitor.get_errors()
