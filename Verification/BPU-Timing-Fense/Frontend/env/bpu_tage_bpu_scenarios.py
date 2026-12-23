"""TAGE mask dispatch in an unmodified, real Bpu module.

Drive production BPU training/redirect inputs directly. There is no Frontend,
FTQ backend model, golden trace, internal force, or replacement predictor.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from types import SimpleNamespace

from .bpu_rtl_dut import ModuleDut
from .bpu_tage_observations import TageTopology
from .bpu_tage_directed_scenarios import TOP_PC, lane_root, top_train
from .bpu_tage_proof import PreconditionBlocked


@dataclass
class BpuTageBundle:
    dut: object
    topology: object
    auxiliary: tuple


def make_bpu_tage_dut(directory):
    topology = TageTopology()
    needed = {memory.bitmap for memory in topology.memories}
    needed.update(memory.word for memory in topology.memories)
    auxiliary = tuple(path for path in topology.signals if re.fullmatch(
        r'(?:useAltOnNaVec_\d+_value|usefulResetCtr_value|.*tage_entry_write_buffer_bank\d+\.(?:dirty|shadowValid)_\d+_\d+|.*tage_useful_write_buffer_bank\d+_way\d+\.(?:enq_ptr_value|deq_ptr_value|maybe_full|empty))', path))
    paths = set(auxiliary) | {'s0_fire', 't0_fire', 'io_contextFlush', 'io_bpuFlushing', 'io_resetDone'}
    for memory in topology.memories:
        raw = memory.path.rsplit('.', 1)[0]
        root = lane_root(memory)
        paths.update(raw + '.' + pin for pin in ('RW0_en', 'RW0_wmode', 'RW0_addr', 'RW0_wdata'))
        if raw + '.RW0_wmask' in topology.signals:
            paths.add(raw + '.RW0_wmask')
        paths.update(root + '.' + pin for pin in ('io_w_req_valid', 'io_w_req_ready'))
        if root + '._resetState' in topology.signals:
            paths.add(root + '._resetState')
        table = next(t for t in topology.tables if t.path == memory.table)
        paths.add(topology.table_prefix(table) + f'usefulResetInFlightMask_{memory.bank}')
    needed.update(topology.name(path) for path in paths)
    observations = {}
    for name in sorted(needed):
        width, expression = topology.observations[name]
        observations[name] = (width, expression.replace('subject.', 'subject.tage.')
                               if expression.startswith('@') else 'tage.' + expression)
    for name, width, expression in (
            ('state', 2, 'fc.flushState'), ('mask', 10, '_fc_io_activeFlushMask'),
            ('context', 1, '_fc_io_contextFlush'), ('window', 1, '_fc_io_bpuFlushing'),
            ('all_done', 1, 'fc.io_resetDone'), ('sram_ready', 1, 'sramResetDone'),
            ('phr_done', 1, '_phr_io_resetDone'), ('common_done', 1, '_commonHR_io_resetDone')):
        observations['bpu_' + name] = (width, expression)
    for bit, instance in enumerate(('ubtb', 'abtb', 'utage', 'uras', 'mbtb', 'tage', 'sc', 'ittage', 'ras'), 1):
        observations[f'bpu_done_{bit}'] = (1, f'_{instance}_io_resetDone')
    dut = ModuleDut('Bpu', directory, observations, probe_inputs={'probe_memory_row': 32})
    return BpuTageBundle(dut, topology, auxiliary)


def _training(dut, *, taken=True):
    widths = {'io_train_branches_0_bits_cfiPosition':
              dut.inputs['io_fromFtq_train_bits_branches_0_bits_cfiPosition']}
    tage_event = top_train(SimpleNamespace(inputs=widths), TOP_PC,
                           actual=int(taken), alternate=0, mispredict=1)
    event = {'io_fromFtq_train_valid': 1}
    for name, value in tage_event.items():
        if name.startswith('io_train_'):
            event['io_fromFtq_train_bits_' + name.removeprefix('io_train_')] = value
    for name in dut.inputs:
        if name.startswith('io_fromFtq_train_bits_startPcVec_'):
            event[name] = TOP_PC
    # Branch attributes are also present in the real MainBTB metadata.
    event['io_fromFtq_train_bits_meta_mbtb_entries_0_0_attribute_branchType'] = 1
    unknown = event.keys() - dut.inputs.keys()
    if unknown:
        raise PreconditionBlocked('BPU training interface changed: ' + str(sorted(unknown)))
    return event


def run_bpu_mask_case(bundle, subcase, proof):
    dut, topology = bundle.dut, bundle.topology
    selected = subcase == 'selected_dispatch'
    active = subcase == 'active'
    proof.bind(topology, dut.directory)
    proof.artifacts['bpu_interface'] = str(dut.directory / 'interface.json')
    config = {'io_ctrl_bpuFlushEn': 1, 'io_ctrl_ubtbFlushEnable': int(not selected),
              'io_ctrl_tageFlushEnable': int(selected), 'io_ctrl_tageEnable': 1,
              'io_resetVector_addr': TOP_PC, 'io_toFtq_prediction_ready': 0}
    expected_mask = 0x59 if selected else 0x1B
    expected_words = None
    writes_in_window = lookups = trains = pulses = windows = 0
    read = topology.read
    with proof.case(29, subcase, 'bpu_top') as evidence, dut.session() as session:
        def track(before, after):
            nonlocal writes_in_window, lookups, trains, pulses, windows
            mask = before['bpu_mask']
            bit = (mask >> 6) & 1
            evidence.check('TAGE_context_matches_mask', read(before, 'io_contextFlush') == before['bpu_context'] * bit)
            evidence.check('TAGE_window_matches_mask', read(before, 'io_bpuFlushing') == before['bpu_window'] * bit)
            expected_done = (all(not (mask & (1 << i)) or before[f'bpu_done_{i}']
                                 for i in range(1, 10))
                             and before['bpu_phr_done'] and before['bpu_common_done'])
            evidence.check('real_participant_completion_reduction', before['bpu_all_done'] == int(expected_done))
            if before['bpu_context']:
                pulses += 1
            if before['bpu_window']:
                windows += 1
                evidence.check('latched_mask', mask == expected_mask)
                lookups += int(bool(read(before, 's0_fire')))
                trains += int(bool(read(before, 't0_fire')))
                if not selected:
                    evidence.check('unselected_TAGE_flush_inputs_zero',
                                   read(before, 'io_contextFlush') == read(before, 'io_bpuFlushing') == 0)
                if before['bpu_state'] == 2:
                    evidence.check('window_waits_for_real_participants',
                                   after['bpu_state'] == (3 if expected_done else 2))
            if expected_words is None or selected:
                return
            for memory in topology.memories:
                raw = memory.path.rsplit('.', 1)[0]
                if not (read(before, raw + '.RW0_en') and read(before, raw + '.RW0_wmode')):
                    continue
                root = lane_root(memory)
                table = next(t for t in topology.tables if t.path == memory.table)
                evidence.check('unselected_write_is_ordinary',
                               read(before, root + '.io_w_req_valid') == 1
                               and read(before, root + '.io_w_req_ready') == 1
                               and (root + '._resetState' not in topology.signals
                                    or read(before, root + '._resetState') == 0)
                               and read(before, topology.table_prefix(table)
                                        + f'usefulResetInFlightMask_{memory.bank}') == 0)
                row = read(before, raw + '.RW0_addr')
                value = read(before, raw + '.RW0_wdata')
                width = topology.widths[raw + '.RW0_wdata']
                word_mask = (1 << width) - 1
                if raw + '.RW0_wmask' in topology.signals:
                    lane_mask = read(before, raw + '.RW0_wmask')
                    lanes = topology.widths[raw + '.RW0_wmask']
                    lane_width = width // lanes
                    word_mask = sum(((1 << lane_width) - 1) << (lane * lane_width)
                                    for lane in range(lanes) if lane_mask & (1 << lane))
                old = expected_words[memory.path][row]
                expected_words[memory.path][row] = (old & ~word_mask) | (value & word_mask)
                writes_in_window += int(bool(before['bpu_window']))

        def step(event=None, *, observe=False):
            before, after = session.step(config | (event or {}))
            if observe:
                track(before, after)
            return before, after

        def snapshot(*, observe=False):
            words = {memory.path: [] for memory in topology.memories}
            for row in range(max(m.rows for m in topology.memories)):
                _, sample = step({'probe_memory_row': row}, observe=observe)
                for memory in topology.memories:
                    if row < memory.rows:
                        words[memory.path].append(sample[memory.word])
            return words

        step({'reset': 1})
        step({'reset': 1})
        for _ in range(4096):
            _, sample = step()
            if sample['bpu_sram_ready']:
                break
        else:
            raise PreconditionBlocked('BPU SRAM initialization did not finish')
        for _ in range(8):
            step()
        evidence.precondition('TAGE_initial_storage_zero',
                              all(session.last[1][m.bitmap] == 0 for m in topology.memories))
        seeded = False
        for _ in range(64):
            if session.last[1]['io_fromFtq_train_ready']:
                step(_training(dut))
            for _ in range(8):
                step()
            seeded = any(session.last[1][m.bitmap] for m in topology.storage(role='entry'))
            if seeded:
                break
        evidence.precondition('real_BPU_training_wrote_TAGE', seeded)
        evidence.event('production_BPU_training')
        config['io_ctrl_tageEnable'] = 0
        for _ in range(32):
            step()
        before_words = snapshot()
        auxiliary = {path: read(session.last[1], path) for path in bundle.auxiliary}
        evidence.precondition('nonempty_TAGE_before_mask_transaction', any(any(v) for v in before_words.values()))
        expected_words = {path: values.copy() for path, values in before_words.items()}
        config['io_ctrl_tageEnable'] = int(active)
        config['io_toFtq_prediction_ready'] = int(active)
        for _ in range(8):
            step(observe=True)
        _, armed = step({'io_flush': 1}, observe=True)
        evidence.precondition('real_BPU_controller_armed', armed['bpu_state'] == 1)
        evidence.check('real_BPU_mask_encoding', armed['bpu_mask'] == expected_mask)
        pre, post = step({'io_fromFtq_redirect_valid': 1,
                          'io_fromFtq_redirect_bits_target_addr': TOP_PC}, observe=True)
        evidence.precondition('redirect_triggered_real_global_window', pre['bpu_context'] == pre['bpu_window'] == 1)
        if selected:
            evidence.check('selected_TAGE_reports_not_done_at_T', read(post, 'io_resetDone') == 0)
        for tick in range(4096):
            # Backpressure prediction briefly before reread training so the
            # single-port bank is available. Alternate lookup/training phases
            # within the same real global window rather than dropping packets
            # when a new request changes combinational train_ready.
            phase = tick % 16
            if active:
                config['io_toFtq_prediction_ready'] = int(phase >= 6)
            event = (_training(dut, taken=bool((tick // 16) & 1))
                     if active and phase == 3 else None)
            pre, post = step(event, observe=True)
            if event is not None:
                evidence.precondition('training_accepted_at_BPU_boundary', pre['io_fromFtq_train_ready'] == 1)
            if pre['bpu_window'] == 0:
                evidence.check('window_released_in_done_state', pre['bpu_state'] == 3)
                break
        else:
            raise PreconditionBlocked('real BPU mask transaction did not complete')
        evidence.check('one_global_context_pulse', pulses == 1)
        evidence.event('real_global_window_cycles', windows)
        for _ in range(24):
            step(observe=True)
        config['io_ctrl_tageEnable'] = 0
        config['io_toFtq_prediction_ready'] = 0
        for _ in range(8):
            step(observe=True)
        after_words = snapshot(observe=True)
        if selected:
            evidence.check('selected_TAGE_all_storage_cleared', all(not any(v) for v in after_words.values()))
            evidence.check('selected_TAGE_completed', read(session.last[1], 'io_resetDone') == 1)
        elif active:
            evidence.event('unselected_lookup_in_global_window', lookups)
            evidence.event('unselected_training_in_global_window', trains)
            evidence.event('unselected_normal_writes_in_global_window', writes_in_window)
            evidence.check('all_cell_changes_match_ordinary_writes', after_words == expected_words)
            evidence.check('trained_state_not_globally_cleared', any(any(v) for v in after_words.values()))
        else:
            evidence.check('quiet_all_storage_unchanged', before_words == after_words)
            evidence.check('quiet_all_buffer_and_policy_state_unchanged',
                           auxiliary == {path: read(session.last[1], path) for path in bundle.auxiliary})
        evidence.details(mask=expected_mask, global_window_cycles=windows, lookup_cycles=lookups,
                         training_cycles=trains, normal_writes_in_window=writes_in_window)
