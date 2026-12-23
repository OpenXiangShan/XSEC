"""Shared DUT stimulus migrated from the former combined BPU refresh suite."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .api import (
    api_Frontend_arm_bpu_context_flush,
    api_Frontend_capture_frontend_stall_snapshot,
    api_Frontend_set_bp_ctrl_enable,
)
from .bpu_predictor_flush_whitebox import (
    PROFILES,
    FullFrontendPredictorFlushProbe,
    PredictorFlushStimulusBlocked,
)
from .bpu_history_flush_whitebox import (
    BpuHistoryFlushProbe,
    HistoryFlushStimulusBlocked,
)
from .sequences import (
    InjectRedirectSequence,
    LoadGoldenTraceSequence,
    LoadProgramSequence,
    RunUntilCommitSequence,
    RunUntilGoldenTraceCompleteSequence,
)
from .transactions import CommitTarget, GoldenTraceSource, ProgramImage, RedirectTxn


_BASE = 0x80000000
_POST_RESET_BASE = 0x81000000
_NOP = 0x00000013
_WFI = 0x10500073
_ITTAGE_TARGET_COUNT = 96
_ITTAGE_BLOCK_WORDS = 8


def _ittage_idle_pc(base_addr):
    # The indirect training image is larger than the shared 512-word image.
    return int(base_addr) + (_ITTAGE_TARGET_COUNT * _ITTAGE_BLOCK_WORDS + 4 + 16) * 4


def _branch(funct3: int, offset: int) -> int:
    imm = int(offset) & 0x1FFF
    return (
        (((imm >> 12) & 1) << 31)
        | (((imm >> 5) & 0x3F) << 25)
        | (1 << 15)
        | ((int(funct3) & 0x7) << 12)
        | (((imm >> 1) & 0xF) << 8)
        | (((imm >> 11) & 1) << 7)
        | 0x63
    )


def _jal(offset: int) -> int:
    imm = int(offset) & 0x1FFFFF
    return (
        (((imm >> 20) & 1) << 31)
        | (((imm >> 1) & 0x3FF) << 21)
        | (((imm >> 11) & 1) << 20)
        | (((imm >> 12) & 0xFF) << 12)
        | 0x6F
    )


def _jal_rd(rd: int, offset: int) -> int:
    return _jal(offset) | ((int(rd) & 0x1F) << 7)


def _jalr(rd: int, rs1: int, offset: int = 0) -> int:
    return (
        ((int(offset) & 0xFFF) << 20)
        | ((int(rs1) & 0x1F) << 15)
        | ((int(rd) & 0x1F) << 7)
        | 0x67
    )


def _auipc(rd: int, imm20: int) -> int:
    return ((int(imm20) & 0xFFFFF) << 12) | ((int(rd) & 0x1F) << 7) | 0x17


def _addi(rd: int, rs1: int, imm: int) -> int:
    return (
        ((int(imm) & 0xFFF) << 20)
        | ((int(rs1) & 0x1F) << 15)
        | ((int(rd) & 0x1F) << 7)
        | 0x13
    )


def _image(words: list[int], base_addr: int = _BASE) -> ProgramImage:
    return ProgramImage(
        payload=b"".join((int(word) & 0xFFFFFFFF).to_bytes(4, "little") for word in words),
        base_addr=int(base_addr),
    )


def _standard_training_image(base_addr: int = _BASE) -> ProgramImage:
    words = [_NOP] * 512
    for index in range(0, 500, 2):
        words[index] = _branch(0 if (index // 2) % 2 == 0 else 1, 8)
    words[-1] = _jal(-(len(words) - 1) * 4)
    # Trailing NOP pad: post-flush isolated lookups without immediate taken-CFI training.
    words.extend([_NOP] * 128)
    words.append(_jal(-128 * 4))
    return _image(words, base_addr)


def _training_idle_pc(base_addr: int = _POST_RESET_BASE) -> int:
    """First PC of the post-image NOP pad in `_standard_training_image`."""
    return int(base_addr) + 512 * 4


def _power_on_idle_image() -> ProgramImage:
    return _image([_jal(0)] + [_NOP] * 63, _BASE)


def _resync_to_training_entry(
    env, reason: str, *, context_rebase: bool, target_pc: int,
    golden_source: GoldenTraceSource | None = None,
    immediate_redirect: bool = False,
    flush_on_drive: bool = False,
) -> None:
    before = len(env.bpu_flush_observer.transactions)
    def wait_for_context():
        # Wait before arming/replacing the oracle: the old program must first
        # provide the live FTQ origin required by redirect queue recovery.
        for _ in range(4096):
            if env.backend_model._latest_non_stale_redirect_drive_context() is not None:
                break
            env.step(1)
        else:
            snapshot = api_Frontend_capture_frontend_stall_snapshot(env)
            raise PredictorFlushStimulusBlocked(
                f'{reason}: no live FTQ context before training redirect; '
                f'stall_snapshot={json.dumps(snapshot, default=str)}')
    if context_rebase or flush_on_drive:
        wait_for_context()
    if context_rebase:
        api_Frontend_arm_bpu_context_flush(
            env,
            ubtb_flush_enable=0,
            abtb_flush_enable=0,
            mbtb_flush_enable=0,
            tage_flush_enable=0,
            sc_flush_enable=0,
            ittage_flush_enable=0,
            ras_flush_enable=0,
        )
        # Arming advances several cycles and can retire the previous origin.
        # Recheck before attaching the new oracle, then inject without stepping.
        wait_for_context()
    if golden_source is not None:
        LoadGoldenTraceSequence(golden_source).run(env)
    redirect_options = {}
    if immediate_redirect:
        redirect_options["delay_cycles"] = 0
    if flush_on_drive:
        redirect_options["flush_on_drive"] = True
    recovered = InjectRedirectSequence(
        RedirectTxn(target_pc=int(target_pc), reason=str(reason), max_cycles=4096),
        **redirect_options,
    ).run(env)
    if not recovered:
        snapshot = api_Frontend_capture_frontend_stall_snapshot(env)
        raise AssertionError(
            f"{reason}: redirect recovery timed out after 4096 cycles "
            f"waiting for PC {int(target_pc):#x}; "
            f"stall_snapshot={json.dumps(snapshot, default=str)}"
        )
    if context_rebase:
        _wait_for_transaction(env, before)


def _train_standard(
    env,
    *,
    phase: int,
    base_addr: int,
    commits: int = 320,
    initial_context_rebase: bool = False,
) -> int:
    env.backend_model.set_golden_trace(None)
    LoadProgramSequence(image=_standard_training_image(base_addr), step_cycles=1).run(env)
    if initial_context_rebase:
        _resync_to_training_entry(
            env,
            f"standard_predictor_training_{phase}_resync",
            context_rebase=True,
            target_pc=base_addr,
        )
    completed = RunUntilCommitSequence(
        CommitTarget(target_count=int(commits), max_cycles=50000)
    ).run(env)
    assert completed >= int(commits)
    return int(base_addr) + 0x100


def _trace_item(pc: int, instr: int, *, taken: bool, target: int) -> dict:
    opcode = int(instr) & 0x7F
    if opcode == 0x63:
        kind = "branch"
    elif opcode == 0x67:
        rd = (int(instr) >> 7) & 0x1F
        rs1 = (int(instr) >> 15) & 0x1F
        kind = "ret" if rs1 in (1, 5) and rd not in (1, 5) else "jump_indirect"
    elif opcode == 0x6F:
        kind = "jump"
    else:
        kind = "normal"
    return {
        "pc": hex(int(pc)),
        "instr": hex(int(instr) & 0xFFFFFFFF),
        "size": 4,
        "kind": kind,
        "taken": bool(taken),
        "target_pc": hex(int(target)),
    }


def _utage_training_program(base_addr, outcomes, *, branch_sites=1):
    """Build a real branch ring, including halfword-aligned branch positions."""
    if not 1 <= branch_sites <= 64:
        raise ValueError('branch_sites must be between 1 and 64')
    # A 24-byte slot leaves room for a branch at offsets 0/2/4/6 and both
    # successor JALs. All targets are instruction boundaries, including RVC
    # alignment, and the parking area remains at base + 512 * 4.
    pcs = [base_addr + site * 24 + 2 * (site % 4) for site in range(branch_sites)]
    payload = bytearray(b'\x01\x00' * 1024)  # C.NOP in unused halfwords.
    payload.extend(_NOP.to_bytes(4, 'little') * 128)
    payload.extend(_WFI.to_bytes(4, 'little'))
    instructions = {}
    for site, pc in enumerate(pcs):
        next_pc = pcs[(site + 1) % len(pcs)]
        for addr, instr in ((pc, _branch(1, 8)),
                            (pc + 4, _jal(next_pc - pc - 4)),
                            (pc + 8, _jal(next_pc - pc - 8))):
            instructions[addr] = instr
            offset = addr - base_addr
            payload[offset:offset + 4] = instr.to_bytes(4, 'little')
    trace = []
    for index, taken in enumerate(outcomes):
        site = index % len(pcs)
        pc = pcs[site]
        target = pc + (8 if taken else 4)
        trace.append(_trace_item(pc, instructions[pc], taken=bool(taken), target=target))
        trace.append(_trace_item(target, instructions[target], taken=True,
                                 target=pcs[(site + 1) % len(pcs)]))
    return ProgramImage(payload=bytes(payload), base_addr=int(base_addr)), trace


def _train_utage(
    env,
    tmp_path: Path,
    phase: int,
    *,
    base_addr: int,
    initial_context_rebase: bool = False,
    force_resync: bool = False,
    outcomes: list[bool] | None = None,
    branch_sites: int = 1,
    cycle_observer=None,
) -> int:
    words = [_branch(1, 8), _jal(-4), _jal(-8)] + [_NOP] * 509
    words.extend([_NOP] * 128)
    # End the post-flush parking area with WFI. A self-looping JAL keeps
    # creating fresh FTQ entries during the final backend drain and makes a
    # quiescence assertion impossible even when all old work is retired.
    words.append(_WFI)
    trace = []
    for index in range(len(outcomes) if outcomes is not None else 200):
        taken = bool(outcomes[index]) if outcomes is not None else bool(index & 1)
        trace.append(
            _trace_item(
                base_addr,
                words[0],
                taken=taken,
                target=base_addr + (8 if taken else 4),
            )
        )
        position = 2 if taken else 1
        trace.append(
            _trace_item(
                base_addr + position * 4,
                words[position],
                taken=True,
                target=base_addr,
            )
        )
    image = _image(words, base_addr)
    if branch_sites != 1:
        image, trace = _utage_training_program(base_addr, outcomes if outcomes is not None
                                              else [bool(i & 1) for i in range(200)],
                                              branch_sites=branch_sites)
    path = tmp_path / f"utage_flush_training_{phase}.json"
    path.write_text(json.dumps(trace), encoding="utf-8")
    env.backend_model.set_golden_trace(None)
    LoadProgramSequence(image=image, step_cycles=1).run(env)
    golden_source = GoldenTraceSource(path=str(path))
    if initial_context_rebase:
        _resync_to_training_entry(
            env,
            f"utage_family_training_{phase}_resync",
            context_rebase=True,
            target_pc=base_addr,
            golden_source=golden_source,
        )
    elif (int(phase) == 1 and int(base_addr) != _BASE) or int(phase) > 1 or force_resync:
        _resync_to_training_entry(
            env,
            f"utage_family_training_{phase}_resync",
            context_rebase=force_resync,
            target_pc=base_addr,
            golden_source=golden_source,
            immediate_redirect=True,
            # The post-reset uTAGE image is a new execution context.  The
            # redirect must retire the old CFVec wrong-path tail and keep the
            # backend model in recovery until the first target-path entry is
            # observed; otherwise the next cycle rejects the legitimate tail
            # as a silent wrong-path cleanup.
            flush_on_drive=True,
        )
    else:
        LoadGoldenTraceSequence(golden_source).run(env)
    assert len(env.backend_model.golden_trace.entries) == len(trace)
    target_cursor = max(1, len(trace) - 40)
    result = RunUntilGoldenTraceCompleteSequence(
        max_cycles=80000,
        target_cursor=target_cursor,
        stagnant_cycles_limit=4000,
        cycle_observer=cycle_observer,
    ).run(env)
    # A finite cycle budget can return ok=True without reaching the target.
    assert result.ok and result.cursor >= target_cursor, result
    target = env.backend_model.current_golden_pc()
    return int(base_addr if target is None else target)


def _train_tage_sc(
    env,
    tmp_path: Path,
    phase: int,
    *,
    base_addr: int,
    initial_context_rebase: bool = False,
    require_sc_correction: bool = False,
    outcomes: list[bool] | None = None,
    branch_sites: int = 1,
    cycle_observer=None,
) -> int:
    """Keep the established TAGE seed; add SC correction only when requested."""
    _train_utage(
        env,
        tmp_path,
        int(phase) * 10,
        base_addr=base_addr,
        initial_context_rebase=False,
        force_resync=True,
        outcomes=outcomes,
        branch_sites=branch_sites,
        cycle_observer=cycle_observer,
    )
    if require_sc_correction:
        _train_sc_provider(env, tmp_path, phase, base_addr=base_addr)
        # SC returns parked, with every table checked after its final drain.
        # Running the shared TAGE enable/recovery tail here re-enters training
        # and can cancel the very SRAM state that the flush must exercise.
        return int(base_addr)
    env.backend_model.set_golden_trace(None)
    quiet_cycles = 0
    for _ in range(4096):
        if (
            not env.backend_model.pending_events
            and not env.backend_model._has_active_wrong_path_episode()
            and env.monitor._recovery_target_pc is None
        ):
            quiet_cycles += 1
            if quiet_cycles >= 16:
                break
        else:
            quiet_cycles = 0
        env.step(1)
    else:
        raise PredictorFlushStimulusBlocked(
            "TAGE/SC training recovery did not settle before write-buffer drain"
        )
    api_Frontend_set_bp_ctrl_enable(env, tage_enable=0, max_cycles=1)
    env.step(32)
    api_Frontend_set_bp_ctrl_enable(env, tage_enable=1, max_cycles=1)
    env.step(128)
    return int(base_addr)


def _train_sc_provider(env, tmp_path: Path, phase: int, *, base_addr: int) -> None:
    """Create a valid SC prediction that actually changes TAGE's direction."""
    from .bpu_signal_access import BpuObservationAccess

    access = BpuObservationAccess(env.dut)
    prefix = f"{access.PREFIX}.sc"
    names = access.GetInternalSignalList(prefix + ".")
    selected = {
        name: access.GetInternalSignal(name)
        for name in names
        if name.startswith(prefix + ".metaUseScPredReg_")
    }
    providers = {
        name: access.GetInternalSignal(name.replace("metaUseScPredReg_", "metaTagePredValidReg_"))
        for name in selected
    }
    sc_directions = {name: access.GetInternalSignal(name.replace('metaUseScPredReg_', 'metaScPredReg_')) for name in selected}
    tage_directions = {name: access.GetInternalSignal(name.replace('metaUseScPredReg_', 'metaTagePredReg_')) for name in selected}
    s3_valid = access.GetInternalSignal(f'{access.PREFIX}.s3_valid')
    assert selected and s3_valid is not None and all(signal is not None for signal in (
        *selected.values(), *providers.values(), *sc_directions.values(), *tage_directions.values())), (
        "SC training requires prediction-selection and TAGE-provider observations"
    )
    qualified_prediction_seen = False
    prediction_counts = {'valid_s3': 0, 'provider': 0, 'selected': 0, 'direction_change': 0}
    arrays = _bind_sc_training_arrays(access)
    endpoints = []

    def save_events():
        import os
        (tmp_path / f'sc_provider_events_{phase}.json').write_text(json.dumps({
            **prediction_counts, 'backend_seed': os.getenv('TB_BACKEND_RANDOM_SEED'),
            'endpoints': endpoints,
        }, indent=2) + '\n')

    def observe_prediction(_env, _cycles):
        nonlocal qualified_prediction_seen
        if not int(s3_valid.value):
            return
        prediction_counts['valid_s3'] += 1
        for name, signal in selected.items():
            provider = bool(int(providers[name].value))
            used = provider and bool(int(signal.value))
            changed = used and int(sc_directions[name].value) != int(tage_directions[name].value)
            prediction_counts['provider'] += int(provider)
            prediction_counts['selected'] += int(used)
            prediction_counts['direction_change'] += int(changed)
            qualified_prediction_seen |= changed

    # The TAGE provider can appear near the end of the original 768 rounds.
    # Continue the SAME architectural trace so SC can train with a provider;
    # finish each bounded segment before checking the observed precondition.
    rounds = 3072
    # Keep the same instruction bytes as _train_utage. Only the architectural
    # outcome trace changes in this phase; rewriting an already fetched PC
    # without fence.i leaves the old instruction in the real I-cache.
    # Retain the same NOP/WFI parking area used by _train_utage so the
    # post-flush cold lookup cannot immediately re-enter conditional training.
    words = [_branch(1, 8), _jal(-4), _jal(-8)] + [_NOP] * 637 + [_WFI]
    trace = []
    for iteration in range(rounds):
        # A single repeating TTNN pattern lets TAGE and SC converge to the
        # same answer; selection alone then never proves a correction. Keep
        # the real instruction image and use biased phases with transitions
        # to exercise their different learning and history mechanisms.
        segment, offset = divmod(iteration, 768)
        taken = (bool((offset // 2) & 1) if segment == 0 else
                 offset % 8 != 0 if segment == 1 else
                 offset % 8 == 0 if segment == 2 else bool((offset // 3) & 1))
        position = 2 if taken else 1
        trace.extend(
            (
                _trace_item(base_addr, words[0], taken=taken, target=base_addr + position * 4),
                _trace_item(base_addr + position * 4, words[position], taken=True, target=base_addr),
            )
        )
    path = tmp_path / f"tage_sc_provider_training_{phase}.json"
    path.write_text(json.dumps(trace), encoding="utf-8")
    env.backend_model.set_golden_trace(None)
    LoadProgramSequence(image=_image(words, base_addr), step_cycles=1).run(env)
    # Reattach the oracle at a real execution boundary, as _train_utage does.
    # Attaching in the live loop can reuse an already committed CFVec entry.
    _resync_to_training_entry(
        env,
        f"sc_provider_training_{phase}_resync",
        context_rebase=True,
        target_pc=base_addr,
        golden_source=GoldenTraceSource(path=str(path)),
        immediate_redirect=True,
        flush_on_drive=True,
    )
    assert len(env.backend_model.golden_trace.entries) == len(trace)
    env.backend_model.resolve_min_delay = 1
    env.backend_model.resolve_max_delay = 8
    for target_cursor in range(2 * 768 - 40, len(trace) - 39, 2 * 64):
        result = RunUntilGoldenTraceCompleteSequence(
            max_cycles=120000,
            target_cursor=target_cursor,
            stagnant_cycles_limit=4000,
            cycle_observer=observe_prediction,
        ).run(env)
        assert result.ok and result.cursor >= target_cursor, result
        _drain_sc_training_writes(env)
        # Sample fresh predictions after the buffered updates reach SRAM.
        for _ in range(8):
            env.step(1)
            observe_prediction(env, 0)
        counts = _sc_training_nonzero_rows(arrays)
        endpoint = {'cursor': result.cursor, 'before_park_nonzero_rows': counts,
                    'direction_change': prediction_counts['direction_change']}
        endpoints.append(endpoint)
        if qualified_prediction_seen and all(counts.values()):
            _park_sc_training(env, base_addr=base_addr)
            endpoint['parked_nonzero_rows'] = _sc_training_nonzero_rows(arrays)
            save_events()
            if all(endpoint['parked_nonzero_rows'].values()):
                return
            # A late accepted update may cancel a counter while parking.
            # Resume genuine execution rather than accepting historical state.
            _resync_to_training_entry(
                env, f'sc_provider_training_{phase}_retry_{target_cursor}',
                context_rebase=True, target_pc=base_addr,
                golden_source=GoldenTraceSource(path=str(path)),
                immediate_redirect=True, flush_on_drive=True,
            )
        save_events()
    raise PredictorFlushStimulusBlocked(
        f"SC training exhausted {rounds} rounds without both a valid TAGE-provider-qualified "
        f"direction correction and drained nonzero SRAM in every table; last endpoint={endpoints[-1]}"
    )


def _bind_sc_training_arrays(access):
    import re
    prefix = access.PREFIX + '.sc.'
    arrays = {name[len(prefix):]: access.GetInternalSignal(name, is_array=True)
              for name in access.GetInternalSignalList(prefix)
              if re.search(PROFILES['sc'].core_array_pattern, name)}
    assert len(arrays) == 16 and all(arrays.values()), 'SC training requires all 16 SRAM arrays'
    return arrays


def _sc_training_nonzero_rows(arrays):
    counts = {}
    for name, rows in arrays.items():
        table = name.split('.')[0]
        counts[table] = counts.get(table, 0) + sum(int(row.value) != 0 for row in rows)
    return counts


def _park_sc_training(env, *, base_addr):
    """Stop conditional traffic and drain late writes through production ports."""
    enabled = env.bp_ctrl_sc_enable
    try:
        env.set_bp_ctrl_enable(sc_enable=0)
        env.backend_model.set_golden_trace(None)
        # Detaching the oracle preserves outstanding real recovery. Let an
        # older redirect finish first: its queue flush can otherwise discard
        # the newly queued parking redirect before that redirect is driven.
        for _ in range(4096):
            if (not env.backend_model.pending_events
                    and not env.backend_model._has_active_wrong_path_episode()
                    and env.monitor._recovery_target_pc is None):
                break
            env.step(1)
        else:
            raise PredictorFlushStimulusBlocked('SC pre-parking redirect recovery did not settle')
        parked = InjectRedirectSequence(RedirectTxn(
            target_pc=_training_idle_pc(base_addr), reason='sc_training_endpoint_park',
            max_cycles=4096), delay_cycles=0, flush_on_drive=True).run(env)
        if not parked:
            raise PredictorFlushStimulusBlocked('SC training endpoint did not reach the NOP parking area')
        quiet = 0
        for _ in range(4096):
            env.step(1)
            if (not env.backend_model.pending_events
                    and not env.backend_model._has_active_wrong_path_episode()
                    and env.monitor._recovery_target_pc is None):
                quiet += 1
                if quiet >= 32:
                    break
            else:
                quiet = 0
        else:
            raise PredictorFlushStimulusBlocked('SC training endpoint recovery did not settle')
        _drain_sc_training_writes(env)
    finally:
        env.set_bp_ctrl_enable(sc_enable=enabled)
    # Flush/cold-lookup assertions run with the original SC enable. The NOP
    # pad prevents fresh conditional updates after this final writeback drain.
    env.step(8)


def _drain_sc_training_writes(env, max_cycles=64):
    """Let SC's single-port banks commit normally queued training updates."""
    import re
    from .bpu_signal_access import BpuObservationAccess

    access = BpuObservationAccess(env.dut)
    prefix = f"{access.PREFIX}.sc."
    names = [name for name in access.GetInternalSignalList(prefix)
             if re.search(r'\.writeBuffer_\d+\.dirty_\d+_\d+$', name)]
    assert names, 'SC writeback drain: no dirty-bit observations'
    signals = {name: access.GetInternalSignal(name) for name in names}
    enabled = env.bp_ctrl_sc_enable
    try:
        # Continuous lookups own the read-priority SRAM port. Stop new S0/T0
        # through the production CSR input, then drain already accepted T1/T2.
        env.set_bp_ctrl_enable(sc_enable=0)
        env.step(4)
        for cycle in range(int(max_cycles)):
            residual = {name: int(signal.value) for name, signal in signals.items()
                        if int(signal.value)}
            if not residual:
                return cycle + 4
            env.step(1)
        raise AssertionError(f'SC writeback drain timed out: {residual}')
    finally:
        env.set_bp_ctrl_enable(sc_enable=enabled)


def _train_sc(
    env,
    tmp_path: Path,
    phase: int,
    *,
    base_addr: int,
    initial_context_rebase: bool = False,
) -> int:
    return _train_tage_sc(
        env,
        tmp_path,
        phase,
        base_addr=base_addr,
        initial_context_rebase=initial_context_rebase,
        require_sc_correction=True,
    )


def _drain_ittage_training_writes(env, max_cycles=64):
    """Give the single-port banks a bounded read-free writeback interval."""
    import re
    from .bpu_signal_access import BpuObservationAccess
    access = BpuObservationAccess(env.dut)
    prefix = f"{access.PREFIX}.ittage."
    names = [name for name in access.GetInternalSignalList(prefix)
             if re.search(r'\.ittage_write_buffer_bank\d+\.dirty_\d+_\d+$', name)]
    if not names:
        raise AssertionError('ITTAGE writeback drain: no dirty-bit observations')
    signals = {name: access.GetInternalSignal(name) for name in names}
    enabled = env.bp_ctrl_ittage_enable
    try:
        # Normal CSR input only: stop new reads/T0, retain already accepted
        # T1/T2 updates, and let the actual WriteBuffers write the SRAM.
        env.set_bp_ctrl_enable(ittage_enable=0)
        env.step(4)
        for cycle in range(int(max_cycles)):
            residual = {name: int(signal.value) for name, signal in signals.items()
                        if int(signal.value)}
            if not residual:
                return cycle + 4
            env.step(1)
        raise AssertionError(f'ITTAGE writeback drain timed out: {residual}')
    finally:
        env.set_bp_ctrl_enable(ittage_enable=enabled)


def _train_ittage(
    env,
    tmp_path: Path,
    phase: int,
    *,
    base_addr: int,
    initial_context_rebase: bool = False,
) -> int:
    """Train a shared indirect site against deterministic architectural targets."""
    # This is the same diversity/latency envelope that reaches RegionWays and
    # an actual ITTAGE provider in the coverage-closure test.  The former
    # 48x16 sequence issued reads and t0 fires but never demonstrated a hit.
    target_count = _ITTAGE_TARGET_COUNT
    rounds = 24
    block_words = _ITTAGE_BLOCK_WORDS
    hub = target_count * block_words + 4
    words = [_NOP] * (hub + 16)
    words.extend([_NOP] * 256)  # isolated cold-lookup area beyond the entire training graph
    words[hub] = _jalr(0, 10)
    for index in range(target_count):
        pos = index * block_words
        nxt = ((index + 1) % target_count) * block_words
        delta = (nxt - pos) * 4
        upper = (delta + 0x800) >> 12
        lower = delta - (upper << 12)
        words[pos] = _auipc(10, upper)
        words[pos + 1] = _addi(10, 10, lower)
        words[pos + 2] = _jal((hub - (pos + 2)) * 4)
    trace = []
    for _ in range(rounds):
        for index in range(target_count):
            pos = index * block_words
            nxt = ((index + 1) % target_count) * block_words
            trace.extend(
                (
                    _trace_item(base_addr + pos * 4, words[pos], taken=False, target=base_addr + (pos + 1) * 4),
                    _trace_item(base_addr + (pos + 1) * 4, words[pos + 1], taken=False, target=base_addr + (pos + 2) * 4),
                    _trace_item(base_addr + (pos + 2) * 4, words[pos + 2], taken=True, target=base_addr + hub * 4),
                    _trace_item(base_addr + hub * 4, words[hub], taken=True, target=base_addr + nxt * 4),
                )
            )
    path = tmp_path / f"ittage_flush_training_{phase}.json"
    path.write_text(json.dumps(trace), encoding="utf-8")
    env.backend_model.set_golden_trace(None)
    LoadProgramSequence(image=_image(words, base_addr), step_cycles=1).run(env)
    golden_source = GoldenTraceSource(path=str(path))
    if initial_context_rebase or int(phase) > 1 or int(base_addr) != _BASE:
        _resync_to_training_entry(
            env,
            f"ittage_training_{phase}_resync",
            context_rebase=initial_context_rebase,
            target_pc=base_addr,
            golden_source=golden_source,
            immediate_redirect=True,
            flush_on_drive=True,
        )
        loaded = len(env.backend_model.golden_trace.entries)
    else:
        loaded = LoadGoldenTraceSequence(golden_source).run(env)
    assert loaded == len(trace)
    env.backend_model.resolve_min_delay = 2
    env.backend_model.resolve_max_delay = 12
    # Once other predictors retain a warm loop across the first flush,
    # continuous reads can starve ITTAGE's single-port SRAM writes. Exercise
    # normal enable control between architectural rounds so real buffered
    # allocations reach SRAM; activity alone is not a trained-state proof.
    for round_index in range(rounds):
        result = RunUntilGoldenTraceCompleteSequence(
            max_cycles=160000,
            target_cursor=min((round_index + 1) * target_count * 4, len(trace) - 24),
            stagnant_cycles_limit=4000,
        ).run(env)
        assert result.ok, result
        _drain_ittage_training_writes(env)
    target = env.backend_model.current_golden_pc()
    return int(base_addr if target is None else target)


def _train_ras(
    env,
    tmp_path: Path,
    phase: int,
    *,
    base_addr: int,
    initial_context_rebase: bool = False,
) -> int:
    depth = 12
    # A short oracle can be exhausted while the backend context epoch drains.
    # Keep a live call/return tail for the post-rebase retraining checkpoint.
    rounds = 16
    block_words = 4
    first_routine = 4
    words = [_NOP] * (first_routine + depth * block_words + 8)
    words[0] = _jal_rd(1, first_routine * 4)
    words[1] = _jal(-4)
    for level in range(depth):
        position = first_routine + level * block_words
        if level + 1 < depth:
            next_position = first_routine + (level + 1) * block_words
            words[position] = _jal_rd(1, (next_position - position) * 4)
        words[position + 1] = _jalr(0, 1)

    # Keep cold post-flush lookups away from calls/returns. The finite golden
    # call trace cannot describe execution past its end while a long global
    # flush drains, and an exhausted oracle prevents backend commits.
    words.extend([_NOP] * (512 - len(words)))
    words.extend([_NOP] * 128)
    words.append(_jal(-128 * 4))

    trace = []
    for _ in range(rounds):
        trace.append(
            {
                **_trace_item(
                    base_addr,
                    words[0],
                    taken=True,
                    target=base_addr + first_routine * 4,
                ),
                "kind": "call",
            }
        )
        return_pcs = [base_addr + 4]
        for level in range(depth):
            position = first_routine + level * block_words
            if level + 1 < depth:
                next_position = first_routine + (level + 1) * block_words
                trace.append(
                    {
                        **_trace_item(
                            base_addr + position * 4,
                            words[position],
                            taken=True,
                            target=base_addr + next_position * 4,
                        ),
                        "kind": "call",
                    }
                )
                return_pcs.append(base_addr + (position + 1) * 4)
            else:
                trace.append(
                    _trace_item(
                        base_addr + position * 4,
                        words[position],
                        taken=False,
                        target=base_addr + (position + 1) * 4,
                    )
                )
        for level in reversed(range(depth)):
            position = first_routine + level * block_words
            trace.append(
                {
                    **_trace_item(
                        base_addr + (position + 1) * 4,
                        words[position + 1],
                        taken=True,
                        target=return_pcs[level],
                    ),
                    "kind": "ret",
                }
            )
        trace.append(
            _trace_item(base_addr + 4, words[1], taken=True, target=base_addr)
        )

    path = tmp_path / f"ras_flush_training_{phase}.json"
    path.write_text(json.dumps(trace), encoding="utf-8")
    env.backend_model.set_golden_trace(None)
    LoadProgramSequence(image=_image(words, base_addr), step_cycles=1).run(env)
    golden_source = GoldenTraceSource(path=str(path))
    if initial_context_rebase and int(phase) == 1:
        _resync_to_training_entry(
            env,
            f"ras_training_{phase}_resync",
            context_rebase=True,
            target_pc=base_addr,
        )
    elif int(phase) > 1:
        _resync_to_training_entry(
            env,
            f"ras_training_{phase}_resync",
            # Rebase the backend epoch when replacing the architectural oracle.
            # The parking area may have live old packets in the reused FTQ slot.
            # All predictor flush enables are zero in this housekeeping epoch.
            context_rebase=True,
            target_pc=base_addr,
            golden_source=golden_source,
            immediate_redirect=True,
            flush_on_drive=True,
        )
    if int(phase) == 1:
        loaded = LoadGoldenTraceSequence(golden_source).run(env)
        assert loaded == len(trace)
    assert len(env.backend_model.golden_trace.entries) == len(trace)
    result = RunUntilGoldenTraceCompleteSequence(
        max_cycles=80000,
        target_cursor=len(trace) - 10,
        stagnant_cycles_limit=4000,
    ).run(env)
    assert result.ok, result
    target = env.backend_model.current_golden_pc()
    assert target is not None, f'RAS training phase {phase} exhausted its golden trace before the live checkpoint'
    return int(target)


def _wait_for_transaction(env, previous_count: int, max_cycles: int = 4096) -> dict:
    observer = env.bpu_flush_observer
    for _ in range(int(max_cycles)):
        if len(observer.transactions) > int(previous_count):
            return observer.transactions[-1]
        env.step(1)
    pytest.fail(
        f"BPU predictor flush did not complete: completed={len(observer.transactions)} "
        f"expected>{previous_count}"
    )


def _wait_for_backend_quiescence(
    env, *, max_cycles: int = 4096, stable_cycles: int = 32
) -> dict:
    """Finish the RAS proof without treating the model's FTQ tail as a DUT error.

    The RAS proof stops the golden trace before its bookkeeping tail.  Those
    already-issued FTQ entries do not necessarily retire after the oracle is
    detached, and a synthetic redirect can allocate another tail.  WFI stops
    new backend work; the test then requires the FTQ/resolve tail to remain
    within a bounded budget for an observation window.  The residual
    bookkeeping is returned as evidence so a real growth or monitor error
    still fails the test without changing the shared backend model.
    """
    env.backend_model.set_golden_trace(None)
    env.backend_model.set_wfi_req(1)
    initial_stats = env.backend_model.get_stats()
    initial_ftq = int(initial_stats.get("ftq_entries_pending", 0))
    initial_pending_work = int(env.backend_model.pending_work_count())
    # A few already-issued entries can move between the model's FTQ and commit
    # bookkeeping while WFI is asserted.  Keep a bounded tail budget so an
    # actual allocation runaway still fails the test.
    tail_limit = max(initial_ftq + 8, 16)
    work_limit = max(initial_pending_work + 16, 32)
    max_ftq = initial_ftq
    max_pending_work = initial_pending_work
    stable = 0
    try:
        for _ in range(int(max_cycles)):
            stats = env.backend_model.get_stats()
            ftq_pending = int(stats.get("ftq_entries_pending", 0))
            max_ftq = max(max_ftq, ftq_pending)
            pending_resolves = int(stats.get("pending_resolves", 0))
            pending_events = int(stats.get("pending_events", 0))
            pending_work = int(env.backend_model.pending_work_count())
            max_pending_work = max(max_pending_work, pending_work)
            active_wrong_path = bool(env.backend_model._has_active_wrong_path_episode())

            # A detached oracle can leave resolve and wrong-path bookkeeping
            # open. Bound that tail and require redirect events to be empty;
            # the flush probe and frontend monitor cover actual RAS recovery.
            if (
                ftq_pending <= int(tail_limit)
                and pending_events == 0
                and pending_work <= int(work_limit)
            ):
                stable += 1
            else:
                stable = 0
            if stable >= int(stable_cycles):
                errors = env.monitor.get_errors()
                if errors:
                    raise AssertionError(
                        f"backend tail settled but frontend monitor has errors: {errors}"
                    )
                return {
                    **stats,
                    "fully_drained": ftq_pending == 0,
                    "active_wrong_path_residual": active_wrong_path,
                    "pending_resolves_residual": pending_resolves,
                    "residual_ftq_entries": ftq_pending,
                    "initial_ftq_entries": initial_ftq,
                    "max_ftq_entries": max_ftq,
                    "ftq_tail_limit": tail_limit,
                    "initial_pending_work": initial_pending_work,
                    "max_pending_work": max_pending_work,
                    "pending_work_limit": work_limit,
                    "stable_cycles": stable,
                    "pending_work": int(env.backend_model.pending_work_count()),
                }
            env.step(1)
    finally:
        env.backend_model.set_wfi_req(0)

    stats = env.backend_model.get_stats()
    raise AssertionError(
        "backend tail did not settle after RAS predictor proof: "
        f"stats={stats} pending_work={env.backend_model.pending_work_count()} "
        f"stable_cycles={stable}/{int(stable_cycles)} max_ftq={max_ftq} "
        f"ftq_tail_limit={tail_limit} max_pending_work={max_pending_work} "
        f"pending_work_limit={work_limit}"
    )


def _mark_rtl_result(
    request, predictor: str, status: str, reasons: list[str]
) -> None:
    request.node.user_properties.extend(
        [
            ("rtl_block_status", str(status)),
            ("rtl_block_predictor", predictor),
            ("rtl_block_reason", "; ".join(reasons)),
        ]
    )
    pytest.fail(f"{status}: {predictor}: {'; '.join(reasons)}", pytrace=False)


def _mark_observability_blocked(request, predictor: str, missing: list[str]) -> None:
    _mark_rtl_result(request, predictor, "RTL_OBSERVABILITY_BLOCKED", missing)


def _record_predictor_block(
    env,
    probe: FullFrontendPredictorFlushProbe,
    request,
    status: str,
    reasons: list[str],
) -> None:
    """Export a blocker to funcov as well as the JUnit result properties."""
    import traceback
    import sys
    if sys.exc_info()[0] is not None:
        reasons = [*reasons, traceback.format_exc()]
    env.bpu_predictor_flush_evidence = probe.blocked_evidence(status, reasons)
    _mark_rtl_result(request, probe.profile.name, status, reasons)


def _record_history_block(
    env,
    request,
    status: str,
    reasons: list[str],
    *,
    histories: dict | None = None,
    external: dict | None = None,
) -> None:
    """Keep history checker evidence while making a runtime blocker explicit."""
    env.bpu_history_flush_evidence = {
        "schema": "frontend-bpu-history-flush-whitebox/v1",
        "status": "BLOCKED",
        "blocker_status": str(status),
        "blocker_reasons": [str(reason) for reason in reasons],
        "dut_mode": "FULL_FRONTEND_WHITEBOX",
        "histories": histories or {},
        "external": external or {},
    }
    _mark_rtl_result(request, "history", status, reasons)


def _run_flush(
    env,
    probe: FullFrontendPredictorFlushProbe,
    target_pc: int,
    *,
    idle_pc: int | None = None,
) -> dict:
    profile = probe.profile
    kwargs = {
        "ubtb_flush_enable": int(profile.name == "ubtb"),
        "abtb_flush_enable": int(profile.name == "abtb"),
        "mbtb_flush_enable": int(profile.name == "mbtb"),
        "tage_flush_enable": 0,
        "sc_flush_enable": int(profile.name == "sc"),
        "ittage_flush_enable": int(profile.name == "ittage"),
        "ras_flush_enable": int(profile.name == "ras"),
    }
    kwargs["tage_flush_enable"] = int(profile.name == "tage")
    trained = probe.assert_trained()
    if profile.name in {"abtb", "utage", "tage", "sc", "ras", "ittage"}:
        env.backend_model.set_golden_trace(None)
    if profile.name == "utage" and idle_pc is not None:
        # Drain the training loop before arming the context flush.  The DUT
        # may have several registered T0/T1 updates in flight; parking on the
        # NOP pad makes the subsequent state-2 activity check measure the
        # flush gate rather than an already-issued old-context transaction.
        parked = InjectRedirectSequence(
            RedirectTxn(
                target_pc=int(idle_pc),
                reason="utage_pre_flush_park",
                max_cycles=4096,
            ),
            flush_on_drive=True,
        ).run(env)
        if not parked:
            raise PredictorFlushStimulusBlocked(
                f"utage pre-flush park did not reach idle PC {int(idle_pc):#x}"
            )
        env.step(8)
    if profile.name == "abtb":
        abtb_enabled = env.bp_ctrl_abtb_enable
        abtb_drain = {"armed": not probe.records, "disabled_at": None}
        if probe.records:
            # Second transaction also covers flushing with ABTB disabled. The
            # redirect can discard held valids before the next enable edge.
            env.set_bp_ctrl_enable(abtb_enable=0)
            env.step(4)
            abtb_drain["disabled_at"] = "before_context"
        else:
            # Keep the first transaction's real T-boundary read, then drain
            # automatic fastTrain using the normal CSR control in the window.
            def disable_abtb_after_context_edge(cycle):
                if abtb_drain["armed"] and probe._read(probe._fc["context_flush"]):
                    abtb_drain.update(armed=False, disabled_at=int(cycle))
                    env.set_bp_ctrl_enable(abtb_enable=0)

            env.dut.StepRis(disable_abtb_after_context_edge)
    probe.start_flush(trained)
    before = len(env.bpu_flush_observer.transactions)
    api_Frontend_arm_bpu_context_flush(
        env,
        ctrl_settle_cycles=3,
        post_fencei_cycles=2,
        **kwargs,
    )
    InjectRedirectSequence(
        RedirectTxn(
            # uTAGE's cold-lookup proof must park the Frontend in the
            # post-image NOP area.  Redirecting back into the training loop
            # would legitimately generate T0/T1 traffic while the flush FSM
            # is still in state 2 and turn the test into a false isolation
            # failure.
            target_pc=int(idle_pc) if profile.name in {"abtb", "utage", "tage", "sc", "ras", "ittage"} and idle_pc is not None else int(target_pc),
            reason=f"{profile.name}_full_frontend_whitebox_flush",
            max_cycles=4096,
        )
    ).run(env)
    transaction = _wait_for_transaction(env, before)
    post_state = probe.capture_post_flush_state()
    if profile.name == "abtb":
        assert abtb_drain["disabled_at"] is not None, "ABTB drain did not observe context edge"
        env.set_bp_ctrl_enable(abtb_enable=abtb_enabled)
    # Redirect straight to the NOP pad during flush; a later redirect leaves
    # a training gap before the cold-lookup observer can begin.
    stale_lookup = probe.assert_clean_post_flush_lookup(env)
    if profile.name == "abtb":
        stale_lookup["stimulus_control"] = {
            "abtb_disabled_at": abtb_drain["disabled_at"],
            "restored_enable": int(abtb_enabled),
            "training_suppression": "normal CSR enable during protected window; enabled for real cold read",
        }
    if profile.name in {"abtb", "tage", "sc", "ras", "ittage"}:
        if int(stale_lookup.get("lookups", 0)) <= 0:
            raise AssertionError(
                f"{profile.name}: post-flush isolated lookup was not observed before retrain"
            )
        if stale_lookup.get("limitation"):
            raise AssertionError(
                f"{profile.name}: training resumed before an isolated post-flush lookup: "
                f"{stale_lookup}"
            )
    # Close the active flush record before any post-proof resync. A later
    # context-rebase redirect would otherwise reopen state==2 sampling and
    # pollute flushing_pipeline_nonzero for predictors that are not enabled.
    probe.finish_flush(transaction, post_state, stale_lookup)
    if profile.name == "abtb":
        _resync_to_training_entry(
            env,
            f"{profile.name}_resume_after_isolated_lookup",
            context_rebase=True,
            target_pc=int(target_pc),
        )
    return trained




def _wait_ittage_power_on(env, max_cycles=4096):
    """Wait for the actual SRAM completion signal before taking a baseline."""
    from .bpu_signal_access import BpuObservationAccess
    access = BpuObservationAccess(env.dut)
    path = f"{access.PREFIX}.ittage.io_sramResetDone"
    done = access.GetInternalSignal(path)
    assert done is not None, f"missing initialization completion: {path}"
    for _ in range(max_cycles):
        if int(done.value):
            env.step(2)
            return
        env.step(1)
    pytest.fail("ITTAGE power-on SRAM initialization did not complete")


def run_predictor_flush(env, tmp_path, request, predictor, *, boundary_evidence=None):
    """Verify one implemented predictor through the compiled full Frontend DUT."""
    initial_context_rebase = predictor in {"abtb", "mbtb"}
    power_on_wait = predictor in {"abtb", "mbtb", "utage", "tage", "sc"}
    training_base = _POST_RESET_BASE if power_on_wait else _BASE
    if predictor in {"utage", "tage", "sc"}:
        LoadProgramSequence(image=_power_on_idle_image(), step_cycles=1).run(env)
    if power_on_wait:
        # Predictor SRAMs clear sequentially after power-on. Capture their
        # reset baseline only after that initialization has completed.
        env.step(600)
    if predictor == "ittage":
        # SRAM initialization continues after reset is released. Never use
        # random, partially initialized storage as the architectural baseline.
        _wait_ittage_power_on(env)
    probe = FullFrontendPredictorFlushProbe(env.dut, predictor)
    if not probe.available:
        _record_predictor_block(
            env,
            probe,
            request,
            "RTL_OBSERVABILITY_BLOCKED",
            probe.missing,
        )
        return
    env.dut.StepRis(probe.on_clock_edge)

    train = (
        _train_ras
        if predictor == "ras"
        else _train_sc
        if predictor == "sc"
        else _train_tage_sc
        if predictor == "tage"
        else _train_utage
        if predictor == "utage"
        else _train_ittage
        if predictor == "ittage"
        else None
    )
    try:
        first_target = (
            train(
                env,
                tmp_path,
                1,
                base_addr=training_base,
                initial_context_rebase=initial_context_rebase,
            )
            if train is not None
            else _train_standard(
                env,
                phase=1,
                base_addr=training_base,
                initial_context_rebase=initial_context_rebase,
            )
        )
    except AssertionError as exc:
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    try:
        probe.assert_trained()
    except AssertionError as exc:
        # The probe and all required observables were bound successfully.
        # Failing to seed a non-reset state is a stimulus/precondition limit,
        # not a missing RTL export.
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    try:
        idle_pc = _ittage_idle_pc(training_base) if predictor == 'ittage' else _training_idle_pc(training_base)
        before_retrain = _run_flush(env, probe, first_target, idle_pc=idle_pc)
    except PredictorFlushStimulusBlocked as exc:
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    except AssertionError as exc:
        env.bpu_predictor_flush_evidence = probe.failure_evidence(
            "first_flush_contract", str(exc)
        )
        _mark_rtl_result(request, predictor, "RTL_VALIDATION_FAILED", [str(exc)])
        return

    try:
        if predictor == "utage":
            # Fast training uses BPU stage-3 corrections, not the backend's
            # architectural outcomes.  The retained ABTB may already predict
            # the old loop perfectly after round one.  A fresh program address
            # provides a real allocation opportunity in the new context.
            training_base += 0x01000000
        second_target = (
            train(
                env,
                tmp_path,
                2,
                base_addr=training_base,
                initial_context_rebase=False,
            )
            if train is not None
            else _train_standard(
                env,
                phase=2,
                base_addr=training_base,
                initial_context_rebase=(predictor == "abtb"),
            )
        )
    except AssertionError as exc:
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    try:
        retrain = probe.assert_retrained(before_retrain)
    except PredictorFlushStimulusBlocked as exc:
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    except AssertionError as exc:
        env.bpu_predictor_flush_evidence = probe.failure_evidence(
            "post_flush_retrain", str(exc)
        )
        _mark_rtl_result(request, predictor, "RTL_VALIDATION_FAILED", [str(exc)])
        return
    try:
        second_idle_pc = _ittage_idle_pc(training_base) if predictor == 'ittage' else _training_idle_pc(training_base)
        _run_flush(env, probe, second_target, idle_pc=second_idle_pc)
    except PredictorFlushStimulusBlocked as exc:
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    except AssertionError as exc:
        env.bpu_predictor_flush_evidence = probe.failure_evidence(
            "second_flush_contract", str(exc)
        )
        _mark_rtl_result(request, predictor, "RTL_VALIDATION_FAILED", [str(exc)])
        return

    drain = None
    if predictor == "ras":
        try:
            drain = _wait_for_backend_quiescence(env)
        except AssertionError as exc:
            env.bpu_predictor_flush_evidence = probe.failure_evidence(
                "backend_quiescence", str(exc)
            )
            _mark_rtl_result(request, predictor, "RTL_VALIDATION_FAILED", [str(exc)])
            return

    assert len(probe.records) == 2
    try:
        boundary_coverage = probe.assert_boundary_coverage(boundary_evidence=boundary_evidence)
    except AssertionError as exc:
        _record_predictor_block(
            env, probe, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    env.bpu_predictor_flush_evidence = probe.evidence(retrain, boundary_coverage)
    env.bpu_predictor_flush_evidence["backend_quiescence"] = drain
    assert not env.monitor.get_errors(), env.monitor.get_errors()



def run_history_flush(env, request, history, *, training_image=None, golden_source=None, flush_enables=None):
    """Verify each history module using its own clear and output-window contract."""
    probe = BpuHistoryFlushProbe(env.dut, histories=(history,))
    if not probe.available:
        _record_history_block(
            env, request, "RTL_OBSERVABILITY_BLOCKED", probe.missing
        )
        return
    env.dut.StepRis(probe.on_clock_edge)
    LoadProgramSequence(image=training_image or _standard_training_image(), step_cycles=1).run(env)
    if golden_source is not None:
        LoadGoldenTraceSequence(golden_source).run(env)
    assert RunUntilCommitSequence(CommitTarget(target_count=320, max_cycles=50000)).run(env) >= 320
    try:
        probe.capture_training()
    except HistoryFlushStimulusBlocked as exc:
        _record_history_block(
            env, request, "RTL_STIMULUS_BLOCKED", [str(exc)]
        )
        return
    before = len(env.bpu_flush_observer.transactions)
    settings = dict(ubtb_flush_enable=0, abtb_flush_enable=0, mbtb_flush_enable=0,
                    tage_flush_enable=0, sc_flush_enable=0, ittage_flush_enable=0, ras_flush_enable=0)
    settings.update(flush_enables or {})
    api_Frontend_arm_bpu_context_flush(env, **settings)
    if golden_source is not None:
        # A commit target can be reached while a golden-path redirect is still
        # recovering. Explicit recovery requires a live FTQ origin, as in
        # _resync_to_training_entry; do not mistake this readiness for an RTL failure.
        for _ in range(4096):
            if env.backend_model._latest_non_stale_redirect_drive_context() is not None:
                break
            env.step(1)
        else:
            raise HistoryFlushStimulusBlocked("no live FTQ origin for PHR golden redirect")
    target = env.backend_model.current_golden_pc() if golden_source is not None else _BASE + 0x100
    assert InjectRedirectSequence(
        RedirectTxn(target_pc=target, reason="history_context_flush", max_cycles=4096)
    ).run(env)
    _wait_for_transaction(env, before)
    evidence = probe.evaluate()
    failures = {
        history: details
        for history, details in evidence["histories"].items()
        if details["status"] != "PASS"
    }
    if failures:
        env.bpu_history_flush_evidence = {
            "status": "FAIL",
            "dut_mode": "FULL_FRONTEND_WHITEBOX",
            "histories": evidence["histories"],
            "failure_reason": repr(failures),
        }
        _mark_rtl_result(request, "history", "RTL_VALIDATION_FAILED", [repr(failures)])
        return
    # Let the redirected, new-context program reach both predictor lookup and
    # training points. CommonHR v3 checks its clear edge, permits window
    # updates, and compares direct S0 source/sink wiring. SC training through
    # saved FTQ metadata is a separate integration requirement.
    env.step(1024)
    try:
        external = probe.assert_external_isolation()
    except HistoryFlushStimulusBlocked as exc:
        # This exception is only raised when downstream source/consumer
        # signals are not exported by the RTL, not when a test stimulus is
        # missing.  Preserve local PASS evidence and classify it accurately.
        _record_history_block(
            env,
            request,
            "RTL_OBSERVABILITY_BLOCKED",
            [str(exc)],
            histories=evidence["histories"],
            external={
                history: {"status": "VACUOUS", "reason": str(exc)}
                for history in evidence["histories"]
            },
        )
        return
    except AssertionError as exc:
        external = probe.evaluate_external()
        env.bpu_history_flush_evidence = {
            "status": "FAIL",
            "dut_mode": "FULL_FRONTEND_WHITEBOX",
            **evidence,
            "external": external,
            "failure_reason": str(exc),
        }
        _mark_rtl_result(request, "history", "RTL_VALIDATION_FAILED", [str(exc)])
        return
    env.bpu_history_flush_evidence = {
        "status": "PASS",
        "dut_mode": "FULL_FRONTEND_WHITEBOX",
        **evidence,
        "external": external,
    }
