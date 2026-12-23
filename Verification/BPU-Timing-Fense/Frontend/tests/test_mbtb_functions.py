"""Current 8b59bf5 mbtb.md contracts and module RTL scenarios.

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

MODULE = 'mbtb'

f = 'bpu/mbtb/MainBtb.scala'
a = 'bpu/mbtb/MainBtbAlignBank.scala'
b = 'bpu/mbtb/MainBtbInternalBank.scala'
v = 'bpu/mbtb/VictimBtb.scala'
vr = 'bpu/mbtb/VictimBtbReplacer.scala'
r = 'bpu/mbtb/MainBtbReplacer.scala'
w = write_buffer_rules()
scan = R(b, '(entrySrams :+ counterSram).foreach(_.extra_reset.get := contextFlush)')
entry_gate = R(b, 'bufWrite.valid := RegNext(valid && !contextFlush, false.B)')
counter_gate = R(b, 'counterWriteBuffer.io.enq.valid := writeCounter.req.valid && !contextFlush')
snapshot = F(b, 'snapshotState.foreach(_ := SnapshotState.Idle)')
predict = F(a, 's1_internalBankMask := 0.U', 's1_posHigherBits := 0.U', 's2_rawHitMask :=', 's2_rawCounters :=', 's2_predictions :=')
vclear = F(v, 'entries.foreach(_ := 0.U.asTypeOf(new VictimBtbEntry))')
vreplace = F(vr, 'replacer.access(flushTouches)', condition='io.contextFlush.get')
vstage = F(v, 's2_selectOH :=', 's2_selectEntry :=', 's2_prediction :=')
CASES = {
    'MBTB8-01': (scan,),
    'MBTB8-02': (scan, R(f, 'io.resetDone.get := io.sramResetDone && !contextFlush')),
    'MBTB8-03': (scan, snapshot, vclear, R(a, 'victimBtb.io.contextFlush.get := io.contextFlush.get')),
    'MBTB8-04': w['clear'] + (R(b, 'entryWriteBuffer.io.contextFlush.get := contextFlush'),),
    'MBTB8-05': (entry_gate,) + w['clear'],
    'MBTB8-06': (entry_gate,),
    'MBTB8-07': (entry_gate, R(b, 'val flushValid = flush.req.valid && flush.req.bits.wayMask(i) && !conflict')),
    'MBTB8-08': (R(b, 'hasFlush = HasBpuFlush', 'counterWriteBuffer.io.flush.get := contextFlush'),),
    'MBTB8-09': (counter_gate, scan),
    'MBTB8-10': (snapshot, R(b, 'ReadSram', 'SendVbtb', 'WriteSram')),
    'MBTB8-11': (snapshot, vclear, R(a, 'snapshotArbiter.io.out.ready := true.B')),
    'MBTB8-12': (snapshot, R(b, 'snapshotResp(i).incoming', 'pendingReady')),
    'MBTB8-13': (predict,),
    'MBTB8-14': (R(a, 'ValidHold', '!io.enable'), K(a, 's1_startPc :=', 's2_startPc :=')),
    'MBTB8-15': (K(a, 't1_victimMask :='), R(f, 'RegEnable')),
    'MBTB8-16': replacer_rules() + (R(r, 'stateBank.io.predictWrite.valid := false.B'),),
    'MBTB8-17': (R(a, 't1_entryNeedWrite || t1_actualTakenMask.reduce(_ || _)'),),
    'MBTB8-18': (R(f, 'b.io.s3_vbtbTaken := io.s3_takenMask(i * (NumWay + 1) + NumWay)'), R(v, 'io.stageCtrl.s3_fire && io.s3_vbtbTaken && s3_selectOH.orR')),
    'MBTB8-19': (snapshot, entry_gate, counter_gate, R(f, 'io.enable')),
    'MBTB8-20': (R(b, 'SnapshotState', 'counterWriteBuffer'), R(a, 'TakenCounter.WeakPositive')),
    'MBTB8-21': w['clear'] + (snapshot, vclear),
    'MBTB8-22': (scan, snapshot, vclear, vreplace),
    'VBTB8-01': (vclear,),
    'VBTB8-02': (vclear, R(v, 'when(snapshotWriteEvicted && snapshotEntryWayMask(w))')),
    'VBTB8-03': (vclear, R(v, 'when(trainEntry.req.valid)', 'counterWayMask', 'entryWayMask')),
    'VBTB8-04': (vclear, R(v, 's2_mainBtbDuplicateMask', 'BranchAttribute.None')),
    'VBTB8-05': (vstage,),
    'VBTB8-06': (K(v, 's2_hitMask :=', 's2_positions :=', 's3_selectOH :='), R(v, 'io.s3_vbtbTaken && s3_selectOH.orR')),
    'VBTB8-07': (vreplace, R(vr, '(0 until NumVictimBtbWays).map', 'v.bits := i.U')),
    'VBTB8-08': (vreplace, R(vr, 'replacer.access(Seq(io.predTouch, io.trainTouch))')),
    'VBTB8-09': (snapshot, entry_gate, R(v, 'io.s3_vbtbTaken'), A(v, 'bpuFlushing')),
    'VBTB8-10': (R(vr, 'PriorityEncoderOH(invalidMask)', 'UIntToOH(replacer.way)'), R(v, 's1_prediction.valid := s1_selectOH.orR')),
    'VBTB8-11': (vclear, vstage, vreplace),
    'VBTB8-12': (R(v, 'io.stageCtrl.s1_fire && io.enable', 'io.s3_vbtbTaken'), vclear),
    'MBTB8-23': w['clear'],
    'MBTB8-24': w['clear'],
    'MBTB8-25': w['clear'] + (scan,),
    'MBTB8-26': w['payload'],
    'MBTB8-27': w['clear'] + (R('bpu/WriteBuffer.scala', 'shadowValid'),),
    'MBTB8-28': (R(b, 'numPorts', 'wayMask'),),
    'MBTB8-29': w['payload'] + (R('bpu/WriteBuffer.scala', 'plru'),),
    'MBTB8-30': (entry_gate, counter_gate, snapshot),
    'MBTB8-31': w['clear'] + w['optional'],
    'MBTB8-32': replacer_rules(),
    'MBTB8-33': replacer_rules(),
    'MBTB8-34': (R('bpu/replacer/ReplacerState.scala', 'io.read.foreach(port => port.state := states(port.setIdx))'),),
    'MBTB8-35': (R(r, 'stateBank.io.predictWrite.valid := false.B', 'stateBank.io.trainWrite.valid := io.train.t1_touch.valid'),),
    'MBTB8-36': (vreplace,),
    'MBTB8-37': (R(v, 'io.s3_vbtbTaken'), R(a, 't1_actualTakenMask', 'io.enable')),
    'MBTB8-38': w['payload'],
    'MBTB8-39': replacer_rules() + (vreplace, R(r, 'hasContextFlush = HasBpuFlush')),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark, zero, nonzero, done_trace, restored, group


@pytest.fixture(scope='module')
def vbtb_dut(tmp_path_factory):
    return make_dut('VictimBtb', tmp_path_factory, (r'entries_.*', r's2_selectOH', r's2_selectEntry_.*', r's2_prediction_.*'), registers_only=True)


def _snapshot(index):
    return {'io_snapshot_req_valid': 1, 'io_snapshot_req_bits_setIdx': index + 3,
            'io_snapshot_req_bits_internalBankIdx': 1 + index % 3,
            'io_snapshot_req_bits_evicted_tag': index + 1,
            'io_snapshot_req_bits_evicted_position': 1,
            'io_snapshot_req_bits_evicted_targetLowerBits': 0x150 + index,
            'io_snapshot_req_bits_evicted_targetCarry_value': 1,
            'io_snapshot_req_bits_evicted_attribute_branchType': 2,
            'io_snapshot_req_bits_evicted_attribute_rasAction': 2}


@RTL
@pytest.mark.parametrize('with_snapshot,with_train', [(0, 0), (1, 0), (0, 1), (1, 1)])
def test_rtl_victim_entries_clear_over_all_writes(vbtb_dut, request, with_snapshot, with_train):
    mark(request, ['VBTB8-01', 'VBTB8-02', 'VBTB8-03', 'VBTB8-05', 'VBTB8-09', 'VBTB8-11'])
    cycles = [{'reset': 1}] + [_snapshot(i) for i in range(16)]
    first = _snapshot(0)
    # Reconstruct the matching byte PC from the frozen generated index widths.
    set_bits = vbtb_dut.inputs['io_snapshot_req_bits_setIdx']
    bank_bits = vbtb_dut.inputs['io_snapshot_req_bits_internalBankIdx']
    align_bank_bits = vbtb_dut.inputs['io_read_req_posHigherBits']
    align_bits = vbtb_dut.inputs['io_snapshot_req_bits_evicted_position'] + 1
    index = ((1 << set_bits) | first['io_snapshot_req_bits_setIdx'])
    index = (index << bank_bits) | first['io_snapshot_req_bits_internalBankIdx']
    pc = index << (align_bits + align_bank_bits)
    cycles += [{'io_enable': 1, 'io_stageCtrl_s1_fire': 1,
                'io_read_req_startPc_addr': pc >> 1, 'io_read_req_posHigherBits': 1}]
    trigger = len(cycles)
    pulse = {'io_contextFlush': 1, 'io_enable': 0}
    if with_snapshot:
        pulse |= _snapshot(17)
    if with_train:
        pulse |= {'io_trainEntry_req_valid': 1, 'io_trainEntry_req_bits_entryWayMask': 1,
                  'io_trainEntry_req_bits_counterWayMask': 1,
                  'io_trainEntry_req_bits_entry_attribute_branchType': 1,
                  'io_trainEntry_req_bits_entry_tag': 0x37,
                  'io_trainEntry_req_bits_counters_0_value': 3}
    cycles += [pulse] + [{}] * 16 + [_snapshot(0), {'io_contextFlush': 1}]
    samples = vbtb_dut.run(cycles)
    restored(*samples[trigger], r'observe_entries_.*|observe_s2_(?:selectOH|selectEntry_.*|prediction_.*)')
    for _, after in samples[trigger:trigger + 17]:
        zero(after, r'observe_entries_.*')
        zero(after, r'observe_s2_(?:selectOH|selectEntry_.*|prediction_.*)')
    nonzero(samples[-2][1], r'observe_entries_.*')
    zero(samples[-1][1], r'observe_entries_.*')


@RTL
def test_rtl_mbtb_done_timing_smoke(tmp_path_factory, request):
    request.node.user_properties.append(('coverage_kind', 'rtl_smoke'))
    done_trace(make_dut('MainBtb', tmp_path_factory), latency=257)

from bpu8.scenarios import owned_buffers, buffer_roundtrip


@pytest.fixture(scope='module')
def internal_buffers(tmp_path_factory):
    return owned_buffers('MainBtb', tmp_path_factory)


@RTL
@pytest.mark.parametrize('pending,write,drain', [(1, False, False), (4, True, False), (4, False, True), (4, True, True), (0, False, False)])
def test_rtl_internal_buffer_flags_and_same_payload_relearn(internal_buffers, request, pending, write, drain):
    from bpu8.runtime import mark
    mark(request, ['MBTB8-04', 'MBTB8-23', 'MBTB8-24', 'MBTB8-25', 'MBTB8-26', 'MBTB8-27', 'MBTB8-28', 'MBTB8-29', 'MBTB8-31'])
    for dut in internal_buffers:
        buffer_roundtrip(dut, pending=pending, concurrent_write=write, concurrent_drain=drain)


from bpu8.scenarios import specializations


@pytest.fixture(scope='module')
def mbtb_storage_banks(tmp_path_factory):
    return [make_dut(kind, tmp_path_factory, (r'snapshotState_\d+',), memories=True)
            for kind in specializations('MainBtb', 'MainBtbInternalBank')]


@RTL
def test_rtl_mbtb_every_storage_row_way_noninitial_then_flush(mbtb_storage_banks, request):
    mark(request, ['MBTB8-01', 'MBTB8-02', 'MBTB8-04', 'MBTB8-22'])
    for dut in mbtb_storage_banks:
        rows = 1 << dut.inputs['io_writeEntry_req_bits_setIdx']
        ways = dut.inputs['io_writeEntry_req_bits_wayMask']
        base = {'io_snapshot_resp_ready': 1}
        with dut.session() as sim:
            sim.step({'reset': 1})
            for _ in range(rows + 2):
                sim.step(base)
            for row in range(rows):
                event = base | {'io_writeEntry_req_valid': 1, 'io_writeEntry_req_bits_hit': 0,
                                'io_writeEntry_req_bits_setIdx': row, 'io_writeEntry_req_bits_wayMask': (1 << ways) - 1,
                                'io_writeEntry_req_bits_entry_tag': row + 1,
                                'io_writeEntry_req_bits_entry_position': 1,
                                'io_writeEntry_req_bits_entry_attribute_branchType': 2,
                                'io_writeEntry_req_bits_entry_attribute_rasAction': 2,
                                'io_writeEntry_req_bits_entry_targetLowerBits': row + 0x100,
                                'io_writeEntry_req_bits_entry_targetCarry_value': 1,
                                'io_writeCounter_req_valid': 1, 'io_writeCounter_req_bits_setIdx': row,
                                'io_writeCounter_req_bits_wayMask': (1 << ways) - 1}
                event |= {f'io_writeCounter_req_bits_counters_{way}_value': 2 for way in range(ways)}
                sim.step(event)
                for _ in range(ways + 5):
                    sim.step(base)
            for row in range(rows):
                _, sample = sim.step(base | {'io_read_req_valid': 1, 'io_read_req_bits_setIdx': row})
                for way in range(ways):
                    assert sample[f'io_read_resp_entries_{way}_tag'] == row + 1
                    assert sample[f'io_read_resp_entries_{way}_targetLowerBits'] == row + 0x100
                    assert sample[f'io_read_resp_counters_{way}_value'] == 2
                    assert sample[f'io_read_resp_entries_{way}_attribute_rasAction'] == 2
            memory = group(sim.last[1], r'observe_memory_\d+')
            assert all(value == (1 << dut.outputs[name]) - 1 for name, value in memory.items())
            pending = {name: value for name, value in event.items() if name.startswith('io_writeEntry_')}
            sim.step(pending | {'io_writeEntry_req_bits_setIdx': 0})
            for _ in range(3):
                sim.step()  # Hold snapshot.ready low with every way pending.
            before, after = sim.step(base | {'io_contextFlush': 1})
            restored(before, after, r'observe_snapshotState_\d+')
            for _ in range(rows + 1):
                sim.step(base)
            restored(before, sim.last[1], r'observe_memory_\d+')
            assert sim.last[1]['io_sramResetDone'] == 1
            for row in range(rows):
                sim.step(base | {'io_read_req_valid': 1, 'io_read_req_bits_setIdx': row})
                zero(sim.last[1], r'io_read_resp_(?:entries|counters)_.*')
