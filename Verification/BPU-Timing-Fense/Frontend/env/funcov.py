from __future__ import annotations

import os


_BPU_SUBPRED_SAMPLE_STRIDE = 32


def _dut(recorder):
    return getattr(getattr(recorder, "env", None), "dut", None)


def _read(recorder, name: str, default: int = 0) -> int:
    dut = _dut(recorder)
    if dut is None:
        return int(default)
    return recorder._read_dut_signal(dut, name, default)


def _read_first(recorder, names) -> int | None:
    dut = _dut(recorder)
    if dut is None:
        return None
    return recorder._read_first_dut_signal(dut, names)


def _count_truthy(values) -> int:
    return sum(1 for value in values if int(value or 0) != 0)


def _classify_block_pos(pc: int) -> str:
    halfword = (int(pc) & 0x3F) >> 1
    if halfword <= 1:
        return "head"
    if halfword >= 30:
        return "tail"
    return "mid"


def _classify_cfi_kind(instr: int, is_rvc: bool) -> str:
    instr = int(instr) & 0xFFFFFFFF
    if bool(is_rvc):
        raw16 = instr & 0xFFFF
        quadrant = raw16 & 0x3
        funct3 = (raw16 >> 13) & 0x7
        if quadrant == 0x1 and funct3 in {0x5, 0x1}:
            return "jal"
        if quadrant == 0x1 and funct3 in {0x6, 0x7}:
            return "branch"
        if quadrant == 0x2 and funct3 == 0x4 and ((raw16 >> 2) & 0x1F) == 0:
            return "jalr"
        return "non_cfi"

    opcode = instr & 0x7F
    if opcode == 0x63:
        return "branch"
    if opcode == 0x6F:
        return "jal"
    if opcode == 0x67:
        return "jalr"
    return "non_cfi"


def _sample_ifu_cfvec_coverage(recorder, cycle: int, slot: int, pc: int, instr: int, is_rvc: bool) -> None:
    size_bin = "rvc_seen" if bool(is_rvc) else "rvi_seen"
    pos_bin = _classify_block_pos(int(pc))
    cfi_bin = _classify_cfi_kind(int(instr), bool(is_rvc))
    evidence = {
        "event": "cfvec",
        "slot": int(slot),
        "pc": int(pc),
        "instr": int(instr) & 0xFFFFFFFF,
        "is_rvc": int(bool(is_rvc)),
        "block_pos": pos_bin,
        "cfi_kind": cfi_bin,
    }

    recorder.mark("ifu_instr_size_type", size_bin, cycle, evidence)
    recorder.mark("ifu_fetch_block_position", pos_bin, cycle, evidence)
    recorder.mark("ifu_cfi_decode_type", cfi_bin, cycle, evidence)

    if bool(is_rvc):
        recorder._ifu_seen_rvc = True
        recorder.mark("ifu_boundary_event", "rvc_start", cycle, evidence)
    else:
        recorder._ifu_seen_rvi = True
        recorder.mark("ifu_boundary_event", "rvi_start", cycle, evidence)

    if recorder._ifu_seen_rvc and recorder._ifu_seen_rvi:
        recorder.mark("ifu_instr_size_type", "mixed_rvi_rvc_seen", cycle, evidence)

    last = getattr(recorder, "_ifu_last_cfvec", None)
    if last is not None:
        last_pc = int(last.get("pc", 0))
        last_is_rvc = bool(last.get("is_rvc", 0))
        expected_step = 2 if last_is_rvc else 4
        actual_step = int(pc) - last_pc
        if 0 < actual_step <= 4:
            if actual_step == expected_step:
                recorder.mark(
                    "ifu_pc_step_type",
                    "step_2b_rvc" if last_is_rvc else "step_4b_rvi",
                    cycle,
                    {**evidence, "last_pc": last_pc, "actual_step": actual_step},
                )
                recorder.mark(
                    "ifu_pc_step_type",
                    "mixed_no_gap_no_dup",
                    cycle,
                    {**evidence, "last_pc": last_pc, "actual_step": actual_step},
                )
            if not last_is_rvc and actual_step == 4:
                recorder.mark(
                    "ifu_boundary_event",
                    "rvi_high_half_suppressed",
                    cycle,
                    {**evidence, "last_pc": last_pc},
                )
    recorder._ifu_last_cfvec = {"pc": int(pc), "is_rvc": int(bool(is_rvc)), "slot": int(slot)}


def _slot_half_region(slot: int) -> str:
    return "front" if int(slot) < 4 else "back"


def sample_cfvec_coverage(recorder, env, cycle: int) -> None:
    dut = getattr(env, "dut", None)
    if dut is None:
        return

    valid_slots: list[int] = []
    saw_cfi = False
    for slot in range(8):
        base = f"io_backend_cfVec_{slot}_"
        if recorder._read_dut_signal(dut, base + "valid", 0) != 1:
            continue

        valid_slots.append(slot)
        pc = int(recorder._read_dut_signal(dut, base + "bits_pc", 0))
        instr = int(recorder._read_dut_signal(dut, base + "bits_instr", 0)) & 0xFFFFFFFF
        is_rvc = bool(recorder._read_dut_signal(dut, base + "bits_isRvc", 0))
        pred_taken = bool(recorder._read_dut_signal(dut, base + "bits_predTaken", 0))
        ex_sum = (
            recorder._read_dut_signal(dut, base + "bits_exceptionVec_1", 0)
            + recorder._read_dut_signal(dut, base + "bits_exceptionVec_2", 0)
            + recorder._read_dut_signal(dut, base + "bits_exceptionVec_12", 0)
            + recorder._read_dut_signal(dut, base + "bits_exceptionVec_19", 0)
            + recorder._read_dut_signal(dut, base + "bits_exceptionVec_20", 0)
        )
        instr = recorder._recover_unavailable_instr(env, int(pc), int(instr), bool(is_rvc), int(ex_sum))
        _sample_ifu_cfvec_coverage(recorder, cycle, slot, pc, instr, is_rvc)

        fetch_path = recorder._infer_fetch_path(env, pc, cycle)
        recorder.mark("fetch_path_type", fetch_path, cycle, {"pc": pc})

        opcode = instr & 0x7F
        if not is_rvc and opcode == 0x6F:
            saw_cfi = True
            recorder.mark("bpu_basic_pred_type", "direct_jmp", cycle, {"pc": pc, "instr": instr})
        elif not is_rvc and opcode == 0x63:
            saw_cfi = True
            branch_bin = "cond_taken" if pred_taken else "cond_nt"
            recorder.mark(
                "bpu_basic_pred_type",
                branch_bin,
                cycle,
                {"pc": pc, "instr": instr, "pred_taken": pred_taken},
            )

        recorder._sample_exception_slot(dut, base, slot, pc, cycle, fetch_path)

    if valid_slots and not saw_cfi:
        recorder.mark("bpu_basic_pred_type", "seq_no_cfi", cycle, {"slot_count": len(valid_slots)})

    if valid_slots and recorder._reset_release_cycle is not None and not recorder._boot_recorded:
        recorder.mark(
            "reset_boot_path",
            "seen",
            cycle,
            {"reset_release_cycle": recorder._reset_release_cycle, "slot_count": len(valid_slots)},
        )
        recorder._boot_recorded = True


def sample_ftq_coverage(recorder, env, cycle: int) -> None:
    if recorder._reset_release_cycle is None:
        return

    backend_cfg = getattr(getattr(env, "config", None), "backend", None)
    ftq_size = int(getattr(backend_cfg, "ftq_size", 64) or 64)
    bpu_flag = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_ftq.bpuPtr_ptrs_0_flag",
            "Frontend_top.Frontend.ftq.bpuPtr_ptrs_0_flag",
        ),
    )
    bpu_value = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_ftq.bpuPtr_ptrs_0_value",
            "Frontend_top.Frontend.ftq.bpuPtr_ptrs_0_value",
        ),
    )
    commit_flag = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_ftq.commitPtr_ptrs_0_flag",
            "Frontend_top.Frontend.ftq.commitPtr_ptrs_0_flag",
        ),
    )
    commit_value = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_ftq.commitPtr_ptrs_0_value",
            "Frontend_top.Frontend.ftq.commitPtr_ptrs_0_value",
        ),
    )
    if None in (bpu_flag, bpu_value, commit_flag, commit_value):
        return

    occupancy = recorder._circular_distance(
        int(bpu_flag),
        int(bpu_value),
        int(commit_flag),
        int(commit_value),
        int(ftq_size),
    )
    evidence = {
        "event": "ftq_pointer_distance",
        "occupancy": int(occupancy),
        "size": int(ftq_size),
        "bpu_ptr": [int(bpu_flag), int(bpu_value)],
        "commit_ptr": [int(commit_flag), int(commit_value)],
    }
    if occupancy <= 0:
        recorder._mark_ftq_state("empty", cycle, evidence)
    if occupancy >= (ftq_size * 3) // 4:
        recorder._mark_ftq_state("near_full", cycle, evidence)
    if occupancy >= ftq_size - 1:
        recorder._mark_ftq_state("full", cycle, evidence)


def sample_backend_redirect_coverage(recorder, env, cycle: int) -> None:
    target = _read(recorder, "io_backend_toFtq_redirect_bits_target", 0)
    offset = _read(recorder, "io_backend_toFtq_redirect_bits_ftqOffset", 0)
    evidence = {"event": "backend_redirect", "target_pc": int(target), "ftq_offset": int(offset)}

    recorder.mark(
        "bpu_backend_redirect_target_align",
        "word" if (int(target) & 0x3) == 0 else "halfword_only",
        cycle,
        evidence,
    )
    if (int(target) & 0x1) == 0:
        recorder.mark("bpu_backend_redirect_target_align", "halfword", cycle, evidence)

    if int(offset) <= 0:
        offset_bin = "head"
    elif int(offset) >= 7:
        offset_bin = "tail"
    else:
        offset_bin = "mid"
    recorder.mark("bpu_backend_redirect_offset", offset_bin, cycle, evidence)


def sample_bpu_to_ftq_coverage(recorder, env, cycle: int) -> None:
    valid = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu_to_ftq_valid",
            "Frontend_top.Frontend.inner_bpu.io_toFtq_prediction_valid",
            "Frontend_top.Frontend._inner_bpu_io_toFtq_prediction_valid",
            "Frontend_top.Frontend.inner_bpu.io_out_valid",
        ),
    )
    ready = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu_to_ftq_ready",
            "Frontend_top.Frontend.inner_bpu.io_toFtq_prediction_ready",
            "Frontend_top.Frontend._inner_bpu_io_toFtq_prediction_ready",
            "Frontend_top.Frontend.inner_ftq.io_fromBpu_ready",
        ),
    )
    if valid != 1 or ready != 1:
        return

    offset = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu_to_ftq_bits_takenCfiOffset",
            "Frontend_top.Frontend.inner_bpu.io_toFtq_prediction_bits_endPosition",
            "Frontend_top.Frontend._inner_bpu_io_toFtq_prediction_bits_endPosition",
            "Frontend_top.Frontend.inner_bpu.io_out_bits_takenCfiOffset",
        ),
    )
    target = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu_to_ftq_bits_target",
            "Frontend_top.Frontend.inner_bpu.s3_s1Prediction_target_addr",
            "Frontend_top.Frontend.inner_bpu.io_out_bits_target",
        ),
    )
    evidence = {"event": "bpu_to_ftq", "offset": offset, "target": target}
    if offset is not None:
        if int(offset) <= 0:
            recorder.mark("bpu_internal_prediction_offset", "head", cycle, evidence)
        elif int(offset) >= 7:
            recorder.mark("bpu_internal_prediction_offset", "tail", cycle, evidence)
        else:
            recorder.mark("bpu_internal_prediction_offset", "mid", cycle, evidence)
    if target is not None:
        recorder.mark(
            "bpu_internal_prediction_target_align",
            "word" if (int(target) & 0x3) == 0 else "halfword_only",
            cycle,
            evidence,
        )
        if (int(target) & 0x1) == 0:
            recorder.mark("bpu_internal_prediction_target_align", "halfword", cycle, evidence)


def sample_bpu_v3_basic_prediction_coverage(recorder, env, cycle: int) -> None:
    s3_valid = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu.s3_valid",
            "Frontend_top.Frontend.bpu.s3_valid",
        ),
    )
    if s3_valid != 1:
        return

    taken = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu.s3_s1Prediction_taken",
            "Frontend_top.Frontend.bpu.s3_s1Prediction_taken",
        ),
    )
    cfi_pos = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu.s3_prediction_cfiPosition",
            "Frontend_top.Frontend.bpu.s3_prediction_cfiPosition",
        ),
    )
    target = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu.s3_prediction_target_addr",
            "Frontend_top.Frontend.inner_bpu.s3_s1Prediction_target_addr",
        ),
    )
    start_pc = _read_first(
        recorder,
        ("Frontend_top.Frontend.inner_bpu.s3_startPc_dup_0_addr",),
    )
    branch_type = _read_first(
        recorder,
        ("Frontend_top.Frontend.inner_bpu.s3_prediction_attribute_branchType",),
    )
    first_taken = [
        _read_first(recorder, (f"Frontend_top.Frontend.inner_bpu.s3_firstTakenBranchOH_{slot}",))
        for slot in range(8)
    ]
    if taken is None:
        return

    evidence = {"event": "bpu_v3_s3", "taken": int(taken)}
    recorder.mark("bpu_v3_prediction_direction", "taken" if int(taken) else "not_taken", cycle, evidence)
    if branch_type is not None and 0 <= int(branch_type) <= 3:
        recorder.mark("bpu_v3_branch_type", str(int(branch_type)), cycle, {**evidence, "branch_type": int(branch_type)})
    if target is not None:
        target = int(target)
        recorder.mark("bpu_v3_target_align", "word" if (target & 3) == 0 else "halfword_only", cycle, {**evidence, "target": target})
        if start_pc is not None and (int(start_pc) & ~0x1F) != (target & ~0x1F):
            recorder.mark("bpu_v3_fetch_block_boundary", "target_next_block", cycle, {**evidence, "start_pc": int(start_pc), "target": target})
    if int(taken) == 0:
        recorder.mark("bpu_v3_basic_flow", "no_cfi", cycle, evidence)
    elif cfi_pos is not None:
        cfi_slot = int(cfi_pos) >> 2
        evidence = {**evidence, "cfi_pos": int(cfi_pos), "cfi_slot": cfi_slot}
        recorder.mark("bpu_v3_basic_flow", "has_cfi", cycle, evidence)
        recorder.mark("bpu_v3_taken_slot_half", _slot_half_region(cfi_slot), cycle, evidence)
        recorder.mark("bpu_v3_cfi_offset_half", _slot_half_region(cfi_slot), cycle, evidence)
        recorder.mark(
            "bpu_v3_cfi_offset_region",
            "head" if int(cfi_pos) == 0 else "tail" if int(cfi_pos) >= 15 else "mid",
            cycle,
            evidence,
        )
        if cfi_slot >= 7 or any(value == 1 for value in first_taken[7:]):
            recorder.mark("bpu_v3_fetch_block_boundary", "branch_tail", cycle, evidence)


def _classify_ubtb_cfi_pos(position: int) -> str:
    # CfiPositionWidth=5 covers a 64B fetch block as halfword indices 0..31.
    # Match IFU block-head encoding: the first RVI/RVC slots (pos 0/1) are head.
    # Closure evidence showed block-start Direct CFIs sampled as pos=1.
    pos = int(position)
    if pos <= 1:
        return "head"
    if pos >= 15:
        return "tail"
    return "mid"


def sample_ubtb_subpredictor_coverage(recorder, cycle: int) -> None:
    """Sample uBTB lookup/prediction bins from the S1 prediction path.

    The older sampler mixed train-side `t1_hit` with prediction payload bits and
    also recorded stale payload values on misses.  Gate payload bins on a real
    S1 hit, and keep hit/miss tied to `s1_fire`.
    """
    s1_fire = _read_first(
        recorder,
        ("Frontend_top.Frontend.inner_bpu.ubtb.io_stageCtrl_s1_fire",),
    )
    if s1_fire != 1:
        return

    s1_hit = _read_first(
        recorder,
        (
            "Frontend_top.Frontend.inner_bpu.ubtb.s1_hit",
            "Frontend_top.Frontend.inner_bpu.ubtb.io_prediction_bits_taken",
        ),
    )
    if s1_hit is None:
        # Compatibility fallback for older observation builds.
        t1_hit = _read_first(
            recorder,
            ("Frontend_top.Frontend.inner_bpu.ubtb.t1_hit",),
        )
        if t1_hit is None:
            return
        recorder.mark(
            "bpu_subpred_ubtb_hit",
            "hit" if t1_hit else "miss",
            cycle,
            {"hit": int(t1_hit), "source": "t1_hit"},
        )
        return

    hit = int(s1_hit) != 0
    recorder.mark(
        "bpu_subpred_ubtb_hit",
        "hit" if hit else "miss",
        cycle,
        {"hit": int(hit), "source": "s1_hit"},
    )
    if not hit:
        return

    ubtb_pos = _read_first(
        recorder,
        ("Frontend_top.Frontend.inner_bpu.ubtb.io_prediction_bits_cfiPosition",),
    )
    ubtb_type = _read_first(
        recorder,
        ("Frontend_top.Frontend.inner_bpu.ubtb.io_prediction_bits_attribute_branchType",),
    )
    if ubtb_pos is not None:
        recorder.mark(
            "bpu_subpred_ubtb_cfi_pos",
            _classify_ubtb_cfi_pos(ubtb_pos),
            cycle,
            {"cfi_position": int(ubtb_pos)},
        )
    if ubtb_type is not None and 0 <= int(ubtb_type) <= 3:
        recorder.mark(
            "bpu_subpred_ubtb_branch_type",
            str(int(ubtb_type)),
            cycle,
            {"branch_type": int(ubtb_type)},
        )


def sample_bpu_subpredictor_coverage(recorder, env, cycle: int) -> None:
    # All predictor metadata is optional so this sampler remains compatible
    # with older generated Frontend bindings.  The observation DUT exports
    # the names below and therefore turns internal state into functional bins.
    def first(names):
        return _read_first(recorder, names)

    def indexed(prefix: str, field: str, count: int):
        return [first((f"Frontend_top.Frontend.inner_bpu.{prefix}_{i}_{field}",)) for i in range(count)]

    # uBTB lookup/prediction uses a handful of cheap S1 signals. Sample it on
    # every cycle so directed closure tests do not miss sparse hits.
    sample_ubtb_subpredictor_coverage(recorder, cycle)

    # The remaining metadata belongs to the s3 prediction transaction.  Avoid
    # scanning hundreds of optional exports while BPU has no valid s3
    # transaction.
    s3_valid = first(("Frontend_top.Frontend.inner_bpu.s3_valid",))
    if s3_valid != 1:
        return

    # SC selection can be a single valid transaction. Sampling it only in
    # phase 4 of the wide metadata sweep missed real s3_scUsed pulses.
    # These sixteen cheap pins are sampled on every valid S3 transaction.
    used = [first((f"Frontend_top.Frontend.inner_bpu.s3_scUsed_{i}",)) for i in range(8)]
    taken = [first((f"Frontend_top.Frontend.inner_bpu.s3_scTakenMask_{i}",)) for i in range(8)]
    if any(v is not None for v in used):
        n = sum(int(v or 0) != 0 for v in used)
        recorder.mark('bpu_subpred_sc_used', 'yes' if n else 'no', cycle, {'used': used})
        recorder.mark('bpu_subpred_sc_used_count', 'zero' if n == 0 else 'single' if n == 1 else 'multi', cycle, {'used': used})
    if any(v is not None for v in taken):
        n = sum(int(v or 0) != 0 for v in taken)
        recorder.mark('bpu_subpred_sc_taken', 'taken' if n else 'not_taken', cycle, {'taken': taken})
        recorder.mark('bpu_subpred_sc_taken_count', 'zero' if n == 0 else 'single' if n == 1 else 'multi', cycle, {'taken': taken})

    # Sample one predictor family periodically from valid transactions.  A
    # typical directed training case contains thousands of s3 transactions;
    # spacing the wide internal-DPI reads keeps coverage collection practical.
    stride = max(1, int(os.getenv("TB_FUNCOV_SUBPRED_STRIDE", str(_BPU_SUBPRED_SAMPLE_STRIDE))))
    if int(cycle) % stride:
        return
    phase = (int(cycle) // _BPU_SUBPRED_SAMPLE_STRIDE) % 6
    if phase == 0:
        hits = [v for v in indexed("s3_abtbMeta_entries", "hit", 4) if v is not None]
        if hits:
            n = sum(int(v) != 0 for v in hits); recorder.mark("bpu_subpred_abtb_hit_count", "zero" if n == 0 else "single" if n == 1 else "multi", cycle, {"hits": hits})
    elif phase == 1:
        hits = indexed("s3_utageMeta_abtbResult", "hit", 4)
        pred = indexed("s3_utageMeta_abtbResult", "predTaken", 4)
        ctr = indexed("s3_utageMeta_abtbResult", "takenCtr_value", 4)
        if any(v is not None for v in hits):
            n = sum(int(v or 0) != 0 for v in hits); recorder.mark("bpu_subpred_utage_hit_count", "zero" if n == 0 else "single" if n == 1 else "multi", cycle, {"hits": hits})
            for i, value in enumerate(pred):
                if value is not None: recorder.mark("bpu_subpred_utage_taken", "taken" if value else "not_taken", cycle, {"slot": i, "pred_taken": value})
            for i, value in enumerate(ctr):
                if value is not None:
                    value = int(value); recorder.mark("bpu_subpred_utage_ctr", "strong_nt" if value <= 0 else "strong_taken" if value >= 3 else "weak", cycle, {"slot": i, "counter": value})
    elif phase == 2:
        taken = indexed("s3_mbtbResult", "bits_taken", 8)
        target = indexed("s3_mbtbResult", "bits_target_addr", 8)
        if any(v is not None for v in taken):
            n = sum(int(v or 0) != 0 for v in taken); recorder.mark("bpu_subpred_mbtb_taken_count", "zero" if n == 0 else "single" if n == 1 else "multi", cycle, {"taken": taken})
            for i, value in enumerate(taken):
                if value is not None:
                    recorder.mark("bpu_subpred_mbtb_taken", "taken" if value else "not_taken", cycle, {"slot": i, "taken": value})
                    if target[i] is not None: recorder.mark("bpu_subpred_mbtb_target_align", "word" if (int(target[i]) & 3) == 0 else "halfword_only", cycle, {"slot": i, "target": target[i]})
    elif phase == 3:
        use = indexed("s3_resolveMeta_tage_r_entries", "useProvider", 8)
        table = indexed("s3_resolveMeta_tage_r_entries", "providerTableIdx", 8)
        ctr = indexed("s3_resolveMeta_tage_r_entries", "providerTakenCtr_value", 8)
        alt = indexed("s3_resolveMeta_tage_r_entries", "altOrBasePred", 8)
        has_alt = [
            first((
                "Frontend_top.Frontend.inner_bpu.tage.hasAlt" if i == 0
                else f"Frontend_top.Frontend.inner_bpu.tage.hasAlt_{i}",
            ))
            for i in range(8)
        ]
        if any(v is not None for v in use):
            n = sum(int(v or 0) != 0 for v in use)
            recorder.mark("bpu_subpred_tage_use_provider", "yes" if n else "no", cycle, {"use_provider": use})
            recorder.mark("bpu_subpred_tage_provider_count", "zero" if n == 0 else "single" if n == 1 else "multi", cycle, {"use_provider": use})
            recorder.mark("bpu_subpred_tage_resolve_provider", "seen", cycle, {"use_provider": use})
            for i, value in enumerate(table):
                if value is not None and 0 <= int(value) <= 7: recorder.mark("bpu_subpred_tage_provider_table", str(int(value)), cycle, {"slot": i, "table": value})
            for i, value in enumerate(ctr):
                if value is not None:
                    value = int(value); recorder.mark("bpu_subpred_tage_provider_ctr", "strong_nt" if value <= 0 else "strong_taken" if value >= 3 else "weak", cycle, {"slot": i, "counter": value})
            for i, value in enumerate(alt):
                if value is not None: recorder.mark("bpu_subpred_tage_alt_or_base", "alt" if value else "base", cycle, {"slot": i, "alt_or_base": value})
            if any(value is not None for value in has_alt):
                n = sum(int(value or 0) != 0 for value in has_alt)
                recorder.mark("bpu_subpred_tage_alt_count", "zero" if n == 0 else "single" if n == 1 else "multi", cycle, {"has_alt": has_alt})
    elif phase == 4:
        pass  # SC already sampled above; do not double-count phase 4.
    else:
        hit = first(("Frontend_top.Frontend.inner_bpu.ittage.io_prediction_hit",))
        provided = first(("Frontend_top.Frontend.inner_bpu.ittage.s3_provided",))
        provider = first(("Frontend_top.Frontend.inner_bpu.ittage.s3_provider",))
        ctr = first(("Frontend_top.Frontend.inner_bpu.ittage.s3_providerCnt_value",))
        alt = first(("Frontend_top.Frontend.inner_bpu.ittage.s3_altProvided",))
        differs = first(("Frontend_top.Frontend.inner_bpu.ittage.io_meta_altDiffers", "Frontend_top.Frontend.inner_bpu.io_toFtq_meta_bits_resolveMeta_ittage_altDiffers"))
        if hit is not None: recorder.mark("bpu_subpred_ittage_hit", "hit" if hit else "miss", cycle, {"hit": hit})
        if provided is not None: recorder.mark("bpu_subpred_ittage_provided", "yes" if provided else "no", cycle, {"provided": provided})
        if provider is not None and 0 <= int(provider) <= 7: recorder.mark("bpu_subpred_ittage_provider", str(int(provider)), cycle, {"provider": provider})
        if ctr is not None:
            value = int(ctr); recorder.mark("bpu_subpred_ittage_provider_ctr", "strong_nt" if value <= 0 else "strong_taken" if value >= 3 else "weak", cycle, {"counter": value})
        if alt is not None: recorder.mark("bpu_subpred_ittage_alt_provided", "yes" if alt else "no", cycle, {"alt_provided": alt})
        if differs is not None: recorder.mark("bpu_subpred_ittage_alt_differs", "yes" if differs else "no", cycle, {"alt_differs": differs})
        ras_action = first(("Frontend_top.Frontend.inner_bpu.s3_s1Prediction_attribute_rasAction", "Frontend_top.Frontend.inner_bpu.ubtb.io_prediction_bits_attribute_rasAction"))
        if ras_action is not None and 0 <= int(ras_action) <= 3: recorder.mark("bpu_subpred_ras_action", str(int(ras_action)), cycle, {"ras_action": ras_action})
