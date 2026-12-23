"""Current 8b59bf5 commonhr.md contracts and module RTL scenarios.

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

MODULE = 'commonhr'

f = 'bpu/history/commonhr/CommonHR.scala'
rewrite = F(f, 'redirect.taken := false.B', 'redirect.meta := 0.U.asTypeOf(new CommonHRMeta)', condition='bpuFlushing')
raw = R(f, 'redirect := io.redirect')
done = R(f, 'io.resetDone.get := !contextFlush && !RegNext(contextFlush, false.B)')
CASES = {
    'CHR8-01': (rewrite, raw),
    'CHR8-02': (R(f, 'val r0_valid = redirect.valid'), raw),
    'CHR8-03': (R(f, 'redirect.meta', 'r1_redirect', 'r0_valid'),),
    'CHR8-04': (rewrite, R(f, 'imli', 'debugCommonHR')),
    'CHR8-05': (R(f, 'r1_redirect', 'r1_commonHR', 'commonHR :='),),
    'CHR8-06': (done,),
    'CHR8-07': (R(f, 'r1_valid', 'r0_valid', 'r1_commonHR'), rewrite),
    'CHR8-08': (R(f, 'writePtr', 'recoverPtr', 'enqPtr', 'predPtr'), A(f, 'when(contextFlush)')),
    'CHR8-09': (R(f, 'histQueue', 'recoverPtr'), A(f, 'histQueue.foreach(_ :=')),
    'CHR8-10': (R(f, 's0_fire', 's1_fire', 's2_fire', 's3_fire'), A(f, '&& !bpuFlushing')),
    'CHR8-11': (R(f, 's1_imliTaken', 'imli'), rewrite),
    'CHR8-12': (R(f, 's3_numHit', 'condHitMask', 'commonHR'),),
    'CHR8-13': (R(f, 'when(r0_valid)', 's2_override', 's3_override'),),
    'CHR8-14': (rewrite, raw),
    'CHR8-15': (R(f, 'RegEnable(redirect', 'r1_redirect'), rewrite),
    'CHR8-16': (R(f, 'io.s0_commonHR'), A(f, 'Mux(bpuFlushing')),
    'CHR8-17': (R(f, 'io.s3ResolveMeta'), A(f, 'when(contextFlush)')),
    'CHR8-18': (R(f, 's2_override', 's3_override', 'when(r0_valid)'), rewrite),
    'CHR8-19': (done, rewrite, A(f, 'histQueue.foreach(_ :=')),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark, zero, nonzero, group, restored


@pytest.fixture(scope='module')
def commonhr_dut(tmp_path_factory):
    return make_dut('CommonHR', tmp_path_factory, (
        r'(?:commonHR|debugCommonHR)_(?:ghr|bw)', r'imli', r'r1_valid',
        r'r1_redirect_(?:taken|meta_(?:ghr|bw|imli))'), extra={'observe_r0_valid': (1, 'io_redirect_valid')})


@RTL
@pytest.mark.parametrize('adjacent_old_redirect', [False, True])
def test_rtl_redirect_rewrite_and_two_cycle_completion(commonhr_dut, request, adjacent_old_redirect):
    mark(request, ['CHR8-01', 'CHR8-02', 'CHR8-03', 'CHR8-04', 'CHR8-05', 'CHR8-06',
                   'CHR8-07', 'CHR8-14', 'CHR8-15', 'CHR8-16', 'CHR8-19'])
    old = {'io_redirect_valid': 1, 'io_redirect_taken': 1,
           'io_redirect_attribute_branchType': 1, 'io_redirect_cfiPc_addr': 0x400,
           'io_redirect_target_addr': 0x300, 'io_redirect_meta_ghr': 0x55,
           'io_redirect_meta_bw': 0x13, 'io_redirect_meta_imli': 7}
    cycles = [{'reset': 1}, old, {}, {}, old if adjacent_old_redirect else {}]
    trigger = len(cycles)
    cycles += [old | {'io_contextFlush': 1, 'io_bpuFlushing': 1}]
    cycles += [{'io_bpuFlushing': 1}] * 3
    cycles += [old | {'io_bpuFlushing': 1}, {}, {}, {'reset': 1}]
    samples = commonhr_dut.run(cycles)
    restored(samples[trigger][0], samples[trigger + 2][0],
             r'observe_(?:commonHR|debugCommonHR)_(?:ghr|bw)|observe_imli')
    before, after = samples[trigger]
    assert before['observe_r0_valid'] == 1
    assert before['io_resetDone'] == after['io_resetDone'] == 0
    restored(before, after, r'observe_r1_redirect_(?:taken|meta_(?:ghr|bw|imli))')
    assert after['observe_imli'] == 0
    zero(after, r'observe_r1_redirect_(?:taken|meta_(?:ghr|bw|imli))')
    assert samples[trigger + 1][0]['observe_r1_valid'] == 1
    assert samples[trigger + 1][0]['io_resetDone'] == 0
    assert samples[trigger + 2][0]['io_resetDone'] == 1
    zero(samples[trigger + 2][0], r'observe_(?:commonHR|debugCommonHR)_(?:ghr|bw)')
    # Final window redirect is captured before E, so r1 must use its rewritten payload at E.
    zero(samples[-2][1], r'observe_(?:commonHR|debugCommonHR)_(?:ghr|bw)')


@pytest.fixture(scope='module')
def commonhr_queue_dut(tmp_path_factory):
    return make_dut('CommonHR', tmp_path_factory, (
        r'(?:commonHR|debugCommonHR)_(?:ghr|bw)', r'imli', r'r1_valid',
        r's[123]_commonHR_.*', r's[123]_imli', r'histQueue_.*',
        r'(?:enqPtr|predPtr|writePtr|recoverPtr)_(?:flag|value)', r'diffCommonHR'))


class _SequentialHistoryPipeline:
    """The real BPU fire/redirect equations for a single FTQ prediction lane."""
    def __init__(self):
        self.valid = [False, False, False]
        self.pc = [0, 0, 0]
        self.next_pc = 0x2000

    def event(self, *, ready=True, redirect=None, flushing=False, trigger=False):
        s1, s2, s3 = self.valid
        fire1, fire2, fire3 = s1 and ready, s2, s3
        fire0 = bool(not s1 or fire1 or redirect)
        issue = redirect['io_redirect_target_addr'] if redirect else self.pc[0] + 32 if s1 else self.next_pc
        event = {'io_stageCtrl_s0_fire': int(fire0), 'io_stageCtrl_s1_fire': int(fire1),
                 'io_stageCtrl_s2_fire': int(fire2), 'io_stageCtrl_s3_fire': int(fire3),
                 'io_s0_startPc_addr': issue, 'io_bpuFlushing': int(flushing),
                 'io_contextFlush': int(trigger)}
        for stage in (2, 3):
            event[f'io_s{stage}Update_startPc_addr'] = self.pc[stage-1]
            event[f'io_s{stage}Update_prediction_target_addr'] = self.pc[stage-1] + 32
            event[f'io_s{stage}Update_prediction_cfiPosition'] = 31
        if redirect:
            event |= redirect
        old_pc = self.pc[:]
        self.valid = [fire0 or (s1 and not fire1 and not redirect),
                      fire1 and not redirect, fire2 and not redirect]
        if fire0:self.pc[0] = issue
        if fire1:self.pc[1] = old_pc[0]
        if fire2:self.pc[2] = old_pc[1]
        if fire0:self.next_pc = issue + 32
        return event


def _history_redirect(target):
    return {'io_redirect_valid': 1, 'io_redirect_taken': 1,
            'io_redirect_attribute_branchType': 1, 'io_redirect_cfiPc_addr': target + 0x100,
            'io_redirect_target_addr': target, 'io_redirect_meta_ghr': 0x55,
            'io_redirect_meta_bw': 0x13, 'io_redirect_meta_imli': 7}


@RTL
@pytest.mark.parametrize('late_redirects', [False, True])
def test_rtl_commonhr_wrapped_queue_long_stall_and_new_context(commonhr_queue_dut, request, late_redirects):
    mark(request, ['CHR8-01', 'CHR8-02', 'CHR8-05', 'CHR8-06', 'CHR8-08', 'CHR8-09',
                   'CHR8-10', 'CHR8-11', 'CHR8-12', 'CHR8-14', 'CHR8-15', 'CHR8-16',
                   'CHR8-17', 'CHR8-18', 'CHR8-19'])
    pipeline = _SequentialHistoryPipeline()
    with commonhr_queue_dut.session() as sim:
        sim.step({'reset': 1})
        sim.step(pipeline.event(redirect=_history_redirect(0x2000)))
        wraps = set()
        for tick in range(96):
            sim.step(pipeline.event(ready=tick % 7 != 0))
            wraps.add(sim.last[1]['observe_writePtr_flag'])
        assert wraps == {0, 1}
        nonzero(sim.last[1], r'observe_commonHR_(?:ghr|bw)')
        old_snapshots = sim.last[1]
        old_slots = group(sim.last[1], r'observe_histQueue_\d+_(?:ghr|bw)')
        assert sum(value != 0 for value in old_slots.values()) >= 8
        event = pipeline.event(redirect=_history_redirect(0x4000), flushing=True, trigger=True)
        before, after = sim.step(event)
        assert before['io_resetDone'] == after['io_resetDone'] == 0
        for offset in range(1, 361):
            redirect = _history_redirect(0x4000 + offset * 64) if late_redirects and offset in (20,21,80,299) else None
            # A held S1 request spans E=300 and drains only after E+30.
            ready = not (280 <= offset < 330) and offset % 7 != 0
            event = pipeline.event(ready=ready, redirect=redirect, flushing=offset < 300)
            before, after = sim.step(event)
            assert before['io_resetDone'] == int(offset >= 2)
            zero(before, r'io_s0_commonHR_(?:ghr|bw)|io_s0_imli')
            if offset >= 2:
                zero(before, r'observe_(?:commonHR|debugCommonHR)_(?:ghr|bw)|observe_imli')
            if offset == 3:
                restored(old_snapshots, before, r'observe_s[123]_commonHR_(?:ghr|bw)')
            if event['io_stageCtrl_s3_fire']:
                zero(before, r'io_s3ResolveMeta_(?:ghr|bw|imli)|io_s3DedupHitMask_\d+')
            if event['io_stageCtrl_s0_fire']:
                ptr = lambda name: before[f'observe_{name}_value'] + 8 * before[f'observe_{name}_flag']
                assert (ptr('writePtr') - ptr('predPtr')) % 16 <= 3
                assert (ptr('predPtr') - ptr('recoverPtr')) % 16 <= 2
        # An ordinary post-window redirect must once again recover its real history.
        sim.step(pipeline.event(redirect=_history_redirect(0x9000)))
        for tick in range(64):
            sim.step(pipeline.event(ready=tick % 5 != 0))
        assert sim.last[1]['observe_commonHR_ghr'] == 0xAB
        assert sim.last[1]['observe_commonHR_bw'] == 0x27
        sim.step(pipeline.event(redirect=_history_redirect(0xA000), flushing=True, trigger=True))
        for _ in range(8):sim.step(pipeline.event(flushing=True))
        zero(sim.last[1], r'observe_(?:commonHR|debugCommonHR)_(?:ghr|bw)|observe_imli')
        sim.step({'reset': 1})
        zero(sim.last[1], r'observe_(?:commonHR|debugCommonHR)_(?:ghr|bw)|observe_imli')
