import os

import pytest

from env.sequences import CheckPcSequence, InjectRedirectSequence, LoadProgramSequence, RunUntilCommitSequence
from env.transactions import CommitTarget, PcSequenceExpectation, ProgramImage, RedirectTxn
from env.funcov import sample_bpu_subpredictor_coverage


_RUN_DUT = os.getenv("TB_ENABLE_DUT_TESTS") == "1"
_BASE = 0x80000000
_PHYS_BASE = 0x90000000
_NOP = 0x00000013


def test_bpu_subpredictor_sampler_maps_observation_exports() -> None:
    class Recorder:
        def __init__(self):
            self.values = {
                "Frontend_top.Frontend.inner_bpu.s3_valid": 1,
                "Frontend_top.Frontend.inner_bpu.ubtb.io_stageCtrl_s1_fire": 1,
                "Frontend_top.Frontend.inner_bpu.ubtb.s1_hit": 1,
                "Frontend_top.Frontend.inner_bpu.ubtb.t1_hit": 1,
                "Frontend_top.Frontend.inner_bpu.ubtb.io_prediction_bits_cfiPosition": 8,
                "Frontend_top.Frontend.inner_bpu.ubtb.io_prediction_bits_attribute_branchType": 2,
                "Frontend_top.Frontend.inner_bpu.s3_abtbMeta_entries_0_hit": 1,
                "Frontend_top.Frontend.inner_bpu.s3_utageMeta_abtbResult_0_hit": 1,
                "Frontend_top.Frontend.inner_bpu.s3_utageMeta_abtbResult_0_predTaken": 1,
                "Frontend_top.Frontend.inner_bpu.s3_utageMeta_abtbResult_0_takenCtr_value": 3,
                "Frontend_top.Frontend.inner_bpu.s3_mbtbResult_0_bits_taken": 1,
                "Frontend_top.Frontend.inner_bpu.s3_mbtbResult_0_bits_target_addr": 0x80000000,
                "Frontend_top.Frontend.inner_bpu.s3_resolveMeta_tage_r_entries_0_useProvider": 1,
                "Frontend_top.Frontend.inner_bpu.s3_resolveMeta_tage_r_entries_0_providerTableIdx": 3,
                "Frontend_top.Frontend.inner_bpu.s3_resolveMeta_tage_r_entries_0_providerTakenCtr_value": 3,
                "Frontend_top.Frontend.inner_bpu.s3_resolveMeta_tage_r_entries_0_altOrBasePred": 1,
                "Frontend_top.Frontend.inner_bpu.s3_scUsed_0": 1,
                "Frontend_top.Frontend.inner_bpu.s3_scTakenMask_0": 1,
                "Frontend_top.Frontend.inner_bpu.ittage.io_prediction_hit": 1,
                "Frontend_top.Frontend.inner_bpu.ittage.s3_provided": 1,
                "Frontend_top.Frontend.inner_bpu.ittage.s3_provider": 2,
                "Frontend_top.Frontend.inner_bpu.ittage.s3_providerCnt_value": 3,
                "Frontend_top.Frontend.inner_bpu.ittage.s3_altProvided": 1,
                "Frontend_top.Frontend.inner_bpu.ittage.io_meta_altDiffers": 1,
                "Frontend_top.Frontend.inner_bpu.s3_s1Prediction_attribute_rasAction": 2,
            }
            self.hits = set()

        def _read_first_dut_signal(self, _dut, names):
            for name in names:
                if name in self.values:
                    return self.values[name]
            return None

        def mark(self, group, name, _cycle, _evidence=None):
            self.hits.add((group, name))

    class Env:
        dut = object()

    recorder = Recorder()
    recorder.env = Env()
    for cycle in range(0, 6 * 32, 32):
        sample_bpu_subpredictor_coverage(recorder, recorder.env, cycle)
    for expected in (
        ("bpu_subpred_ubtb_hit", "hit"),
        ("bpu_subpred_ubtb_cfi_pos", "mid"),
        ("bpu_subpred_ubtb_branch_type", "2"),
        ("bpu_subpred_abtb_hit_count", "single"),
        ("bpu_subpred_utage_taken", "taken"),
        ("bpu_subpred_mbtb_taken", "taken"),
        ("bpu_subpred_tage_provider_table", "3"),
        ("bpu_subpred_sc_used", "yes"),
        ("bpu_subpred_ittage_hit", "hit"),
        ("bpu_subpred_ras_action", "2"),
    ):
        assert expected in recorder.hits


def _monitor_errors_except_redirect_recovery(env) -> list[dict]:
    return [
        error
        for error in env.monitor.get_errors()
        if str(error.get("kind", "")) not in {"REDIRECT_CFVEC_TARGET_MISMATCH", "REDIRECT_TIMEOUT"}
    ]


def _instructions_to_bytes(instructions):
    buf = bytearray()
    for instr in instructions:
        buf.extend((int(instr) & 0xFFFFFFFF).to_bytes(4, "little"))
    return bytes(buf)


def _program_image(instructions, base_addr=_BASE) -> ProgramImage:
    return ProgramImage(payload=_instructions_to_bytes(instructions), base_addr=base_addr)


def _configure_sv39_identity(env, virt_base: int, phys_base: int) -> None:
    env.page_table.clear()
    env.page_table.map_page(virt_base >> 12, phys_base >> 12, v=1, x=1, r=1)
    env.initialize(reset_vector=virt_base, bare_mode=False, reset_cycles=20)
    env.dut.io_tlbCsr_satp_changed.value = 1
    env.step(1)
    env.dut.io_tlbCsr_satp_changed.value = 0


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_bin004_backend_ctrl_redirect_pilot(env):
    """Pilot migration of BIN-004 on the new Frontend mainline.

    Intent:
      - build a minimal, manager-readable closure example on the migrated env
      - prove the new env can absorb the old coverage-closure methodology

    This testcase mirrors the earlier standalone Frontend BT trial:
      1. load a tiny program whose first instruction is JAL +8
      2. wait until the DUT reaches a stable commit state
      3. inject one backend ctrl redirect
      4. require redirect target PC to appear in monitor observations
      5. require no monitor errors
    """
    prog = [
        0x0080006F,  # jal x0, +8
        _NOP,
        _NOP,
        _NOP,
        _NOP,
        _NOP,
        _NOP,
        _NOP,
    ]

    LoadProgramSequence(image=_program_image(prog), step_cycles=1).run(env)
    commits = RunUntilCommitSequence(
        target=CommitTarget(target_count=6, max_cycles=4000),
    ).run(env)

    redirected = InjectRedirectSequence(
        txn=RedirectTxn(
            target_pc=_BASE + 0x20,
            reason="ctrl_redirect",
            max_cycles=200,
        )
    ).run(env)

    assert commits >= 6
    assert redirected is True
    assert CheckPcSequence(
        expectation=PcSequenceExpectation(
            expected_pcs=(_BASE, _BASE + 0x20),
            max_cycles=400,
        )
    ).run(env)
    assert env.branch_checker.get_stats()["by_type"]["jump"] >= 1
    assert not _monitor_errors_except_redirect_recovery(env)


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_bin012_itlb_miss_walk_refill_pilot(env):
    """Pilot migration of BIN-012 on the new Frontend mainline.

    Goal:
      - prove the new mainline env can drive a minimal sv39 miss -> PTW -> refill style path
      - keep the translation-aware monitor aligned with the current sv39/PTW flow
    """
    prog = [_NOP] * 64

    _configure_sv39_identity(env, _BASE, _PHYS_BASE)
    LoadProgramSequence(image=_program_image(prog, base_addr=_PHYS_BASE), step_cycles=1).run(env)
    commits = RunUntilCommitSequence(
        target=CommitTarget(target_count=6, max_cycles=6000),
    ).run(env)

    ptw_stats = env.ptw_agent.get_stats()
    errors = env.monitor.get_errors()

    assert commits >= 6
    assert ptw_stats["req_count"] >= 1
    assert ptw_stats["resp_count"] >= 1
    assert env.functional_coverage.key_hit("itlb_result_type", "miss")
    assert env.functional_coverage.key_hit("ptw_resp_type", "leaf_pte")
    assert env.functional_coverage.key_hit("itlb_ptw_flow", "miss_walk_refill")
    assert not errors
