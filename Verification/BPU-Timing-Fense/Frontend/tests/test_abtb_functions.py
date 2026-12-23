"""Current 8b59bf5 abtb.md contracts and module RTL scenarios.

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

MODULE = 'abtb'

f = 'bpu/abtb/AheadBtb.scala'
b = 'bpu/abtb/AheadBtbBank.scala'
r = 'bpu/abtb/AheadBtbReplacer.scala'
w = write_buffer_rules()
clear = F(f, 's1_bankMask := 0.U', 's2_state := 0.U.asTypeOf(new PipelineState)', 'bpuS3ReplayState.bits := 0.U.asTypeOf(new PipelineState)', 't2_fire := false.B', 'cleanMultiHitValid := false.B')
scan = R(b, 'extraReset = HasBpuFlush', 'sram.extra_reset.get := io.contextFlush.get', 'set = NumSets', 'waySplit = NumWays / 2')
gate = R(f, 't0_train.abtbMeta.valid && io.enable')
CASES = {
    'ABTB8-01': (scan,),
    'ABTB8-02': (R(f, 'io.resetDone.get := io.sramResetDone && !contextFlush'), scan),
    'ABTB8-03': (R(b, 'io.readReq.ready := sram.io.r.req.ready'), gate),
    'ABTB8-04': w['clear'] + (R(b, 'writeBuffer.io.contextFlush.get := io.contextFlush.get'),),
    'ABTB8-05': (R(b, 'writeBuffer.io.read.head.ready := sram.io.w.req.ready && !io.readReq.valid', 'io.writeResp.valid := writeBuffer.io.read.head.fire'), scan),
    'ABTB8-06': (clear,),
    'ABTB8-07': (F(f, 't2_fire := false.B'), R(f, 'RegNext(t0_fire, init = false.B)')),
    'ABTB8-08': (clear,) + w['clear'],
    'ABTB8-09': (F(f, 'cleanMultiHitValid := false.B'), R(f, 'cleanMultiHitValid', 'cleanMultiHitApplied')),
    'ABTB8-10': (R(f, 'when(!io.enable)', 's1_valid := false.B', 's2_valid := false.B'),),
    'ABTB8-11': (clear, R(f, 'io.bpuS2Override', 'io.bpuS3Override')),
    'ABTB8-12': (F(f, 's1_bankMask := 0.U'), R(f, 'io.toMicroTage.fastPositions')),
    'ABTB8-13': replacer_rules() + (R(r, 'flushTouches', 'EnableCommitGHistDiff'),),
    'ABTB8-14': (R(f, 'readValid', 'writeResp', 't2_fire'),),
    'ABTB8-15': (R(f, 'ctr.resetWeakPositive()'), K(f, 'takenCounters :=')),
    'ABTB8-16': (R(f, 'io.normalPathHist'), A(f, 'phrIsolated')),
    'ABTB8-17': (scan, gate) + w['clear'],
    'ABTB8-18': (clear, scan),
    'ABTB8-19': w['clear'],
    'ABTB8-20': w['clear'],
    'ABTB8-21': (R(b, 'io.writeResp.valid := writeBuffer.io.read.head.fire'),) + w['clear'],
    'ABTB8-22': w['payload'],
    'ABTB8-23': w['clear'] + (R('bpu/WriteBuffer.scala', 'shadowValid'),),
    'ABTB8-24': w['payload'] + (R('bpu/WriteBuffer.scala', 'plru'),),
    'ABTB8-25': (F(f, 't2_fire := false.B', 'cleanMultiHitValid := false.B'), gate, A(b, 'bpuFlushing')),
    'ABTB8-26': w['clear'] + w['optional'],
    'ABTB8-27': replacer_rules(),
    'ABTB8-28': replacer_rules(),
    'ABTB8-29': (R('bpu/replacer/ReplacerState.scala', 'io.read.foreach(port => port.state := states(port.setIdx))'),),
    'ABTB8-30': (R(r, 'flushTouches', 'flushSets'),),
    'ABTB8-31': (R(f, 'readValid', 'writeResp'),),
    'ABTB8-32': (gate, clear),
    'ABTB8-33': w['payload'],
    'ABTB8-34': replacer_rules() + (R(r, 'if (HasBpuFlush)'),),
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
    dut = make_dut('AheadBtb', tmp_path_factory)
    done_trace(dut, latency=65)

from bpu8.scenarios import owned_buffers, buffer_roundtrip


@pytest.fixture(scope='module')
def internal_buffers(tmp_path_factory):
    return owned_buffers('AheadBtb', tmp_path_factory)


@RTL
@pytest.mark.parametrize('pending,write,drain', [(1, False, False), (4, True, False), (4, False, True), (4, True, True), (0, False, False)])
def test_rtl_internal_buffer_flags_and_same_payload_relearn(internal_buffers, request, pending, write, drain):
    from bpu8.runtime import mark
    mark(request, ['ABTB8-04', 'ABTB8-19', 'ABTB8-20', 'ABTB8-21', 'ABTB8-22', 'ABTB8-23', 'ABTB8-24', 'ABTB8-26'])
    for dut in internal_buffers:
        buffer_roundtrip(dut, pending=pending, concurrent_write=write, concurrent_drain=drain)


from bpu8.runtime import mark, group, zero, nonzero
from bpu8.scenarios import specializations


@pytest.fixture(scope='module')
def abtb_storage_banks(tmp_path_factory):
    kinds = specializations('AheadBtb', 'AheadBtbBank')
    return [make_dut(kind, tmp_path_factory, memories=True) for kind in kinds]


def _abtb_bank_write(row, way, *, generation=0, call=False):
    return {'io_writeReq_valid': 1, 'io_writeReq_bits_needResetCtr': 1,
            'io_writeReq_bits_setIdx': row, 'io_writeReq_bits_wayIdx': way,
            'io_writeReq_bits_entry_valid': 1, 'io_writeReq_bits_entry_tag': row * 4 + way + 1,
            'io_writeReq_bits_entry_position': way + 1,
            'io_writeReq_bits_entry_attribute_branchType': 2 if call else 1,
            'io_writeReq_bits_entry_attribute_rasAction': 2 if call else 0,
            'io_writeReq_bits_entry_targetLowerBits': 0x1000 + row * 64 + way * 2 + generation * 0x4000}


@RTL
@pytest.mark.parametrize('pending_on_trigger', [False, True])
def test_rtl_abtb_bank_all_rows_ways_dirty_clean_and_full_scan(abtb_storage_banks, request, pending_on_trigger):
    def write(row, way, **kwargs):
        return _abtb_bank_write(row, way, call=True, **kwargs)
    mark(request, ['ABTB8-01', 'ABTB8-02', 'ABTB8-04', 'ABTB8-05', 'ABTB8-15', 'ABTB8-16',
                   'ABTB8-17', 'ABTB8-18', 'ABTB8-19', 'ABTB8-20', 'ABTB8-21',
                   'ABTB8-22', 'ABTB8-23', 'ABTB8-24', 'ABTB8-25', 'ABTB8-26'])
    for dut in abtb_storage_banks:
        with dut.session() as sim:
            sim.step({'reset': 1})
            for _ in range(66):sim.step()
            assert sim.last[1]['io_sramResetDone'] == 1
            for row in range(64):
                for way in range(4):
                    sim.step(write(row, way))
                    before, _ = sim.step()
                    assert before['io_writeResp_valid'] == 1
                    assert before['io_writeResp_bits_needResetCtr'] == 1
                    assert before['io_writeResp_bits_setIdx'] == row
                    assert before['io_writeResp_bits_wayIdx'] == way
            for row in range(64):
                sim.step({'io_readReq_valid': 1, 'io_readReq_bits_setIdx': row})
                sample = sim.last[1]
                for way in range(4):
                    expected = write(row, way)
                    for field in ('valid','tag','position','attribute_branchType','attribute_rasAction','targetLowerBits'):
                        assert sample[f'io_readResp_entries_{way}_{field}'] == expected['io_writeReq_bits_entry_' + field], (dut.module,row,way,field)
            memory = group(sim.last[1], r'observe_memory_\d+')
            assert all(value == (1 << dut.outputs[name]) - 1 for name,value in memory.items())
            if pending_on_trigger:
                for row in range(4):
                    sim.step({'io_readReq_valid': 1} | write(row, 0, generation=1))
                nonzero(sim.last[1], r'observe_buffer_.*dirty_.*')
            else:
                zero(sim.last[1], r'observe_buffer_.*dirty_.*')
            nonzero(sim.last[1], r'observe_buffer_.*shadowValid_.*')
            before, after = sim.step({'io_contextFlush': 1} | write(63, 3))
            from bpu8.runtime import restored
            old_memory = before
            if pending_on_trigger:assert before['io_writeResp_valid'] == 1
            assert after['io_sramResetDone'] == 0
            zero(after, r'observe_buffer_.*(?:dirty|shadowValid)_.*')
            for offset in range(1, 301):
                before, after = sim.step()
                assert before['io_sramResetDone'] == int(offset >= 65)
                if offset >= 64:zero(after, r'observe_memory_\d+')
                zero(after, r'observe_buffer_.*(?:dirty|shadowValid)_.*')
            restored(old_memory, after, r'observe_memory_\d+')
            for row in range(64):
                sim.step({'io_readReq_valid': 1, 'io_readReq_bits_setIdx': row})
                zero(sim.last[1], r'io_readResp_entries_.*')
            sim.step(_abtb_bank_write(63, 3))
            nonzero(sim.last[1], r'observe_buffer_.*dirty_.*')
            before, _ = sim.step()
            assert before['io_writeResp_valid'] == 1
            sim.step({'io_readReq_valid': 1, 'io_readReq_bits_setIdx': 63})
            assert sim.last[1]['io_readResp_entries_3_valid'] == 1
            assert sim.last[1]['io_readResp_entries_3_targetLowerBits'] == _abtb_bank_write(63,3)['io_writeReq_bits_entry_targetLowerBits']
            sim.step({'io_contextFlush': 1})
            if pending_on_trigger:
                for _ in range(8):sim.step()
                nonzero(sim.last[1], r'observe_memory_\d+')
                sim.step({'reset': 1})
            for _ in range(65):sim.step()
            zero(sim.last[1], r'observe_memory_\d+')


@RTL
@pytest.mark.parametrize('same_tag',[False,True])
@pytest.mark.parametrize('block_drain',[False,True])
def test_rtl_abtb_distinct_way_updates_survive_read_write_conflict(abtb_storage_banks,request,same_tag,block_drain):
    """Two different physical ways must keep independently accepted writes."""
    mark(request,['ABTB8-17'])
    for dut in abtb_storage_banks:
        first=_abtb_bank_write(9,0)
        second=_abtb_bank_write(9,1)
        if same_tag:second['io_writeReq_bits_entry_tag']=first['io_writeReq_bits_entry_tag']
        with dut.session() as sim:
            sim.step({'reset':1})
            for _ in range(66):sim.step()
            # This is new-context relearning after an actual context clear.
            sim.step({'io_contextFlush':1})
            for _ in range(300):sim.step()
            zero(sim.last[1],r'observe_memory_\d+')
            # Normal port, no force/MBIST/deposit and no full-buffer condition.
            busy={'io_readReq_valid':1,'io_readReq_bits_setIdx':10} if block_drain else {}
            sim.step(first|busy)
            if not block_drain:sim.step()
            sim.step(second|busy)
            for _ in range(8):sim.step()
            sim.step({'io_readReq_valid':1,'io_readReq_bits_setIdx':9})
            sample=sim.last[1]
            for way,expected in [(0,first),(1,second)]:
                for field in ('valid','tag','position','targetLowerBits'):
                    assert sample[f'io_readResp_entries_{way}_{field}']==expected[f'io_writeReq_bits_entry_{field}'], {
                        'module':dut.module,'way':way,'field':field,'same_tag':same_tag,
                        'block_drain':block_drain,'observed':sample[f'io_readResp_entries_{way}_{field}'],
                        'expected':expected[f'io_writeReq_bits_entry_{field}']}


from bpu8.runtime import build_root,driver


@pytest.fixture(scope='module', params=['enabled','disabled','baseline'])
def abtb_parent_write_dut(tmp_path_factory, request):
    import os
    from pathlib import Path
    from bpu8.artifacts import inspect_build, DEFAULT_OFF_BUILD
    if request.param=='enabled':
        root=build_root('AheadBtb')
    elif request.param=='disabled':
        root=Path(os.getenv('TB_BPU8_OFF_BUILD_ROOT',str(DEFAULT_OFF_BUILD))).resolve()
        inspect_build(root,source_root=root.parent,enabled=False)
    else:
        baseline=Path(os.getenv('TB_BPU8_BASELINE_SOURCE_ROOT',str(build_root('AheadBtb').parent.parent/'XiangShan-kunminghu-v3-6053167'))).resolve()
        if baseline.name=='frontend':baseline=next(p for p in baseline.parents if (p/'.git').exists())
        root=baseline/'build'
        inspect_build(root,source_root=baseline,enabled=False)
    extra={}
    ports=driver().module_ports('AheadBtbBank',root)
    for direction,width,name in ports:
        if name.startswith(('io_writeReq','io_writeResp','io_readReq','io_readResp')):
            extra['observe_bank_'+name]=(width,'banks_0.'+name)
    flags=driver().scalar_observations('WriteBuffer',(r'dirty_0_\d+',r'shadowValid_0_\d+',r'entries_0_\d+_.*'),root)
    for name,(width,path) in flags.items():extra[name]=(width,'banks_0.writeBuffer.'+path)
    if request.param=='enabled':
        dut=make_dut('AheadBtb',tmp_path_factory,extra=extra)
    else:
        dut=driver().ModuleDut('AheadBtb',tmp_path_factory.mktemp('bpu8_AheadBtb_'+request.param),extra,build_root=root)
    dut.comparison_build=request.param
    return dut


def _abtb_meta_from_sample(sample):
    return {name.replace('io_meta_','io_fastTrain_bits_abtbMeta_'):value
            for name,value in sample.items() if name.startswith('io_meta_')}


@RTL
@pytest.mark.parametrize('block_drain',[False,True])
def test_rtl_abtb_parent_target_repairs_keep_both_resident_ways(abtb_parent_write_dut,request,block_drain):
    mark(request,['ABTB8-17'])
    dut=abtb_parent_write_dut
    request.node.user_properties.append(('comparison_build',dut.comparison_build))
    # The two distinct PCs alias the bank/set but have different tags. Each
    # independently predicted indirect branch is entitled to repair its own way.
    pcs=[0x1000,0x1100];targets=[0x2000,0x3000];repaired=[0x2400,0x3400]
    def train(pc,target,meta):
        return {'io_enable':1,'io_fastTrain_valid':1,'io_fastTrain_bits_startPc_addr':pc,
                'io_fastTrain_bits_branch_taken':1,'io_fastTrain_bits_branch_cfiPosition':3,
                'io_fastTrain_bits_branch_attribute_branchType':3,
                'io_fastTrain_bits_branch_target_addr':target}|meta
    def read(pc):
        return {'io_enable':1,'io_stageCtrl_s0_fire':1,'io_stageCtrl_s1_fire':1,
                'io_stageCtrl_s2_fire':1,'io_startPc_addr':pc,'io_newStartPc_addr':pc}
    with dut.session() as sim:
        sim.step({'reset':1})
        for _ in range(70):sim.step({'io_enable':1})
        if 'io_contextFlush' in dut.inputs:
            sim.step({'io_contextFlush':1,'io_redirect':1})
        else:
            # Baseline/OFF have no context hardware. Their reset supplies the
            # identical cold precondition for the ordinary-function comparison.
            sim.step({'io_redirect':1})
        for _ in range(300):sim.step()
        metas=[]
        for pc,target in zip(pcs,targets):
            for _ in range(6):sim.step(read(pc))
            meta=_abtb_meta_from_sample(sim.last[0])
            assert meta['io_fastTrain_bits_abtbMeta_valid']==1
            assert meta['io_fastTrain_bits_abtbMeta_bankMask']==1
            assert meta['io_fastTrain_bits_abtbMeta_setIdx']==0
            sim.step(train(pc,target,meta))
            for _ in range(10):sim.step({'io_enable':1})
        ways=[]
        for pc in pcs:
            for _ in range(6):sim.step(read(pc))
            meta=_abtb_meta_from_sample(sim.last[0]);metas.append(meta)
            hits=[way for way in range(4) if meta[f'io_fastTrain_bits_abtbMeta_entries_{way}_hit']]
            assert len(hits)==1,(pc,hits)
            ways.append(hits[0])
        assert ways[0]!=ways[1],ways
        for _ in range(4):sim.step({'io_enable':1})
        trace=[]
        for index,(pc,target,meta) in enumerate(zip(pcs,repaired,metas)):
            for tick in range(4):
                event=read(pcs[0]) if block_drain else {'io_enable':1}
                if tick==0:event |= train(pc,target,meta)
                before,after=sim.step(event)
                trace.append(before)
                assert sum(group(before,r'observe_dirty_0_\d+').values())<4
        for _ in range(12):
            before,_=sim.step({'io_enable':1});trace.append(before)
        writes=[s for s in trace if s['observe_bank_io_writeReq_valid']]
        assert len(writes)==2
        assert {s['observe_bank_io_writeReq_bits_wayIdx'] for s in writes}==set(ways)
        for index,pc in enumerate(pcs):
            for _ in range(6):sim.step(read(pc))
            sample=sim.last[0];way=ways[index]
            assert sample[f'io_meta_entries_{way}_hit']==1
            assert sample[f'io_result_entries_{way}_bits_target_addr']==repaired[index], {
                'pc':pc,'way':way,'block_drain':block_drain,
                'expected_target_halfword':repaired[index],
                'actual_target_halfword':sample[f'io_result_entries_{way}_bits_target_addr'],
                'comparison_build':dut.comparison_build,
                'accepted_bank_writes':[(s['observe_bank_io_writeReq_bits_wayIdx'],s['observe_bank_io_writeReq_bits_entry_targetLowerBits']) for s in writes]}
