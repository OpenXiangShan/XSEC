"""Directed TAGE scenarios with hard preconditions and per-endpoint assertions.

Only external DUT/MBIST inputs are driven. Probes are read-only. Each scenario
runs in one persistent process and emits evidence only after its checks pass.
"""
from __future__ import annotations

import re

from .bpu_tage_proof import PreconditionBlocked
from .bpu_tage_reference import UsefulScan, reset_done_offset


def initialize(session, topology):
    session.step({'reset': 1})
    session.step({'reset': 1})
    return session.run_until(lambda before, after: after['io_sramResetDone'] == 1,
                             inputs={'io_enable': 1} if topology.module == 'Tage' else {},
                             max_cycles=topology.completion_offset + 16)[1]


def table_write(table, row=0, *, bank_mask=None, way_mask=None, tag=0x11,
                counter=None, useful=None, entry=True, useful_en=True):
    event = {'io_writeReq_valid': 1, 'io_writeReq_bits_setIdx': row % table.sets,
             'io_writeReq_bits_bankMask': (1 << table.banks) - 1 if bank_mask is None else bank_mask,
             'io_writeReq_bits_wayMask': (1 << table.ways) - 1 if way_mask is None else way_mask}
    for way in range(table.ways):
        event.update({f'io_writeReq_bits_writeEntryEn_{way}': int(entry),
                      f'io_writeReq_bits_writeUsefulEn_{way}': int(useful_en),
                      f'io_writeReq_bits_actualTakenMask_{way}': 1,
                      f'io_writeReq_bits_entries_{way}_valid': 1,
                      f'io_writeReq_bits_entries_{way}_tag': (tag + way) & ((1 << table.tag_width) - 1),
                      f'io_writeReq_bits_entries_{way}_takenCtr_value': (1 << table.entry_counter_width) - 1 if counter is None else counter,
                      f'io_writeReq_bits_usefulCtrs_{way}_value': (1 << table.useful_counter_width) - 1 if useful is None else useful})
    return event


def table_read(table, row=0, *, bank_mask=None, port=0):
    return {f'io_readReq_{port}_valid': 1,
            f'io_readReq_{port}_bits_setIdx': row % table.sets,
            f'io_readReq_{port}_bits_bankMask': (1 << table.banks) - 1 if bank_mask is None else bank_mask}


def table_activity(table, tick):
    event = table_write(table, tick % table.sets, tag=0x41 + tick % 7)
    # Prediction and train read ports must not request the same bank.
    first = sum(1 << bank for bank in range(table.banks) if bank % 2 == 0)
    second = ((1 << table.banks) - 1) ^ first
    event.update(table_read(table, tick, bank_mask=first))
    if second:
        event.update(table_read(table, tick + 1, bank_mask=second, port=1))
    return event


def mbist_seed_event(dut, row, salt=0):
    groups = sorted({name.rsplit('_', 1)[0] for name in dut.inputs
                     if name.startswith('boreChildrenBd_') and name.endswith('_wdata')})
    if not groups:
        raise PreconditionBlocked('generated DUT has no MBIST write inputs for all-row seed')
    event = {}
    for index, prefix in enumerate(groups):
        for name, width in dut.inputs.items():
            if not name.startswith(prefix + '_'):
                continue
            suffix = name[len(prefix) + 1:]
            if suffix in {'ack', 'selectedOH', 'we', 'req', 'writeen', 'all'}:
                event[name] = (1 << width) - 1
            elif suffix in {'wdata', 'wmask', 'indata', 'be'}:
                mask = (1 << width) - 1
                if suffix in {'wdata', 'indata'}:
                    pattern = ((row + 1) * 0x9E37 + (index + 1) * 0x27 + salt * 0x101) & mask
                    # Every two-bit useful lane stays nonzero; Entry valid stays set.
                    event[name] = pattern | sum(1 << bit for bit in range(0, width, 2)) | (1 << (width - 1))
                else:
                    event[name] = mask
            elif suffix in {'addr', 'addr_rd'}:
                event[name] = row % (1 << width)
    return event


def seed_all(session, dut, topology, *, salt=0):
    for row in range(max(m.rows for m in topology.memories)):
        event = mbist_seed_event(dut, row, salt)
        # The exported MBIST route is pipelined; keep each address stable.
        for _ in range(10):
            session.step(event)
    for _ in range(12):
        session.step()
    sample = session.last[1]
    if not all(sample[m.bitmap] == (1 << m.rows) - 1 for m in topology.memories):
        raise PreconditionBlocked('MBIST did not occupy every physical row')
    return sample


def memory_snapshot(session, topology, *, inputs=None):
    result = {m.path: [] for m in topology.memories}
    for row in range(max(m.rows for m in topology.memories)):
        _, sample = session.step({**(inputs or {}), 'probe_memory_row': row})
        for memory in topology.memories:
            if row < memory.rows:
                result[memory.path].append(sample[memory.word])
    return result


def buffer_paths(topology, pattern):
    return topology.paths(r'(?:.*\.)?' + pattern)


def assert_buffers_empty(topology, sample, evidence):
    valid = buffer_paths(topology, r'tage_entry_write_buffer_bank\d+\.(?:dirty|shadowValid)_\d+_\d+')
    queues = buffer_paths(topology, r'tage_useful_write_buffer_bank\d+_way\d+\.empty')
    evidence.check('all_entry_slots_invalid', all(topology.read(sample, p) == 0 for p in valid))
    evidence.check('all_useful_queues_empty', all(topology.read(sample, p) == 1 for p in queues))
    pointers = buffer_paths(topology, r'tage_useful_write_buffer_bank\d+_way\d+\.(?:enq_ptr_value|deq_ptr_value|maybe_full)')
    evidence.check('useful_pointers_and_occupancy_reset', all(topology.read(sample, p) == 0 for p in pointers))


def assert_no_enqueue(topology, sample, evidence):
    entry = buffer_paths(topology, r'tage_entry_write_buffer_bank\d+\.io_write_\d+_valid')
    useful = buffer_paths(topology, r'tage_useful_write_buffer_bank\d+_way\d+\.io_enq_valid')
    evidence.check('entry_and_useful_enqueue_valid_zero', all(topology.read(sample, p) == 0 for p in entry + useful))


def lane_root(memory):
    return memory.path.split('.tage_', 1)[0] + '.tage_' + memory.path.split('.tage_', 1)[1].split('.')[0] if '.tage_' in memory.path else memory.path.split('.')[0]


def scan_flush(session, topology, evidence, *, activity=None, trigger=None, extra_window=8,
               require_full_seed=True):
    """Exact per-instance Entry scan and logical useful scan, then held window."""
    seeded = session.last[1]
    if require_full_seed:
        evidence.precondition('all_physical_rows_nonzero', all(
            seeded[m.bitmap] == (1 << m.rows) - 1 for m in topology.memories))
    start = {'io_contextFlush': 1, 'io_bpuFlushing': 1}
    if topology.module != 'Tage':
        start['io_usefulResetStart'] = 1
    start.update(trigger or {})
    t = session.cycle
    before, after = session.step(start)
    evidence.event('context_flush_single_pulse')
    models = {}
    for table in topology.tables:
        prefix = topology.table_prefix(table)
        evidence.check(prefix + 'entry_done_low_at_T', topology.read(after, prefix + 'io_entryResetDone') == 0)
        for bank in range(table.banks):
            model = UsefulScan(table.sets)
            model.edge(start=True, write_fire=False)
            models[(table.path, bank)] = model
            evidence.check(prefix + f'useful_restart_b{bank}',
                           topology.read(after, prefix + f'usefulResetSetIdx_{bank}') == 0)
    if 'io_resetDone' in after:
        evidence.check('top_done_low_at_T', after['io_resetDone'] == 0)
    completion = reset_done_offset(topology.entry_rows, topology.logical_sets)
    for offset in range(1, completion + extra_window):
        event = activity(offset) if activity else {}
        before, after = session.step({**event, 'io_bpuFlushing': 1})
        for memory in topology.memories:
            root = lane_root(memory)
            if memory.role == 'entry' and offset <= memory.rows:
                evidence.check(root + f'_scan_addr_{offset}', topology.read(before, root + '._resetSet') == offset - 1)
                evidence.check(root + '_scan_active', topology.read(before, root + '._resetState') == 1)
                evidence.check(root + '_ordinary_write_backpressure', topology.read(before, root + '.io_w_req_ready') == 0)
                raw = memory.path.rsplit('.', 1)[0]
                evidence.check(raw + '_scan_zero_data', topology.read(before, raw + '.RW0_wdata') == 0)
                evidence.check(raw + '_scan_enable', topology.read(before, raw + '.RW0_en') == 1)
                evidence.check(raw + '_scan_wmode', topology.read(before, raw + '.RW0_wmode') == 1)
                evidence.check(raw + '_scan_physical_addr', topology.read(before, raw + '.RW0_addr') == offset - 1)
                expected = ((1 << memory.rows) - 1) ^ ((1 << offset) - 1)
                if require_full_seed:
                    evidence.check(memory.path + f'_monotonic_{offset}', after[memory.bitmap] == expected)
        for table in topology.tables:
            prefix = topology.table_prefix(table)
            table_offset = max(m.rows for m in topology.storage(table, 'entry')) + 1
            evidence.check(prefix + 'entry_done_exact', topology.read(before, prefix + 'io_entryResetDone') == int(offset >= table_offset))
            for bank in range(table.banks):
                model = models[(table.path, bank)]
                evidence.check(prefix + f'useful_index_b{bank}', topology.read(before, prefix + f'usefulResetSetIdx_{bank}') == model.index)
                evidence.check(prefix + f'useful_active_b{bank}', topology.read(before, prefix + f'usefulResetInFlightMask_{bank}') == int(model.active))
                memory = next(m for m in topology.storage(table, 'useful') if m.bank == bank and m.way == 0)
                root = lane_root(memory)
                fire = bool(topology.read(before, root + '.io_w_req_valid') and topology.read(before, root + '.io_w_req_ready'))
                if model.active:
                    evidence.check(root + '_useful_scan_no_stall', fire)
                    for m in topology.storage(table, 'useful'):
                        if m.bank != bank:
                            continue
                        raw = m.path.rsplit('.', 1)[0]
                        folds = table.sets // m.rows
                        evidence.check(raw + '_useful_physical_enable', topology.read(before, raw + '.RW0_en') == 1)
                        evidence.check(raw + '_useful_zero', topology.read(before, raw + '.RW0_wdata') == 0)
                        evidence.check(raw + '_folded_addr', topology.read(before, raw + '.RW0_addr') == model.index // folds)
                        evidence.check(raw + '_fold_mask', topology.read(before, raw + '.RW0_wmask') == 1 << (model.index % folds))
                model.edge(start=False, write_fire=fire)
        assert_no_enqueue(topology, before, evidence)
        assert_no_enqueue(topology, after, evidence)
        if offset <= topology.entry_rows:
            for m in topology.storage(role='entry'):
                root = lane_root(m)
                # FIRRTL removes the unused Decoupled ready port. rckEn is
                # the actual SRAM read clock acceptance after arbitration.
                evidence.check(root + '_read_not_accepted', topology.read(before, root + '.rckEn') == 0)
        if offset >= completion:
            evidence.check('all_storage_stays_zero_after_local_done', all(after[m.bitmap] == 0 for m in topology.memories))
            assert_buffers_empty(topology, after, evidence)
        if 'io_resetDone' in before:
            evidence.check('top_resetDone_exact', before['io_resetDone'] == int(offset >= completion))
    evidence.details(trigger_cycle=t, completion_offset=completion, protected_cycles=session.cycle - t)
    evidence.record.setdefault('flush_transactions', []).append({
        'trigger_cycle': t, 'completion_cycle': t + completion,
        'release_after_cycle': session.cycle, 'instance_paths': [table.path for table in topology.tables]})
    return t, completion


def occupy_buffers(session, table, *, count, entry=True, useful=True, bank_mask=None, way_mask=None):
    mask = (1 << table.banks) - 1 if bank_mask is None else bank_mask
    read = table_read(table, bank_mask=mask)
    for index in range(count):
        session.step({**table_write(table, 16 + index, bank_mask=mask, way_mask=way_mask,
                                   tag=0x31 + index, entry=entry, useful_en=useful), **read})
        session.step(read)
    session.step(read)
    return session.last[1]


def check_occupancy(topology, sample, evidence, table, count, *, entry, useful, bank_mask=None, way_mask=None):
    mask = (1 << table.banks) - 1 if bank_mask is None else bank_mask
    ways = (1 << table.ways) - 1 if way_mask is None else way_mask
    prefix = topology.table_prefix(table)
    for bank in range(table.banks):
        if not mask & (1 << bank):
            continue
        for way in range(table.ways):
            if not ways & (1 << way):
                continue
            if entry:
                paths = topology.paths(re.escape(prefix) + rf'tage_entry_write_buffer_bank{bank}\.dirty_{way}_\d+')
                evidence.precondition(f'entry_b{bank}_w{way}_occupancy_{count}', sum(topology.read(sample, p) for p in paths) == count)
            if useful:
                q = prefix + f'tage_useful_write_buffer_bank{bank}_way{way}.'
                enq, deq = topology.read(sample, q + 'enq_ptr_value'), topology.read(sample, q + 'deq_ptr_value')
                full = topology.read(sample, q + 'maybe_full')
                depth = table.queue_depth
                occupied = depth if enq == deq and full else (enq - deq) % depth
                evidence.precondition(f'useful_b{bank}_w{way}_occupancy_{count}', occupied == count)


def wrap_useful_queues(session, table, topology, evidence):
    queues = [f'tage_useful_write_buffer_bank{bank}_way{way}.'
              for bank in range(table.banks) for way in range(table.ways)]
    wraps = {queue: 0 for queue in queues}
    dequeues = {queue: 0 for queue in queues}
    for _ in range(table.queue_depth + 1):
        sample = occupy_buffers(session, table, count=1, entry=False, useful=True)
        check_occupancy(topology, sample, evidence, table, 1, entry=False, useful=True)
        for _ in range(table.queue_depth + 4):
            before, after = session.step()
            for queue in queues:
                old = topology.read(before, queue + 'deq_ptr_value')
                new = topology.read(after, queue + 'deq_ptr_value')
                fire = (topology.read(before, queue + 'io_deq_valid')
                        and topology.read(before, queue + 'io_deq_ready'))
                evidence.check(queue + 'dequeue_pointer_tracks_handshake',
                               new == (old + int(bool(fire))) % table.queue_depth)
                dequeues[queue] += int(bool(fire))
                wraps[queue] += int(bool(fire) and old == table.queue_depth - 1 and new == 0)
            if all(topology.read(after, queue + 'empty') for queue in queues):
                break
        evidence.precondition('wrapped_queues_drained', all(
            topology.read(session.last[1], queue + 'empty') for queue in queues))
    evidence.precondition('dequeue_pointer_really_wrapped', all(wraps.values()))
    evidence.event('dequeue_pointer_wrap', sum(wraps.values()))
    evidence.details(useful_queue_wraps=wraps, useful_queue_dequeues=dequeues)


def same_address_rewrite(session, table, topology, evidence, *, tag=0x67):
    event = table_write(table, row=16, tag=tag)
    session.step(event)
    accepted = False
    for _ in range(table.queue_depth + 6):
        before, after = session.step()
        enqueues = buffer_paths(topology, r'tage_entry_write_buffer_bank\d+\.io_write_\d+_valid')
        accepted |= any(topology.read(before, p) for p in enqueues)
    evidence.check('same_address_new_write_enqueued', accepted)
    session.step(table_read(table, row=16))
    _, response = session.step()
    for way in range(table.ways):
        evidence.check(f'same_address_value_w{way}', response[f'io_readResp_0_entries_{way}_valid'] == 1
                       and response[f'io_readResp_0_entries_{way}_tag'] == ((tag + way) & ((1 << table.tag_width) - 1)))


def run_table_case(bundle, point, subcase, proof, *, shared_cases=None):
    dut, topology, instance = bundle.dut, bundle.topology, bundle.instance
    proof.bind(topology, dut.directory)
    table = topology.tables[0]
    context = (proof.cases(shared_cases, 'tage_table', instance=instance) if shared_cases
               else proof.case(point, subcase, 'tage_table', instance=instance))
    with context as evidence, dut.session() as session:
        initialize(session, topology)
        evidence.precondition('all_bank_way_storage_lanes_bound', len(topology.memories) == 2 * table.banks * table.ways)
        if point in {1, 3, 4, 5, 7, 8, 28}:
            seed_all(session, dut, topology)
            if point == 3 or any(p == 3 for p, _ in (shared_cases or [])):
                words = memory_snapshot(session, topology)
                evidence.precondition('different_nonzero_boundary_words', all(
                    values[0] != 0 and values[-1] != 0 and values[0] != values[-1] for values in words.values()))
                evidence.details(boundary_words={name: [values[0], values[-1]] for name, values in words.items()})
                for memory in topology.storage(table, 'entry'):
                    counter_mask = (1 << table.entry_counter_width) - 1
                    tag_mask = (1 << table.tag_width) - 1
                    evidence.precondition(memory.path + '_all_entry_fields_nonzero', all(
                        ((word >> (table.tag_width + table.entry_counter_width)) & 1)
                        and ((word >> table.entry_counter_width) & tag_mask)
                        and (word & counter_mask) for word in words[memory.path]))
            if point == 8:
                position = {'collision_start': 0, 'collision_mid': table.sets // 2,
                            'collision_end': table.sets - 1}[subcase]
                session.step({'io_usefulResetStart': 1})
                for _ in range(position):
                    session.step()
                sample = session.last[1]
                evidence.precondition('periodic_scan_active_before_flush', sample['io_usefulResetInFlight'] == 1)
                for bank in range(table.banks):
                    evidence.precondition(f'collision_position_b{bank}', topology.read(sample, f'usefulResetSetIdx_{bank}') == position)
                scan_flush(session, topology, evidence, activity=lambda tick: table_activity(table, tick),
                           trigger={'io_usefulResetStart': 1}, require_full_seed=False)
            else:
                scan_flush(session, topology, evidence, activity=lambda tick: table_activity(table, tick))
            if point == 28:
                session.step()
                seed_all(session, dut, topology, salt=1)
                scan_flush(session, topology, evidence, activity=lambda tick: table_activity(table, tick))
                evidence.event('two_nonempty_scans', 2)
            evidence.event('all_arrays_and_rows_checked', len(topology.memories) * table.sets)
            return
        if point == 13:
            seed_all(session, dut, topology)
            # Ordinary request really reaches a queue before periodic reset starts.
            session.step(table_write(table, 20, entry=False, useful_en=True))
            session.step(table_read(table, 20))
            session.step({'io_usefulResetStart': 1})
            models = {bank: UsefulScan(table.sets, active=True) for bank in range(table.banks)}
            qualified = 0
            for tick in range(table.sets):
                before, after = session.step(table_write(table, tick, entry=False))
                for bank, model in models.items():
                    evidence.check(f'periodic_scan_set_b{bank}', topology.read(before, f'usefulResetSetIdx_{bank}') == model.index)
                    for m in topology.storage(table, 'useful'):
                        if m.bank != bank:
                            continue
                        raw = m.path.rsplit('.', 1)[0]
                        folds = table.sets // m.rows
                        evidence.check(raw + '_zero_wins', topology.read(before, raw + '.RW0_wdata') == 0)
                        evidence.check(raw + '_address_wins', topology.read(before, raw + '.RW0_addr') == model.index // folds)
                        evidence.check(raw + '_mask_wins', topology.read(before, raw + '.RW0_wmask') == 1 << (model.index % folds))
                        q = f'tage_useful_write_buffer_bank{bank}_way{m.way}.'
                        root = lane_root(m)
                        evidence.check(root + '_periodic_scan_handshake', topology.read(before, root + '.io_w_req_valid') == 1
                                       and topology.read(before, root + '.io_w_req_ready') == 1
                                       and topology.read(before, raw + '.RW0_en') == 1)
                        qualified += topology.read(before, q + 'io_enq_valid')
                        evidence.check(q + 'old_dequeue_blocked', topology.read(before, q + 'io_deq_ready') == 0)
                    model.edge(start=False, write_fire=True)
            evidence.event('ordinary_useful_enqueue_during_periodic_reset', qualified)
            # Sample at the final scan edge, before ordinary queued writes resume.
            evidence.check('periodic_final_all_useful_zero', all(session.last[1][m.bitmap] == 0 for m in topology.storage(table, 'useful')))
            return
        if point in {6, 12}:
            # Only one bank/way participates, so the T-cycle count has no port ambiguity.
            sample = occupy_buffers(session, table, count=1, bank_mask=1, way_mask=1)
            check_occupancy(topology, sample, evidence, table, 1, entry=True, useful=True, bank_mask=1, way_mask=1)
            before, after = session.step({'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_usefulResetStart': 1})
            entry = next(m for m in topology.memories if m.role == 'entry' and m.bank == 0 and m.way == 0)
            useful = next(m for m in topology.memories if m.role == 'useful' and m.bank == 0 and m.way == 0)
            for m in (entry, useful):
                root = lane_root(m)
                fire = topology.read(before, root + '.io_w_req_valid') and topology.read(before, root + '.io_w_req_ready')
                evidence.event(m.role + '_old_write_at_T', int(bool(fire)))
            assert_buffers_empty(topology, after, evidence)
            # T has already occurred. Inspect all remaining scan and held-window cycles.
            for offset in range(1, topology.completion_offset + 8):
                before, after = session.step({'io_bpuFlushing': 1})
                assert_no_enqueue(topology, before, evidence)
                assert_buffers_empty(topology, after, evidence)
                if offset <= topology.entry_rows:
                    for m in topology.storage(role='entry'):
                        evidence.check(m.path + '_T_plus_1_backpressure', topology.read(before, lane_root(m) + '.io_w_req_ready') == 0)
                if offset >= topology.completion_offset:
                    evidence.check('no_late_residual_write', all(after[m.bitmap] == 0 for m in topology.memories))
                    assert_buffers_empty(topology, after, evidence)
            session.step()
            same_address_rewrite(session, table, topology, evidence)
            return
        if point in {9, 10, 11}:
            if subcase == 'shadow_rewrite':
                session.step(table_write(table, 16, tag=0x67))
                for _ in range(table.queue_depth + 5):
                    session.step()
                paths = buffer_paths(topology, r'tage_entry_write_buffer_bank\d+\.shadowValid_\d+_\d+')
                evidence.precondition('clean_shadow_exists', any(topology.read(session.last[1], p) for p in paths))
                scan_flush(session, topology, evidence, require_full_seed=False)
                same_address_rewrite(session, table, topology, evidence, tag=0x67)
            else:
                count = table.queue_depth if subcase == 'full' else max(1, table.queue_depth - 1)
                if subcase == 'wrapped':
                    wrap_useful_queues(session, table, topology, evidence)
                sample = occupy_buffers(session, table, count=count,
                                        entry=point == 9, useful=True)
                check_occupancy(topology, sample, evidence, table, count, entry=point == 9, useful=True)
                evidence.event('pending_buffers_at_flush', count)
                scan_flush(session, topology, evidence, require_full_seed=False,
                           activity=lambda tick: {**table_activity(table, tick),
                               **table_write(table, tick, entry=point != 11)})
                session.step()
                same_address_rewrite(session, table, topology, evidence)
            return
        raise ValueError(f'unregistered table scenario {point}/{subcase}')


# Tage top-level helpers use the encoded PrunedAddr.addr input. The low bank
# bits are already below the set field (the instruction-offset bit is pruned).
TOP_PC = 0x40004800


def top_lookup(dut, pc=TOP_PC, *, history=0):
    event = {'io_enable': 1, 'io_stageCtrl_s0_fire': 1, 'io_stageCtrl_s1_fire': 1,
             'io_startPc_addr': pc}
    for name, width in dut.inputs.items():
        if name.startswith('io_fromPhr_foldedPathHist_'):
            event[name] = history & ((1 << width) - 1)
    slots = sorted({int(m[1]) for name in dut.inputs for m in [re.match(r'io_fromMainBtb_result_(\d+)_valid', name)] if m})
    for slot in slots:
        event[f'io_fromMainBtb_result_{slot}_valid'] = int(slot == 0)
        position_pin = f'io_fromMainBtb_result_{slot}_bits_cfiPosition'
        position = pc & ((1 << (dut.inputs[position_pin] - 1)) - 1)
        event[position_pin] = position
        event[f'io_fromMainBtb_result_{slot}_bits_taken'] = 0
        event[f'io_fromMainBtb_s1_positions_{slot}'] = position
    return event


def top_train(dut, pc=TOP_PC, *, actual=1, mispredict=1, provider=False,
              table=0, way=0, counter=4, useful=0, alternate=0):
    position = pc & ((1 << (dut.inputs['io_train_branches_0_bits_cfiPosition'] - 1)) - 1)
    event = {'io_enable': 1, 'io_stageCtrl_t0_fire': 1,
             'io_train_startPcVec_dup_0_0_addr': pc,
             'io_train_branches_0_valid': 1,
             'io_train_branches_0_bits_taken': int(actual),
             'io_train_branches_0_bits_cfiPosition': position,
             'io_train_branches_0_bits_attribute_branchType': 1,
             'io_train_branches_0_bits_mispredict': int(mispredict),
             'io_train_meta_mbtb_entries_0_0_rawHit': 1,
             'io_train_meta_mbtb_entries_0_0_position': position,
             'io_train_meta_mbtb_entries_0_0_counter_value': 3 if alternate else 0,
             'io_train_meta_tage_entries_0_useProvider': int(provider),
             'io_train_meta_tage_entries_0_providerTableIdx': table,
             'io_train_meta_tage_entries_0_providerWayIdx': way,
             'io_train_meta_tage_entries_0_providerTakenCtr_value': counter,
             'io_train_meta_tage_entries_0_providerUsefulCtr_value': useful,
             'io_train_meta_tage_entries_0_altOrBasePred': int(alternate)}
    return event


def top_response(session, dut, topology, evidence, pc=TOP_PC, *, expected=None, require_hit=True, history=0):
    event = top_lookup(dut, pc, history=history)
    found = None
    for _ in range(6):
        before, after = session.step(event)
        if after['io_prediction_takenVec_0_valid']:
            found = after
    if require_hit:
        evidence.precondition('provider_hit_established', found is not None)
        if expected is not None:
            evidence.check('predicted_direction_matches_context', found['io_prediction_takenVec_0_bits'] == int(expected))
    else:
        evidence.check('cold_lookup_no_provider', found is None)
    evidence.event('complete_lookup_response', 1)
    return found


def train_packet(session, dut, topology, evidence, event, *, expected_meta=None, pending=False):
    before, after = session.step(event)
    evidence.precondition('legal_training_accepted', topology.read(before, 't0_fire') == 1 and before['io_trainReady'] == 1)
    if expected_meta is not None:
        evidence.precondition('requested_training_path', topology.read(before, 't0_useMeta') == int(expected_meta))
    samples = [before, after]
    for _ in range(2 if pending else 7):
        before, after = session.step({'io_enable': 1})
        samples.extend([before, after])
    return samples


def lane_seed(session, dut, topology, table, bank, way, *, valid=True, tag=None, counter=7, useful=0, pc=TOP_PC, row_override=None):
    """Drive one physical lane through its traced, real root MBIST inputs."""
    bank_bits = (table.banks - 1).bit_length()
    set_bits = (table.sets - 1).bit_length()
    row = (pc >> bank_bits) & (table.sets - 1)
    if row_override is not None:
        row = row_override
    if tag is None:
        position_width = dut.inputs['io_train_branches_0_bits_cfiPosition'] - 1
        position = pc & ((1 << position_width) - 1)
        tag = ((pc >> (bank_bits + set_bits)) ^ position) & ((1 << table.tag_width) - 1)
    prefix = topology.table_prefix(table)
    for role, value in [('entry', (int(valid) << (table.tag_width + table.entry_counter_width)) |
                          (tag << table.entry_counter_width) | counter), ('useful', useful)]:
        path = prefix + f'tage_{role}_sram_bank{bank}_way{way}'
        mapping = topology.mbist_lanes.get(path)
        if not mapping:
            raise PreconditionBlocked('root MBIST route unavailable: ' + path)
        memory = next(m for m in topology.storage(table, role) if m.bank == bank and m.way == way)
        folds = table.sets // memory.rows
        payload = value if role == 'entry' else sum(value << (lane * table.useful_counter_width) for lane in range(folds))
        event = {'io_enable': 1}
        for pin, root in mapping.items():
            if pin.endswith(('_ack', '_we', '_selectedOH', '_wmask')):
                event[root] = (1 << dut.inputs[root]) - 1
            elif pin.endswith('_wdata'):
                event[root] = payload
            elif pin.endswith(('_addr', '_addr_rd')):
                event[root] = row // folds
        for _ in range(10):
            session.step(event)
        for _ in range(4):
            session.step({'io_enable': 1})
    return row, tag


def clear_storage(session, topology, evidence):
    return scan_flush(session, topology, evidence, require_full_seed=False)


def learn_context(session, dut, topology, evidence, *, pc=TOP_PC, actual=1, max_packets=96):
    training = 0
    provider_seen = False
    for _ in range(max_packets):
        event = top_train(dut, pc, actual=actual, alternate=1 - int(actual), mispredict=1)
        train_packet(session, dut, topology, evidence, event)
        training += 1
        for _ in range(4):
            _, sample = session.step(top_lookup(dut, pc))
            if sample['io_prediction_takenVec_0_valid'] and sample['io_prediction_takenVec_0_bits'] == int(actual):
                provider_seen = True
        if provider_seen:
            break
    evidence.precondition('new_context_learned_from_training', provider_seen)
    evidence.check('new_entry_exists_after_training', any(session.last[1][m.bitmap] for m in topology.storage(role='entry')))
    evidence.event('new_training_packets', training)
    return top_response(session, dut, topology, evidence, pc, expected=actual)


def top_window_activity(dut, topology, tick, *, source='reread'):
    table = topology.tables[-1]
    event = top_lookup(dut, TOP_PC + (tick % 16) * table.banks, history=tick + 1)
    # Choose another bank for training, preserving the no-conflict contract.
    train_pc = TOP_PC + (1 if table.banks > 1 else 0)
    event.update(top_train(dut, train_pc, provider=source == 'provider',
                           mispredict=int(source != 'provider'), table=len(topology.tables) - 1,
                           counter=(1 << table.entry_counter_width) - 1))
    if table.banks == 1 and source != 'provider':
        event['io_stageCtrl_s0_fire'] = 0
    return event


TRAINING_PAYLOAD_FIELDS = {
    1: ('startPc', 'branches', 'setIdx', 'bankMask', 'useMeta', 'meta', 'basePred', 'mbtbHitMask', 'foldedHist'),
    2: ('branches', 'startPc', 'setIdx', 'bankMask', 'rawTag', 'readResp', 'useMeta', 'meta', 'basePred', 'mbtbHitMask'),
    3: ('branches', 'startPc', 'setIdx', 'bankMask', 'rawTag', 'readResp', 'useMeta', 'mbtbHitMask', 'cfiUseAltOnNaIdxVec', 'trainInfoVec'),
}


def training_payload_paths(topology):
    # Debug/trace-only fields may be eliminated by FIRRTL. Accept the three
    # known absent groups only if the selected module RTL has no reference at
    # all; a missing observation of retained hardware remains BLOCKED. All 29
    # source register groups have a separate mandatory source-clear check.
    from .bpu_tage_observations import rtl_text
    result = {}
    for stage, fields in TRAINING_PAYLOAD_FIELDS.items():
        for field in fields:
            group = f't{stage}_{field}'
            pattern = group + r'(?:_.*)?'
            if group in {'t3_startPc', 't3_useMeta', 't3_mbtbHitMask'}:
                if not re.search(r'\b' + group + r'(?:_\w+)?\b', rtl_text(topology.module, topology.build_root)):
                    continue
            result[group] = topology.paths(pattern)
    return result


def assert_training_payload_cleared(topology, sample, evidence):
    groups = training_payload_paths(topology)
    evidence.details(training_payload_observed_groups=sorted(groups),
                     training_payload_source_only_groups=sorted(
                         f't{stage}_{field}' for stage, fields in TRAINING_PAYLOAD_FIELDS.items()
                         for field in fields if f't{stage}_{field}' not in groups))
    for group, paths in groups.items():
        evidence.check(group + '_cleared_at_T_edge', all(topology.read(sample, p) == 0 for p in paths))


def check_top_endpoints(topology, sample, evidence, *, trigger_before=False):
    evidence.check('external_prediction_stage_progress_preserved',
                   topology.read(sample, 's0_fire') == (topology.read(sample, 'io_stageCtrl_s0_fire') & topology.read(sample, 'io_enable'))
                   and topology.read(sample, 's1_fire') == topology.read(sample, 'io_stageCtrl_s1_fire'))
    for path in topology.paths(r't[0-3]_fire'):
        evidence.check(path + '_killed', topology.read(sample, path) == 0)
    for path in topology.paths(r'tables_\d+\.io_readReq_[01]_valid'):
        evidence.check(path + '_read_blocked', topology.read(sample, path) == 0)
    for path in topology.paths(r'tables_\d+\.io_writeReq_valid'):
        evidence.check(path + '_write_blocked', topology.read(sample, path) == 0)
    assert_no_enqueue(topology, sample, evidence)
    # At T before the edge, old provider/payload may still be visible; the
    # redirect discards it. Effective training endpoints are already killed.
    if trigger_before:
        return
    for path in topology.paths(r'(?:t3_trainInfoVec_\d+_valid|hasProvider(?:_\d+)?|hasAlt(?:_\d+)?)'):
        evidence.check(path + '_no_old_side_effect', topology.read(sample, path) == 0)
    for path in topology.paths(r'io_prediction_takenVec_\d+_valid'):
        evidence.check(path + '_prediction_invalid', topology.read(sample, path) == 0)


def flush_top_window(session, dut, topology, evidence, *, source='reread', check_payload=False):
    evidence.precondition('nonempty_storage_before_flush', any(session.last[1][m.bitmap] for m in topology.memories))
    trigger_cycle = session.cycle
    payload = [p for p in topology.signals if re.fullmatch(
        r'(?:s[12]_startPc_addr|s1_foldedHist_.*|s1_readRespHold_.*|s2_tag_.*|s2_readResp_.*)', p)]
    if check_payload:
        for pattern in (r's1_foldedHist_.*', r's1_readRespHold_.*', r's2_tag_.*', r's2_readResp_.*'):
            group = topology.paths(pattern)
            evidence.precondition('nonzero_' + pattern, any(topology.read(session.last[1], p) for p in group))
    before, after = session.step({**top_window_activity(dut, topology, 0, source=source),
                             'io_contextFlush': 1, 'io_bpuFlushing': 1})
    evidence.event('flush_at_established_state')
    evidence.check('T_before_resetDone_low', before['io_resetDone'] == 0)
    check_top_endpoints(topology, before, evidence, trigger_before=True)
    assert_training_payload_cleared(topology, after, evidence)
    evidence.check('T_edge_resetDone_low', after['io_resetDone'] == 0)
    check_top_endpoints(topology, after, evidence)
    assert_buffers_empty(topology, after, evidence)
    evidence.check('all_policy_reset_at_T', all(topology.read(after, p) == 0 for p in topology.paths(r'(?:useAltOnNaVec_\d+_value|usefulResetCtr_value)')))
    if check_payload:
        evidence.check('all_S1_S2_payload_cleared_at_T', all(topology.read(after, p) == 0 for p in payload))
    completed = None
    responses = topology.paths(r's1_readResp_\d+_(?:entries_\d+_(?:valid|tag|takenCtr_value)|usefulCtrs_\d+_value)')
    for tick in range(1, topology.completion_offset + 12):
        before, after = session.step({**top_window_activity(dut, topology, tick, source=source), 'io_bpuFlushing': 1})
        if before['io_resetDone'] and completed is None:
            completed = tick
        evidence.check('exact_done_timing', before['io_resetDone'] == int(tick >= topology.completion_offset))
        local_storage_done = all(topology.read(before, t.path + '.io_entryResetDone') == 1
                                 and topology.read(before, t.path + '.io_usefulResetInFlight') == 0 for t in topology.tables)
        evidence.check('done_equals_all_instance_storage_completion', before['io_resetDone'] == int(local_storage_done))
        check_top_endpoints(topology, before, evidence)
        check_top_endpoints(topology, after, evidence)
        evidence.check('all_combination_read_response_zero', all(topology.read(after, p) == 0 for p in responses))
        policy = topology.paths(r'(?:useAltOnNaVec_\d+_value|usefulResetCtr_value)')
        evidence.check('all_policy_stays_zero_in_window', all(topology.read(after, p) == 0 for p in policy))
        if tick >= topology.completion_offset:
            evidence.check('local_done_cannot_refill_storage', all(after[m.bitmap] == 0 for m in topology.memories))
            assert_buffers_empty(topology, after, evidence)
    evidence.check('done_rise_exact_offset', completed == topology.completion_offset)
    evidence.event('post_local_done_protected_cycles', 12)
    evidence.record.setdefault('flush_transactions', []).append({
        'trigger_cycle': trigger_cycle, 'completion_cycle': trigger_cycle + completed,
        'release_after_cycle': session.cycle})
    return after




def external_stage_activity(dut, tick):
    event = {'io_enable': 1, 'io_stageCtrl_s0_fire': 0,
             'io_stageCtrl_s1_fire': int(tick % 3 != 1)}
    # s2_fire only feeds performance/trace in some builds; FIRRTL can remove
    # its unused IO. Missing hardware is not a legal input to the simulator.
    if 'io_stageCtrl_s2_fire' in dut.inputs:
        event['io_stageCtrl_s2_fire'] = int(tick % 2 == 0)
    return event


def run_external_input_case(session, dut, topology, evidence, subcase):
    """SPEC 4.4.1: raw mBTB activity cannot reach a flushing receiver.

    Module inputs model an active/unflushed source; actual mask combinations
    remain a separate BPU acceptance obligation. Cold SRAM removes alternate
    selection, making altOrBasePred a direct witness of consumed base taken.
    """
    evidence.precondition('cold_tables_no_alternate', all(
        session.last[1][m.bitmap] == 0 for m in topology.memories))
    evidence.precondition('tag_pipeline_observable', bool(topology.paths(r's2_tag_0_\d+')))
    slots = sorted({int(m[1]) for name in dut.inputs
                    for m in [re.fullmatch(r'io_fromMainBtb_result_(\d+)_valid', name)] if m})
    evidence.precondition('all_external_branch_slots_bound', bool(slots))

    def inputs(tick, *, flushing=False, trigger=False):
        event = external_stage_activity(dut, tick)
        for name, width in dut.inputs.items():
            if name.startswith(('io_fromMainBtb_result_', 'io_fromMainBtb_s1_positions_')):
                event[name] = ((tick + 1) % ((1 << width) - 1)) + 1
        if flushing:
            event['io_bpuFlushing'] = 1
            event['io_contextFlush'] = int(trigger)
        return event

    # Demonstrate that the same observable endpoints carry nonzero source
    # data normally, so an absent consumer cannot pass the isolation test.
    for tick in range(3):
        before, after = session.step({**inputs(tick), 'io_stageCtrl_s0_fire': 1, 'io_startPc_addr': 0})
    if subcase == 'external_result':
        evidence.precondition('raw_base_reaches_consumer_without_flush', all(
            after[f'io_meta_entries_{slot}_altOrBasePred'] == 1 for slot in slots))
    else:
        evidence.precondition('raw_positions_reach_tags_without_flush', any(
            topology.read(after, p) != 0 for p in topology.paths(r's2_tag_0_\d+')))
    evidence.event('unflushed_source_changes_valid_and_payload')
    trigger_cycle = session.cycle
    for tick in range(topology.completion_offset + 12):
        before, after = session.step(inputs(tick, flushing=True, trigger=tick == 0))
        evidence.check('external_stage_control_preserved',
                       topology.read(before, 's1_fire') == inputs(tick)['io_stageCtrl_s1_fire'])
        if subcase == 'external_result':
            # This output has no validity of its own. SPEC nevertheless
            # requires the entire received bundle, including taken, zero.
            for slot in slots:
                evidence.check(f'external_result_base_zero_slot_{slot}',
                               before[f'io_meta_entries_{slot}_altOrBasePred'] == 0)
        else:
            # S1 PC/history remain zero (s0 is stalled), so neutral position
            # yields tag zero. Check both advance and hold cycles after T.
            evidence.check('external_positions_do_not_repopulate_s2_tag', all(
                topology.read(after, p) == 0 for p in topology.paths(r's2_tag_\d+_\d+')))
        evidence.check('external_isolation_done_timing', before['io_resetDone'] == int(
            tick >= topology.completion_offset))
    evidence.event('external_isolation_held_past_local_done', 12)
    evidence.record.setdefault('flush_transactions', []).append({
        'trigger_cycle': trigger_cycle, 'completion_cycle': trigger_cycle + topology.completion_offset,
        'release_after_cycle': session.cycle})
    for tick in range(3):
        before, after = session.step(inputs(tick))
    if subcase == 'external_result':
        evidence.check('external_result_connection_restored', all(
            after[f'io_meta_entries_{slot}_altOrBasePred'] == 1 for slot in slots))
    else:
        evidence.check('external_position_sampling_restored', any(
            topology.read(after, p) != 0 for p in topology.paths(r's2_tag_0_\d+')))


def run_top_case(bundle, point, subcase, proof):
    dut, topology = bundle.dut, bundle.topology
    proof.bind(topology, dut.directory)
    with proof.case(point, subcase, 'top') as evidence, dut.session() as session:
        initialize(session, topology)
        evidence.precondition('hardware_initialization_complete', session.last[1]['io_sramResetDone'] == 1)
        if point == 2:
            seed_all(session, dut, topology)
            snapshot = memory_snapshot(session, topology, inputs={'io_enable': 1})
            evidence.precondition('all_instance_arrays_preseeded', all(all(words) for words in snapshot.values()))
            # Only one bank receives ordinary reads; other banks retain seeded data.
            for _ in range(5):
                session.step(top_lookup(dut, TOP_PC))
            scan_flush(session, topology, evidence, require_full_seed=True,
                       activity=lambda tick: top_window_activity(dut, topology, tick))
            evidence.event('all_actual_instances_scanned', len(topology.tables))
            return
        if point == 30:
            run_external_input_case(session, dut, topology, evidence, subcase)
            return
        if point == 19 and subcase == 'payload':
            table = topology.tables[0]
            lane_seed(session, dut, topology, table, 0, 0, counter=7, pc=TOP_PC)
            for _ in range(3):
                before, after = session.step(top_train(dut, TOP_PC, provider=True, mispredict=0, counter=7))
                evidence.precondition('payload_train_accepted', topology.read(before, 't0_fire') == 1
                                      and before['io_trainReady'] == 1)
            groups = training_payload_paths(topology)
            for stage in range(1, 4):
                evidence.precondition(f't{stage}_payload_nonzero_before_flush', any(
                    topology.read(after, p) for group, paths in groups.items()
                    if group.startswith(f't{stage}_') for p in paths))
                evidence.precondition(f't{stage}_fire_inflight', topology.read(after, f't{stage}_fire') == 1)
            evidence.event('all_training_stages_occupied')
            flush_top_window(session, dut, topology, evidence)
            return
        if point in {19, 20}:
            stage = int(subcase[-1]) if point == 19 else 2
            use_meta = point == 20 and subcase == 'meta'
            table = topology.tables[0]
            lane_seed(session, dut, topology, table, 0, 0, counter=7, pc=TOP_PC)
            event = top_train(dut, TOP_PC, actual=1, provider=use_meta,
                              mispredict=int(not use_meta), counter=7)
            before, after = session.step(event)
            evidence.precondition('t0_train_fire_before_flush', topology.read(before, 't0_fire') == 1)
            if stage:
                for _ in range(stage - 1):
                    session.step({'io_enable': 1})
                evidence.precondition(f't{stage}_token_inflight', topology.read(session.last[1], f't{stage}_fire') == 1)
            if point == 20:
                evidence.precondition('selected_t2_path', topology.read(session.last[1], 't2_useMeta') == int(use_meta))
                if not use_meta:
                    evidence.event('train_reread_requested', sum(topology.read(before, p) for p in topology.paths(r'tables_\d+\.io_readReq_1_valid')))
            evidence.event(f'valid_train_at_stage_{stage}')
            flush_top_window(session, dut, topology, evidence)
            return
        if point in {21}:
            seed_policy(session, dut, topology, evidence)
            policy = topology.paths(r'(?:useAltOnNaVec_\d+_value|usefulResetCtr_value)')
            evidence.precondition('every_policy_register_nonzero', all(topology.read(session.last[1], p) for p in policy))
            flush_top_window(session, dut, topology, evidence)
            evidence.check('all_policy_zero_after_window', all(topology.read(session.last[1], p) == 0 for p in policy))
            session.step({'io_enable': 1})
            exercise_policy_index(session, dut, topology, evidence, TOP_PC, require_base=True)
            evidence.check('policy_updates_resume_after_release',
                           topology.read(session.last[1], 'useAltOnNaVec_0_value') != 0)
            return
        if point in {26, 27, 28, 22}:
            learn_context(session, dut, topology, evidence, actual=1)
            if point == 22:
                # Seek an actual misprediction allocation, not a speculative flag.
                for _ in range(96):
                    before, after = session.step(top_train(dut, TOP_PC + 0x800, actual=0, alternate=1))
                    for _ in range(3):
                        before, after = session.step({'io_enable': 1})
                        if topology.read(after, 't3_fire') and topology.read(after, 't3_allocate'):
                            break
                    if topology.read(after, 't3_fire') and topology.read(after, 't3_allocate'):
                        break
                evidence.precondition('allocation_valid_at_boundary', topology.read(after, 't3_fire') == 1
                                      and topology.read(after, 't3_needAllocate') == 1 and topology.read(after, 't3_allocate') == 1)
                evidence.event('allocation_before_flush')
            flush_top_window(session, dut, topology, evidence)
            top_response(session, dut, topology, evidence, require_hit=False)
            if point in {27, 28, 22}:
                learn_context(session, dut, topology, evidence, actual=0)
                if point == 28:
                    flush_top_window(session, dut, topology, evidence)
                    top_response(session, dut, topology, evidence, require_hit=False)
                    evidence.event('two_training_flush_transactions', 2)
            return
        # Other pipeline/window cases start with a genuine normally trained provider.
        learn_context(session, dut, topology, evidence)
        if point == 14:
            for _ in range(6):
                session.step(top_lookup(dut, TOP_PC, history=0xA5))
            matching = session.last[1]
            for table_index in (len(topology.tables) - 2, len(topology.tables) - 1):
                if table_index < 0:
                    raise PreconditionBlocked('payload provider/alternate needs two tables')
                table = topology.tables[table_index]
                row = topology.read(matching, table.path + '.io_readReq_0_bits_setIdx')
                tag = topology.read(matching, f's2_tag_0_{table_index}')
                lane_seed(session, dut, topology, table, TOP_PC & (table.banks - 1), 0,
                          tag=tag, row_override=row)
            top_response(session, dut, topology, evidence, history=0xA5)
            evidence.precondition('provider_and_alternate_hit_before_payload_flush',
                                  topology.read(session.last[1], 'hasProvider') == 1 and topology.read(session.last[1], 'hasAlt') == 1)
        source = subcase if point == 11 else 'reread'
        if point == 11:
            # Build the actual source update before applying flush gating.
            qualify_write_source(session, dut, topology, evidence, subcase, pending=True)
        flush_top_window(session, dut, topology, evidence, source=source, check_payload=point == 14)
        if point == 18:
            # The FIRST released cycle contains the new read; no quiet tail.
            before, after = session.step(top_lookup(dut, TOP_PC + 0x200))
            evidence.check('release_pre_edge_old_response_invalid', topology.read(before, 's1_readRespValid') == 0)
            evidence.check('release_pre_edge_full_response_zero', all(topology.read(before, p) == 0 for p in topology.paths(r's1_readResp_.*')))
            evidence.check('release_has_new_read_request', topology.read(before, 's0_sramReadValid') == 1)
            before_next, after_next = session.step({'io_enable': 1, 'io_stageCtrl_s1_fire': 1})
            evidence.check('next_cycle_new_response_valid', topology.read(before_next, 's1_readRespValid') == 1)
            evidence.check('next_cycle_reads_cold_data', not after_next['io_prediction_takenVec_0_valid'])
            evidence.event('read_on_first_released_cycle')
        return


def train_info(topology, samples, evidence):
    candidates = [sample for sample in samples if topology.read(sample, 't3_fire')
                  and topology.read(sample, 't3_trainInfoVec_0_valid')]
    evidence.precondition('valid_T3_update_result', bool(candidates))
    return candidates[0]


def seed_matching_provider(session, dut, topology, table, way, *, counter, useful=0, pc=TOP_PC, exclusive=True):
    bank = pc & (table.banks - 1)
    # Prevent a stale longer-history provider from making the test ambiguous.
    for candidate in topology.tables if exclusive else ():
        for candidate_way in range(candidate.ways):
            lane_seed(session, dut, topology, candidate, bank, candidate_way, valid=False,
                      counter=0, useful=0, pc=pc)
    lane_seed(session, dut, topology, table, bank, way, counter=counter, useful=useful, pc=pc)


def exercise_policy_index(session, dut, topology, evidence, pc, *, packets=1, require_base=False):
    table = topology.tables[-1]
    midpoint = 1 << (table.entry_counter_width - 1)
    lane_seed(session, dut, topology, table, pc & (table.banks - 1), 0,
              counter=midpoint, pc=pc)
    actual = 0
    for _ in range(packets):
        # Reread the real weak provider seeded above. Alternating outcomes keep
        # its counter weak while the base prediction supplies the right answer.
        samples = train_packet(session, dut, topology, evidence,
            top_train(dut, pc, actual=actual, alternate=actual, mispredict=1),
            expected_meta=False)
        info = train_info(topology, samples, evidence)
        evidence.precondition('policy_provider_is_longest_table',
                              topology.read(info, 't3_trainInfoVec_0_providerTableOH')
                              == 1 << (len(topology.tables) - 1))
        if require_base:
            evidence.precondition('policy_has_no_stale_alternate',
                                  topology.read(info, 't3_trainInfoVec_0_altTableOH') == 0)
        evidence.precondition('policy_provider_counter_stays_weak',
                              topology.read(info, 't3_trainInfoVec_0_providerEntry_takenCtr_value')
                              == (midpoint - 1 if actual == 0 else midpoint))
        evidence.precondition('policy_increment_qualified', topology.read(info, 't3_trainInfoVec_0_incUseAltOnNa') == 1)
        evidence.check('policy_index_matches_training_pc',
                       topology.read(info, 't3_cfiUseAltOnNaIdxVec_0')
                       == pc % len(topology.paths(r'useAltOnNaVec_\d+_value')))
        actual = 1 - actual


def seed_allocation_failure(session, dut, topology, evidence, *, repeat=1, pc=TOP_PC):
    table = topology.tables[0]
    bank = pc & (table.banks - 1)
    for candidate in topology.tables:
        for way in range(candidate.ways):
            position = pc & ((1 << (dut.inputs['io_train_branches_0_bits_cfiPosition'] - 1)) - 1)
            raw_tag = ((pc >> ((candidate.banks - 1).bit_length() + (candidate.sets - 1).bit_length())) ^ position) & ((1 << candidate.tag_width) - 1)
            lane_seed(session, dut, topology, candidate, bank, way, valid=True, tag=raw_tag ^ 1,
                      counter=(1 << candidate.entry_counter_width) - 1,
                      useful=(1 << candidate.useful_counter_width) - 1, pc=pc)
    for _ in range(repeat):
        lane_seed(session, dut, topology, table, bank, 0,
                  counter=(1 << table.entry_counter_width) - 1,
                  useful=(1 << table.useful_counter_width) - 1, pc=pc)
        samples = train_packet(session, dut, topology, evidence,
                              top_train(dut, pc, actual=0, alternate=1, mispredict=1))
        info = train_info(topology, samples, evidence)
        evidence.precondition('real_allocation_failure', topology.read(info, 't3_needAllocate') == 1
                              and topology.read(info, 't3_allocate') == 0)
    return samples


def policy_setup_pc(topology, policy_pcs):
    def row(table, pc):
        return (pc >> (table.banks - 1).bit_length()) & (table.sets - 1)
    # The failed campaign reused the allocation-failure PC: its valid table0
    # became an alternate and replaced the expected MBTB base direction.
    stride = max(table.banks for table in topology.tables)
    allocation_pc = next((pc for pc in range(TOP_PC, TOP_PC + stride * min(t.sets for t in topology.tables), stride)
                          if all(row(table, pc) not in {row(table, p) for p in policy_pcs}
                                 for table in topology.tables)), None)
    return allocation_pc


def seed_policy(session, dut, topology, evidence):
    policy = topology.paths(r'useAltOnNaVec_\d+_value')
    policy_pcs = [TOP_PC + index for index in range(len(policy))]
    allocation_pc = policy_setup_pc(topology, policy_pcs)
    evidence.precondition('allocation_and_policy_sets_disjoint', allocation_pc is not None)
    seed_allocation_failure(session, dut, topology, evidence, pc=allocation_pc)
    evidence.event('usefulResetCounter_incremented')
    # Drain normal writes without resetting the nonzero usefulResetCtr.
    for _ in range(max(t.queue_depth for t in topology.tables) + 16):
        session.step({'io_enable': 1})
    dirty = topology.paths(r'tables_\d+\.tage_entry_write_buffer_bank\d+\.dirty_\d+_\d+')
    queues = topology.paths(r'tables_\d+\.tage_useful_write_buffer_bank\d+_way\d+\.empty')
    evidence.precondition('allocation_writes_drained_before_policy_training',
                          all(topology.read(session.last[1], p) == 0 for p in dirty)
                          and all(topology.read(session.last[1], p) == 1 for p in queues))
    evidence.precondition('usefulResetCounter_preserved_nonzero',
                          topology.read(session.last[1], 'usefulResetCtr_value') != 0)
    evidence.details(allocation_failure_pc=allocation_pc, policy_pcs=policy_pcs)
    for index in range(len(policy)):
        exercise_policy_index(session, dut, topology, evidence, TOP_PC + index, require_base=True)
        evidence.precondition(f'policy_index_{index}_nonzero',
                              topology.read(session.last[1], f'useAltOnNaVec_{index}_value') != 0)
    evidence.event('all_useAlt_indices_trained', len(policy))


def qualify_write_source(session, dut, topology, evidence, source, *, pending=False, allow_flush=True):
    from .bpu_tage_reference import positive
    if source == 'provider':
        table = topology.tables[-1]
        counter = (1 << table.entry_counter_width) - 2
        seed_matching_provider(session, dut, topology, table, 0, counter=counter)
        event = top_train(dut, actual=1, mispredict=0, provider=True,
                          table=len(topology.tables) - 1, counter=counter)
        samples = train_packet(session, dut, topology, evidence, event, expected_meta=True, pending=pending)
        info = train_info(topology, samples, evidence)
        evidence.precondition('provider_write_qualified', topology.read(info, 't3_trainInfoVec_0_needUpdateProviderCtr') == 1)
    elif source == 'alternate':
        if len(topology.tables) < 2:
            raise PreconditionBlocked('alternate test requires two instantiated tables')
        top, alternate = topology.tables[-1], topology.tables[-2]
        midpoint = 1 << (top.entry_counter_width - 1)
        seed_matching_provider(session, dut, topology, top, 0, counter=midpoint)
        # Move the actual policy counter to positive using legal training.
        policy_width = topology.widths[topology.paths(r'useAltOnNaVec_0_value')[0]]
        exercise_policy_index(session, dut, topology, evidence, TOP_PC, packets=1 << (policy_width - 1))
        lane_seed(session, dut, topology, top, TOP_PC & (top.banks - 1), 0, counter=midpoint, pc=TOP_PC)
        lane_seed(session, dut, topology, alternate, TOP_PC & (alternate.banks - 1), 0,
                  counter=midpoint + 1, pc=TOP_PC)
        samples = train_packet(session, dut, topology, evidence, top_train(dut, actual=0, mispredict=1, alternate=1), pending=pending)
        info = train_info(topology, samples, evidence)
        evidence.precondition('alternate_write_qualified', topology.read(info, 't3_trainInfoVec_0_needUpdateAltCtr') == 1)
    elif source == 'allocation':
        if allow_flush:
            clear_storage(session, topology, evidence)
            table = topology.tables[0]
            lane_seed(session, dut, topology, table, 0, 0,
                      pc=TOP_PC + table.banks, counter=(1 << table.entry_counter_width) - 1)
            evidence.precondition('unrelated_entry_survives_allocation_setup',
                                  any(session.last[1][memory.bitmap] for memory in topology.storage(role='entry')))
        else:
            evidence.precondition('normal_allocation_starts_from_hardware_cold_state', all(session.last[1][m.bitmap] == 0 for m in topology.memories))
        samples = train_packet(session, dut, topology, evidence, top_train(dut, actual=1, alternate=0), pending=pending)
        info = train_info(topology, samples, evidence)
        evidence.precondition('allocation_write_qualified', topology.read(info, 't3_allocate') == 1)
    else:
        raise ValueError(source)
    evidence.event(source + '_real_normal_write')
    return samples


def run_normal_case(bundle, subcase, proof, *, seed=0):
    """TAGE-23 checks actual results, including physical SRAM readback."""
    from .bpu_tage_reference import positive, saturating_update, useful_update, provider_choice, allocation_ways
    dut, topology = bundle.dut, bundle.topology
    proof.bind(topology, dut.directory)
    with proof.case(23, subcase, 'top') as evidence, dut.session() as session:
        initialize(session, topology)
        evidence.precondition('normal_mode_no_context_flush', True)
        if subcase in {'counter', 'useful'}:
            checked = 0
            for table_index, table in enumerate(topology.tables):
                for way in range(table.ways):
                    for old in range(1 << table.entry_counter_width):
                        for actual in (0, 1):
                            useful_values = range(1 << table.useful_counter_width) if subcase == 'useful' else (0,)
                            for old_useful in useful_values:
                                case_pc = TOP_PC + checked * 128
                                seed_matching_provider(session, dut, topology, table, way, counter=old, useful=old_useful, pc=case_pc, exclusive=False)
                                predicted = positive(old, table.entry_counter_width)
                                alternate = 1 - actual
                                event = top_train(dut, case_pc, actual=actual, mispredict=int(predicted != bool(actual)),
                                                  provider=True, table=table_index, way=way,
                                                  counter=old, useful=old_useful, alternate=alternate)
                                samples = train_packet(session, dut, topology, evidence, event)
                                info = train_info(topology, samples, evidence)
                                counter = saturating_update(old, actual, table.entry_counter_width)
                                useful = useful_update(old, old_useful, actual, alternate,
                                                       table.entry_counter_width, table.useful_counter_width)
                                evidence.check('provider_table_and_way_selected',
                                    topology.read(info, 't3_trainInfoVec_0_providerTableOH') == 1 << table_index
                                    and topology.read(info, 't3_trainInfoVec_0_providerWayOH') == 1 << way)
                                evidence.check('counter_update_matches_reference',
                                               topology.read(info, 't3_trainInfoVec_0_providerEntry_takenCtr_value') == counter)
                                evidence.check('useful_update_matches_reference',
                                               topology.read(info, 't3_trainInfoVec_0_providerNewUsefulCtr_value') == useful)
                                evidence.check('counter_hold_matches_reference',
                                               topology.read(info, 't3_trainInfoVec_0_needUpdateProviderCtr') == int(counter != old))
                                row = (case_pc >> (table.banks - 1).bit_length()) & (table.sets - 1)
                                _, final = session.step({'io_enable': 1, 'probe_memory_row': row})
                                memory = next(m for m in topology.storage(table, 'entry')
                                              if m.bank == (case_pc & (table.banks - 1)) and m.way == way)
                                evidence.check('physical_counter_written', final[memory.word] & ((1 << table.entry_counter_width) - 1) == counter)
                                tag = (case_pc >> ((table.banks - 1).bit_length() + (table.sets - 1).bit_length())) & ((1 << table.tag_width) - 1)
                                expected_word = (1 << (table.tag_width + table.entry_counter_width)) | (tag << table.entry_counter_width) | counter
                                evidence.check('physical_entry_all_fields_match_reference', final[memory.word] == expected_word)
                                umemory = next(m for m in topology.storage(table, 'useful') if m.bank == (case_pc & (table.banks - 1)) and m.way == way)
                                folds = table.sets // umemory.rows
                                _, ufinal = session.step({'io_enable': 1, 'probe_memory_row': row // folds})
                                uvalue = (ufinal[umemory.word] >> ((row % folds) * table.useful_counter_width)) & ((1 << table.useful_counter_width) - 1)
                                evidence.check('physical_useful_written', uvalue == useful)
                                lane_shift = (row % folds) * table.useful_counter_width
                                expected_useful_word = sum(old_useful << (lane * table.useful_counter_width) for lane in range(folds))
                                expected_useful_word = (expected_useful_word & ~(((1 << table.useful_counter_width) - 1) << lane_shift)) | (useful << lane_shift)
                                evidence.check('physical_useful_other_fold_lanes_unchanged', ufinal[umemory.word] == expected_useful_word)
                                checked += 1
            evidence.event('counter_useful_boundary_combinations', checked)
        elif subcase == 'alternate':
            if len(topology.tables) < 2:
                raise PreconditionBlocked('alternate updates require two tables')
            provider = topology.tables[-1]
            policy_width = topology.widths['useAltOnNaVec_0_value']
            exercise_policy_index(session, dut, topology, evidence, TOP_PC, packets=1 << (policy_width - 1))
            evidence.precondition('alternate_policy_positive', positive(topology.read(session.last[1], 'useAltOnNaVec_0_value'), policy_width))
            checked = 0
            for table_index, alternate_table in enumerate(topology.tables[:-1]):
                for way in range(alternate_table.ways):
                    for old in range(1 << alternate_table.entry_counter_width):
                        for actual in (0, 1):
                            pc = TOP_PC + checked * 128
                            policy_index = pc % len(topology.paths(r'useAltOnNaVec_\d+_value'))
                            policy_path = f'useAltOnNaVec_{policy_index}_value'
                            if not positive(topology.read(session.last[1], policy_path), policy_width):
                                exercise_policy_index(session, dut, topology, evidence, pc,
                                                      packets=1 << (policy_width - 1))
                            evidence.precondition(f'alternate_policy_positive_case_{checked}',
                                                  positive(topology.read(session.last[1], policy_path), policy_width))
                            midpoint = 1 << (provider.entry_counter_width - 1)
                            seed_matching_provider(session, dut, topology, provider, 0, counter=midpoint, pc=pc)
                            lane_seed(session, dut, topology, alternate_table, pc & (alternate_table.banks - 1), way,
                                      counter=old, pc=pc)
                            prediction = top_response(session, dut, topology, evidence, pc, expected=positive(old, alternate_table.entry_counter_width))
                            expected_provider, expected_alt, use_provider = provider_choice(
                                [table_index, len(topology.tables) - 1],
                                {table_index: old, len(topology.tables) - 1: midpoint}, True, provider.entry_counter_width)
                            evidence.check('provider_selection_matches_reference',
                                prediction['io_meta_entries_0_providerTableIdx'] == expected_provider
                                and prediction['io_meta_entries_0_useProvider'] == int(use_provider))
                            samples = train_packet(session, dut, topology, evidence, top_train(dut, pc, actual=actual,
                                                   mispredict=1, alternate=positive(old, alternate_table.entry_counter_width)))
                            info = train_info(topology, samples, evidence)
                            new = saturating_update(old, actual, alternate_table.entry_counter_width)
                            evidence.check('alternate_selection_matches_reference',
                                topology.read(info, 't3_trainInfoVec_0_altTableOH') == 1 << expected_alt
                                and topology.read(info, 't3_trainInfoVec_0_altWayOH') == 1 << way)
                            evidence.check('alternate_update_and_saturation',
                                topology.read(info, 't3_trainInfoVec_0_altEntry_takenCtr_value') == new
                                and topology.read(info, 't3_trainInfoVec_0_needUpdateAltCtr') == int(new != old))
                            memory = next(m for m in topology.storage(alternate_table, 'entry')
                                          if m.bank == (pc & (alternate_table.banks - 1)) and m.way == way)
                            row = (pc >> (alternate_table.banks - 1).bit_length()) & (alternate_table.sets - 1)
                            _, final = session.step({'io_enable': 1, 'probe_memory_row': row})
                            evidence.check('physical_alternate_counter_written', final[memory.word] & ((1 << alternate_table.entry_counter_width) - 1) == new)
                            checked += 1
            evidence.event('alternate_boundary_combinations', checked)
        elif subcase in {'provider', 'allocation'}:
            samples = qualify_write_source(session, dut, topology, evidence, subcase, allow_flush=False)
            info = train_info(topology, samples, evidence)
            if subcase == 'allocation':
                table_mask = topology.read(info, 't3_allocateTableOH')
                way_mask = topology.read(info, 't3_allocateWayOH')
                evidence.check('one_legal_allocation_candidate', table_mask > 0 and table_mask & (table_mask - 1) == 0
                               and way_mask > 0 and way_mask & (way_mask - 1) == 0)
                evidence.check('allocated_counter_is_weak_taken',
                               topology.read(info, 't3_allocateEntry_takenCtr_value') == 1 << (topology.tables[0].entry_counter_width - 1))
                evidence.check('empty_tables_choose_first_eligible_candidate', table_mask == 1 and way_mask == 1)
                allocated = topology.tables[0]
                row = (TOP_PC >> (allocated.banks - 1).bit_length()) & (allocated.sets - 1)
                tag = (TOP_PC >> ((allocated.banks - 1).bit_length() + (allocated.sets - 1).bit_length())) & ((1 << allocated.tag_width) - 1)
                expected_word = (1 << (allocated.tag_width + allocated.entry_counter_width)) | (tag << allocated.entry_counter_width) | (1 << (allocated.entry_counter_width - 1))
                _, physical = session.step({'io_enable': 1, 'probe_memory_row': row})
                memory = next(m for m in topology.storage(allocated, 'entry') if m.bank == (TOP_PC & (allocated.banks - 1)) and m.way == 0)
                evidence.check('allocated_physical_entry_matches_reference', physical[memory.word] == expected_word)
                # Opposite outcome on a distinct cold set exercises weak-negative allocation.
                negative_pc = TOP_PC + 128
                negative_row = (negative_pc >> (allocated.banks - 1).bit_length()) & (allocated.sets - 1)
                _, cold = session.step({'io_enable': 1, 'probe_memory_row': negative_row})
                evidence.precondition('negative_allocation_set_is_cold', all(cold[m.word] == 0 for m in topology.storage(role='entry')))
                negative_samples = train_packet(session, dut, topology, evidence, top_train(dut, negative_pc, actual=0, alternate=1))
                negative_info = train_info(topology, negative_samples, evidence)
                weak_negative = (1 << (allocated.entry_counter_width - 1)) - 1
                evidence.check('weak_negative_allocation_matches_reference',
                               topology.read(negative_info, 't3_allocate') == 1 and topology.read(negative_info, 't3_allocateEntry_takenCtr_value') == weak_negative)
                _, negative_physical = session.step({'io_enable': 1, 'probe_memory_row': negative_row})
                negative_tag = (negative_pc >> ((allocated.banks - 1).bit_length() + (allocated.sets - 1).bit_length())) & ((1 << allocated.tag_width) - 1)
                evidence.check('negative_physical_allocation_written', negative_physical[memory.word] ==
                               (1 << (allocated.tag_width + allocated.entry_counter_width)) | (negative_tag << allocated.entry_counter_width) | weak_negative)
                top_response(session, dut, topology, evidence, negative_pc, expected=0)
                evidence.event('allocation_taken_and_not_taken', 2)
            else:
                old = topology.read(info, 't3_trainInfoVec_0_providerEntry_takenCtr_value')
                evidence.check('normal_update_has_valid_entry', topology.read(info, 't3_trainInfoVec_0_providerEntry_valid') == 1)
                evidence.check('provider_counter_incremented', old == (1 << topology.tables[-1].entry_counter_width) - 1)
            # Read the resulting normally learned prediction as well.
            top_response(session, dut, topology, evidence)
        elif subcase == 'replacement':
            # Useful=0 admits replacement. Strong/useful>0 excludes a candidate.
            pc = TOP_PC
            for table in topology.tables:
                for way in range(table.ways):
                    raw_tag = (pc >> ((table.banks - 1).bit_length() + (table.sets - 1).bit_length())) & ((1 << table.tag_width) - 1)
                    lane_seed(session, dut, topology, table, pc & (table.banks - 1), way,
                              valid=True, tag=raw_tag ^ 1, counter=(1 << table.entry_counter_width) - 1,
                              useful=(1 << table.useful_counter_width) - 1, pc=pc)
            chosen = topology.tables[-1]
            lane_seed(session, dut, topology, chosen, pc & (chosen.banks - 1), 0,
                      valid=False, counter=(1 << chosen.entry_counter_width) - 1, useful=0, pc=pc)
            samples = train_packet(session, dut, topology, evidence, top_train(dut, actual=1, alternate=0))
            info = train_info(topology, samples, evidence)
            evidence.precondition('replacement_allocation_occurs', topology.read(info, 't3_allocate') == 1)
            evidence.check('replacement_uses_only_eligible_table', topology.read(info, 't3_allocateTableOH') == 1 << (len(topology.tables) - 1))
            evidence.check('replacement_uses_only_eligible_way', topology.read(info, 't3_allocateWayOH') == 1)
            expected_ways = allocation_ways([False] + [True] * (chosen.ways - 1),
                                            [(1 << chosen.entry_counter_width) - 1] * chosen.ways,
                                            [0] + [(1 << chosen.useful_counter_width) - 1] * (chosen.ways - 1),
                                            chosen.entry_counter_width)
            evidence.check('candidate_set_matches_independent_reference', topology.read(info, 't3_allocateWayMask') == sum(1 << way for way in expected_ways))
            top_response(session, dut, topology, evidence, pc, expected=1)
            evidence.check('replacement_provider_selected', session.last[1]['io_meta_entries_0_providerTableIdx'] == len(topology.tables) - 1
                           and session.last[1]['io_meta_entries_0_providerWayIdx'] == 0)
            evidence.event('eligible_and_ineligible_replacement_candidates')
            for mode, chosen_counter in [('weak_unused', 1 << (chosen.entry_counter_width - 1)),
                                          ('strong_unused', (1 << chosen.entry_counter_width) - 1)]:
                new_pc = TOP_PC + (0x1000 if mode == 'weak_unused' else 0x2000)
                for table in topology.tables:
                    wrong_tag = ((new_pc >> ((table.banks - 1).bit_length() + (table.sets - 1).bit_length())) & ((1 << table.tag_width) - 1)) ^ 1
                    for way in range(table.ways):
                        eligible = table.path == chosen.path and way == 0
                        lane_seed(session, dut, topology, table, new_pc & (table.banks - 1), way, valid=True, tag=wrong_tag,
                                  counter=chosen_counter if eligible else (1 << table.entry_counter_width) - 1,
                                  useful=0 if eligible else (1 << table.useful_counter_width) - 1, pc=new_pc)
                values = train_packet(session, dut, topology, evidence, top_train(dut, new_pc, actual=1, alternate=0))
                result = train_info(topology, values, evidence)
                candidates = allocation_ways([True] * chosen.ways,
                    [chosen_counter] + [(1 << chosen.entry_counter_width) - 1] * (chosen.ways - 1),
                    [0] + [(1 << chosen.useful_counter_width) - 1] * (chosen.ways - 1), chosen.entry_counter_width)
                evidence.check(mode + '_candidate_and_selection_match_reference',
                    topology.read(result, 't3_allocate') == 1
                    and topology.read(result, 't3_allocateTableOH') == 1 << (len(topology.tables) - 1)
                    and topology.read(result, 't3_allocateWayMask') == sum(1 << way for way in candidates)
                    and topology.read(result, 't3_allocateWayOH') == 1)
                top_response(session, dut, topology, evidence, new_pc, expected=1)
                evidence.event(mode + '_replacement')
        elif subcase == 'periodic':
            width = topology.widths['usefulResetCtr_value']
            seed_allocation_failure(session, dut, topology, evidence, repeat=(1 << width) - 1)
            evidence.precondition('useful_reset_counter_saturated', topology.read(session.last[1], 'usefulResetCtr_value') == (1 << width) - 1)
            samples = train_packet(session, dut, topology, evidence, top_train(dut, actual=0, alternate=1))
            evidence.event('periodic_useful_start', sum(topology.read(s, 't3_usefulResetStart') for s in samples))
            for _ in range(topology.logical_sets + 8):
                session.step({'io_enable': 1})
            evidence.check('periodic_all_useful_storage_zero', all(session.last[1][m.bitmap] == 0 for m in topology.storage(role='useful')))
            evidence.check('periodic_counter_reset', topology.read(session.last[1], 'usefulResetCtr_value') == 0)
        else:
            raise ValueError(subcase)
        evidence.details(seed=seed, reference='bpu_tage_reference', normal_mode=True)
