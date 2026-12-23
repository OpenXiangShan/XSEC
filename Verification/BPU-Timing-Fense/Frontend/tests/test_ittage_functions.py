"""Current 8b59bf5 ittage.md contracts and module RTL scenarios.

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

MODULE = 'ittage'

f = 'bpu/ittage/Ittage.scala'
t = 'bpu/ittage/IttageTable.scala'
r = 'bpu/ittage/RegionWays.scala'
w = write_buffer_rules()
scan = R(t, 'tables.foreach(_.extra_reset.get := io.contextFlush.get)', 'holdRead = false')
cut = F(f, 't2_fire := false.B', 's3_provided := false.B', 'tickCnt.resetZero()')
aging = F(t, 'usefulResetActive := false.B', 'usefulResetSet := 0.U')
region = F(r, 'regions.foreach(_.valid := false.B)', condition='io.contextFlush.get')
CASES = {
    'ITTAGE8-01': (scan,),
    'ITTAGE8-02': (scan, R(f, 'io.resetDone.get := io.sramResetDone && !contextFlush'), R(t, 'foldedWidth')),
    'ITTAGE8-03': w['clear'] + (R(t, 'writeBuffers.foreach(_.io.contextFlush.get := io.contextFlush.get)'),),
    'ITTAGE8-04': w['clear'] + (scan, R(t, 'bufferWrite', 'bufferRead')),
    'ITTAGE8-05': (F(f, 't2_fire := false.B'),),
    'ITTAGE8-06': (cut, region) + w['clear'],
    'ITTAGE8-07': (F(f, 'tickCnt.resetZero()'),),
    'ITTAGE8-08': (aging,),
    'ITTAGE8-09': (R(t, 'usefulResetValid', 'hasInvalidate = true', 'invalidate'),),
    'ITTAGE8-10': (aging, R(t, 'Counter(usefulResetFire, NumSetsPerBank)')),
    'ITTAGE8-11': (region, R(r, 'io.respHit(i) := regions(io.reqPointer(i)).valid', 'io.trainRespHit(i) := regions(ptr).valid')),
    'ITTAGE8-12': (R(r, 'writePointer', 'valid', 'replacer'),),
    'ITTAGE8-13': (F(f, 's3_provided := false.B'), R(f, 'io.prediction.hit')),
    'ITTAGE8-14': (R(t, 'holdRead = false', 's1_valid', 't1_valid'), A(t, 'DataHoldBypass')),
    'ITTAGE8-15': (R(f, 'io.trainReady', 'io.enable && io.stageCtrl.t0_fire && t0_hasTrainBranch'),),
    'ITTAGE8-16': (R(f, 't0_needRead', 't1_provider', 't2_providerInfo'), R(r, 'io.trainRespHit')),
    'ITTAGE8-17': (R(f, 't2_update', 'alloc'),),
    'ITTAGE8-18': (cut, aging, R(f, 'io.enable')),
    'ITTAGE8-19': (F(f, 's3_provided := false.B'), scan),
    'ITTAGE8-20': (cut, region, scan),
    'ITTAGE8-21': (scan, aging, region),
    'ITTAGE8-22': w['clear'],
    'ITTAGE8-23': w['clear'],
    'ITTAGE8-24': w['clear'] + (scan,),
    'ITTAGE8-25': w['clear'] + (R('bpu/WriteBuffer.scala', 'io.invalidate'), R(t, 'hasInvalidate = true')),
    'ITTAGE8-26': w['payload'],
    'ITTAGE8-27': w['clear'] + (R('bpu/WriteBuffer.scala', 'shadowValid'),),
    'ITTAGE8-28': w['payload'],
    'ITTAGE8-29': (cut, aging, R(f, 'io.enable')),
    'ITTAGE8-30': w['clear'] + w['optional'],
    'ITTAGE8-31': w['payload'] + (K(r, 'replacer', condition='io.contextFlush.get'), region),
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
    dut = make_dut('Ittage', tmp_path_factory)
    done_trace(dut, latency=129)

from bpu8.scenarios import owned_buffers, buffer_roundtrip


@pytest.fixture(scope='module')
def internal_buffers(tmp_path_factory):
    return owned_buffers('Ittage', tmp_path_factory)


@RTL
@pytest.mark.parametrize('pending,write,drain', [(1, False, False), (4, True, False), (4, False, True), (4, True, True), (0, False, False)])
def test_rtl_internal_buffer_flags_and_same_payload_relearn(internal_buffers, request, pending, write, drain):
    from bpu8.runtime import mark
    mark(request, ['ITTAGE8-03', 'ITTAGE8-22', 'ITTAGE8-23', 'ITTAGE8-24', 'ITTAGE8-26', 'ITTAGE8-27', 'ITTAGE8-28', 'ITTAGE8-30', 'ITTAGE8-31'])
    for dut in internal_buffers:
        buffer_roundtrip(dut, pending=pending, concurrent_write=write, concurrent_drain=drain)

from bpu8.runtime import zero, nonzero, mark


@pytest.fixture(scope='module')
def region_dut(tmp_path_factory):
    return make_dut('RegionWays', tmp_path_factory, (r'regions_\d+_valid',), registers_only=True)


@RTL
@pytest.mark.parametrize('concurrent_write', [False, True])
def test_rtl_region_valid_clear_and_reallocate(region_dut, request, concurrent_write):
    mark(request, ['ITTAGE8-11', 'ITTAGE8-12', 'ITTAGE8-20', 'ITTAGE8-31'])
    cycles = [{'reset': 1}] + [{'io_writeValid': 1, 'io_writeRegion': index + 1} for index in range(16)]
    trigger = len(cycles)
    cycles += [{'io_contextFlush': 1, 'io_writeValid': int(concurrent_write), 'io_writeRegion': 0x21},
               {}, {'io_writeValid': 1, 'io_writeRegion': 1}, {}, {'io_contextFlush': 1}]
    samples = region_dut.run(cycles)
    from bpu8.runtime import restored
    restored(*samples[trigger], r'observe_regions_\d+_valid')
    zero(samples[trigger + 1][0], r'io_(?:respHit|trainRespHit|updateHit)_\d+')
    nonzero(samples[-2][1], r'observe_regions_\d+_valid')
    zero(samples[-1][1], r'observe_regions_\d+_valid')


from bpu8.scenarios import specializations
from bpu8.runtime import group, restored


@pytest.fixture(scope='module')
def ittage_storage_tables(tmp_path_factory):
    return [make_dut(kind, tmp_path_factory,
                     (r'updateIdx', r'usefulReset(?:Active|Set)(?:_\d+)?'), memories=True)
            for kind in specializations('Ittage', 'IttageTable')]


@RTL
@pytest.mark.parametrize('aging_in_progress', [False, True])
def test_rtl_ittage_every_storage_row_noninitial_then_flush(ittage_storage_tables, request, aging_in_progress):
    mark(request, ['ITTAGE8-01', 'ITTAGE8-02', 'ITTAGE8-03', 'ITTAGE8-08', 'ITTAGE8-10'])
    for dut in ittage_storage_tables:
        sets_per_bank = 1 << dut.outputs['observe_updateIdx']
        rows = sets_per_bank * 2  # Frozen IttageParameters.NumBanks=2.
        def pc(row):
            return rows + row  # Zero folded history: nonzero tag, every bank/set.
        def update(row):
            return {'io_update_valid': 1, 'io_update_alloc': 1, 'io_update_correct': 1,
                    'io_update_startPc_addr': pc(row), 'io_update_usefulCntValid': 1,
                    'io_update_usefulCnt_value': 1,
                    'io_update_targetOffset_offset_addr': row + 1,
                    'io_update_targetOffset_pointer': 1 + row % 15,
                    'io_update_targetOffset_usePcRegion': 1}
        with dut.session() as sim:
            sim.step({'reset': 1})
            for _ in range(sets_per_bank + 2):
                sim.step()
            assert sim.last[1]['io_sramResetDone'] == 1
            for row in range(rows):
                sim.step(update(row))
                sim.step()
            for row in range(rows):
                _, sample = sim.step({'io_req_valid': 1, 'io_req_bits_startPc_addr': pc(row)})
                assert sample['io_resp_valid'] == 1
                assert sample['io_resp_bits_cnt_value'] == 2
                assert sample['io_resp_bits_targetOffset_offset_addr'] == row + 1
                assert sample['io_resp_bits_targetOffset_pointer'] == 1 + row % 15
                assert sample['io_resp_bits_targetOffset_usePcRegion'] == 1
                # Whole-core lowering drops the unused prediction useful leaf.
                # The real training read retains it; verify the same SRAM row.
                _, training = sim.step({'io_trainReq_valid': 1, 'io_trainReq_bits_startPc_addr': pc(row)})
                assert training['io_trainResp_valid'] == 1
                assert training['io_trainResp_bits_usefulCnt_value'] == 1
            memory = group(sim.last[1], r'observe_memory_\d+')
            assert len(memory) == 2
            assert all(value == (1 << dut.outputs[name]) - 1 for name, value in memory.items())
            if aging_in_progress:
                sim.step({'io_update_resetUsefulCnt': 1})
                for _ in range(7):
                    sim.step()
            before, after = sim.step({'io_contextFlush': 1} | update(0))
            aging = r'observe_usefulReset(?:Active|Set)(?:_\d+)?'
            if aging_in_progress:
                restored(before, after, aging)
            else:
                zero(after, aging)
            zero(after, r'observe_buffer_.*(?:dirty|shadowValid)_.*')
            assert after['io_sramResetDone'] == 0
            for _ in range(sets_per_bank + 2):
                sim.step()
            restored(before, sim.last[1], r'observe_memory_\d+')
            assert sim.last[1]['io_sramResetDone'] == 1
            for row in range(rows):
                sim.step({'io_req_valid': 1, 'io_req_bits_startPc_addr': pc(row)})
                assert sim.last[1]['io_resp_valid'] == 0
                zero(sim.last[1], r'io_resp_bits_.*')
                sim.step({'io_trainReq_valid': 1, 'io_trainReq_bits_startPc_addr': pc(row)})
                assert sim.last[1]['io_trainResp_valid'] == 0
                zero(sim.last[1], r'io_trainResp_bits_.*')
