"""Current 8b59bf5 ubtb.md contracts and module RTL scenarios.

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

MODULE = 'ubtb'

f = 'bpu/ubtb/MicroBtb.scala'
r = 'bpu/ubtb/MicroBtbReplacer.scala'
clear = F(f, 'entries.foreach(_ := 0.U.asTypeOf(new MicroBtbEntry))')
hit_clear = F(f, 's1_hitOH := 0.U(NumEntries.W)')
gated = R(f, '(t0_useFast || t0_useResolve) && io.enable', 'io.stageCtrl.s0_fire && io.enable', 'io.stageCtrl.s1_fire && io.enable')
replace = F(r, 'replacer.access(flushTouches)')
CASES = {
    'UBTB8-01': (clear,),
    'UBTB8-02': (clear, hit_clear, replace),
    'UBTB8-03': (R(f, 'io.stageCtrl.t0_fire && io.train.mispredictBranch.valid', 'Mux(t0_useResolve, io.train.startPc, io.fastTrain.get.bits.startPc)', 'io.fastTrain.get.bits.branch'), A(f, 'UseFastTrain')),
    'UBTB8-04': (gated,),
    'UBTB8-05': (clear, R(f, 't1_fire := RegNext(t0_fire, false.B)', '}.elsewhen(t1_fire && (t1_hit || t1_allocate))'), replace),
    'UBTB8-06': (R(f, 'replacer.io.trainTouch.valid := t1_fire'), replace),
    'UBTB8-07': (hit_clear, R(f, 'replacer.io.predTouch.valid := s1_hit && s1_fire')),
    'UBTB8-08': (R(f, 'io.prediction.valid := s1_hit && io.enable', 'io.prediction.bits.taken := s1_hit'),),
    'UBTB8-09': (replace, R(r, '(0 until NumEntries).map', 'v.valid := true.B', 'v.bits := i.U')),
    'UBTB8-10': (replace, R(r, 'replacer.access(Seq(io.predTouch, io.trainTouch))')),
    'UBTB8-11': (K(f, 't1_tag :=', 't1_target :=', 't1_actualTaken :='), R(f, 'RegNext(t0_fire, false.B)')),
    'UBTB8-12': (R(f, 'io.resetDone.get := !contextFlush', 'io.trainReady := true.B', 'io.sramResetDone := true.B'), gated),
    'UBTB8-13': (R(f, 'e.valid && e.tag === s0_tag'), clear),
    'UBTB8-14': (R(f, 't1_allocate := !t1_hit && t1_actualTaken'), gated),
    'UBTB8-15': (R(f, 'entries.map(e => e.valid && e.tag === t1_tag)', 'entries(t1_updateIdx) := t1_updatedEntry'), A(f, 't0_hitT1Update')),
    'UBTB8-16': (clear, hit_clear, replace),
    'UBTB8-17': (replace, R(r, '(0 until NumEntries).map', 'v.bits := i.U')),
    'UBTB8-18': (gated, R(f, 'replacer.io.predTouch.valid := s1_hit && s1_fire', 'RegNext(t0_fire, false.B)')),
    'UBTB8-19': (replace, R(r, 'ReplacementPolicy.fromString', 'if (HasBpuFlush)')),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark, zero, nonzero, build_root, restored


@pytest.fixture(scope='module')
def ubtb_dut(tmp_path_factory):
    text = (build_root('MicroBtb') / 'rtl/MicroBtb.sv').read_text()
    import re
    retained = 't1_fire' if re.search(r'\b(?:reg|wire)\s+t1_fire\b', text) else 't1_fire_REG'
    assert re.search(r'\breg\s+' + retained + r'\s*;', text) or retained == 't1_fire'
    return make_dut('MicroBtb', tmp_path_factory, (r'entries_.*', r's1_hitOH', r't0_fire'),
                    extra={'observe_t1_fire': (1, retained)})


def _fast(index, *, taken=1):
    return {'io_enable': 1, 'io_fastTrain_valid': 1, 'io_fastTrain_bits_startPc_addr': 0x1000 + index * 32,
            'io_fastTrain_bits_branch_cfiPosition': 3,
            'io_fastTrain_bits_branch_target_addr': 0x8000 + index * 32,
            'io_fastTrain_bits_branch_attribute_branchType': 1,
            'io_fastTrain_bits_branch_taken': taken}


def _resolve(index, *, taken=1):
    return {'io_enable': 1, 'io_stageCtrl_t0_fire': 1, 'io_train_branches_0_valid': 1, 'io_train_branches_0_bits_mispredict': 1,
            'io_train_startPcVec_dup_0_0_addr': 0x1000 + index * 32,
            'io_train_branches_0_bits_cfiPosition': 3,
            'io_train_branches_0_bits_target_addr': 0x8000 + index * 32,
            'io_train_branches_0_bits_attribute_branchType': 1,
            'io_train_branches_0_bits_taken': taken}


def _lookup(index):
    return {'io_enable': 1, 'io_stageCtrl_s0_fire': 1, 'io_stageCtrl_s1_fire': 1,
            'io_startPc_addr': 0x1000 + index * 32}


@RTL
@pytest.mark.parametrize('source', ['fast', 'resolve', 'both'])
@pytest.mark.parametrize('pending_taken', [0, 1])
def test_rtl_train_flush_priority_and_relearn(ubtb_dut, request, source, pending_taken):
    mark(request, ['UBTB8-01', 'UBTB8-02', 'UBTB8-03', 'UBTB8-04', 'UBTB8-05', 'UBTB8-06',
                   'UBTB8-07', 'UBTB8-08', 'UBTB8-11', 'UBTB8-12', 'UBTB8-13', 'UBTB8-14',
                   'UBTB8-15', 'UBTB8-16'])
    train = _fast if source == 'fast' else _resolve
    def event(i, taken=1):
        result = train(i, taken=taken)
        if source == 'both':
            result |= _fast(i + 64, taken=1)
        return result
    cycles = [{'reset': 1}]
    for i in range(32):
        cycles += [event(i), {'io_enable': 1}]
    cycles += [_lookup(0), _lookup(0), event(40, pending_taken)]
    trigger = len(cycles)
    cycles += [{'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_enable': 0}]
    cycles += [event(100 + i) | {'io_enable': 0, 'io_bpuFlushing': 1} for i in range(16)]
    cycles += [_lookup(0), _lookup(0), event(0), {'io_enable': 1}, _lookup(0), _lookup(0)]
    if 'io_bpuFlushing' not in ubtb_dut.inputs:
        # MicroBtb never reads this BasePredictor input; enable provides isolation.
        cycles = [{key: value for key, value in event.items() if key != 'io_bpuFlushing'}
                  for event in cycles]
    samples = ubtb_dut.run(cycles)
    before, after = samples[trigger]
    restored(before, after, r'observe_entries_\d+_(?:tag|usefulCnt_value|slot1_(?:position|target|attribute_branchType))|observe_s1_hitOH')
    assert before['observe_t1_fire'] == 1  # Old T1 is legal on T=W.
    assert before['io_resetDone'] == 0
    zero(after, r'observe_entries_.*')
    assert after['observe_s1_hitOH'] == 0
    for before, after in samples[trigger + 1:trigger + 17]:
        assert before['observe_t0_fire'] == before['observe_t1_fire'] == 0
        assert before['io_prediction_bits_taken'] == 0
        if 'io_prediction_valid' in ubtb_dut.outputs:
            assert before['io_prediction_valid'] == 0
        assert before['io_resetDone'] == 1
        zero(after, r'observe_entries_.*')
    assert samples[trigger + 18][1]['io_prediction_bits_taken'] == 0
    if 'io_prediction_valid' in ubtb_dut.outputs:
        assert samples[trigger + 18][1]['io_prediction_valid'] == 0
    assert samples[-1][1]['io_prediction_bits_taken'] == 1
    if 'io_prediction_valid' in ubtb_dut.outputs:
        assert samples[-1][1]['io_prediction_valid'] == 1
    # Bpu consumes bits.taken; this whole-core specialization drops its unused
    # Valid.valid output. No replacement valid pin is fabricated.
    assert samples[-1][1]['io_prediction_bits_target_addr'] == 0x8000
    if source == 'both':
        # The returned target belongs to resolve(0), rather than fast(64).
        assert samples[-1][1]['io_prediction_bits_target_addr'] != _fast(64)['io_fastTrain_bits_branch_target_addr']


@RTL
def test_rtl_all_retained_entry_fields_have_nonreset_prestate(ubtb_dut, request):
    mark(request, ['UBTB8-01', 'UBTB8-02', 'UBTB8-07', 'UBTB8-16'])
    count = len([name for name in ubtb_dut.outputs if name.endswith('_usefulCnt_value')])
    assert count == 32
    cycles = [{'reset': 1}]
    for index in range(count):
        call = _fast(index) | {'io_fastTrain_bits_branch_attribute_branchType': 2,
                               'io_fastTrain_bits_branch_attribute_rasAction': 2}
        cycles += [call, {'io_enable': 1}]
    cycles += [_lookup(0), {'io_contextFlush': 1}]
    before, after = ubtb_dut.run(cycles)[-1]
    # All retained fields, including the RAS action, have a genuine old value.
    restored(before, after, r'observe_entries_.*|observe_s1_hitOH')
