"""Current 8b59bf5 sc.md contracts and module RTL scenarios.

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

MODULE = 'sc'

f = 'bpu/sc/Sc.scala'
t = 'bpu/sc/ScTable.scala'
w = write_buffer_rules()
scan = R(t, 'sram.foreach(_.extra_reset.get := io.contextFlush.get)')
clear = F(f, 's2_biasPercsum :=', 's2_bwPercsum :=', 's2_imliPercsum :=', 's2_pathPercsum :=', 's2_globalPercsum :=')
meta = F(f, 's3_scPred :=', 's3_tagePredValid :=', 's3_useScPred :=', 's3_sumAboveThres :=')
threshold = F(f, 'scThreshold := VecInit.tabulate(NumWays)(_ => ThresholdCounter.Init)')
cut = F(f, 't2_writeValid := false.B')
hold = R(t, 'val flushed = RegNext(contextFlush, init = false.B)', 'Mux(flushed, 0.U.asTypeOf(predictReadData), predictReadData)', 'predictRespValid || flushed')
CASES = {
    'SC8-01': (scan,),
    'SC8-02': (R(f, 'io.resetDone.get := io.sramResetDone && !contextFlush'), scan),
    'SC8-03': w['clear'] + (R(t, 'writeBuffer.foreach(_.io.contextFlush.get := io.contextFlush.get)'),),
    'SC8-04': w['clear'] + (scan, R(t, 'io.update')),
    'SC8-05': (cut, threshold),
    'SC8-06': (threshold, R('bpu/sc/Parameters.scala', 'ThresholdInit: Int = 1130')),
    'SC8-07': (clear, R(f, 's2_biasPercsum = RegEnable', 's2_bwPercsum = RegEnable', 's2_imliPercsum = RegEnable', 's2_pathPercsum = RegEnable', 's2_globalPercsum = RegEnable')),
    'SC8-08': (meta,),
    'SC8-09': (hold,),
    'SC8-10': (hold, clear, meta),
    'SC8-11': (K(f, 's1_startPc :=', 's2_startPc :=', 's1_pathIdx :='), R(t, 'predictReadBankMaskNext = RegEnable')),
    'SC8-12': (R(f, 'io.enable', 'io.trainReady', 't0_fire'),),
    'SC8-13': (R(f, 'io.scUsed', 'io.enable', 'providerTakenCtrs'), A(f, 'Mux(bpuFlushing')),
    'SC8-14': (R(f, 'tagePredValid', 't0_writeValidVec'), meta),
    'SC8-15': (meta, clear, hold),
    'SC8-16': (R(f, 'io.enable'), K(f, 's1_startPc :=')),
    'SC8-17': (scan, cut, threshold, R(f, 'io.enable')),
    'SC8-18': (R(f, 's2_useScPred', 'scThreshold', 's2_biasPercsum'),),
    'SC8-19': (R(f, 't0_writeValidVec', 'scThreshold', 'commonHR'),),
    'SC8-20': (clear, meta, threshold, cut, scan),
    'SC8-21': w['clear'],
    'SC8-22': w['clear'],
    'SC8-23': w['clear'] + (scan,),
    'SC8-24': w['payload'],
    'SC8-25': w['clear'] + (R('bpu/WriteBuffer.scala', 'shadowValid'),),
    'SC8-26': w['payload'],
    'SC8-27': (cut, R(f, 'io.enable'), A(t, 'bpuFlushing')),
    'SC8-28': w['clear'] + w['optional'],
    'SC8-29': w['payload'],
    'SC8-30': w['payload'] + w['optional'],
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
    dut = make_dut('Sc', tmp_path_factory)
    done_trace(dut, latency=129)

from bpu8.scenarios import owned_buffers, buffer_roundtrip


@pytest.fixture(scope='module')
def internal_buffers(tmp_path_factory):
    return owned_buffers('Sc', tmp_path_factory)


@RTL
@pytest.mark.parametrize('pending,write,drain', [(1, False, False), (4, True, False), (4, False, True), (4, True, True), (0, False, False)])
def test_rtl_internal_buffer_flags_and_same_payload_relearn(internal_buffers, request, pending, write, drain):
    from bpu8.runtime import mark
    mark(request, ['SC8-03', 'SC8-21', 'SC8-22', 'SC8-23', 'SC8-24', 'SC8-25', 'SC8-26', 'SC8-28', 'SC8-29'])
    for dut in internal_buffers:
        buffer_roundtrip(dut, pending=pending, concurrent_write=write, concurrent_drain=drain)

from bpu8.runtime import group, mark, restored


@pytest.fixture(scope='module')
def sc_threshold_dut(tmp_path_factory):
    return make_dut('Sc', tmp_path_factory, (r'scThreshold_\d+_value', r't2_writeValid'))


@RTL
def test_rtl_sc_threshold_reset_over_pending_training(sc_threshold_dut, request):
    mark(request, ['SC8-05', 'SC8-06', 'SC8-12', 'SC8-14', 'SC8-17'])
    train = {'io_enable': 1, 'io_stageCtrl_t0_fire': 1,
             'io_train_startPcVec_dup_0_0_addr': 0x1000,
             'io_train_branches_0_valid': 1, 'io_train_branches_0_bits_taken': 1,
             'io_train_branches_0_bits_attribute_branchType': 1,
             'io_train_meta_mbtb_entries_0_0_rawHit': 1,
             'io_train_meta_sc_tagePredValid_0': 1,
             'io_train_meta_commonHR_valid': 1}
    cycles = [{'reset': 1}] + [{}] * 600
    ways = len([name for name in sc_threshold_dut.outputs if name.startswith('observe_scThreshold_')])
    assert ways == 8
    for way in range(ways):
        # Positions 0..7 hash to distinct SC ways; retain a matching MBTB
        # prediction meta entry so this is accepted training for each way.
        lane = train | {'io_train_branches_0_bits_cfiPosition': way,
                        'io_train_meta_mbtb_entries_0_0_position': way}
        for _ in range(8):
            cycles += [lane, {'io_enable': 1}]
    # Keep both an old t2 write and a younger t1 write pending on T. Without
    # context priority, t2 would remain valid and the threshold would update.
    cycles += [lane, lane]
    trigger = len(cycles)
    cycles += [{'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_enable': 0}]
    cycles += [train | {'io_enable': 0, 'io_bpuFlushing': 1}] * 150
    if 'io_bpuFlushing' not in sc_threshold_dut.inputs:
        # Sc uses io.enable to block its entry; it has no local window reader.
        cycles = [{key: value for key, value in event.items() if key != 'io_bpuFlushing'}
                  for event in cycles]
    samples = sc_threshold_dut.run(cycles)
    before, after = samples[trigger]
    thresholds = r'observe_scThreshold_\d+_value'
    restored(before, after, thresholds, 1130)
    restored(before, after, r'observe_t2_writeValid')
    for _, sample in samples[trigger:]:
        assert set(group(sample, thresholds).values()) == {1130}
        assert sample['observe_t2_writeValid'] == 0
    assert before['io_resetDone'] == 0
    assert samples[trigger + 129][0]['io_resetDone'] == 1


from bpu8.scenarios import specializations
from bpu8.runtime import zero, nonzero


@pytest.fixture(scope='module')
def sc_storage_tables(tmp_path_factory):
    kinds = specializations('Sc', 'Sc_Anon')
    assert len(kinds) == 8, kinds  # path/global/backward x2, IMLI and bias.
    return [make_dut(kind, tmp_path_factory, memories=True) for kind in kinds]


def _sc_table_write(dut, bank, row, generation=0):
    event = {'io_update_valid': 1, 'io_update_setIdx': row, 'io_update_bankMask': 1 << bank}
    for name, width in dut.inputs.items():
        if name.startswith('io_update_wayMask_'):
            event[name] = 1
        elif name.startswith('io_update_entryVec_'):
            way = int(name.split('_')[3])
            event[name] = 1 + ((row * 7 + bank * 11 + way * 3 + generation * 13) % ((1 << width) - 1))
    return event


def _sc_table_read(bank, row, *, training=False):
    prefix = 'io_trainReadReq' if training else 'io_predictReadReq'
    return {prefix + '_valid': 1, prefix + '_bits_setIdx': row, prefix + '_bits_bankMask': 1 << bank}


@RTL
@pytest.mark.parametrize('read_before_trigger', [False, True])
def test_rtl_all_sc_tables_every_row_way_scan_hold_and_relearn(sc_storage_tables, request, read_before_trigger):
    mark(request, ['SC8-01', 'SC8-02', 'SC8-03', 'SC8-04', 'SC8-09', 'SC8-20',
                   'SC8-21', 'SC8-22', 'SC8-23', 'SC8-24', 'SC8-25', 'SC8-26'])
    request.node.user_properties.extend([
        ('complete_function_points', 'SC8-01,SC8-09'),
        ('coverage_group', 'sc-full-storage-and-hold'),
        ('coverage_bin', 'with_read' if read_before_trigger else 'without_read'),
        ('required_bins', 'with_read,without_read'),
    ])
    for dut in sc_storage_tables:
        rows = 1 << dut.inputs['io_update_setIdx']
        banks = dut.inputs['io_update_bankMask']
        assert rows == 128 and banks == 2
        with dut.session() as sim:
            sim.step({'reset': 1})
            for _ in range(rows + 2):
                sim.step()
            assert sim.last[1]['io_sramResetDone'] == 1
            for bank in range(banks):
                for row in range(rows):
                    sim.step(_sc_table_write(dut, bank, row))
                    sim.step()  # Actual buffer drain/SRAM write.
            # Verify all ways at every row by a normal read before trusting a scan.
            for bank in range(banks):
                for row in range(rows):
                    sim.step(_sc_table_read(bank, row))
                    expected = _sc_table_write(dut, bank, row)
                    sample = sim.last[1]
                    for name in sample:
                        if name.startswith('io_predictReadResp_'):
                            way = int(name.split('_')[2])
                            assert sample[name] == expected[f'io_update_entryVec_{way}_ctr_value'], (dut.module, bank, row, way)
            memory = group(sim.last[1], r'observe_memory_\d+')
            assert len(memory) == banks
            assert all(value == (1 << dut.outputs[name]) - 1 for name, value in memory.items())
            # Keep both bank read ports occupied while filling all four dirty slots.
            blocked = _sc_table_read(0, 0) | _sc_table_read(1, 0, training=True)
            for row in range(4):
                for bank in range(banks):
                    sim.step(blocked | _sc_table_write(dut, bank, row, generation=1))
            nonzero(sim.last[1], r'observe_buffer_.*dirty_.*')
            if not read_before_trigger:
                sim.step()
                sim.step()
            trigger = {'io_contextFlush': 1} | _sc_table_write(dut, 0, 7)
            if read_before_trigger:
                trigger |= blocked
            before, after = sim.step(trigger)
            nonzero(before, r'io_predictReadResp_.*')
            held_before = before
            zero(after, r'observe_buffer_.*(?:dirty|shadowValid)_.*')
            assert after['io_sramResetDone'] == 0
            for offset in range(1, 301):
                before, after = sim.step()
                if offset == 1:
                    restored(held_before, before, r'io_predictReadResp_.*')
                assert before['io_sramResetDone'] == int(offset >= rows + 1), (dut.module, offset)
                zero(before, r'io_predictReadResp_.*')
                zero(after, r'io_predictReadResp_.*')
                zero(after, r'observe_buffer_.*(?:dirty|shadowValid)_.*')
                if offset >= rows:
                    zero(after, r'observe_memory_\d+')
            restored(held_before, after, r'observe_memory_\d+')
            # A clean old shadow must not suppress the same new-context write.
            sim.step(_sc_table_write(dut, 0, 0, generation=1))
            nonzero(sim.last[1], r'observe_buffer_.*dirty_.*')
            sim.step()
            sim.step(_sc_table_read(0, 0))
            expected = _sc_table_write(dut, 0, 0, generation=1)
            for name, value in sim.last[1].items():
                if name.startswith('io_predictReadResp_'):
                    way = int(name.split('_')[2])
                    assert value == expected[f'io_update_entryVec_{way}_ctr_value']
            sim.step({'io_contextFlush': 1})
            for _ in range(rows + 1):
                sim.step()
            zero(sim.last[1], r'observe_memory_\d+')
            sim.step({'reset': 1})
            for _ in range(rows + 1):
                sim.step()
            zero(sim.last[1], r'observe_memory_\d+')
