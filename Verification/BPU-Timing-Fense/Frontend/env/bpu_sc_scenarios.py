"""Directed SC scenarios against unmodified generated Sc/ScTable RTL."""
from __future__ import annotations

from itertools import product
import re

from .bpu_sc_proof import PreconditionBlocked

PC = 0x40000110  # generated PrunedAddr: half-word units, bank in bit zero


def initialize(session, topology):
    session.step({'reset': 1})
    session.step({'reset': 1})
    for _ in range(topology.rows + 8):
        _, sample = session.step()
        if sample['io_sramResetDone']:
            session.step()
            return session.last[1]
    raise PreconditionBlocked('SC power-on SRAM scan did not complete')


def lookup(*, pc=PC, common=1, provider=1, counter=3, position=0):
    event = {'io_enable': 1, 'io_startPc_addr': pc, 'io_commonHR_valid': common,
             'io_stageCtrl_s0_fire': 1, 'io_stageCtrl_s1_fire': 1, 'io_stageCtrl_s2_fire': 1}
    for i in range(8):
        event.update({f'io_mbtbResult_{i}_valid': 1,
                      f'io_mbtbResult_{i}_bits_cfiPosition': (position + i) % 32,
                      f'io_mbtbResult_{i}_bits_attribute_branchType': 1,
                      f'io_providerTakenCtrs_{i}_valid': provider,
                      f'io_providerTakenCtrs_{i}_bits_value': counter})
    return event


def training(*, pc=PC, way=0, taken=1, sc_pred=0, tage_pred=0, provider=1,
             common=1, used=1, above=0, counter=3, bias=2, conditional=1, hit=1):
    return {'io_enable': 1, 'io_stageCtrl_t0_fire': 1,
            'io_train_startPcVec_dup_0_0_addr': pc,
            'io_train_branches_0_valid': 1, 'io_train_branches_0_bits_taken': taken,
            'io_train_branches_0_bits_cfiPosition': way,
            'io_train_branches_0_bits_attribute_branchType': conditional,
            'io_train_meta_mbtb_entries_0_0_rawHit': hit,
            'io_train_meta_mbtb_entries_0_0_position': way,
            'io_train_meta_commonHR_valid': common,
            'io_train_meta_sc_tagePredValid_0': provider,
            'io_train_meta_sc_tageCtr_0': counter,
            'io_train_meta_sc_useScPred_0': used, 'io_train_meta_sc_sumAboveThres_0': above,
            'io_train_meta_sc_scPred_0': sc_pred, 'io_train_meta_sc_tagePred_0': tage_pred,
            'io_train_meta_sc_scBiasLowerBits_0': bias}


def train_once(session, event):
    before, accepted = session.step(event)
    if not before['io_trainReady']:
        raise PreconditionBlocked('SC training request conflicted with a prediction read')
    t1_before, t1_after = session.step({'io_enable': 1})
    t2_before, t2_after = session.step({'io_enable': 1})
    for _ in range(8):
        session.step({'io_enable': 1})
    return accepted, t1_before, t1_after, t2_before, t2_after


def train_all(session, topology, evidence):
    initial = {p: topology.read(session.last[1], p) for p in topology.paths(r'scThreshold_\d+_value')}
    for bank in range(2):
        for way in range(8):
            train_once(session, training(pc=PC + bank, way=way))
    sample = session.last[1]
    evidence.precondition('provider_qualified_training_reached_every_SRAM',
                          all(sample[m.bitmap] != 0 for m in topology.memories))
    evidence.precondition('all_eight_thresholds_noninitial',
                          all(topology.read(sample, p) != v for p, v in initial.items()))
    evidence.event('provider_qualified_training', 16)
    evidence.details(threshold_initial=initial,
                     threshold_trained={p: topology.read(sample, p) for p in initial})
    return initial


def table_read(*, row=0, predict=1, train=2):
    return {'io_predictReadReq_valid': int(bool(predict)), 'io_predictReadReq_bits_setIdx': row,
            'io_predictReadReq_bits_bankMask': predict,
            'io_trainReadReq_valid': int(bool(train)), 'io_trainReadReq_bits_setIdx': row,
            'io_trainReadReq_bits_bankMask': train}


def table_update(dut, *, row=0, value=13, mask=3):
    event = {'io_update_valid': 1, 'io_update_setIdx': row, 'io_update_bankMask': mask}
    for name in dut.inputs:
        if name.startswith('io_update_wayMask_'):
            event[name] = 1
        elif name.startswith('io_update_entryVec_'):
            event[name] = value
    return event


def seed_all(session, dut, topology, evidence, *, value=None):
    """Distinct nonzero 6-bit counters in every way and first/last set."""
    groups = [name.removesuffix('_wdata') for name in dut.inputs
              if name.startswith('boreChildrenBd_') and name.endswith('_wdata')]
    evidence.precondition('MBIST_inputs_present', bool(groups))
    for row in range(topology.rows):
        event = {}
        for group_index, prefix in enumerate(groups):
            for name, width in dut.inputs.items():
                if not name.startswith(prefix + '_'):
                    continue
                suffix = name[len(prefix) + 1:]
                if suffix in {'ack', 'selectedOH', 'we', 'req', 'writeen', 'all'}:
                    event[name] = (1 << width) - 1
                elif suffix in {'wmask', 'be'}:
                    event[name] = (1 << width) - 1
                elif suffix in {'wdata', 'indata'}:
                    event[name] = sum((value if value is not None else (row + way + group_index) % 63 + 1) << (6 * way)
                                      for way in range(width // 6))
                elif suffix in {'addr', 'addr_rd'}:
                    event[name] = row
        session.step(event)
    for _ in range(3):
        session.step()
    evidence.precondition('every_physical_row_nonzero', all(
        session.last[1][m.bitmap] == (1 << m.rows) - 1 for m in topology.memories))
    evidence.event('MBIST_physical_rows_seeded', topology.rows * len(topology.memories))


def snapshot(session, topology, inputs=None):
    words = {m.path: [] for m in topology.memories}
    for row in range(topology.rows):
        _, sample = session.step({**(inputs or {}), 'probe_memory_row': row})
        for m in topology.memories:
            words[m.path].append(sample[m.word])
    return words


def empty_buffers(topology, sample, evidence):
    paths = topology.paths(r'(?:.*\.)?writeBuffer_\d+\.(?:dirty|shadowValid)_\d+_\d+')
    evidence.check('all_buffer_dirty_and_shadow_flags_zero', all(topology.read(sample, p) == 0 for p in paths))


def scan_flush(session, topology, evidence, *, activity=None, full_seed=False,
               trigger=None, thresholds=None, hold=8, at_context=None):
    start = {'io_contextFlush': 1, 'io_bpuFlushing': 1} | (trigger or {})
    tick = session.cycle
    before, after = session.step(start)
    if at_context:
        at_context(before, after)
    if 'io_resetDone' in before:
        evidence.check('resetDone_low_on_context_pulse', before['io_resetDone'] == 0)
    evidence.check('SRAM_not_done_after_context_edge', after['io_sramResetDone'] == 0)
    empty_buffers(topology, after, evidence)
    if thresholds:
        evidence.check('all_thresholds_reset_at_T', all(topology.read(after, p) == v for p, v in thresholds.items()))
    late_cycles = 0
    for offset in range(1, topology.completion_offset + hold):
        pressure = activity(offset) if activity else {}
        before, after = session.step({'io_bpuFlushing': 1} | pressure)
        for m in topology.memories:
            if offset <= m.rows:
                evidence.check(m.root + ':scan_state', topology.read(before, m.root + '._resetState') == 1)
                evidence.check(m.root + ':scan_address', topology.read(before, m.root + '._resetSet') == offset - 1)
                evidence.check(m.root + ':read_blocked', topology.read(before, m.root + '.ren') == 0)
                evidence.check(m.root + ':write_backpressure', topology.read(before, m.root + '.io_w_req_ready') == 0)
                raw = m.path.rsplit('.', 1)[0]
                evidence.check(m.root + ':physical_zero_write',
                               topology.read(before, raw + '.RW0_en') == 1 and
                               topology.read(before, raw + '.RW0_wmode') == 1 and
                               topology.read(before, raw + '.RW0_addr') == offset - 1 and
                               topology.read(before, raw + '.RW0_wdata') == 0)
                if full_seed:
                    expected = ((1 << m.rows) - 1) ^ ((1 << offset) - 1)
                    evidence.check(m.path + ':monotonic_full_scan', after[m.bitmap] == expected)
            evidence.check(m.root + ':per_SRAM_done_exact',
                           topology.read(before, m.root + '.io_resetDone') == int(offset >= topology.completion_offset))
        evidence.check('table_reduction_done_exact', before['io_sramResetDone'] == int(offset >= topology.completion_offset))
        if 'io_resetDone' in before:
            evidence.check('Sc_resetDone_exact', before['io_resetDone'] == int(offset >= topology.completion_offset))
        if thresholds:
            evidence.check('thresholds_stable_through_window', all(topology.read(before, p) == v for p, v in thresholds.items()))
        empty_buffers(topology, after, evidence)
        enqueues = topology.paths(r'(?:.*\.)?writeBuffer_\d+\.io_write_\d+_valid')
        evidence.check('all_buffer_inputs_blocked', all(topology.read(before, p) == 0 for p in enqueues))
        if topology.module == 'Sc':
            paths = topology.paths(r'(?:' + '|'.join(re.escape(t) for t in topology.tables) + r')\.io_(?:predictReadReq_valid|trainReadReq_valid|update_valid)')
            evidence.check('all_five_families_blocked', all(topology.read(before, p) == 0 for p in paths))
            for control in ('t0_fire', 't1_fire', 't1_writeValid', 't2_writeValid'):
                evidence.check(control + ':window_zero', topology.read(before, control) == 0)
            evidence.check('SC_output_not_used', all(before[f'io_scUsed_{i}'] == 0 for i in range(8)))
        if offset >= topology.completion_offset:
            late_cycles += 1
            evidence.check('all_physical_bits_zero_after_done', all(after[m.bitmap] == 0 for m in topology.memories))
    evidence.event('context_flush')
    evidence.event('local_done_with_global_window', late_cycles)
    evidence.details(trigger_cycle=tick, completion_offset=topology.completion_offset,
                     SRAM_instances=[m.root for m in topology.memories])
    return before, after


def run_table_case(bundle, scenario, evidence):
    dut, topology = bundle
    with dut.session() as session:
        initialize(session, topology)
        if scenario in {'distinct_boundaries', 'scan_contention'}:
            seed_all(session, dut, topology, evidence)
            words = snapshot(session, topology)
            ways = 32 if 'io_update_wayMask_31' in dut.inputs else 8
            for m in topology.memories:
                first, last = words[m.path][0], words[m.path][-1]
                evidence.precondition(m.path + ':distinct_first_last_set', first != last and first != 0 and last != 0)
                evidence.precondition(m.path + ':distinct_boundary_ways',
                                      (first & 63) != ((first >> (6 * (ways - 1))) & 63))
            pressure = lambda i: table_update(dut, row=i % 128) | table_read(row=i % 128)
            scan_flush(session, topology, evidence, full_seed=True, activity=pressure)
            return
        if scenario == 'bank_masks':
            seed_all(session, dut, topology, evidence)
            session.step(table_read(predict=3, train=0))
            session.step(table_read(predict=0, train=3))
            masks = topology.paths(r'(?:predict|train)ReadBankMaskNext')
            evidence.precondition('prediction_and_training_masks_nonzero',
                                  len(masks) == 2 and all(topology.read(session.last[1], p) == 3 for p in masks))
            _, after = session.step({'io_contextFlush': 1, 'io_bpuFlushing': 1})
            evidence.check('both_bank_masks_clear_at_T_edge', all(topology.read(after, p) == 0 for p in masks))
            responses = [p for p in dut.outputs if re.fullmatch(r'io_(?:predict|train)ReadResp_\d+_ctr_value', p)]
            evidence.check('holdRead_selection_removed', all(after[p] == 0 for p in responses))
            evidence.event('nonzero_masks_to_zero')
            return
        # Occupy every slot in both banks via normal table updates, with reads
        # owning both single-port SRAMs. No MBIST is involved in this boundary.
        seen = set()
        flags = topology.paths(r'writeBuffer_\d+\.(?:dirty|shadowValid)_\d+_\d+')
        for row in range(8):
            _, sample = session.step(table_update(dut, row=16 + row) | table_read(predict=3, train=0))
            seen.update(p for p in flags if topology.read(sample, p))
        evidence.precondition('every_bank_slot_dirty_and_shadow_was_exercised', set(flags) <= seen)
        evidence.precondition('all_dirty_flags_pending_at_T', all(topology.read(sample, p) for p in flags if '.dirty_' in p))
        if scenario == 'buffer_slots':
            scan_flush(session, topology, evidence)
        else:
            fires = [m.root + '.ordinary_write_fire' for m in topology.memories]
            # Drop the held read only at T: queued old data may dequeue once.
            # scan_flush's before-edge sample observes that permitted write.
            trigger_cycle = session.cycle
            def pending_at_T(before, after):
                evidence.precondition('old_write_accepted_at_T_each_bank',
                                      all(topology.read(before, p) == 1 for p in fires))
                evidence.check('old_write_blocked_after_T_edge',
                               all(topology.read(after, p) == 0 for p in fires))
                evidence.event('old_write_accepted_at_context', sum(topology.read(before, p) for p in fires))
            scan_flush(session, topology, evidence, at_context=pending_at_T)
            evidence.details(pending_write_trigger_cycle=trigger_cycle)
        # Reuse the same previously shadowed address after flush; stale shadow
        # must not suppress the write, hit, or merge it with the old payload.
        session.step()
        session.step(table_update(dut, row=23, value=9))
        for _ in range(12):
            session.step()
        _, sample = session.step({'probe_memory_row': 23})
        ways = 32 if 'io_update_wayMask_31' in dut.inputs else 8
        expected = sum(9 << (6 * w) for w in range(ways))
        evidence.check('same_address_rewrite_after_shadow_clear', all(sample[m.word] == expected for m in topology.memories))


def run_training_matrix(bundle, evidence):
    dut, topology = bundle
    bins = []
    with dut.session() as session:
        # Cross independent conditions, checking numerical updates as well as
        # the filtering decision. Include invalid provider, nonbranch and miss.
        for actual, correct, strong, above, common, used, provider in product(range(2), repeat=7):
            sample = initialize(session, topology)
            initial = topology.read(sample, 'scThreshold_0_value')
            pred = actual if correct else 1 - actual
            counter = 7 if strong else 3
            tage = int(counter >= 4)
            allow = bool(provider and (not (used and pred == actual) or not (used and pred == tage)))
            update = bool(allow and (pred != actual or not above))
            event = training(taken=actual, sc_pred=pred, tage_pred=tage, counter=counter,
                             above=above, common=common, used=used, provider=provider)
            _, t1_before, t1_after, t2_before, _ = train_once(session, event)
            evidence.check('T1_filter_matches_reference', topology.read(t1_before, 't1_writeValid') == int(allow))
            evidence.check('T2_filter_matches_reference', topology.read(t2_before, 't2_writeValid') == int(allow))
            delta = (1 if pred != actual else -1) if update else 0
            evidence.check('threshold_numerical_update', topology.read(t1_after, 'scThreshold_0_value') == initial + delta)
            _, sample = session.step({'probe_memory_row': (PC >> 4) & 127})
            for m in topology.memories:
                enabled = common if m.table.startswith(('global', 'bw')) else 1
                expected = (1 if actual else 63) if update and enabled and m.bank == (PC & 1) else 0
                # Only way zero (bias way two) is trained by this transaction.
                lane = 2 if m.table == 'biasTable' else 0
                evidence.check(m.path + ':counter_numerical_update', sample[m.word] == expected << (6 * lane))
            bins.append([actual, correct, strong, above, common, used, provider])
        for options in ({'conditional': 0}, {'hit': 0}):
            sample = initialize(session, topology)
            initial = topology.read(sample, 'scThreshold_0_value')
            _, t1_before, t1_after, t2_before, _ = train_once(session, training(**options))
            evidence.check('nonconditional_or_miss_filtered', topology.read(t1_before, 't1_writeValid') == topology.read(t2_before, 't2_writeValid') == 0)
            evidence.check('filtered_threshold_preserved', topology.read(t1_after, 'scThreshold_0_value') == initial)
        evidence.precondition('all_reference_combinations_executed', len(bins) == 128)
        evidence.event('training_condition_cross', len(bins))
        evidence.details(training_condition_bins=bins)


def responses(topology):
    paths = topology.paths(r's1_(?:path|global|bw|imli|bias)Resp_\d+(?:_\d+)?_ctr_value')
    if len(paths) != 88:
        raise PreconditionBlocked(f'need every SC response lane, got {len(paths)}/88')
    return paths


def correction(session, topology, evidence):
    event = lookup()
    for _ in range(4):
        before, sample = session.step(event)
    slots = [i for i in range(8) if before[f'io_scUsed_{i}'] and
             event[f'io_providerTakenCtrs_{i}_valid'] and
             before[f'io_scTakenMask_{i}'] != int(event[f'io_providerTakenCtrs_{i}_bits_value'] >= 4)]
    evidence.precondition('valid_prediction_actually_changes_TAGE_direction', bool(slots))
    evidence.check('SC_correction_matches_trained_taken_result', all(before[f'io_scTakenMask_{i}'] == 1 for i in slots))
    evidence.check('correction_metadata_aligned', all(
        sample[f'io_meta_useScPred_{i}'] and sample[f'io_meta_tagePredValid_{i}'] and
        sample[f'io_meta_scPred_{i}'] != sample[f'io_meta_tagePred_{i}'] for i in slots))
    evidence.event('provider_qualified_direction_correction', len(slots))


def cold_lookup(session, topology, evidence):
    lane_paths = responses(topology)
    count = 0
    for bank in range(2):
        # Return to the exact trained PC, table indices and commonHR. No train
        # input is driven during this proof or its complete response latency.
        for _ in range(4):
            before, after = session.step(lookup(pc=PC + bank))
            evidence.check('cold_original_pc_all_response_lanes_zero', all(topology.read(after, p) == 0 for p in lane_paths))
            evidence.check('cold_original_pc_no_SC_selection', all(after[f'io_scUsed_{i}'] == 0 for i in range(8)))
            evidence.check('cold_original_pc_no_training', topology.read(before, 't0_fire') == 0)
            count += 1
    evidence.event('cold_original_pc_bank_lookups', count)


def _payload_paths(topology, train=False):
    pattern = r't[12]_.*' if train else r'(?:s[12]_(?:commonHRValid|startPc_addr|(?:path|global|bw|imli|bias)Idx.*|.*PercsumRegs_\d+)|meta.*Reg_\d+|debug.*(?:Regs?_\d+|Reg(?:_\d+)?))'
    result = [p for p in topology.registers if re.fullmatch(pattern, p) and p in topology.signals]
    if not result:
        raise PreconditionBlocked('no observable SC payload fields')
    return result


def dense_training(dut, *, rotation=0, taken=1):
    event = {name: (1 << width) - 1 for name, width in dut.inputs.items()
             if name.startswith('io_train_') or name.startswith('io_trainFoldedPathHist_')}
    event.update({'io_enable': 1, 'io_stageCtrl_t0_fire': 1,
                  'io_train_startPcVec_dup_0_0_addr': 0x40000650})
    for i in range(8):
        event[f'io_train_branches_{i}_bits_attribute_branchType'] = 1
        event[f'io_train_branches_{i}_bits_cfiPosition'] = 8 + i
        event[f'io_train_branches_{i}_bits_taken'] = taken
        # Permute the matching MBTB slot so every index register is nonzero in
        # at least one pre-flush transaction (slot zero is a legal index).
        slot = (i + rotation) % 8
        event[f'io_train_meta_mbtb_entries_{slot // 4}_{slot % 4}_position'] = 8 + i
    if taken:
        for i in range(8):
            event[f'io_train_meta_sc_useScPred_{i}'] = 0
            event[f'io_train_meta_sc_scPred_{i}'] = 0
    return event


def run_module_case(bundle, scenario, evidence):
    dut, topology = bundle
    read = topology.read
    pressure = lambda tick: lookup(pc=PC, common=tick % 2) | training(pc=PC + 1)
    with dut.session() as session:
        initial_sample = initialize(session, topology)
        initial_thresholds = {p: read(initial_sample, p) for p in topology.paths(r'scThreshold_\d+_value')}
        evidence.precondition('all_16_SRAMs_observable', len(topology.memories) == 16)
        if scenario == 'parallel_scan':
            seed_all(session, dut, topology, evidence)
            before, _ = session.step(lookup(common=0))
            expected_active = {t for t in topology.tables if not t.startswith(('global', 'bw'))}
            actual_active = {t for t in topology.tables if read(before, t + '.io_predictReadReq_valid')}
            evidence.precondition('only_subset_of_tables_predicting', actual_active == expected_active)
            scan_flush(session, topology, evidence, full_seed=True,
                       activity=lambda tick: lookup(common=0) | training(pc=PC + 1))
            return
        if scenario in {'trained_flush', 'all_thresholds', 'repeat', 'relearn', 'cold_original_pc', 'hold_global'}:
            rounds = 2 if scenario in {'repeat', 'relearn'} else 1
            for phase in range(rounds):
                thresholds = train_all(session, topology, evidence)
                correction(session, topology, evidence)
                def repeated_payload_T(before, after):
                    paths = _payload_paths(topology) + _payload_paths(topology, train=True)
                    masks = topology.paths(r'.*\.(?:predict|train)ReadBankMaskNext')
                    evidence.check(f'round_{phase + 1}_all_payloads_clear_at_T',
                                   all(read(after, p) == 0 for p in paths))
                    evidence.check(f'round_{phase + 1}_all_bank_masks_clear_at_T',
                                   all(read(after, p) == 0 for p in masks))
                scan_flush(session, topology, evidence, thresholds=thresholds, activity=pressure,
                           trigger=pressure(0) if scenario == 'repeat' else None,
                           at_context=repeated_payload_T if scenario == 'repeat' else None)
                words = snapshot(session, topology, {'io_bpuFlushing': 1})
                evidence.check('every_word_in_every_SRAM_zero', all(v == 0 for words_ in words.values() for v in words_))
                empty_buffers(topology, session.last[1], evidence)
                cold_lookup(session, topology, evidence)
                evidence.event(f'trained_flush_round_{phase + 1}')
            return
        if scenario.startswith('read_gates_hr'):
            common = int(scenario[-1])
            event = lookup(common=common) | training(pc=PC + 1, common=common)
            before, _ = session.step(event)
            for table in topology.tables:
                expected = common if table.startswith(('global', 'bw')) else 1
                evidence.check(table + ':ordinary_prediction_gate', read(before, table + '.io_predictReadReq_valid') == expected)
                evidence.check(table + ':ordinary_training_gate', read(before, table + '.io_trainReadReq_valid') == expected)
            evidence.precondition('ordinary_nonflush_reads_exercised', read(before, 's0ScReadValid') == 1)
            scan_flush(session, topology, evidence, activity=lambda tick: event)
            evidence.event('commonHR_valid_' + str(common))
            return
        if scenario.startswith('train_block_conflict'):
            conflict = int(scenario[-1])
            event = lookup() | training(pc=PC if conflict else PC + 1)
            # Probe the ready decision without illegally firing a conflicting
            # training transaction. During the window the raw request stays on.
            before, _ = session.step(event | {'io_stageCtrl_t0_fire': 0})
            evidence.precondition('original_ready_condition_exercised', before['io_trainReady'] == 1 - conflict)
            def pressure_ready(tick):
                return event
            def at_T(before, after):
                evidence.check('trainReady_not_rewritten_by_flush', before['io_trainReady'] == 1 - conflict)
            scan_flush(session, topology, evidence, trigger=event, activity=pressure_ready, at_context=at_T)
            evidence.event('original_bank_conflict_' + str(conflict))
            return
        if scenario.startswith('pending_t'):
            stage = int(scenario[-1])
            train_all(session, topology, evidence)
            event = training()
            if stage:
                session.step(event)
                if stage == 2:
                    session.step({'io_enable': 1})
            pending = session.last[1]
            if stage:
                pin = 't1_fire' if stage == 1 else 't2_writeValid'
                evidence.precondition('actual_inflight_' + pin, read(pending, pin) == 1)
            # A raw T0 request on T and every protected cycle; older T1/T2 may
            # also be pending. The flush must suppress them through release.
            scan_flush(session, topology, evidence, trigger=event, activity=pressure, thresholds=initial_thresholds)
            session.step()
            before, _ = session.step(training())
            evidence.check('new_training_accepted_after_release', read(before, 't0_fire') == 1)
            evidence.event('flush_at_training_stage_' + str(stage))
            return
        if scenario == 'prediction_payload':
            seed_all(session, dut, topology, evidence, value=4)
            event = lookup(counter=4)
            for _ in range(4):
                session.step(event)
            paths = _payload_paths(topology)
            evidence.precondition('every_prediction_payload_register_nonzero', all(read(session.last[1], p) != 0 for p in paths))
            evidence.precondition('SC_used_with_valid_provider_before_T', any(session.last[1][f'io_meta_useScPred_{i}'] and session.last[1][f'io_meta_tagePredValid_{i}'] for i in range(8)))
            def payload_T(before, after):
                evidence.check('every_prediction_payload_register_zero_at_T', all(read(after, p) == 0 for p in paths))
            scan_flush(session, topology, evidence, trigger=event, at_context=payload_T)
            evidence.event('prediction_payload_fields_cleared', len(paths))
            evidence.details(prediction_payload_fields=paths)
            return
        if scenario == 'training_payload':
            paths = _payload_paths(topology, train=True)
            seen = set()
            for phase in range(2):
                seed_all(session, dut, topology, evidence, value=4)
                event = dense_training(dut, rotation=phase + 1, taken=1 - phase)
                for _ in range(3):
                    session.step(event)
                seen.update(p for p in paths if read(session.last[1], p) != 0)
                def payload_T(before, after):
                    evidence.check('every_training_payload_register_zero_at_T', all(read(after, p) == 0 for p in paths))
                scan_flush(session, topology, evidence, trigger=event, at_context=payload_T)
                session.step()
            missing = sorted(set(paths) - seen)
            evidence.details(training_payload_fields=paths, preflush_nonzero_fields=sorted(seen), missing_preflush_nonzero=missing)
            evidence.precondition('every_training_payload_register_nonzero_before_a_flush', not missing)
            evidence.event('training_payload_fields_cleared', len(paths))
            return
        if scenario in {'response_alignment', 'response_no_previous_read', 'first_read', 'output_invalidation'}:
            seed_all(session, dut, topology, evidence, value=4)
            paths = responses(topology)
            for _ in range(3):
                session.step(lookup())
            old = session.last[1]
            evidence.precondition('all_five_response_families_nonzero_before_T', all(read(old, p) != 0 for p in paths))
            previous_read = scenario != 'response_no_previous_read'
            if not previous_read:
                session.step({'io_enable': 1})  # No S0 request on T-1.
            # Keep S1/S2 active but stop S0 at T. The valid from T-1 may align
            # on T; cleared table bank masks remove the old response at T edge.
            event = lookup() | {'io_stageCtrl_s0_fire': 0}
            def alignment_T(before, after):
                evidence.check('T_response_valid_only_from_previous_read', read(before, 's1ScReadValid') == int(previous_read))
                if not previous_read:
                    evidence.check('T_response_zero_without_previous_read', all(read(before, p) == 0 for p in paths))
                evidence.check('T_has_no_new_read', read(before, 's0ScReadValid') == 0)
                if scenario == 'output_invalidation':
                    evidence.precondition('actual_SC_selection_before_flush', any(old[f'io_scUsed_{i}'] for i in range(8)))
                    evidence.details(context_SC_used=[before[f'io_scUsed_{i}'] for i in range(8)],
                                     preflush_SC_used=[old[f'io_scUsed_{i}'] for i in range(8)])
                    evidence.check('context_pulse_blocks_SC_selection_before_edge',
                                   all(before[f'io_scUsed_{i}'] == 0 for i in range(8)))
                evidence.check('T_edge_removes_old_holdRead_selection', all(read(after, p) == 0 for p in paths))
            scan_flush(session, topology, evidence, trigger=event,
                       activity=lambda tick: event | training(pc=PC + 1), at_context=alignment_T)
            before, after = session.step(lookup())
            evidence.check('first_release_read_zero_before_new_mask', all(read(before, p) == 0 for p in paths))
            evidence.check('first_release_new_zero_SRAM_response', all(read(after, p) == 0 for p in paths))
            for _ in range(3):
                before, after = session.step(lookup())
                evidence.check('zero_counters_never_selected_with_valid_provider', all(before[f'io_scUsed_{i}'] == 0 for i in range(8)))
            evidence.check('zero_counter_taken_direction_not_used', any(before[f'io_scTakenMask_{i}'] == 1 for i in range(8)))
            # A fresh MBIST write after the cold proof produces distinct new
            # data. It demonstrates that a normal first/second read selects the
            # new response, rather than leaving the interface permanently zero.
            seed_all(session, dut, topology, evidence, value=7)
            session.step(lookup())
            _, after = session.step(lookup())
            evidence.check('new_read_response_after_recovery', all(read(after, p) == 7 for p in paths))
            evidence.event('read_alignment_and_recovery')
            return
        raise ValueError('unknown SC scenario: ' + scenario)


def run_external_input_case(bundle, family, evidence):
    """Exercise SPEC 09 4.4.1 with active raw inputs throughout a local flush.

    Collect the whole protected window before asserting so a failed build keeps
    both a minimal counterexample and recovery/tail-window observations. Drive
    production ports only; consumers are observed from the generated RTL.
    """
    dut, topology = bundle
    read = topology.read
    if family not in {'mbtb', 'provider'}:
        raise ValueError('unknown external SC input family: ' + family)
    consumer_paths = (topology.paths(r's2_hitMask_\d+') + topology.paths(r's2_wayIdx_\d+')
                      if family == 'mbtb' else
                      topology.paths(r'metaTage(?:Pred(?:Valid)?|Ctr)Reg_\d+'))
    evidence.precondition('all_consumer_lanes_observable', len(consumer_paths) == (16 if family == 'mbtb' else 24))
    violations = []
    observations = {'protected_cycles': 0, 'local_done_while_flushing': 0,
                    's2_advances': 0, 's2_stalls': 0, 'raw_input_changes': 0}

    def check_zero(phase, sample):
        bad = {path: read(sample, path) for path in consumer_paths if read(sample, path)}
        if bad:
            violations.append({'phase': phase, 'nonzero_consumers': bad})

    with dut.session() as session:
        initialize(session, topology)
        for _ in range(4):
            session.step(lookup(counter=7, position=7))
        evidence.precondition('raw_inputs_reach_consumers_before_flush',
                              any(read(session.last[1], path) for path in consumer_paths))
        previous = None
        # Keep the local window high beyond the real SRAM completion, with
        # both stalled and advancing prediction stages and changing raw data.
        for offset in range(max(topology.completion_offset + 9, 257)):
            event = lookup(counter=3 if offset % 2 else 7, position=(offset + 7) % 32)
            event.update({'io_contextFlush': int(offset == 0), 'io_bpuFlushing': 1,
                          'io_stageCtrl_s1_fire': int(offset % 3 != 2),
                          'io_stageCtrl_s2_fire': int(offset % 4 != 3)})
            # Invalid entries must isolate their payload too. Alternate valid
            # independently from nonzero payload after the first active cycle.
            if offset % 5 == 4:
                for i in range(8):
                    event[f'io_mbtbResult_{i}_valid'] = 0
                    event[f'io_providerTakenCtrs_{i}_valid'] = 0
            before, after = session.step(event)
            phase = 'T' if offset == 0 else f'T+{offset}'
            # MBTB consumers are combinational and must already isolate on T.
            # Provider meta samples on s2_fire, with contextFlush winning at T.
            check_zero(phase + (':before' if family == 'mbtb' else ':after'),
                       before if family == 'mbtb' else after)
            if offset == 0:
                evidence.check('context_edge_clears_provider_meta', all(
                    after[f'io_meta_tagePredValid_{i}'] == after[f'io_meta_tageCtr_{i}'] == 0
                    for i in range(8)))
            evidence.check('existing_SC_output_still_invalid', all(after[f'io_scUsed_{i}'] == 0 for i in range(8)))
            evidence.check('existing_local_completion_exact', before['io_resetDone'] == int(offset >= topology.completion_offset))
            observations['protected_cycles'] += 1
            observations['local_done_while_flushing'] += int(before['io_resetDone'])
            observations['s2_advances' if event['io_stageCtrl_s2_fire'] else 's2_stalls'] += 1
            raw = {k: v for k, v in event.items() if k.startswith(('io_mbtbResult_', 'io_providerTakenCtrs_'))}
            observations['raw_input_changes'] += int(previous is not None and raw != previous)
            previous = raw
        # A stalled release must preserve the zero provider meta; a subsequent
        # s2_fire must sample the original unisolated external inputs again.
        _, stalled = session.step(lookup(counter=7, position=7) | {'io_stageCtrl_s2_fire': 0})
        if family == 'provider':
            check_zero('release:s2_stalled', stalled)
        before, after = session.step(lookup(counter=7, position=7))
        if family == 'mbtb':
            evidence.check('original_mbtb_connection_resumes', all(read(before, f's2_hitMask_{i}') == 1 for i in range(8)))
        else:
            evidence.check('original_provider_sampling_resumes', all(
                after[f'io_meta_tagePredValid_{i}'] == 1 and after[f'io_meta_tageCtr_{i}'] == 7
                for i in range(8)))
        evidence.details(input_family=family, activity=observations,
                         violation_count=len(violations), first_violations=violations[:16],
                         consumer_paths=consumer_paths,
                         integration_scope='Sc receiving module; BPU source-mask combinations require separate integration evidence')
        for name, count in observations.items():
            evidence.event(name, count)
        evidence.check('external_' + family + '_isolated_for_entire_local_window', not violations)
