"""Current 8b59bf5 phr.md contracts and module RTL scenarios.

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

MODULE = 'phr'

f = 'bpu/history/phr/Phr.scala'
clear = F(f, 'phr := 0.U.asTypeOf(Vec(PhrHistoryLength, Bool()))', 'phrPtr := 0.U.asTypeOf(new PhrPtr)', 'pendingValid := false.B', 's0_foldedPhrReg :=', 's1_foldedPhrReg :=', 's1_phrPtr :=')
redirect = R(f, 'redirectData.valid := io.train.redirect.valid && (if (HasBpuFlush) !bpuFlushing else true.B)')
retention = K(f, 's2_', 's3_', 'pendingTaken :=', 'pendingLowBits :=', 'pendingShiftBits :=')
CASES = {
    'PHR8-01': (clear,),
    'PHR8-02': (F(f, 'pendingValid := false.B'), retention),
    'PHR8-03': (clear,),
    'PHR8-04': (retention, R(f, 'RegEnable')),
    'PHR8-05': (clear,),
    'PHR8-06': (redirect,),
    'PHR8-07': (R(f, 's1Train', 's1UpdateData', 'pendingValid'), A(f, 's1Train.valid && !bpuFlushing')),
    'PHR8-08': (R(f, 's2_overrideData.fromUpdateStage(io.train.s2)', 's3_overrideData.fromUpdateStage(io.train.s3)'), A(f, 's2UpdateData.valid := io.s2Train.valid &&', 's3UpdateData.valid := io.s3Train.valid &&')),
    'PHR8-09': (clear, redirect),
    'PHR8-10': (A(f, 'Mux(contextFlush', 'Mux(bpuFlushing'), clear),
    'PHR8-11': (R(f, 'io.trainFoldedPhr', 'io.train'), A(f, 'io.trainFoldedPhr := Mux(bpuFlushing')),
    'PHR8-12': (R(f, 'io.phrMeta', 'oldFoldedPhr'), retention),
    'PHR8-13': (R(f, 'io.resetDone.get := !contextFlush'), redirect),
    'PHR8-14': (R(f, 'pendingValid', 'phrPtr', 's0_foldedPhrReg'), A(f, 'phrIsolated')),
    'PHR8-15': (R(f, 'redirectData.valid', 's3UpdateWins = s3_override && !redirectData.valid', 's2UpdateWins = s2_override && !redirectData.valid && !s3_override', 's1UpdateData.valid'),),
    'PHR8-16': (clear, K(f, 'commitHist :=', 'commitPtr :=')),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark, zero, nonzero, restored


@pytest.fixture(scope='module')
def phr_dut(tmp_path_factory):
    return make_dut('Phr', tmp_path_factory, (
        r'phr(?:_\d+)?', r'phrPtr_(?:flag|value)', r'pendingValid',
        r's[01]_foldedPhrReg.*', r's1_phrPtr_(?:flag|value)'))


@RTL
def test_rtl_pending_flush_and_late_redirect(phr_dut, request):
    mark(request, ['PHR8-01', 'PHR8-02', 'PHR8-03', 'PHR8-05', 'PHR8-06', 'PHR8-07',
                   'PHR8-09', 'PHR8-10', 'PHR8-13', 'PHR8-14', 'PHR8-16'])
    train = {'io_s1Train_valid': 1, 'io_s1Train_startPc_addr': 0x1234,
             'io_s1Train_prediction_cfiPosition': 3, 'io_s1Train_prediction_taken': 1,
             'io_s1Train_prediction_target_addr': 0x4567}
    cycles = [{'reset': 1}]
    for _ in range(12):
        cycles += [{'io_train_stageCtrl_s0_fire': 1}, train, {}]
    cycles += [{'io_train_stageCtrl_s0_fire': 1}, train]
    trigger = len(cycles)
    cycles += [{'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_train_redirect_valid': 1}]
    quiet = {'io_bpuFlushing': 1, 'io_s1Train_valid': 1, 'io_train_stageCtrl_s0_fire': 1,
             'io_train_stageCtrl_s1_fire': 1, 'io_train_stageCtrl_s2_fire': 1, 'io_train_stageCtrl_s3_fire': 1}
    cycles += [quiet | {'io_train_redirect_valid': int(i % 3 == 0),
                       'io_train_redirect_bits_taken': 1, 'io_train_redirect_bits_meta_phr_phrLowBits': 15}
               for i in range(16)]
    cycles += [{}, {'io_train_stageCtrl_s0_fire': 1}, train, {}, {}]
    if 'io_train_stageCtrl_s3_fire' not in phr_dut.inputs:
        # Production elaboration removes this debug-only fire input.
        cycles = [{key: value for key, value in event.items() if key != 'io_train_stageCtrl_s3_fire'}
                  for event in cycles]
    samples = phr_dut.run(cycles)
    nonzero(samples[trigger][0], r'observe_phr(?:_\d+)?')
    assert samples[trigger][0]['observe_pendingValid'] == 1
    for before, after in samples[trigger:trigger + 17]:
        zero(after, r'observe_(?:phr(?:_\d+)?|phrPtr_(?:flag|value)|pendingValid|s[01]_foldedPhrReg.*|s1_phrPtr_(?:flag|value))')
    assert samples[trigger][0]['io_resetDone'] == 0
    assert samples[trigger + 1][0]['io_resetDone'] == 1
    nonzero(samples[-1][1], r'observe_phr(?:_\d+)?')


from bpu8.runtime import group

# Sorted (HistoryLength, FoldedLength) tuples for the frozen DefaultConfig.
# Widths and the number of generated histories are checked before simulation.
_PHR_FOLDS=[(4,4),(5,4),(5,5),(8,7),(8,8),(9,7),(9,8),(9,9),(13,8),(13,9),
            (16,7),(16,8),(16,9),(17,11),(17,12),(17,13),(29,11),(29,12),(29,13),
            (32,8),(32,9),(56,11),(56,12),(56,13),(109,11),(109,12),(109,13),
            (211,11),(211,12),(211,13),(397,11),(397,12),(397,13)]


def _fold_logical_history(history,length,width):
    value=history&((1<<length)-1)
    result=0
    while value:
        result ^= value&((1<<width)-1)
        value >>= width
    return result


def _phr_check_folds(sample,history,prefix='observe_s0_foldedPhrReg_hist_'):
    for index,(length,width) in enumerate(_PHR_FOLDS):
        name=f'{prefix}{index}_foldedHist'
        if name in sample:
            assert sample[name]==_fold_logical_history(history,length,width),(name,history,sample[name])


def _phr_zero_functional(sample):
    zero(sample,r'observe_(?:phr(?:_\d+)?|phrPtr_(?:flag|value)|pendingValid|s[01]_foldedPhrReg.*|s1_phrPtr_(?:flag|value))')
    assert sample['io_phr']==0


@RTL
@pytest.mark.parametrize('pattern',['dense','random'])
@pytest.mark.parametrize('pending_at_trigger',[False,True])
def test_rtl_phr_complete_history_ring_and_independent_fold_reference(phr_dut,request,pattern,pending_at_trigger):
    import random
    mark(request,['PHR8-01','PHR8-02','PHR8-03','PHR8-04','PHR8-05','PHR8-06',
                  'PHR8-07','PHR8-09','PHR8-10','PHR8-11','PHR8-12','PHR8-13','PHR8-14','PHR8-16'])
    request.node.user_properties.extend([
        ('complete_function_points','PHR8-06,PHR8-07,PHR8-09,PHR8-10,PHR8-11,PHR8-13,PHR8-14'),
        ('coverage_group','phr-full-history-and-folds'),
        ('coverage_bin',pattern+('-pending' if pending_at_trigger else '-stalled')),
        ('required_bins','dense-pending,dense-stalled,random-pending,random-stalled')])
    dut=phr_dut;length=dut.outputs['io_phr'];mask=(1<<length)-1
    assert length==532
    for index,(_,width) in enumerate(_PHR_FOLDS):
        assert dut.outputs[f'observe_s0_foldedPhrReg_hist_{index}_foldedHist']==width
        assert dut.outputs[f'observe_s1_foldedPhrReg_hist_{index}_foldedHist']==width
    if 'observe_phrPtr_flag' not in dut.outputs:
        request.node.user_properties.append(('elided_state','PHR pointer flags have no retained register or interface leaf in the fullcore RTL; no flag value is fabricated.'))
    rand=random.Random(0x6053167);history=0;pointer=0;wraps=0
    def next_branch(dense=False):
        start=0 if dense else rand.randrange(0x800)*64
        position=0 if dense else rand.randrange(32)
        target=12 if dense else rand.randrange(1<<16)*2
        pc=(start&~31)+2*position
        path_hash=((((pc>>1)&0x1FF)<<4)^((target>>2)&0x7FFF))&0x7FFF
        event={'io_s1Train_valid':1,'io_train_stageCtrl_s1_fire':1,
               'io_s1Train_startPc_addr':start>>1,'io_s1Train_prediction_cfiPosition':position,
               'io_s1Train_prediction_target_addr':target>>1,'io_s1Train_prediction_taken':1}
        return event,path_hash
    with dut.session() as sim:
        sim.step({'reset':1})
        for transaction in range(length+130):
            sim.step({'io_train_stageCtrl_s0_fire':1})
            _phr_check_folds(sim.last[1],history,prefix='observe_s1_foldedPhrReg_hist_')
            event,path_hash=next_branch(pattern=='dense')
            new_history=((history<<2)^path_hash)&mask
            new_pointer=(pointer-2)%length
            can_stop=transaction>=length+1 and new_pointer!=0
            if pattern=='random':
                can_stop &= all(_fold_logical_history(new_history,h,w)!=0 for h,w in _PHR_FOLDS)
                can_stop &= all(_fold_logical_history(history,h,w)!=0 for h,w in _PHR_FOLDS)
                can_stop &= pointer != 0
            if can_stop and pending_at_trigger:
                # The final S1 also launches the younger S0 that may fire on T.
                event['io_train_stageCtrl_s0_fire']=1
            sim.step(event)
            if pointer<2:wraps+=1
            pointer=new_pointer;history=new_history
            assert sim.last[1]['observe_phrPtr_value']==pointer
            assert sim.last[1]['observe_pendingValid']==1
            _phr_check_folds(sim.last[1],history)
            if can_stop and pending_at_trigger:break
            sim.step({'io_train_stageCtrl_s2_fire':1})
            physical=sim.last[1]['io_phr']
            logical=((physical|(physical<<length))>>(pointer+1))&mask
            assert logical==history,('physical/logical',transaction)
            _phr_check_folds(sim.last[1],history)
            if can_stop:break
        else:raise AssertionError('Required nonzero folded histories were not reached')
        assert wraps>=2
        before=sim.last[1]
        assert before['io_phr']!=0
        if pattern=='dense':assert before['io_phr']==mask
        if pattern=='random':
            nonzero(before,r'observe_s0_foldedPhrReg_.*')
            assert all(group(before,r'observe_s0_foldedPhrReg_.*').values())
        trigger={'io_contextFlush':1,'io_bpuFlushing':1,'io_train_redirect_valid':1,
                 'io_train_redirect_bits_taken':1,'io_train_redirect_bits_meta_phr_phrPtr_value':123,
                 'io_train_redirect_bits_meta_phr_phrLowBits':0x1FFF,'io_train_s0_stall':int(not pending_at_trigger)}
        if pending_at_trigger:
            trigger |= {'io_train_stageCtrl_s0_fire':1,'io_train_stageCtrl_s1_fire':1,
                        'io_train_stageCtrl_s2_fire':1,'io_s1Train_valid':1}
        before,after=sim.step(trigger)
        assert before['io_phr']!=0  # Context has no combinational output-zero mux.
        assert before['io_resetDone']==0
        assert before['observe_pendingValid']==int(pending_at_trigger)
        restored(before, after, r'observe_phrPtr_value|observe_s1_phrPtr_value')
        if pattern == 'random':
            restored(before, after, r'observe_s[01]_foldedPhrReg_.*')
        if pending_at_trigger:
            restored(before, after, r'observe_pendingValid')
        _phr_zero_functional(after)
        for tick in range(300):
            valid1=int(pending_at_trigger or tick>=1)
            valid2=int(tick>=1 if pending_at_trigger else tick>=2)
            old_meta=(0x159A^(tick*31))&0x1FFF
            event={'io_bpuFlushing':1,'io_train_stageCtrl_s0_fire':1,
                   'io_train_stageCtrl_s1_fire':valid1,'io_train_stageCtrl_s2_fire':valid2,
                   'io_s1Train_valid':valid1,'io_train_redirect_valid':int(tick%7==0),
                   'io_train_redirect_bits_taken':1,'io_train_redirect_bits_meta_phr_phrPtr_value':123,
                   'io_train_redirect_bits_meta_phr_phrLowBits':0x1FFF,
                   'io_commit_bits_meta_phr_phrPtr_value':123,
                   'io_commit_bits_meta_phr_phrLowBits':old_meta}
            before,after=sim.step(event)
            assert before['io_resetDone']==1
            _phr_zero_functional(before);_phr_zero_functional(after)
            _phr_check_folds(before,old_meta,prefix='io_trainFoldedPhr_hist_')
        history=0;pointer=0
        for transaction in range(32):
            sim.step({'io_train_stageCtrl_s0_fire':1})
            event,path_hash=next_branch()
            sim.step(event);history=((history<<2)^path_hash)&mask;pointer=(pointer-2)%length
            sim.step({'io_train_stageCtrl_s2_fire':1})
            assert sim.last[1]['observe_phrPtr_value']==pointer
            _phr_check_folds(sim.last[1],history)
            physical=sim.last[1]['io_phr']
            assert ((physical|(physical<<length))>>(pointer+1))&mask==history
        sim.step({'io_contextFlush':1,'io_bpuFlushing':1})
        _phr_zero_functional(sim.last[1])
        sim.step({'reset':1});_phr_zero_functional(sim.last[1])
