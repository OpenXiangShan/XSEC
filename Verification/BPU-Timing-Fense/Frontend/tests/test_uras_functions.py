"""Current 8b59bf5 uras.md contracts and module RTL scenarios.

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

MODULE = 'uras'

f = 'bpu/ras/MicroRas.scala'
redirect = R(f, 'when(s3_override || io.hasRedirect)', 'when(io.hasRedirect)', 'isCanUse := false.B')
no_local_flush = A(f, 'when(contextFlush)', 'io.contextFlush.get', 'io.bpuFlushing.get', 'io.enable')
CASES = {
    'URAS8-01': (R(f, 'io.resetDone.get := true.B', 'io.sramResetDone := true.B', 'io.trainReady := true.B'),),
    'URAS8-02': (redirect, no_local_flush),
    'URAS8-03': (redirect, R(f, 's2_hasPush := false.B', 's2_hasPop := false.B', 's3_hasPush := false.B', 's3_hasPop := false.B')),
    'URAS8-04': (R(f, 'when(io.hasRedirect) { isCanUse := false.B'), no_local_flush),
    'URAS8-05': (R(f, 'when(io.stageCtrl.s1_fire && !s2_override && specPush)', 's2_retAddr := specPushAddr', 'when(io.stageCtrl.s2_fire)'),),
    'URAS8-06': (R(f, 'RegNext(io.hasRedirect, init = false.B)', 'Mux(redirectDelay1, false.B, true.B)'),),
    'URAS8-07': (R(f, 'specPush = io.specIn.attribute.isCall', 'specPop = io.specIn.attribute.isReturn'), no_local_flush),
    'URAS8-08': (R(f, 'io.specOut.isCanUse := isCanUse', 'io.specOut.retTarget := topRetAddr'), no_local_flush),
    'URAS8-09': (R(f, 'topRetAddr := io.fullRetAddr', 'isCanUse := true.B'), no_local_flush),
    'URAS8-10': (R(f, 'Mux(s3_realPush, s3_realPushAddr, io.fullRetAddr)'), no_local_flush),
    'URAS8-11': (R(f, 'private val s2_override = io.s2OverrideData.valid', 'private val s3_override = io.s3OverrideData.valid', 's2_retAddr := s2_realPushAddr'),),
    'URAS8-12': (R(f, '}.elsewhen(io.stageCtrl.s1_fire)', '}.elsewhen(io.stageCtrl.s2_fire)'), no_local_flush),
    'URAS8-13': (R(f, 'getCfiPcFromPosition(io.specIn.startPc, io.specIn.cfiPosition) + 2.U', 'topRetAddr := specPushAddr'),),
    'URAS8-14': (redirect, R(f, 'private val isCanUse = RegInit(false.B)', 'private val s2_hasPush = RegInit(false.B)')),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark, zero, nonzero, restored


@pytest.fixture(scope='module')
def uras_dut(tmp_path_factory):
    return make_dut('MicroRas', tmp_path_factory, (
        r's[23]_has(?:Push|Pop)', r's[23]_retAddr_addr', r'isCanUse', r'topRetAddr_addr', r'redirectDelay1'))


@RTL
@pytest.mark.parametrize('retained_main', [0, 0x4000])
@pytest.mark.parametrize('override_stage', [None, 2, 3])
def test_rtl_redirect_invalidation_and_neutral_window(uras_dut, request, retained_main, override_stage):
    mark(request, list(CASES))
    call = {'io_stageCtrl_s1_fire': 1, 'io_specIn_startPc_addr': 0x2000,
            'io_specIn_cfiPosition': 3, 'io_specIn_attribute_rasAction': 2}
    pulse = {'io_hasRedirect': 1, 'io_contextFlush': 1, 'io_bpuFlushing': 1,
             'io_specIn_attribute_rasAction': 2,
             'io_stageCtrl_s1_fire': 1, 'io_stageCtrl_s2_fire': 1, 'io_stageCtrl_s3_fire': 1}
    if override_stage:
        pulse |= {f'io_s{override_stage}OverrideData_valid': 1,
                  f'io_s{override_stage}OverrideData_bits_attribute_rasAction': 2,
                  f'io_s{override_stage}OverrideData_bits_startPc_addr': 0x3000}
    neutral = {'io_bpuFlushing': 1, 'io_stageCtrl_s1_fire': 1, 'io_stageCtrl_s2_fire': 1,
               'io_stageCtrl_s3_fire': 1, 'io_fullRetAddr_addr': retained_main}
    cycles = [{'reset': 1}, call, call | {'io_stageCtrl_s2_fire': 1}, {}, pulse]
    cycles += [neutral] * 8 + [dict(neutral, io_bpuFlushing=0), call, {},
                               {'io_contextFlush': 1, 'io_hasRedirect': 1}, {'reset': 1}]
    # MicroRas uses hasRedirect, rather than either inherited flush input.
    missing = {'io_contextFlush', 'io_bpuFlushing'} - uras_dut.inputs.keys()
    request.node.user_properties.append(('elided_inputs', ','.join(sorted(missing))))
    cycles = [{key: value for key, value in event.items() if key not in missing} for event in cycles]
    samples = uras_dut.run(cycles)
    restored(*samples[4], r'observe_s[23]_hasPush|observe_isCanUse')
    nonzero(samples[4][0], r'observe_s[23]_retAddr_addr')
    for before, after in samples:
        for name in ('io_resetDone', 'io_trainReady', 'io_sramResetDone'):
            if name in uras_dut.outputs:
                assert before[name] == after[name] == 1
    after = samples[4][1]
    zero(after, r'observe_s[23]_has(?:Push|Pop)')
    assert after['observe_isCanUse'] == 0
    assert after['observe_redirectDelay1'] == 1
    # Invalidation does not require clearing the retained address data.
    assert after['observe_topRetAddr_addr'] == samples[4][0]['observe_topRetAddr_addr']
    for _, after in samples[6:13]:
        zero(after, r'observe_s[23]_has(?:Push|Pop)')
        assert after['io_specOut_isCanUse'] == 1
        assert after['io_specOut_retTarget_addr'] == retained_main
    zero(samples[-2][1], r'observe_s[23]_has(?:Push|Pop)')
    assert samples[-2][1]['io_specOut_isCanUse'] == 0


@RTL
def test_rtl_redirect_clears_each_pending_pop(uras_dut, request):
    mark(request, ['URAS8-02', 'URAS8-03', 'URAS8-04', 'URAS8-14'])
    pop = {'io_stageCtrl_s1_fire': 1, 'io_specIn_attribute_rasAction': 1}
    # Pending pops legitimately keep isCanUse low. The push scenario above
    # separately proves isCanUse=1 -> 0; do not demand incompatible pre-states.
    samples = uras_dut.run([{'reset': 1}, pop,
                           pop | {'io_stageCtrl_s2_fire': 1}, {}, {},
                           {'io_hasRedirect': 1, 'io_stageCtrl_s1_fire': 1,
                            'io_stageCtrl_s2_fire': 1, 'io_specIn_attribute_rasAction': 1}])
    restored(*samples[-1], r'observe_s[23]_hasPop')
    zero(samples[-1][1], r'observe_s[23]_has(?:Push|Pop)')
