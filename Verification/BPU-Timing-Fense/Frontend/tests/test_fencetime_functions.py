"""Enabled RTL tests for function-list/fencetime.md (see fencetime_cases.md).

Component tests exercise the real DecodeUnit/Rename/Fence. Frontend tests inject
already-decided phase-1 requests; they do not model an executing Fence FU/ROB.
"""
from __future__ import annotations

import json
import os

import pytest

from env.bpu_fencetime import (
    FENCETIME, FENCEI, annotate, build_root, component, encoding, fence_request,
    frontend_signal, frontend_snapshot, needs_flush, require_pins,
)

_RUN = os.getenv("TB_ENABLE_DUT_TESTS") == "1"
rtl_test = pytest.mark.skipif(not _RUN, reason="set TB_ENABLE_DUT_TESTS=1 for real enabled RTL")


@pytest.fixture(scope="module")
def ftime_decode(tmp_path_factory):
    dut = component("DecodeUnit", tmp_path_factory.mktemp("fencetime_decode"))
    require_pins(dut, inputs=("io_enq_decodeInUop_instr",), outputs=(
        "io_deq_decodedInst_fuOpType", "io_deq_decodedInst_imm",
        "io_deq_decodedInst_waitForward", "io_deq_decodedInst_blockBackward",
        "io_deq_decodedInst_flushPipe", "io_deq_decodedInst_exceptionVec_2"))
    return dut


@pytest.fixture(scope="module")
def ftime_fence(tmp_path_factory):
    dut = component("Fence", tmp_path_factory.mktemp("fencetime_fence"), {
        "observe_state": (3, "state"), "observe_imm": (64, "uop_data_imm")})
    require_pins(dut, inputs=("io_in_valid", "io_in_bits_ctrl_fuOpType", "io_in_bits_data_imm",
                             "io_fenceio_sbuffer_sbIsEmpty"), outputs=(
        "io_fenceio_bpuFlush", "io_out_valid", "io_fenceio_fencei", "io_fenceio_sbuffer_flushSb"))
    return dut


@pytest.fixture(scope="module")
def ftime_rename(tmp_path_factory):
    dut = component("Rename", tmp_path_factory.mktemp("fencetime_rename"))
    require_pins(dut, inputs=("io_in_0_valid", "io_in_0_bits_imm", "io_out_0_ready"),
                 outputs=("io_out_0_bits_imm", "io_out_0_valid", "io_in_0_ready"))
    return dut


def _decode(dut, words, policy=0):
    csr = {name: policy for name in dut.inputs if name.startswith(("io_fromCSR_illegalInst_", "io_fromCSR_virtualInst_"))}
    return dut.run([csr | {"io_enq_decodeInUop_instr": word} for word in words])


def _ctrl(sample, name):
    return sample["io_deq_decodedInst_" + name]


@rtl_test
@pytest.mark.function_points("FTIME-01", "FTIME-03", "FTIME-04", "FTIME-06", "FTIME-07", "FTIME-14", "FTIME-39")
def test_fencetime_decode_all_flags(ftime_decode, request):
    annotate(request, "decode_component_rtl")
    samples = _decode(ftime_decode, [encoding(f) for f in range(16)] + [0x0000100F])
    fencei_type = _ctrl(samples[-1][0], "fuType")
    assert fencei_type != 0
    for flags, (before, after) in enumerate(samples[:16]):
        assert before == after, "DecodeUnit must be combinational"
        assert _ctrl(before, "fuOpType") == FENCETIME
        assert _ctrl(before, "fuType") == fencei_type
        assert _ctrl(before, "imm") == flags
        assert _ctrl(before, "selImm") == 4, "SelImm.IMM_I must select I-type"
        for bit in ("waitForward", "blockBackward", "flushPipe"):
            assert _ctrl(before, bit) == 1, (flags, bit)
        for bit in ("rfWen", "fpWen", "vecWen", "exceptionVec_2"):
            assert _ctrl(before, bit) == 0, (flags, bit)
        for bit in ("v0Wen", "vlWen"):
            if "io_deq_decodedInst_" + bit in before:
                assert _ctrl(before, bit) == 0


@rtl_test
@pytest.mark.function_points("FTIME-02")
@pytest.mark.parametrize("flags", [0, 1, 2, 15])
def test_fencetime_decode_fixed_bit_mutations(ftime_decode, request, flags):
    annotate(request, "decode_component_rtl")
    fixed = [bit for bit in range(32) if bit not in range(20, 24)]
    samples = _decode(ftime_decode, [encoding(flags) ^ (1 << bit) for bit in fixed] + [0x0000100F])
    fence_type = _ctrl(samples[-1][0], "fuType")
    for bit, (before, _) in zip(fixed, samples[:-1], strict=True):
        # Other opcodes can legally reuse the same numeric fuOpType.
        assert not (_ctrl(before, "fuType") == fence_type and _ctrl(before, "fuOpType") == FENCETIME
                    and _ctrl(before, "exceptionVec_2") == 0), (flags, bit, before)


@rtl_test
@pytest.mark.function_points("FTIME-05")
def test_fencetime_decode_does_not_consume_unrelated_privilege_illegal_controls(ftime_decode, request):
    """CSR illegal/virtual controls are not a substitute for an actual U/S/M run."""
    annotate(request, "decode_component_rtl_partial_privilege")
    for before, _ in _decode(ftime_decode, [encoding(f) for f in range(16)], policy=1):
        assert _ctrl(before, "fuOpType") == FENCETIME
        assert _ctrl(before, "exceptionVec_2") == 0
        if "io_deq_decodedInst_exceptionVec_22" in before:
            assert _ctrl(before, "exceptionVec_22") == 0


@rtl_test
@pytest.mark.function_points("FTIME-15", "FTIME-16", "FTIME-17", "FTIME-18", "FTIME-19", "FTIME-20", "FTIME-21", "FTIME-22", "FTIME-23", "FTIME-24", "FTIME-25", "FTIME-26", "FTIME-43")
@pytest.mark.parametrize("flags", range(16), ids=lambda f: f"VM_SD_AS_Priv_{f:04b}")
@pytest.mark.parametrize("empty", [0, 1], ids=["sbuffer_nonempty", "sbuffer_empty"])
def test_fencetime_fu_flag_matrix_and_latched_request(ftime_fence, request, flags, empty):
    annotate(request, "fence_component_rtl")
    idle = {"io_fenceio_sbuffer_sbIsEmpty": empty}
    if "io_out_ready" in ftime_fence.inputs:
        idle["io_out_ready"] = 1
    original = fence_request(flags, empty=empty)
    # An unaccepted different input while busy must not change the locked uop.
    distractor = fence_request(flags ^ 15, op=FENCEI, empty=empty, tag=19)
    cycles = [idle | {"reset": 1}, idle, idle | original, idle | distractor, idle, idle]
    samples = ftime_fence.run(cycles)
    accept_before, accept_after = samples[2]
    busy_before, busy_after = samples[3]
    assert accept_before["io_in_ready"] == 1
    assert accept_after["observe_state"] == 6
    assert accept_after["observe_imm"] == flags
    assert busy_before["io_in_ready"] == 0
    assert busy_before["observe_imm"] == flags
    assert busy_before["io_out_valid"] == 1
    assert busy_before["io_fenceio_bpuFlush"] == needs_flush(flags)
    assert busy_before["io_out_bits_ctrl_flushPipe"] == 1
    assert busy_before["io_out_bits_ctrl_robIdx_value"] == 37
    assert busy_before["io_out_bits_ctrl_robIdx_flag"] == 1
    assert busy_before["io_out_bits_res_data"] == 0
    assert busy_after["observe_state"] == 0
    assert busy_after["observe_imm"] == flags
    for before, after in samples[1:]:
        for sample in (before, after):
            assert sample["io_fenceio_fencei"] == 0
            assert sample["io_fenceio_sbuffer_flushSb"] == 0
            assert sample["io_fenceio_sfence_valid"] == 0
    assert sum(before["io_fenceio_bpuFlush"] for before, _ in samples[1:]) == needs_flush(flags)
    assert sum(before["io_out_valid"] for before, _ in samples[1:]) == 1


@rtl_test
@pytest.mark.function_points("FTIME-15", "FTIME-18", "FTIME-31")
def test_fencetime_fencei_still_waits_for_sbuffer(ftime_fence, request):
    annotate(request, "fence_component_rtl")
    cycles = [{"reset": 1}, fence_request(15, op=FENCEI)] + [{}] * 5
    cycles += [{"io_fenceio_sbuffer_sbIsEmpty": 1}, {}, {}]
    samples = ftime_fence.run(cycles)
    for before, _ in samples[2:7]:
        assert before["observe_state"] == 1
        assert before["io_fenceio_sbuffer_flushSb"] == 1
        assert before["io_out_valid"] == before["io_fenceio_fencei"] == 0
    assert samples[7][1]["observe_state"] == 3
    assert samples[8][0]["io_fenceio_fencei"] == samples[8][0]["io_out_valid"] == 1
    assert samples[8][1]["observe_state"] == 0
    assert not any(before["io_fenceio_bpuFlush"] for before, _ in samples)


def _rename_inputs(dut, decoded, *, ready=1):
    cycle = {name: ready for name in dut.inputs if name.startswith("io_out_") and name.endswith("_ready")}
    for name, value in decoded.items():
        if name.startswith("io_deq_decodedInst_"):
            target = name.replace("io_deq_decodedInst_", "io_in_0_bits_", 1)
            if target in dut.inputs:
                cycle[target] = value
    cycle.update(io_in_0_valid=1, io_validVec_0=1, io_toLsqEnqCtrl_canAccept=1)
    for bit in ("firstUop", "lastUop"):
        name = "io_in_0_bits_" + bit
        if name in dut.inputs:
            cycle[name] = 1
    return cycle


@rtl_test
@pytest.mark.function_points("FTIME-08", "FTIME-10")
def test_fencetime_real_rename_preserves_flags_and_existing_fence_pack(ftime_decode, ftime_rename, request):
    annotate(request, "decode_and_rename_component_rtl")
    decoded = [sample[0] for sample in _decode(ftime_decode, [encoding(f) for f in range(16)] + [0x0000100F])]
    with ftime_rename.session() as sim:
        sim.step({"reset": 1})
        for _ in range(40):
            sim.step()
        for flags, item in enumerate(decoded[:16]):
            inputs = _rename_inputs(ftime_rename, item)
            before, _ = sim.step(inputs)
            assert before["io_in_0_ready"] == before["io_out_0_valid"] == 1, (flags, before)
            assert before["io_out_0_bits_fuOpType"] == FENCETIME
            assert before["io_out_0_bits_imm"] == flags, (flags, before)
            assert before["io_out_0_bits_imm"] != flags << 5 or flags == 0
        for op in (0x00, 0x10, 0x11, FENCEI, 0x13, 0x14):
            inputs = _rename_inputs(ftime_rename, decoded[-1])
            inputs.update(io_in_0_bits_fuOpType=op, io_in_0_bits_lsrc_0=3,
                          io_in_0_bits_lsrc_1=5, io_in_0_bits_imm=0xBAD)
            before, _ = sim.step(inputs)
            assert before["io_in_0_ready"] == before["io_out_0_valid"] == 1
            assert before["io_out_0_bits_imm"] == (5 << ftime_rename.inputs["io_in_0_bits_lsrc_0"]) | 3, (op, before)


@rtl_test
@pytest.mark.function_points("FTIME-07", "FTIME-08", "FTIME-09", "FTIME-16", "FTIME-36", "FTIME-39")
def test_fencetime_decode_rename_to_fu_sequential_components(ftime_decode, ftime_rename, ftime_fence, request):
    """Transfer real sampled payloads; this does not instantiate Issue Queue/ROB."""
    annotate(request, "sequential_components_partial_issue_path")
    flags_order = [2, 0, 1, 15, 4, 3, 8, 1, 0, 14]
    decoded = [sample[0] for sample in _decode(ftime_decode, [encoding(f) for f in flags_order])]
    with ftime_rename.session() as rename, ftime_fence.session() as fence:
        rename.step({"reset": 1})
        fence.step({"reset": 1})
        for _ in range(40):
            rename.step()
        for flags, item in zip(flags_order, decoded, strict=True):
            before, _ = rename.step(_rename_inputs(ftime_rename, item))
            assert before["io_in_0_ready"] == before["io_out_0_valid"] == 1
            fu_input = fence_request(before["io_out_0_bits_imm"], op=before["io_out_0_bits_fuOpType"])
            fence.step(fu_input)
            completed, _ = fence.step()
            assert completed["io_out_valid"] == 1
            assert completed["io_fenceio_bpuFlush"] == needs_flush(flags)
            assert completed["observe_imm"] == flags
            fence.step()


@pytest.fixture
def ftime_frontend(env, request, tmp_path):
    from env.sequences import LoadProgramSequence, RunUntilCommitSequence
    from env.transactions import CommitTarget, ProgramImage
    annotate(request, "frontend_phase1_injection_partial_core")
    # Require real pins and retained observations before spending time training.
    frontend_signal(env.dut, "io_bpuFlush")
    frontend_snapshot(env)
    base = 0x80000000
    # Infinite loop with correctly aligned branch/JAL targets, no Fence instruction:
    # requests below are injected at the Frontend boundary, never fabricated by
    # treating Python commit bookkeeping as a real Fence FU/ROB.
    words = [0x00000463, 0x00000013] * 255 + [0x00000013, 0x805FF06F]
    image = ProgramImage(b''.join(word.to_bytes(4, 'little') for word in words), base)
    LoadProgramSequence(image=image, step_cycles=1).run(env)
    assert RunUntilCommitSequence(CommitTarget(8, 10000)).run(env) >= 8
    env.set_bp_context_flush_enable(bpu_flush_enable=1, ubtb_flush_enable=1)
    env.step(16)  # Existing CSR propagation pipeline; not an extra DUT handshake.
    snapshots = []
    def capture():
        sample = frontend_snapshot(env)
        snapshots.append(sample)
        return sample
    env._ftime_capture = capture
    yield env
    (tmp_path / 'fencetime_frontend_samples.json').write_text(json.dumps(snapshots, indent=2) + '\n')


def _pulse(env, *, bpu=0, fencei=0):
    bpu_pin = frontend_signal(env.dut, "io_bpuFlush")
    fencei_pin = frontend_signal(env.dut, "io_fencei")
    before = env._ftime_capture()
    bpu_pin.value, fencei_pin.value = bpu, fencei
    try:
        env.step(1)
        driven = env._ftime_capture()
        # picker refreshes observed XData before the rising edge. This is the
        # drive-cycle sample, before RegNext takes the asserted input.
        assert driven['bpu_reg'] == driven['fencei_reg'] == 0
    finally:
        bpu_pin.value = fencei_pin.value = 0
    env.step(1)
    registered = env._ftime_capture()
    env.step(1)
    consumed = env._ftime_capture()
    return before, registered, consumed


def _redirect_and_finish(env, *, expected_mask=0x1B):
    from env.sequences import InjectRedirectSequence
    from env.transactions import RedirectTxn
    observer = env.bpu_flush_observer
    count = len(observer.transactions)
    env.backend_model.arm_context_flush_epoch()
    assert InjectRedirectSequence(RedirectTxn(0x80000100, 'fencetime_phase2', 2000)).run(env)
    for _ in range(2048):
        sample = env._ftime_capture()
        if len(observer.transactions) > count:
            transaction = observer.assert_latest_transaction(expected_mask)
            assert transaction['bpu_flushing_cycles'] >= 257
            observer.assert_selected_participants_completed(expected_mask, transaction)
            observer.assert_completion_levels_held(transaction)
            assert not env.monitor.get_errors(), env.monitor.get_errors()
            return transaction
        env.step(1)
    pytest.fail(f"FENCE.TIME phase-2 failed to complete: {sample}")


@rtl_test
@pytest.mark.function_points("FTIME-28", "FTIME-29", "FTIME-30", "FTIME-31", "FTIME-32", "FTIME-37", "FTIME-39")
@pytest.mark.parametrize('bpu,fencei', [(1, 0), (0, 1), (1, 1)],
                         ids=['fencetime_only', 'fencei_only', 'both_sources'])
def test_fencetime_frontend_registered_sources(ftime_frontend, bpu, fencei):
    env = ftime_frontend
    before, registered, consumed = _pulse(env, bpu=bpu, fencei=fencei)
    assert before['state'] == before['phase1'] == 0
    assert registered['bpu_reg'] == bpu
    assert registered['fencei_reg'] == registered['icache_fencei'] == fencei
    assert registered['phase1'] == 1
    assert consumed['bpu_reg'] == consumed['fencei_reg'] == consumed['phase1'] == 0
    assert consumed['state'] == 1
    assert consumed['context_flush'] == consumed['bpu_flushing'] == 0
    for _ in range(8):
        env.step(1)
        waiting = env._ftime_capture()
        assert waiting['state'] == 1
        assert waiting['context_flush'] == waiting['bpu_flushing'] == 0
    _redirect_and_finish(env)


@rtl_test
@pytest.mark.function_points("FTIME-25", "FTIME-26", "FTIME-33", "FTIME-35")
@pytest.mark.parametrize('flags,enabled', [(0, 1), (1, 1), (2, 0), (4, 0), (8, 0)])
def test_fencetime_frontend_no_accepted_phase1(ftime_frontend, flags, enabled):
    """Flags label the injected FU decision, not instruction execution evidence."""
    from env.sequences import InjectRedirectSequence
    from env.transactions import RedirectTxn
    env = ftime_frontend
    env.set_bp_context_flush_enable(bpu_flush_enable=enabled, ubtb_flush_enable=1)
    env.step(16)
    count = len(env.bpu_flush_observer.transactions)
    _, registered, consumed = _pulse(env, bpu=needs_flush(flags))
    assert registered['phase1'] == needs_flush(flags)
    assert consumed['state'] == 0
    assert InjectRedirectSequence(RedirectTxn(0x80000100, 'fencetime_no_phase1', 2000)).run(env)
    for _ in range(300):
        env.step(1)
        sample = env._ftime_capture()
        assert sample['state'] == sample['context_flush'] == sample['bpu_flushing'] == 0
    assert len(env.bpu_flush_observer.transactions) == count
    assert not env.monitor.get_errors(), env.monitor.get_errors()


@rtl_test
@pytest.mark.function_points("FTIME-27", "FTIME-32", "FTIME-36")
def test_fencetime_frontend_repeated_masks_and_requests(ftime_frontend):
    env = ftime_frontend
    for enables, mask in [({'ubtb_flush_enable': 1}, 0x1B),
                          ({'ubtb_flush_enable': 0, 'tage_flush_enable': 1}, 0x59),
                          ({'ubtb_flush_enable': 1}, 0x1B)]:
        env.set_bp_context_flush_enable(bpu_flush_enable=1, **enables)
        env.step(16)
        assert env._ftime_capture()['state'] == 0
        _, _, consumed = _pulse(env, bpu=1)
        assert consumed['state'] == 1 and consumed['mask'] == mask
        _redirect_and_finish(env, expected_mask=mask)
        env.step(32)
        for no_request in (0, 1):
            _, _, consumed = _pulse(env, bpu=needs_flush(no_request))
            assert consumed['state'] == 0


@pytest.fixture(scope="module")
def ftime_dispatch(tmp_path_factory):
    dut = component("Dispatch", tmp_path_factory.mktemp("fencetime_dispatch"))
    require_pins(dut, inputs=("io_enqRob_canAccept", "io_enqRob_isEmpty",
                             "io_fromRename_0_bits_waitForward", "io_fromRename_0_bits_blockBackward"),
                 outputs=("io_enqRob_req_0_valid", "io_enqRob_req_1_valid"))
    return dut


def _dispatch_inputs(dut, fence_type, *, empty, younger=False):
    cycle = {name: 1 for name in dut.inputs if name.endswith("_ready")}
    cycle.update(io_enqRob_canAccept=1, io_enqRob_isEmpty=int(empty),
                 io_toLsqEnqCtrl_lsqEnqIO_canAccept=1,
                 io_renameIn_0_valid=1, io_renameIn_0_bits_fuType=fence_type,
                 io_fromRename_0_valid=1, io_fromRename_0_bits_fuType=fence_type,
                 io_fromRename_0_bits_fuOpType=FENCETIME,
                 io_fromRename_0_bits_waitForward=1,
                 io_fromRename_0_bits_blockBackward=1,
                 io_fromRename_0_bits_flushPipe=1,
                 io_fromRename_0_bits_firstUop=1,
                 io_fromRename_0_bits_lastUop=1,
                 io_fromRename_0_bits_numWB=1)
    if younger:
        # Use another Fence type as the younger instruction, but without its
        # own waitForward/blockBackward, so only the older barrier can block it.
        cycle.update(io_renameIn_1_valid=1, io_renameIn_1_bits_fuType=fence_type,
                     io_fromRename_1_valid=1, io_fromRename_1_bits_fuType=fence_type,
                     io_fromRename_1_bits_fuOpType=FENCEI,
                     io_fromRename_1_bits_firstUop=1, io_fromRename_1_bits_lastUop=1,
                     io_fromRename_1_bits_numWB=1)
    return cycle


@rtl_test
@pytest.mark.function_points("FTIME-11", "FTIME-12", "FTIME-14")
def test_fencetime_dispatch_older_and_younger_barriers(ftime_decode, ftime_dispatch, request):
    """Actual Dispatch, with ROB occupancy driven through its real interface."""
    annotate(request, "dispatch_component_partial_rob")
    decoded = _decode(ftime_decode, [encoding(0)])[0][0]
    fence_type = _ctrl(decoded, "fuType")
    busy = _dispatch_inputs(ftime_dispatch, fence_type, empty=False, younger=True)
    empty = _dispatch_inputs(ftime_dispatch, fence_type, empty=True, younger=True)
    samples = ftime_dispatch.run([{"reset": 1}, {}] + [busy] * 5 + [empty] + [busy] * 3)
    for before, _ in samples[2:7]:
        assert before["io_enqRob_req_0_valid"] == 0
        assert before["io_enqRob_req_1_valid"] == 0
    assert samples[7][0]["io_enqRob_req_0_valid"] == 1, "barrier must dispatch once ROB is empty"
    assert samples[7][0]["io_enqRob_req_1_valid"] == 0, "younger lane must not cross blockBackward"
    for before, _ in samples[8:]:
        assert before["io_enqRob_req_0_valid"] == before["io_enqRob_req_1_valid"] == 0
