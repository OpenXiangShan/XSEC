"""ITTAGE checks using real generated RTL and read-only observations.

Dimensions come from the selected build. No register forcing, replacement
datapath, or expected result is injected into the production design.
"""
from __future__ import annotations

import re

from .bpu_rtl_dut import BUILD_ROOT, ModuleDut, memory_observations, module_ports


def children(module, root=BUILD_ROOT):
    return re.findall(r'^  (\w+) (\w+) \(', (root / 'rtl' / (module + '.sv')).read_text(), re.M)


def scalars(module, root=BUILD_ROOT):
    text = (root / 'rtl' / (module + '.sv')).read_text()
    result = {name: width for _, width, name in module_ports(module, root)}
    for hi, lo, name in re.findall(r'^\s*(?:reg|wire|logic)\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*[;=]', text, re.M):
        result[name] = int(hi) - int(lo) + 1 if hi else 1
    return result


def alias(path):
    return 'observe_' + path.replace('.', '__')


def add(observations, module, prefix, pattern, root=BUILD_ROOT):
    matches = [(n, w) for n, w in scalars(module, root).items() if re.fullmatch(pattern, n)]
    assert matches, (module, prefix, 'missing required observations', pattern)
    for name, width in matches:
        path = prefix + name
        observations[alias(path)] = (width, path)


def make_dut(module, directory, root=BUILD_ROOT):
    observations = memory_observations(module, root, boundary_rows=True)
    if module == 'Ittage':
        add(observations, module, '', r's3_provided|s3_ittageTarget_addr|tickCnt_value|t0_fire|updateValid|updateValid_REG|updateMask_\d+|updateAlloc_\d+|tables_\d+_io_update_resetUsefulCnt_REG', root)
        tables = [(kind, name + '.') for kind, name in children(module, root) if re.fullmatch(r'tables_\d+', name)]
        regions = [(kind, name) for kind, name in children(module, root) if name == 'rTable']
        assert len(regions) == 1, 'missing RegionWays instance'
        add(observations, regions[0][0], 'rTable.', r'regions_\d+_(?:valid|region)|io_writeValid', root)
    else:
        tables = [(module, '')]
    for kind, prefix in tables:
        add(observations, kind, prefix, r'io_update_(?:valid|resetUsefulCnt)|io_sramResetDone|io_req_valid|io_resp_valid|s1_valid|needReset|usefulCanReset', root)
        for child, instance in children(kind, root):
            if re.fullmatch(r'ittage_write_buffer_bank\d+', instance):
                add(observations, child, prefix + instance + '.',
                    r'io_write_\d+_valid|io_read_\d+_(?:valid|ready)|(?:dirty|shadowValid)_\d+_\d+|entries_\d+_\d+_.+|state_reg', root)
            elif re.fullmatch(r'ittage_table_bank\d+', instance):
                add(observations, child, prefix + instance + '.', r'io_r_req_valid', root)
    return ModuleDut(module, directory, observations, build_root=root)


def geometry(dut):
    memories = {n: w for n, w in dut.outputs.items() if n.startswith('observe_memory_')}
    assert memories, 'no SRAM observations'
    depths = set(memories.values())
    assert len(depths) == 1, ('mixed physical row depths require separate scan schedules', memories)
    return depths.pop(), len(memories)


def initialize(session):
    session.step({'reset': 1})
    session.step({'reset': 1})
    rows, _ = geometry(session.dut)
    session.run_until(lambda before, after: after['io_sramResetDone'] == 1, max_cycles=rows + 32)
    session.step()


def matching(dut, pattern):
    names = [n for n in dut.outputs if re.search(pattern, n)]
    assert names, ('missing endpoints', pattern)
    return names


def zero(sample, names, label):
    residual = {n: sample[n] for n in names if sample[n]}
    assert not residual, (label, residual)


def lookup(pc=0x10000):
    return {'io_enable': 1, 'io_startPc_addr': pc,
            **{f'io_stageCtrl_s{i}_fire': 1 for i in range(4)}}


def training(dut, table=0, pc=0x10000, target=0x180123):
    # PrunedAddr pins omit bit zero. branchType=3, rasAction=0 is an
    # ordinary indirect jump (not a call/return).
    return {'io_enable': 1, 'io_stageCtrl_t0_fire': 1,
            'io_train_branches_0_valid': 1, 'io_train_branches_0_bits_taken': 1,
            'io_train_branches_0_bits_attribute_branchType': 3,
            'io_train_branches_0_bits_mispredict': 1,
            'io_train_branches_0_bits_target_addr': target,
            'io_train_startPcVec_dup_0_0_addr': pc,
            'io_train_meta_ittage_allocate_valid': 1,
            'io_train_meta_ittage_allocate_bits': table}


def learn(session, table=0, pc=0x10000, target=0x180123):
    session.step(training(session.dut, table, pc, target))
    for _ in range(12):
        session.step()
    samples = [session.step(lookup(pc))[1] for _ in range(8)]
    assert any(s['io_prediction_hit'] for s in samples), 'training failed to establish a provider'
    assert any(s['io_prediction_hit'] and s['io_prediction_target_addr'] == target for s in samples), (
        'trained provider did not reconstruct target', target,
        [(s['io_prediction_hit'], s['io_prediction_target_addr']) for s in samples])
    return samples[-1]


def window_endpoints(dut):
    return matching(dut, r'observe_.*(?:io_write_\d+_valid|io_read_\d+_ready|io_r_req_valid|rTable__io_writeValid)$|^observe_tables_\d+__io_update_(?:valid|resetUsefulCnt)$|^observe_(?:read|write)_handshake_')


def check_top_window(dut, *, enabled=True, pending=0, near_tick=False, require_meta=False):
    """T0/T1/T2 kills, sustained activity and protection after local done."""
    rows, _ = geometry(dut)
    memories = matching(dut, r'^observe_memory_')
    valid = matching(dut, r'^observe_rTable__regions_\d+_valid$')
    buffer = matching(dut, r'^observe_buffer_')
    endpoints = window_endpoints(dut)
    s1_tokens = matching(dut, r'^observe_tables_\d+__s1_valid$')
    meta = ['io_meta_valid'] if 'io_meta_valid' in dut.outputs else []
    if require_meta:
        assert meta, 'meta.valid must be a retained real DUT output'
    with dut.session() as session:
        initialize(session)
        learn(session)
        if require_meta:
            # Keep both provider and alternate payloads alive at the boundary.
            learn(session, table=1, target=0x280123)
            assert session.last[1]['io_meta_valid'] == 1
            assert session.last[1]['io_meta_provider_valid'] == 1
            assert session.last[1]['io_meta_altProvider_valid'] == 1
        assert any(session.last[1][n] for n in memories), 'no old entry'
        assert any(session.last[1][n] for n in valid), 'cross-region training did not create RegionWays'
        assert session.last[1]['observe_s3_provided'], 'no old S3 token'
        if near_tick:
            width = dut.outputs['observe_tickCnt_value']
            event = training(dut) | {'io_train_meta_ittage_allocate_valid': 0}
            for _ in range((1 << width) - 2):
                session.step(event)
            assert session.last[1]['observe_tickCnt_value'] >= (1 << width) - 4, 'tick precondition not reached'
        # Position a training token at T1 or T2 before the trigger.
        pending_tokens = 0
        if pending:
            session.step(training(dut, target=0x280321))
            if pending == 2:
                session.step()
            token = ('observe_updateValid_REG' if pending == 1 else None)
            if token:
                assert session.last[1][token], 'T1 precondition absent'
                pending_tokens = session.last[1][token]
            else:
                pending_tokens = sum(session.last[1][n] for n in matching(dut, r'observe_tables_\d+__io_update_valid$'))
                assert pending_tokens, 'T2 precondition absent'
        trigger = lookup() | training(dut) | {'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_enable': int(enabled)}
        before, after = session.step(trigger)
        assert before['io_resetDone'] == 0, 'done must be low on T'
        assert before['io_prediction_hit'] == 0
        zero(before, meta, 'T meta.valid')
        zero(after, meta, 'T+1 meta.valid')
        zero(before, endpoints, 'T side effects')
        zero(after, valid + buffer + ['observe_s3_provided'], 'T+1 tokens')
        local_done = None
        for tick in range(rows + 24):
            event = lookup(0x10000 + tick * 2) | training(dut, target=0x380001 + tick)
            event |= {'io_bpuFlushing': 1, 'io_enable': int(enabled)}
            for name, width in dut.inputs.items():
                if 'foldedPhr' in name:
                    event[name] = (tick * 7 + 1) & ((1 << width) - 1)
            before, after = session.step(event)
            zero(before, endpoints + meta + ['io_prediction_hit', 'observe_t0_fire', 'observe_updateValid'], 'window endpoints')
            zero(after, meta, 'window meta.valid after edge')
            zero(after, valid + buffer + s1_tokens + ['observe_s3_provided'], 'window tokens')
            zero(before, matching(dut, r'^observe_updateAlloc_\d+$'), 'invalid allocation defaults')
            # Constant trainReady is optimized out in some generated builds.
            # Its source check remains separate from dynamic fire assertions.
            if 'io_trainReady' in before:
                assert before['io_trainReady'] == 1, 'trainReady interface changed'
            if after['io_resetDone']:
                local_done = tick if local_done is None else local_done
                zero(after, memories, 'all SRAM after local done')
        assert local_done is not None and local_done < rows + 8, 'missing local completion'
        for _ in range(4):
            before, after = session.step(lookup())
            zero(before, ['io_prediction_hit'], 'old hit after release')
            zero(after, memories + valid + buffer, 'discarded inputs replayed')
        learn(session, target=0x480321)
        # A second flush runs in the SAME simulator, without hardware reset.
        # This catches a sticky resetDone and previous-window state reuse.
        assert any(session.last[1][n] for n in memories)
        assert any(session.last[1][n] for n in valid)
        before, after = session.step(lookup() | training(dut, target=0x580001) |
                                     {'io_contextFlush': 1, 'io_bpuFlushing': 1})
        assert before['io_resetDone'] == 0
        zero(before, endpoints + ['io_prediction_hit'], 'second T side effects')
        zero(before, meta, 'second T meta.valid')
        zero(after, meta, 'second T+1 meta.valid')
        zero(after, valid + buffer + ['observe_s3_provided'], 'second T+1 clear')
        for tick in range(rows + 24):
            before, after = session.step(lookup(0x10000 + tick * 2) | training(dut) |
                                         {'io_bpuFlushing': 1})
            zero(before, endpoints + meta + ['io_prediction_hit'], 'second window endpoints')
            zero(after, meta, 'second window meta.valid after edge')
            zero(after, valid + buffer + s1_tokens + ['observe_s3_provided'], 'second window tokens')
            if after['io_resetDone']:
                zero(after, memories, 'second all-row clear')
        assert session.last[1]['io_resetDone'] == 1
        for _ in range(8):
            before, after = session.step(lookup())
            zero(before, ['io_prediction_hit'], 'second cold lookup')
            zero(after, memories + valid + buffer, 'second stale replay')
        learn(session, target=0x680321)
    return {'status': 'PASS', 'pending_stage': pending, 'rows': rows,
            'pending_training_tokens_at_T': pending_tokens,
            'read_input_valid_at_T': trigger['io_stageCtrl_s1_fire'],
            'completed_flushes': 2,
            'real_meta_valid_checked': bool(meta),
            'blocked_endpoints': len(endpoints),
            'local_done_tick': local_done, 'protected_tail_cycles': rows + 24 - local_done - 1}


def check_negative_provider(dut):
    with dut.session() as session:
        initialize(session)
        learn(session, pc=0)
        event = training(dut, pc=0) | {
            'io_train_meta_ittage_allocate_valid': 0,
            'io_train_meta_ittage_provider_valid': 1,
            'io_train_meta_ittage_provider_bits': 0,
            'io_train_meta_ittage_providerCnt_value': 1,
            'io_train_meta_ittage_providerTarget_addr': 0,
        }
        session.step(event)
        for _ in range(12):
            session.step()
        samples = [session.step(lookup(0))[1] for _ in range(8)]
        assert any(s['io_prediction_hit'] and s['io_prediction_target_addr'] == 0 and
                   s['io_meta_providerCnt_value'] == 0 and not s['io_meta_altProvider_valid']
                   for s in samples), 'negative provider / no alternate boundary was not reached'
        before, after = session.step(lookup() | {'io_contextFlush': 1, 'io_bpuFlushing': 1})
        assert before['io_prediction_hit'] == 0 and after['observe_s3_provided'] == 0


def check_useful_boundary(dut, *, phase):
    """Reach real tick saturation and flush before/after its T2 register."""
    assert phase in {'saturated', 'registered'}
    rows, _ = geometry(dut)
    maximum = (1 << dut.outputs['observe_tickCnt_value']) - 1
    pending = matching(dut, r'^observe_tables_\d+_io_update_resetUsefulCnt_REG$')
    reset_outputs = matching(dut, r'^observe_tables_\d+__io_update_resetUsefulCnt$')
    need_reset = matching(dut, r'^observe_tables_\d+__needReset$')
    useful = matching(dut, r'^observe_tables_\d+__usefulCanReset$')
    memories = matching(dut, r'^observe_memory_')
    regions = matching(dut, r'^observe_rTable__regions_\d+_valid$')
    buffers = matching(dut, r'^observe_buffer_')
    endpoints = window_endpoints(dut)

    def reach_saturation(session):
        initialize(session)
        learn(session)
        event = training(dut) | {'io_train_meta_ittage_allocate_valid': 0}
        session.run_until(lambda before, after: after['observe_tickCnt_value'] == maximum,
                          inputs=event, max_cycles=maximum + 8)
        assert session.last[1]['observe_tickCnt_value'] == maximum, 'tick must reach actual saturation'
        zero(session.last[1], pending + need_reset, 'saturation precondition')

    # Control run: the SAME naturally generated pulse must start table aging
    # when no flush is present. This prevents a permanently-zero pulse passing.
    with dut.session() as control:
        reach_saturation(control)
        _, after = control.step()
        assert all(after[n] for n in pending + reset_outputs), 'no genuine registered useful-reset pulse'
        _, after = control.step()
        assert all(after[n] for n in need_reset), 'unflushed control did not start aging'

    with dut.session() as session:
        reach_saturation(session)
        if phase == 'registered':
            _, after = session.step()
            assert all(after[n] for n in pending + reset_outputs), 'pending T2 useful-reset token absent'
            zero(after, need_reset, 'pulse has already reached the table')
        before, after = session.step(lookup() | training(dut) |
                                     {'io_contextFlush': 1, 'io_bpuFlushing': 1})
        tick_at_T = before['observe_tickCnt_value']
        pending_at_T = sum(before[n] for n in pending)
        assert (tick_at_T == maximum) if phase == 'saturated' else (pending_at_T == len(pending))
        if phase == 'saturated':
            assert all(after[n] for n in pending), 'saturated event did not cross the trigger edge'
        zero(before, endpoints, 'useful reset at T')
        zero(after, need_reset + buffers + regions, 'useful reset at T+1')
        for tick in range(rows + 24):
            event = lookup(0x10000 + tick * 2) | training(dut, target=0x380001 + tick)
            before, after = session.step(event | {'io_bpuFlushing': 1})
            zero(before, endpoints + ['io_prediction_hit'], 'useful reset window endpoints')
            zero(after, need_reset + useful + buffers + regions, 'blocked old aging started')
            if after['io_resetDone']:
                zero(after, memories, 'old aging/write restored SRAM')
        assert after['io_resetDone'] == 1
        for _ in range(8):
            before, after = session.step(lookup())
            zero(before, ['io_prediction_hit'] + reset_outputs, 'old useful pulse replayed')
            zero(after, memories + need_reset + buffers + regions, 'old context replayed')
        learn(session, target=0x480321)
    return {'status': 'PASS', 'phase': phase, 'tick_saturation': maximum,
            'tick_at_T': tick_at_T, 'pending_reset_useful_at_T': pending_at_T,
            'tables': len(pending), 'unflushed_control_started_aging': True,
            'window_reset_useful_blocked': True, 'post_release_replay': False}


def table_update(pc=0, target=0x1234):
    return {'io_update_valid': 1, 'io_update_alloc': 1, 'io_update_correct': 1,
            'io_update_startPc_addr': pc, 'io_update_targetOffset_offset_addr': target,
            'io_update_targetOffset_usePcRegion': 1}


def check_table_buffer(dut, *, full=False, useful=False, require_context_invalidation=False):
    rows, _ = geometry(dut)
    buffer = matching(dut, r'^observe_buffer_')
    dirty = matching(dut, r'^observe_buffer_.*dirty')
    reuse_payload = matching(dut, r'__entries_\d+_\d+_|__state_reg$')
    shadow = matching(dut, r'^observe_buffer_.*shadowValid')
    read_valid = matching(dut, r'^observe_ittage_write_buffer_bank\d+__io_read_\d+_valid$')
    memories = matching(dut, r'^observe_memory_')
    endpoints = window_endpoints(dut)
    bank_ids = sorted({int(re.search(r'ittage_write_buffer_bank(\d+)', n)[1]) for n in dut.outputs if 'ittage_write_buffer_bank' in n})
    assert bank_ids == list(range(len(bank_ids)))
    banks = len(bank_ids)
    slots = len(dirty) // banks
    with dut.session() as session:
        initialize(session)
        # Leave a clean shadow and nonzero SRAM in every bank first.
        for bank in bank_ids:
            session.step(table_update(bank))
            for _ in range(8):
                session.step()
        assert any(session.last[1][n] for n in memories), 'normal write did not reach SRAM'
        pending_banks = []
        for bank in bank_ids:
            # Keep this bank busy with reads so pending writes cannot drain.
            # Earlier banks drain while a later bank is being filled. Seed
            # them fully so a partial-occupancy trigger still has dirty state
            # in multiple banks simultaneously, rather than only in history.
            occupancy = slots if full or bank != bank_ids[-1] else max(1, slots // 2)
            for slot in range(occupancy):
                session.step(table_update((slot + 1) * banks + bank) |
                             {'io_req_valid': 1, 'io_req_bits_startPc_addr': bank})
            sample = session.last[1]
            # observe_buffer names omit instance prefixes. Derive controls
            # through the direct per-instance aliases instead.
            bank_dirty = matching(dut, rf'observe_ittage_write_buffer_bank{bank}__dirty_\d+_\d+$')
            count = sum(bool(sample[n]) for n in bank_dirty)
            assert count == occupancy, ('occupancy precondition', bank, count, slots)
            pending_banks.append(bank)
        if useful:
            session.step({'io_update_resetUsefulCnt': 1, 'io_req_valid': 1})
        before, after = session.step({'io_contextFlush': 1, 'io_bpuFlushing': 1} | table_update())
        occupancy_at_T = {bank: sum(bool(before[n]) for n in matching(
            dut, rf'observe_ittage_write_buffer_bank{bank}__dirty_\d+_\d+$')) for bank in bank_ids}
        if full:
            assert slots in occupancy_at_T.values(), ('no full bank at T', occupancy_at_T)
        elif banks > 1:
            assert sum(count > 0 for count in occupancy_at_T.values()) >= 2, (
                'multiple-bank dirty precondition absent at T', occupancy_at_T)
        zero(before, endpoints, 'T write/dequeue')
        zero(after, buffer, 'T buffer authorization clear')
        if require_context_invalidation:
            trigger_before, trigger_after = before, after
            assert any(before[n] for n in reuse_payload), 'old entry/replacer precondition absent'
            assert any(before[n] for n in shadow), 'old shadow precondition absent'
            assert any(before[n] for n in read_valid), 'pending read precondition absent'
            zero(after, read_valid, 'old requests still authorized after contextFlush')
            # Shared WriteBuffer semantics invalidate dirty and shadowValid.
            # entries and internal PLRU may physically retain old values; a
            # post-flush same-address rewrite below proves shadow cannot
            # suppress a new-context update after Entry SRAM has been reset.
        saw_useful = False
        for tick in range(rows + 24):
            event = {'io_bpuFlushing': 1}
            if useful:
                event['io_update_resetUsefulCnt'] = 1
            else:
                event |= table_update(tick * banks) | {'io_req_valid': 1, 'io_req_bits_startPc_addr': tick % banks}
            before, after = session.step(event)
            saw_useful |= bool(before['observe_usefulCanReset'])
            zero(before, endpoints, 'window enqueue/dequeue/read')
            zero(after, buffer, 'buffer refilled in window')
            if after['io_sramResetDone']:
                zero(after, memories, 'late write restored SRAM')
        if useful:
            assert saw_useful, 'useful-only stimulus did not become active'
        # No input from the window is implicitly replayed. Pending useful
        # aging may legally resume after release, so only check entry data
        # here before re-enabling normal writes.
        session.step()
        zero(session.last[1], memories, 'old update replayed')
        session.step(table_update())
        for _ in range(12):
            session.step()
        assert any(session.last[1][n] for n in memories), 'clean shadow suppressed same-address rewrite'
    return {'status': 'PASS', 'rows': rows, 'banks': banks, 'slots_per_bank': slots,
            'pending_banks_at_seed': pending_banks, 'dirty_slots_at_T': occupancy_at_T,
            'full': full, 'useful_only': useful,
            'old_payload_fields_at_T': sum(bool(trigger_before[n]) for n in reuse_payload) if require_context_invalidation else None,
            'old_payload_fields_after_T': sum(bool(trigger_after[n]) for n in reuse_payload) if require_context_invalidation else None,
            'read_valid_blocked_after_T': require_context_invalidation}


def check_read_response_boundary(dut):
    """An outstanding T response may stay valid; it must never reach S3."""
    rows, _ = geometry(dut)
    responses = matching(dut, r'^observe_tables_\d+__io_resp_valid$')
    tokens = matching(dut, r'^observe_tables_\d+__s1_valid$')
    endpoints = window_endpoints(dut)
    with dut.session() as session:
        initialize(session)
        learn(session)
        assert any(session.last[1][n] for n in responses), 'no outstanding old response'
        assert session.last[1]['observe_s3_provided'], 'no old S3 authorization'
        assert session.last[1]['io_prediction_target_addr'], 'old target must be nonzero'
        before, after = session.step(lookup() | {'io_contextFlush': 1, 'io_bpuFlushing': 1})
        # Table resp.valid deliberately has no combinational flush mask.
        assert any(before[n] for n in responses), 'T response precondition absent'
        zero(before, endpoints + ['io_prediction_hit'], 'T response escaped')
        zero(after, responses + tokens + ['observe_s3_provided'], 'T+1 response drain')
        for _ in range(rows + 8):
            before, after = session.step(lookup() | {'io_bpuFlushing': 1})
            zero(before, endpoints + responses + ['io_prediction_hit'], 'old response captured')
            zero(after, tokens + ['observe_s3_provided'], 'S3 authorization restored')
        assert after['io_resetDone'] == 1
        # Expose S3 immediately on release while S2 is stalled. A full lookup
        # could overwrite a forgotten S3 token and hide a missing flush clear.
        for _ in range(4):
            before, after = session.step({'io_enable': 1, 'io_stageCtrl_s3_fire': 1})
            zero(before, ['io_prediction_hit', 'observe_s3_provided'], 'stalled release reused S3')
            zero(after, ['io_prediction_hit', 'observe_s3_provided'], 'stalled release reused S3')
        for _ in range(8):
            before, after = session.step(lookup())
            zero(before, ['io_prediction_hit'], 'cold lookup reused old response')
        learn(session, target=0x480321)
    return {'status': 'PASS', 'old_response_valid_at_T': True,
            'response_drained_at_T1': True, 's2_stalled_release_cycles': 4}


def check_allocation_defaults(dut):
    """Check every table with active training, with and without allocation."""
    allocations = matching(dut, r'^observe_updateAlloc_\d+$')
    writes = matching(dut, r'^observe_rTable__io_writeValid$')
    with dut.session() as session:
        initialize(session)
        for table in range(len(allocations)):
            # Positive control: a real cross-region allocation selects exactly
            # one table and authorizes RegionWays. Others must default false.
            event = training(dut, table=table)
            _, active = session.step(event)
            assert active['observe_updateValid'] == 1, 'positive control has no T1 training'
            for name in allocations:
                selected = int(re.search(r'updateAlloc_(\d+)$', name)[1]) == table
                assert active[name] == int(selected), ('allocation defaults', table, name, active[name])
            assert active[writes[0]] == 1, 'positive allocation did not authorize RegionWays'
            session.step()
            # Both a correct prediction and a mispredict without a candidate
            # have valid T1 training but must not create a RegionWays write.
            for reason, overrides in (
                ('correct', {'io_train_branches_0_bits_mispredict': 0}),
                ('no_candidate', {'io_train_meta_ittage_allocate_valid': 0}),
            ):
                _, active = session.step(event | overrides)
                assert active['observe_updateValid'] == 1, (reason, 'no valid T1 precondition')
                zero(active, allocations + writes, reason + ' must not allocate')
                session.step()
        # Stale allocation payload without a training token has no authority.
        _, idle = session.step({'io_train_meta_ittage_allocate_valid': 1})
        assert idle['observe_updateValid'] == 0
        zero(idle, allocations + writes, 'invalid training must not allocate')
    return {'status': 'PASS', 'tables_checked': len(allocations),
            'active_no_allocation_reasons': ['correct', 'no_candidate']}
