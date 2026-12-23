"""Current 8b59bf5 utage.md contracts and module RTL scenarios.

Source contracts guard the implementation subset of each checklist item.
A passing source contract is not evidence of dynamic functional coverage.
No FENCE instructions are executed.  See bpu8.runtime for RTL provenance.
"""
from __future__ import annotations

import pytest
from bpu8.contracts import (
    rule as R, flush as F, absent as A, retained as K, external as X,
    assert_mapping, check_case, write_buffer_rules, replacer_rules,
)

MODULE = 'utage'

f = 'bpu/utage/MicroTage.scala'
b = 'bpu/utage/BypassShadowBuffer.scala'
t = 'bpu/utage/MicroTageTable.scala'
clear = F(b, 'entries := 0.U.asTypeOf(entries)', 'statusEntries := 0.U.asTypeOf(statusEntries)', 'enqPtr :=', 'deqPtr :=', 'usefulEntries :=')
predict = F(f, 'a1_readIndex :=', 'a2_readIndex :=', 'a2_predRead :=', 'a2_foldedPathHist :=', 'a2_fromAbtbPos :=', 'a2_abtbUseTableIDVec :=', 'a2_abtbTakenVec :=')
tick = F(f, 'lowTickCounter := 0.U', 'highTickCounter := 0.U')
CASES = {
    'UTAGE8-01': (R(t, 'extraReset = HasBpuFlush', 'extra_reset.get'),),
    'UTAGE8-02': (R(f, 'io.resetDone.get := io.sramResetDone && !contextFlush'), R(t, 'io.sramResetDone')),
    'UTAGE8-03': (clear,),
    'UTAGE8-04': (K(b, 'priorityMask :=', 'forceWrite :='), R(b, 'statusEntries')),
    'UTAGE8-05': (R(t, 'tryWrite', 'writeSuccess'), clear),
    'UTAGE8-06': (predict,),
    'UTAGE8-07': (R(f, 'when(redirectValid)', 'a2_abtbHitVec := 0.U.asTypeOf(Vec(NumAheadBtbPredictionEntries, Bool()))'), K(f, 'a2_abtbHitVec :=')),
    'UTAGE8-08': (R(f, 'io.bpuS2Override', 'io.bpuS3Override', 'a3_'), K(f, 'a3_', 'a2_posHitVec :=')),
    'UTAGE8-09': (R(f, 'req.valid := true.B', 'io.enable'),),
    'UTAGE8-10': (R(f, 'io.fromAheadBtb.fastPositions', 'io.fromAheadBtb.result', 'abtbResult'), A(f, 'Mux(bpuFlushing')),
    'UTAGE8-11': (R(f, 't0_fire', 'io.enable', 'RegNext(io.fastTrain.get'),),
    'UTAGE8-12': (clear, tick, R(f, 't1_fire')),
    'UTAGE8-13': (tick,),
    'UTAGE8-14': (tick, clear, R(t, 'usefulReset')),
    'UTAGE8-15': (K(f, 't1_'), K(b, 't1_'), R(f, 't1_fire')),
    'UTAGE8-16': (R(f, 't0_abtbResult(i).valid', 't1_fire'),),
    'UTAGE8-17': (clear, predict, R(f, 'io.enable', 'req.valid := true.B')),
    'UTAGE8-18': (clear, tick, R(f, 't0_abtbResult(i).valid')),
    'UTAGE8-19': (R(t, 'shouldReset = true'), clear),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, done_trace


@RTL
def test_rtl_reset_and_refresh_done(tmp_path_factory, request):
    # Timing smoke has no nonzero full-table precondition and does not close
    # the checklist's storage/restore requirements.
    request.node.user_properties.append(('coverage_kind', 'rtl_smoke'))
    dut = make_dut('MicroTage', tmp_path_factory)
    done_trace(dut, latency=129)

from bpu8.scenarios import specializations
from bpu8.runtime import mark, zero, nonzero, group, restored


@pytest.fixture(scope='module')
def shadow_buffers(tmp_path_factory):
    return [make_dut(kind, tmp_path_factory, (
        r'entries_.*', r'statusEntries_.*', r'(?:enqPtr|deqPtr)_(?:flag|value)', r'usefulEntries_.*'),
        registers_only=True) for kind in specializations('MicroTage', 'BypassShadowBuffer')]


@RTL
@pytest.mark.parametrize('concurrent_alloc,write_success', [(False, False), (True, False), (True, True)])
def test_rtl_shadow_buffer_full_clear_and_relearn(shadow_buffers, request, concurrent_alloc, write_success):
    mark(request, ['UTAGE8-03', 'UTAGE8-04', 'UTAGE8-05', 'UTAGE8-12', 'UTAGE8-14', 'UTAGE8-18'])
    for dut in shadow_buffers:
        read = {'io_train_t0_trainIndex_bits': 0}
        # This buffer reads the index unconditionally; only some elaborations
        # retain the otherwise unused Valid.valid leaf.
        if 'io_train_t0_trainIndex_valid' in dut.inputs:
            read['io_train_t0_trainIndex_valid'] = 1
        alloc = {'io_train_t1_alloc_valid': 1, 'io_train_t1_alloc_bits_taken': 1,
                 'io_train_t1_alloc_bits_cfiPosition': 3, 'io_train_t1_tag': 9}
        cycles = [{'reset': 1}]
        for index in range(8):
            cycles += [read | {'io_train_t0_trainIndex_bits': index + 1}, alloc | {'io_train_t1_tag': index + 9}]
        cycles += [read]
        trigger = len(cycles)
        pulse = {'io_contextFlush': 1, 'io_usefulReset': 1, 'io_writeSuccess': int(write_success)}
        if concurrent_alloc:
            pulse |= alloc
        cycles += [pulse] + [{}] * 8 + [read, alloc, {}, {'io_contextFlush': 1}]
        samples = dut.run(cycles)
        fields = r'observe_(?:entries_.*|statusEntries_.*|(?:enqPtr|deqPtr)_(?:flag|value)|usefulEntries_.*)'
        restored(*samples[trigger], r'observe_entries_.*|observe_statusEntries_.*|observe_enqPtr_flag')
        nonzero(samples[trigger][0], r'observe_usefulEntries_.*')
        for _, after in samples[trigger:trigger + 9]:
            zero(after, fields)
            assert after['io_resp_hit'] == after['io_tryWrite_valid'] == 0
        nonzero(samples[-2][1], r'observe_entries_.*')
        zero(samples[-1][1], fields)


@RTL
def test_rtl_shadow_all_useful_counters_and_pointer_fields_restore(shadow_buffers, request):
    mark(request, ['UTAGE8-03', 'UTAGE8-05', 'UTAGE8-14', 'UTAGE8-18'])
    for dut in shadow_buffers:
        useful = r'observe_usefulEntries_.*'
        count = len(group({name: 0 for name in dut.outputs}, useful))
        with dut.session() as sim:
            sim.step({'reset': 1})
            def step(event=None):
                # Acknowledge only an actual old tryWrite, as a normal table does.
                ack = int(sim.last[1]['io_tryWrite_valid'])
                return sim.step({'io_writeSuccess': ack} | (event or {}))
            for index in [*range(count), *range(1, 10)]:
                read = {'io_train_t0_trainIndex_bits': index}
                if 'io_train_t0_trainIndex_valid' in dut.inputs:
                    read['io_train_t0_trainIndex_valid'] = 1
                step(read)
                step({'io_train_t1_alloc_valid': 1, 'io_train_t1_alloc_bits_taken': 1,
                      'io_train_t1_alloc_bits_cfiPosition': 3, 'io_train_t1_tag': 9})
            for _ in range(10):
                step()
            before, after = sim.step({'io_contextFlush': 1})
            # The last eight cache entries use nonzero indices. Full useful
            # storage was trained through normal ports, rather than deposited.
            restored(before, after, useful)
            restored(before, after, r'observe_entries_.*|observe_statusEntries_\d+_valid')
            restored(before, after, r'observe_(?:enqPtr|deqPtr)_(?:flag|value)')
            zero(after, r'observe_statusEntries_.*')


@pytest.fixture(scope='module')
def utage_storage_tables(tmp_path_factory):
    return [make_dut(kind, tmp_path_factory, memories=True)
            for kind in specializations('MicroTage', 'MicroTageTable')]


@RTL
def test_rtl_utage_every_storage_row_noninitial_then_flush(utage_storage_tables, request):
    mark(request, ['UTAGE8-01', 'UTAGE8-02', 'UTAGE8-03', 'UTAGE8-05', 'UTAGE8-19'])
    for dut in utage_storage_tables:
        count = 1 << dut.inputs['io_req_bits_readIndex']
        tag_max = (1 << dut.inputs['io_train_t1_tag']) - 1
        def read_index(index):
            return {'io_req_bits_readIndex': index}
        def allocate(index):
            event = {'io_train_t0_trainIndex_bits': index}
            if 'io_train_t0_trainIndex_valid' in dut.inputs:
                event['io_train_t0_trainIndex_valid'] = 1
            return event
        with dut.session() as sim:
            sim.step({'reset': 1})
            for _ in range(count // 4 + 2):
                sim.step()
            assert sim.last[1]['io_sramResetDone'] == 1
            for index in range(count):
                # The table reads one bank even when req.valid is absent.
                # Keep prediction on another bank so write-back can progress.
                other = read_index(index ^ 1)
                sim.step(other | allocate(index))
                sim.step(other | {'io_train_t1_alloc_valid': 1,
                                  'io_train_t1_alloc_bits_taken': 1,
                                  'io_train_t1_alloc_bits_cfiPosition': 3,
                                  'io_train_t1_tag': 1 + index % tag_max})
                for _ in range(2):
                    sim.step(other)
            for index in range(count):
                _, sample = sim.step(read_index(index))
                assert sample['io_resps_readEntry_valid'] == 1
                assert sample['io_resps_readEntry_tag'] == 1 + index % tag_max
                assert sample['io_resps_readEntry_cfiPosition'] == 3
                assert sample['io_resps_readEntry_takenCtr_value'] == 4
            memory = group(sim.last[1], r'observe_memory_\d+')
            assert len(memory) == 4
            assert all(value == (1 << dut.outputs[name]) - 1 for name, value in memory.items())
            before, after = sim.step({'io_contextFlush': 1})
            zero(after, r'observe_buffer_.*')
            assert after['io_sramResetDone'] == 0
            for _ in range(count // 4 + 2):
                sim.step()
            restored(before, sim.last[1], r'observe_memory_\d+')
            assert sim.last[1]['io_sramResetDone'] == 1
            for index in range(count):
                sim.step(read_index(index))
                zero(sim.last[1], r'io_resps_readEntry_.*')
