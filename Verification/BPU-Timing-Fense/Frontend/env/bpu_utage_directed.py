"""uTAGE directed checks against production RTL, using only normal/MBIST inputs.

All observations are read-only. Precondition failures fail the test; no function
point is credited merely because an endpoint was bound or a node was collected.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, ModuleDut, memory_observations
from .bpu_tage_observations import children, scalar_widths
from .bpu_sram_scenarios import mbist_seed


def alias(path):
    return 'observe_' + path.replace('.', '__')


def make_top(directory):
    tables = [(module, instance) for module, instance in children('MicroTage')
              if module.startswith('MicroTageTable')]
    assert len(tables) == 2, 'uTAGE proof requires the documented two-table configuration'
    assert 'lowTickCounter' in scalar_widths('MicroTage'), 'required lowTickCounter is missing from RTL'
    observations = memory_observations('MicroTage')
    paths = {}
    def add(module, prefix, pattern):
        matches = [(name, width) for name, width in scalar_widths(module).items()
                   if re.fullmatch(pattern, name)]
        assert matches, (module, pattern)
        for name, width in matches:
            path = prefix + name
            paths[path] = alias(path)
            observations[alias(path)] = (width, path)
    add('MicroTage', '', r'a[123]_.*|t[01]_fire(?:_REG)?|t1_(?:foldedPathHistForTrain_.*|trainRead_.*|trainResult_.*|misPredProviderOH|needAlloc|allocTaken|allocCfiPosition|trainStartPc_addr|normalAllocMask)|lowTickCounter')
    for module, instance in children('MicroTage'):
        if not module.startswith('MicroTageTable'):
            continue
        prefix = instance + '.'
        add(module, prefix, r'io_req_valid|io_train_t1_(?:alloc|update)_valid|io_usefulReset|sramRealReadEntry_.*|io_resps_readEntry_.*')
        for bank_kind, bank in children(module):
            if not bank.startswith('utage_entry_sram_bank'):
                continue
            add(bank_kind, prefix + bank + '.', r'extra_reset|_resetState|_resetSet|rckEn|io_r_req_valid|io_w_req_valid')
        buffer_kind = next(kind for kind, inst in children(module) if inst == 'wbuffer')
        add(buffer_kind, prefix + 'wbuffer.', r'entries_.*|statusEntries_.*|usefulEntries_.*|(?:enqPtr|deqPtr)_.*|priorityMask|forceWrite|a1_.*|t1_(?:hasHit|microTageHit|cleanId|trainIndex|trainReadEntry_.*)|io_tryWrite_valid|io_writeSuccess')
    dut = ModuleDut('MicroTage', directory, observations)
    dut.utage_paths = paths
    dut.utage_configuration = {
        'table_count': len(tables), 'banks_per_table': 4,
        'high_tick_counter': {
            'status': 'NOT_APPLICABLE',
            'reason': 'Two-table configuration has no table 2/3 usefulReset consumer.',
            'retained_in_rtl': 'highTickCounter' in scalar_widths('MicroTage'),
        },
    }
    return dut


def read(sample, path):
    return sample[alias(path)]


def initialize(session, top=False):
    session.step({'reset': 1})
    session.step({'reset': 1})
    for _ in range(140 if top else 4):
        session.step()
    if top:
        assert session.last[1]['io_resetDone'] == 1


def lookup(pc=0x10000):
    return {'io_stageCtrl_s0_fire': 1, 'io_stageCtrl_s1_fire': 1,
            'io_startPc_addr': pc, 'io_s1StartPc_addr': pc,
            'io_abtbPosVec_0': 3, 'io_abtbPrediction_0_valid': 1,
            'io_abtbPrediction_0_bits_attribute_branchType': 1}


def train_event(sample, pc=0x10000, *, hit=False, provider=0, taken=True):
    event = lookup(pc) | {
        'io_fastTrain_valid': 1, 'io_fastTrain_bits_startPc_addr': pc,
        'io_fastTrain_bits_finalPrediction_attribute_branchType': 1,
        'io_fastTrain_bits_finalPrediction_cfiPosition': 3,
        'io_fastTrain_bits_finalPrediction_taken': int(taken),
        'io_fastTrain_bits_utageMeta_abtbResult_0_valid': 1,
        'io_fastTrain_bits_utageMeta_abtbResult_0_cfiPosition': 3,
        'io_fastTrain_bits_utageMeta_abtbResult_0_hit': int(hit),
        'io_fastTrain_bits_utageMeta_abtbResult_0_tableId': provider,
        'io_fastTrain_bits_utageMeta_abtbResult_0_predTaken': int(not taken) if hit else 0,
        'io_fastTrain_bits_utageMeta_abtbResult_0_baseTaken': 0,
        'io_fastTrain_bits_utageMeta_abtbResult_0_takenCtr_value': 4,
    }
    for table in range(2):
        event[f'io_fastTrain_bits_utageMeta_readIndex_{table}'] = sample[f'io_meta_bits_readIndex_{table}']
    return event


def train_top(session, pc=0x10000):
    for _ in range(5):
        session.step(lookup(pc))
    event = train_event(session.last[1], pc)
    samples = [session.step(event)[1] for _ in range(12)]
    for _ in range(8):
        samples.append(session.step(lookup(pc))[1])
    assert any(s['io_prediction_hitVec_0'] for s in samples), 'training produced no real provider hit'
    assert any(s['io_prediction_takenVec_0'] for s in samples), 'training produced no taken prediction'
    return event


def save_evidence(name, details):
    root = os.getenv('TB_UTAGE_PROOF_DIR')
    if root:
        directory = Path(root)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / (name + '.json')).write_text(json.dumps(details, indent=2) + '\n')


def check_buffer_flush(module):
    """All useful cells, occupied slots/pointers, T-edge clear and held isolation."""
    with module.session() as session:
        initialize(session)
        # Raise every useful counter through its real t0/t1 interface. Drain
        # dirty entries so the subsequent occupancy precondition is controlled.
        for index in range(512):
            session.step({'io_train_t0_trainIndex_bits': index})
            for _ in range(3):
                session.step({'io_train_t0_trainIndex_bits': index,
                              'io_train_t1_update_valid': 1,
                              'io_train_t1_update_bits_usefulValid': 1,
                              'io_train_t1_update_bits_needUseful': 1,
                              'io_train_t1_update_bits_updateTaken': 1,
                              'io_train_t1_tag': 0x35, 'io_writeSuccess': 1})
        for _ in range(12):
            session.step({'io_writeSuccess': 1})
        useful = [n for n in module.outputs if n.startswith('observe_usefulEntries_')]
        assert len(useful) == 512
        assert all(session.last[1][n] > 0 for n in useful), 'not every useful cell seeded'
        old_useful = {n: session.last[1][n] for n in useful}
        session.step({'io_usefulReset': 1})
        decrement = module.module == 'BypassShadowBuffer'
        assert all(session.last[1][n] == (max(v - 1, 0) if decrement else v >> 1)
                   for n, v in old_useful.items()), 'normal useful aging changed'
        assert all(session.last[1][n] > 0 for n in useful)
        # Seven dirty, distinct entries raise forceWrite and priorityMask.
        for index in range(7):
            session.step({'io_train_t0_trainIndex_bits': 64 + index})
            session.step({'io_train_t0_trainIndex_bits': 64 + index,
                          'io_train_t1_alloc_valid': 1, 'io_train_t1_tag': 0x71,
                          'io_train_t1_alloc_bits_taken': 1,
                          'io_train_t1_alloc_bits_cfiPosition': 3})
        session.step({'io_req_readIndex': 70, 'io_train_t0_trainIndex_bits': 70})
        session.step({'io_req_readIndex': 70, 'io_train_t0_trainIndex_bits': 70})
        seeded = session.last[1]
        assert seeded['io_resp_hit'] == 1
        assert seeded['observe_forceWrite'] == 1
        assert seeded['observe_priorityMask'] != 0
        assert any(seeded[n] for n in module.outputs if 'observe_statusEntries_' in n and n.endswith('_dirty'))
        before, after = session.step({'io_contextFlush': 1, 'io_bpuFlushing': 1,
                                      'io_usefulReset': 1, 'io_train_t1_alloc_valid': 1,
                                      'io_train_t1_update_valid': 1})
        # Registers, not combinational muxes: all explicitly reset payloads
        # must be zero on T's ending edge, including t1 payload and hit masks.
        state = [n for n in module.outputs if re.match(
            r'observe_(?:entries_|statusEntries_|usefulEntries_|enqPtr_|deqPtr_|priorityMask|forceWrite|a1_(?:chosenFirstMask|entryHit_|firstHit_)|t1_(?:hasHit|microTageHit|cleanId|trainIndex|trainReadEntry_))', n)]
        assert state and all(after[n] == 0 for n in state), [(n, after[n]) for n in state if after[n]]
        held = [n for n in state if not n.startswith('observe_t1_')]
        for tick in range(150):
            event = {'io_bpuFlushing': 1, 'io_usefulReset': 1,
                     'io_train_t0_trainIndex_bits': tick % 512,
                     'io_train_t1_alloc_valid': 1, 'io_train_t1_alloc_bits_taken': 1,
                     'io_train_t1_update_valid': 1, 'io_train_t1_update_bits_usefulValid': 1,
                     'io_train_t1_update_bits_needUseful': 1,
                     'io_train_t1_tag': 0xff, 'io_req_readIndex': 70}
            before, after = session.step(event)
            assert all(after[n] == 0 for n in held)
            assert before['io_tryWrite_valid'] == after['io_tryWrite_valid'] == 0
            assert after['io_resp_hit'] == 0
        # The old shadow address must allocate again and become visible.
        session.step({'io_train_t0_trainIndex_bits': 70})
        session.step({'io_train_t0_trainIndex_bits': 70,
                      'io_train_t1_alloc_valid': 1, 'io_train_t1_tag': 0x52,
                      'io_train_t1_alloc_bits_taken': 1,
                      'io_train_t1_alloc_bits_cfiPosition': 3})
        for _ in range(3):
            session.step({'io_req_readIndex': 70})
        assert session.last[1]['io_resp_hit'] == 1
        assert session.last[1]['io_resp_readEntry_tag'] == 0x52
        save_evidence(module.module + '_flush', {'status': 'PASS', 'useful_cells_seeded': len(useful),
                       'normal_aging_cells_checked': len(useful),
                       'normal_aging_mode': 'decrement' if decrement else 'shift_right',
                       't_edge_registers_checked': len(state), 'isolation_cycles': 150,
                       'same_address_new_tag': 0x52})


def check_top_flush(dut):
    """Two real trained hits, eight complete scans, hostile window, cold lookup."""
    paths = dut.utage_paths
    memories = [n for n in dut.outputs if n.startswith('observe_memory_')]
    assert len(memories) == 8
    first_clear = [p for p in paths if re.fullmatch(
        r'a1_readIndex_.*|a2_(?:readIndex|predRead|posHitVec|foldedPathHist|fromAbtbPos|abtbUseTableIDVec|abtbTakenVec|abtbHitVec)_.*|a3_(?:predRead|readIndex|posHitVec)_.*', p)]
    payload = [p for p in paths if re.fullmatch(
        r't1_(?:foldedPathHistForTrain_.*|trainRead_.*|trainResult_.*|misPredProviderOH|needAlloc|allocTaken|allocCfiPosition|trainStartPc_addr)', p)]
    gates = [p for p in paths if re.fullmatch(
        r't[01]_fire|MicroTageTable(?:_1)?\.io_(?:req_valid|train_t1_(?:alloc|update)_valid)', p)]
    bank_reads = [p for p in paths if p.endswith('.io_r_req_valid')]
    sram_responses = [p for p in paths if '.io_resps_readEntry_' in p]
    ticks = ['lowTickCounter']
    useful_resets = [p for p in paths if p.endswith('.io_usefulReset')]
    assert len(bank_reads) == 8 and len(sram_responses) == 8 and len(useful_resets) == 2
    outputs = [f'io_prediction_{kind}Vec_{i}' for kind in ('hit', 'taken') for i in range(4)]
    records = []
    with dut.session() as session:
        initialize(session, top=True)
        for round_index in range(2):
            training = train_top(session)
            # Freeze lookup pipeline with a real old prediction pending at T.
            session.step(lookup())
            for _ in range(4): session.step()
            # Fill all 8x128 rows via existing MBIST ports, outside the flush.
            for row in range(128): session.step(mbist_seed(dut, row))
            for _ in range(4): session.step()
            assert all(session.last[1][n] == (1 << 128) - 1 for n in memories)
            # Re-establish old payload while leaving all physical rows nonzero.
            for _ in range(5): session.step(lookup())
            assert any(read(session.last[1], p) for p in first_clear), 'no preflush pipeline payload'
            # A mispredicted highest-table provider has no higher candidate.
            # It must increment tick instead of silently passing a zero seed.
            blocked_alloc = train_event(session.last[1], hit=True, provider=1)
            for name, width in dut.inputs.items():
                if name.startswith('io_fastTrain_bits_utageMeta_foldedPathHistForTrain_'):
                    blocked_alloc[name] = (1 << width) - 1
            for _ in range(5): session.step(blocked_alloc)
            assert read(session.last[1], 'lowTickCounter') > 0, 'tick was never seeded'
            assert any(read(session.last[1], p) for p in payload), 'T1 payload was never seeded'
            before, after = session.step(training | {'io_contextFlush': 1, 'io_bpuFlushing': 1})
            low_tick_before = read(before, 'lowTickCounter')
            low_tick_after = read(after, 'lowTickCounter')
            assert low_tick_before > 0, 'lowTickCounter was zero at the actual flush boundary'
            pending_tokens = sum(read(before, p) != 0 for p in paths if re.fullmatch(r't[01]_fire_REG', p))
            assert pending_tokens > 0, 'no incoming training token at the actual contextFlush edge'
            assert before['io_resetDone'] == 0
            old_hits_at_t = sum(before[f'io_prediction_hitVec_{i}'] for i in range(4))
            assert old_hits_at_t > 0, 'T-boundary case never established an old provider hit'
            assert all(read(before, p) == 0 for p in gates + bank_reads), 'T-cycle read/training gate leaked'
            assert all(read(after, p) == 0 for p in first_clear + payload)
            assert all(read(after, p) == 0 for p in ticks), 'tick survived the T ending edge'
            # Persistent external fires and fastTrain deliberately stress the
            # gates even after local SRAM done. Tick/useful reset is checked.
            for offset in range(1, 146):
                before, after = session.step(training | {'io_bpuFlushing': 1})
                assert all(read(before, p) == 0 for p in gates), (offset, 'gate')
                assert all(read(before, p) == 0 for p in bank_reads), (offset, 'bank request')
                assert all(read(before, p) == read(after, p) == 0 for p in sram_responses), (offset, 'SRAM response')
                assert all(read(after, p) == 0 for p in payload), (offset, 'payload')
                assert read(before, 'lowTickCounter') == read(after, 'lowTickCounter') == 0, (offset, 'lowTickCounter')
                assert all(read(before, p) == read(after, p) == 0 for p in useful_resets), (offset, 'usefulReset')
                assert all(before[n] == after[n] == 0 for n in outputs), (offset, 'prediction')
                for p in paths:
                    if p.endswith('TickCounter') or '.usefulEntries_' in p:
                        assert read(after, p) == 0, (offset, p)
                    if p.endswith('rckEn'):
                        assert read(before, p) == 0, (offset, p)
                if offset <= 128:
                    expected = ((1 << 128) - 1) ^ ((1 << offset) - 1)
                    assert all(after[n] == expected for n in memories), (offset, 'scan')
                if offset >= 129:
                    assert all(after[n] == 0 for n in memories)
                assert before['io_resetDone'] == int(offset >= 129), (offset, 'done')
            # Deassert incoming fastTrain while still flushing so registered
            # valid tokens drain, then query the SAME old ABTB branch with no
            # training for a complete response latency, not just an issue edge.
            for _ in range(4): session.step({'io_bpuFlushing': 1})
            cold = []
            for _ in range(8):
                before, after = session.step(lookup())
                assert all(read(before, p) == 0 for p in gates if 'train' in p or p.startswith('t'))
                assert all(after[n] == 0 for n in outputs)
                assert all(after[n] == 0 for n in memories)
                cold.append(after['io_prediction_hitVec_0'])
            records.append({'pending_training_tokens_at_T': pending_tokens, 'scan_arrays': 8, 'rows_per_array': 128,
                            'reset_done_offset': 129, 'held_cycles': 145,
                            't_edge_tick_zero': True, 'old_provider_hits_at_T': old_hits_at_t,
                            'low_tick_counter': {'before_flush': low_tick_before,
                                                 'after_flush': low_tick_after,
                                                 'window_cycles_checked': 145,
                                                 'window_value': 0,
                                                 'useful_reset_endpoints': len(useful_resets),
                                                 'useful_reset_value': 0},
                            'bank_read_gates_checked': len(bank_reads),
                            'sram_zero_response_endpoints': len(sram_responses),
                            'cold_lookup_cycles': len(cold), 'training_events': 0,
                            'stale_hits': sum(cold), 'output_endpoints': len(outputs)})
        evidence = {'status': 'PASS', 'transactions': records,
                    'configuration': dut.utage_configuration,
                    'rtl_module_sha256': hashlib.sha256((BUILD_ROOT / 'rtl/MicroTage.sv').read_bytes()).hexdigest(),
                    'first_edge_payload_endpoints': len(first_clear),
                    'training_payload_endpoints': len(payload), 'gate_endpoints': len(gates)}
        save_evidence('MicroTage_directed', evidence)
        return evidence


def check_allocation_matrix(dut):
    """FastTrain provider/base errors and zero/nonzero useful candidates."""
    results = {}
    for case in ('base_wrong', 'provider_wrong', 'useful_blocks_allocation'):
        with dut.session() as session:
            initialize(session, top=True)
            for _ in range(5): session.step(lookup())
            state = session.last[1]
            if case == 'useful_blocks_allocation':
                # A correct table-1 provider that corrects the ABTB base
                # raises that candidate's real useful register above zero.
                useful_update = train_event(state, hit=True, provider=1)
                useful_update['io_fastTrain_bits_utageMeta_abtbResult_0_predTaken'] = 1
                for _ in range(6): session.step(useful_update)
                useful_paths = [p for p in dut.utage_paths if p.startswith('MicroTageTable_1.wbuffer.usefulEntries_')]
                assert any(read(session.last[1], p) for p in useful_paths)
            event = train_event(state, hit=case != 'base_wrong', provider=0)
            samples = [session.step(event)[1] for _ in range(8)]
            allocations = [[read(s, f'MicroTageTable{"_1" if i else ""}.io_train_t1_alloc_valid') for s in samples] for i in range(2)]
            if case == 'base_wrong':
                assert any(allocations[0]), 'ABTB error did not allocate table0'
            elif case == 'provider_wrong':
                assert any(allocations[1]), 'provider error did not allocate higher table1'
            else:
                assert not any(allocations[0] + allocations[1]), 'nonzero useful candidate overwritten'
                assert read(samples[-1], 'lowTickCounter') > 0
            results[case] = {'table_allocations': [sum(v) for v in allocations],
                             'tick': read(samples[-1], 'lowTickCounter')}
    save_evidence('MicroTage_allocation_matrix', {'status': 'PASS', 'cases': results})


def check_external_input_source(text):
    """Supplement simulation with whole-bundle and complete-consumer checks."""
    code = re.sub(r'//[^\n]*|/\*[\s\S]*?\*/', '', text)
    code = re.sub(r'\s+', '', code)
    for name in ('abtbPrediction', 'abtbPosVec'):
        declaration = (f'privateval{name}=if(HasBpuFlush)'
                       f'Mux(bpuFlushing,0.U.asTypeOf(io.{name}),io.{name})elseio.{name}')
        assert declaration in code, f'{name}: missing receiver-local whole-bundle isolation'
        remainder = code.replace(declaration, '', 1)
        assert f'io.{name}' not in remainder, f'{name}: raw input bypasses isolation alias'
    consumers = (
        'a1_predEntries(j).cfiPosition===abtbPosVec(i)',
        'RegEnable(abtbPosVec,a1_fire)',
        'abtbPrediction(i).valid&&abtbPrediction(i).bits.attribute.isConditional',
        ':=abtbPrediction(i).bits.taken',
        'a2_abtbHitVec(i)&&abtbPrediction(i).valid',
        ':=abtbPrediction(i).bits.isStrongBias',
        'privatevala1_fire=a0_fire',
        'privatevaloverrideValid=io.overrideValid',
        'privatevalredirectValid=io.redirectValid',
    )
    for expression in consumers:
        assert expression in code, f'missing unchanged consumer/control: {expression}'


def assert_external_sample(sample, *, after_edge):
    """Current external fields isolate at T; old position may survive before T."""
    fields = [name for name in sample if re.fullmatch(
        r'io_meta_bits_abtbResult_\d+_(?:valid|baseTaken|hit|baseIsStrongBias)', name)]
    required = {f'io_meta_bits_abtbResult_{lane}_{field}'
                for lane in range(4) for field in ('valid', 'baseTaken', 'hit')}
    assert required <= set(fields), 'missing four-lane aBTB metadata observations'
    leaks = {name: sample[name] for name in fields if sample[name]}
    assert not leaks, f'external aBTB prediction leaked during bpuFlushing: {leaks}'
    if after_edge:
        positions = [name for name in sample if re.fullmatch(
            r'io_meta_bits_abtbResult_\d+_cfiPosition', name)]
        assert len(positions) == 4
        leaks = {name: sample[name] for name in positions if sample[name]}
        assert not leaks, f'external aBTB position leaked after flush edge: {leaks}'


def _external_event(dut, tick, *, active=True):
    event = lookup(0x12340) | {'io_overrideStartPc_addr': 0x56780}
    if 'io_enable' in dut.inputs:
        event['io_enable'] = 1
    # Also vary any additional payload fields retained by another configuration.
    for name, width in dut.inputs.items():
        if name.startswith(('io_abtbPrediction_', 'io_abtbPosVec_')):
            event[name] = (tick * 13 + len(name)) & ((1 << width) - 1)
    for lane in range(4):
        event[f'io_abtbPrediction_{lane}_valid'] = int(active)
        event[f'io_abtbPrediction_{lane}_bits_attribute_branchType'] = 1
        event[f'io_abtbPrediction_{lane}_bits_taken'] = (tick + lane) % 2
        event[f'io_abtbPosVec_{lane}'] = 1 + (tick + lane * 7) % 31
    return event


def check_external_input_isolation(dut, source_mode):
    """Port-contract test; source mask propagation requires separate BPU testing."""
    assert source_mode in ('participating', 'retained')
    checked = 0
    for advance in (0, 1):
        for override in (0, 1):
            with dut.session() as session:
                initialize(session, top=True)
                for tick in range(5):
                    session.step(_external_event(dut, tick))
                seeded = session.last[1]
                assert all(seeded[f'io_meta_bits_abtbResult_{i}_valid'] for i in range(4))
                assert all(seeded[f'io_meta_bits_abtbResult_{i}_cfiPosition'] for i in range(4))
                event = _external_event(dut, 5) | {
                    'io_contextFlush': 1, 'io_bpuFlushing': 1,
                    'io_stageCtrl_s0_fire': advance, 'io_stageCtrl_s1_fire': advance,
                    'io_overrideValid': override}
                before, after = session.step(event)
                assert_external_sample(before, after_edge=False)
                assert_external_sample(after, after_edge=True)
                assert before['io_resetDone'] == 0
                for offset in range(1, 146):
                    event = _external_event(dut, offset + 5,
                        active=source_mode == 'retained' or offset < 4) | {
                        'io_bpuFlushing': 1, 'io_overrideValid': override,
                        'io_stageCtrl_s0_fire': advance, 'io_stageCtrl_s1_fire': advance}
                    before, after = session.step(event)
                    assert_external_sample(before, after_edge=True)
                    assert_external_sample(after, after_edge=True)
                    assert before['io_resetDone'] == int(offset >= 129)
                    # a2 keeps the original advance/override selection even
                    # though the external prediction data is isolated.
                    for table in range(2):
                        target = f'a2_readIndex_{table}'
                        source = (f'a3_readIndex_{table}' if override else f'a1_readIndex_{table}')
                        assert read(after, target) == read(before, source if advance else target)
                    checked += 1
                # Source becomes active on release. Check immediate prediction
                # fields and the original position register enable separately.
                for tick in range(8):
                    event = _external_event(dut, tick + 200) | {
                        'io_stageCtrl_s0_fire': tick % 2,
                        'io_stageCtrl_s1_fire': (tick + 1) % 2,
                        'io_overrideValid': tick % 2}
                    before, after = session.step(event)
                    for lane in range(4):
                        prefix = f'io_meta_bits_abtbResult_{lane}_'
                        assert before[prefix + 'valid'] == after[prefix + 'valid'] == 1
                        assert before[prefix + 'baseTaken'] == event[f'io_abtbPrediction_{lane}_bits_taken']
                        expected = (event[f'io_abtbPosVec_{lane}'] if tick % 2 else before[prefix + 'cfiPosition'])
                        assert after[prefix + 'cfiPosition'] == expected
    evidence = {'status': 'PASS', 'source_mode': source_mode,
                'scope': 'MicroTage input-port contract; no upstream mask integration claim',
                'control_combinations': 4, 'window_cycles': checked,
                'release_cycles_per_combination': 8,
                'rtl_module_sha256': hashlib.sha256((dut.build_root / 'rtl/MicroTage.sv').read_bytes()).hexdigest()}
    save_evidence('MicroTage_external_' + source_mode, evidence)
    return evidence


def check_disabled_structure():
    from .bpu_config_contracts import check_disabled_structure as check_generic, require_build, reachable_rtl
    check_generic('MicroTage')
    root = require_build('TB_BPU_DISABLED_BUILD_ROOT')
    paths = []
    for path, text in reachable_rtl('MicroTage', root):
        code = re.sub(r'//[^\n]*|/\*[\s\S]*?\*/', '', text)
        assert not re.search(r'\b(?:io_resetDone|\w*(?:contextFlush|bpuFlushing|extra_reset)\w*)\b', code), f'refresh-only port retained: {path}'
        paths.append(str(path))
    save_evidence('MicroTage_disabled_structure', {'status': 'PASS', 'build_root': str(root),
        'reachable_files': paths,
        'limit': 'Structural port audit; internal logic removal and baseline behavior also require equivalence acceptance.'})
