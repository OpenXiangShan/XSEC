"""Current 8b59bf5 ras.md contracts and module RTL scenarios.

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

MODULE = 'ras'

f = 'bpu/ras/Ras.scala'
s = 'bpu/ras/RasStack.scala'
clear = F(s, 'commitStack.foreach', 'specQueue.foreach', 'specNos.foreach', 'timingTop := 0.U.asTypeOf(new RasEntry)', condition='io.contextFlush.get')
ptr = F(s, 'nsp := 0.U', 'ssp := 0.U', 'sctr := 0.U', 'tosr := RasPtr(true.B, (SpecQueueSize - 1).U)', 'tosw := RasPtr(false.B, 0.U)', 'bos := RasPtr(false.B, 0.U)', condition='io.contextFlush.get')
keep = K(s, 'writeBypassEntry :=', 'writeBypassNos :=', 'specNearOverflowed :=', condition='io.contextFlush.get')
CASES = {
    'RAS8-01': (clear,),
    'RAS8-02': (ptr,),
    'RAS8-03': (clear,),
    'RAS8-04': (R(s, 'io.spec.popAddr := timingTop.retAddr'), A(s, 'Mux(io.contextFlush.get')),
    'RAS8-05': (clear, R(f, 'io.resetDone.get := !io.contextFlush.get', 'io.sramResetDone := true.B', 'io.trainReady := true.B')),
    'RAS8-06': (R(f, 'stack.spec', 'io.enable', 'specPush', 'specPop'),),
    'RAS8-07': (clear, R(s, 'realPush', 'RegNext')),
    'RAS8-08': (clear, ptr, R(f, 'commitValid')),
    'RAS8-09': (R(f, 'io.commit.valid && io.enable'),),
    'RAS8-10': (R(f, 'stack.redirect.valid', 'io.enable', 'RegNext'),),
    'RAS8-11': (keep, R(s, 'writeBypassValid', 'timingTop')),
    'RAS8-12': (ptr, keep, R(s, 'specNearOverflowed', 'RegNext')),
    'RAS8-13': (R(s, 'when(realPush)', 'realWriteEntry'), keep),
    'RAS8-14': (clear, ptr, R(f, 'io.enable')),
    'RAS8-15': (R(f, 'stack.redirect.valid', 'io.enable'),),
    'RAS8-16': (R(f, 'RegNext', 'stack.redirect.valid', 'io.enable'), A(f, 'epoch')),
    'RAS8-17': (R(f, 'stack.spec', 'commitValid', 'stack.redirect'), R(s, 'realPush')),
    'RAS8-18': (clear, ptr, R(s, 'RegInit')),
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
    dut = make_dut('Ras', tmp_path_factory)
    done_trace(dut, latency=1)


from bpu8.runtime import build_root, driver, mark, zero, nonzero, group, restored, RestoreCoverage


@pytest.fixture(scope='module')
def ras_state_dut(tmp_path_factory):
    root = build_root('Ras')
    child = driver().scalar_observations('RasStack', (
        r'commitStack_.*', r'specQueue_.*', r'specNos_.*',
        r'nsp|ssp|sctr', r'(?:tosr|tosw|bos)_(?:flag|value)',
        r'timingTop_.*', r'writeBypassValid', r'writeBypassEntry_.*',
        r'specNearOverflowed', r'realPush'), root)
    observations = {name: (width, 'RasStack.' + path) for name, (width, path) in child.items()}
    observations.update({
        'observe_commitValid': (1, 'commitValid'),
        'observe_stackRedirect': (1, 'RasStack.io_redirect_valid'),
        'observe_specPush': (1, 'RasStack.io_spec_pushValid'),
        'observe_specPop': (1, 'RasStack.io_spec_popValid'),
        'observe_specFire': (1, 'RasStack.io_spec_fire'),
    })
    return make_dut('Ras', tmp_path_factory, extra=observations)


def _ras_initial(sample):
    zero(sample, r'observe_(?:commitStack_.*|specQueue_.*|specNos_.*|nsp|ssp|sctr|timingTop_.*)')
    for pointer in ('tosw', 'bos'):
        assert sample[f'observe_{pointer}_flag'] == sample[f'observe_{pointer}_value'] == 0
    assert sample['observe_tosr_flag'] == 1
    assert sample['observe_tosr_value'] == 31
    assert sample['io_topRetAddr_addr'] == sample['io_redirectMeta_topRetAddr_addr'] == 0


def _ras_call(pc):
    return {'io_enable': 1, 'io_specIn_valid': 1, 'io_specIn_bits_attribute_rasAction': 2,
            'io_specIn_bits_startPc': pc, 'io_specIn_bits_cfiPosition': 3}


def _ras_commit(meta, action=2):
    return {'io_enable': 1, 'io_commit_valid': 1, 'io_commit_bits_meta_attribute_rasAction': action,
            **{f'io_commit_bits_meta_ras_{field}': meta[f'io_commitMeta_{field}']
               for field in ('ssp', 'tosw_flag', 'tosw_value')}}


@RTL
@pytest.mark.parametrize('pending_commit', [False, True])
def test_rtl_ras_full_nonzero_storage_pending_writes_and_two_flushes(ras_state_dut, request, pending_commit):
    # This closes more storage and pipeline obligations than the old timing smoke.
    # Normal return/redirect arbitration and all counter corner cases remain separate.
    mark(request, ['RAS8-01', 'RAS8-02', 'RAS8-03', 'RAS8-04', 'RAS8-05',
                   'RAS8-06', 'RAS8-07', 'RAS8-08', 'RAS8-09', 'RAS8-10',
                   'RAS8-11', 'RAS8-13', 'RAS8-14', 'RAS8-17', 'RAS8-18'])
    dut = ras_state_dut
    with dut.session() as sim:
        sim.step({'reset': 1})
        sim.step({'io_enable': 1})
        for transaction in range(49):
            before, _ = sim.step(_ras_call(0x10000 + transaction * 64))
            sim.step({'io_enable': 1})  # realPush writes the speculative entry.
            sim.step(_ras_commit(before))
            sim.step({'io_enable': 1})  # commitValid writes the committed entry.
        sample = sim.last[1]
        # Every physical slot, including both ends, must hold real old-context data.
        assert len(group(sample, r'observe_commitStack_\d+_retAddr_addr')) == 16
        assert all(group(sample, r'observe_commitStack_\d+_retAddr_addr').values())
        assert len(group(sample, r'observe_specQueue_\d+_retAddr_addr')) == 32
        assert all(group(sample, r'observe_specQueue_\d+_retAddr_addr').values())
        nonzero(sample, r'observe_specNos_.*')
        nonzero(sample, r'observe_(?:nsp|ssp|tosw_value|bos_value)')
        prior_meta, _ = sim.step(_ras_call(0x17000))
        sim.step({'io_enable': 1})  # This call is outstanding until W-1.
        # W=T: an old speculative write and optionally a delayed commit are due on T.
        event = _ras_call(0x18000)
        if pending_commit:
            event |= _ras_commit(prior_meta)
        sim.step(event)
        before, after = sim.step({'io_contextFlush': 1, 'io_redirect_valid': 1,
                                  'io_redirect_bits_cfiPc_addr': 0x2000,
                                  'io_redirect_bits_attribute_rasAction': 2,
                                  'io_redirect_bits_meta_ras_ssp': 9,
                                  'io_redirect_bits_meta_ras_tosw_value': 13,
                                  'io_redirect_bits_meta_ras_tosr_value': 12})
        assert before['observe_realPush'] == 1
        assert before['observe_commitValid'] == int(pending_commit)
        assert before['io_topRetAddr_addr'] != 0  # No combinational clear is required on T.
        assert before['io_resetDone'] == 0
        _ras_initial(after)
        restored(before, after, r'observe_(?:commitStack_\d+|specQueue_\d+)_retAddr_addr')
        for tick in range(300):
            event = {'io_commit_valid': 1, 'io_commit_bits_meta_attribute_rasAction': 2,
                     'io_specIn_valid': 1, 'io_specIn_bits_attribute_rasAction': 0,
                     'io_redirect_valid': int(tick % 5 == 0),
                     'io_redirect_bits_attribute_rasAction': 2,
                     'io_redirect_bits_cfiPc_addr': 0x4000 + tick}
            before, after = sim.step(event)
            _ras_initial(after)
            assert before['observe_realPush'] == before['observe_commitValid'] == 0
            assert before['observe_stackRedirect'] == 0
            assert before['observe_specPush'] == before['observe_specPop'] == before['observe_specFire'] == 0
            assert before['io_resetDone'] == 1
        # A new call is learned from its own PC, with no old target reappearance.
        before, after = sim.step(_ras_call(0x30000))
        assert after['io_topRetAddr_addr'] == (0x30000 + 8) >> 1
        sim.step({'io_enable': 1})
        sim.step(_ras_commit(before))
        sim.step({'io_enable': 1})
        nonzero(sim.last[1], r'observe_commitStack_.*_retAddr_addr')
        sim.step({'io_contextFlush': 1})
        _ras_initial(sim.last[1])
        sim.step({'reset': 1})
        _ras_initial(sim.last[1])


@RTL
def test_rtl_ras_each_counter_and_pointer_restores_initial_value(ras_state_dut, request):
    """Repeated calls seed counters; shifted queues cover every physical slot."""
    import json
    mark(request, ['RAS8-01', 'RAS8-03', 'RAS8-04', 'RAS8-05', 'RAS8-06', 'RAS8-08', 'RAS8-11'])
    dut = ras_state_dut
    with dut.session() as sim:
        _, initial = sim.step({'reset': 1})
        _ras_initial(initial)  # Validate the oracle, including tosr=(true,31).
        targets = group(initial, r'observe_(?:commitStack_.*|specQueue_.*|specNos_.*|nsp|ssp|sctr|timingTop_.*|(?:tosr|tosw|bos)_(?:flag|value))')
        coverage = RestoreCoverage(targets)
        for padding, transactions, with_pop in ((0, 41, False), (1, 57, False), (1, 32, True)):
            sim.step({'reset': 1})
            sim.step({'io_enable': 1})
            pcs = ([0x8000] if padding else [])
            # Each distinct return address is called twice, leaving a nonzero
            # compressed count in every committed slot. The odd extra call
            # changes which speculative physical slots hold the second call.
            pcs += [0x10000 + index * 64 for index in range(transactions) for _ in range(2)]
            for pc in pcs:
                meta, _ = sim.step(_ras_call(pc))
                sim.step({'io_enable': 1})
                sim.step(_ras_commit(meta))
                sim.step({'io_enable': 1})
            if with_pop:
                # Straight pushes always store predecessor value 0 in slot 1.
                # A real return before reusing that slot gives it a different
                # predecessor, proving that field can also be restored.
                sim.step({'io_enable': 1, 'io_specIn_valid': 1,
                          'io_specIn_bits_attribute_rasAction': 1})
                sim.step({'io_enable': 1})
                meta, _ = sim.step(_ras_call(0x20000))
                sim.step({'io_enable': 1})
                sim.step(_ras_commit(meta))
                sim.step({'io_enable': 1})
            before, after = sim.step({'io_contextFlush': 1})
            _ras_initial(after)
            coverage.check(before, after)
        witnesses = coverage.require_complete()
        (dut.directory / 'counter-pointer-clear-transitions.json').write_text(json.dumps(witnesses, indent=2) + '\n')


@RTL
@pytest.mark.parametrize('seed', range(8))
def test_rtl_postflush_ras_against_abstract_call_return_stack(ras_state_dut, request, seed):
    """Independent software stack, within physical capacity, with real delayed commits."""
    import random
    mark(request, ['RAS8-03','RAS8-14','RAS8-17','RAS8-18'])
    rand=random.Random(seed)
    with ras_state_dut.session() as sim:
        sim.step({'reset':1});sim.step({'io_enable':1})
        for index in range(8):
            before,_=sim.step(_ras_call(0x8000+index*64))
            sim.step({'io_enable':1});sim.step(_ras_commit(before));sim.step({'io_enable':1})
        nonzero(sim.last[1],r'observe_commitStack_.*_retAddr_addr')
        sim.step({'io_contextFlush':1})
        for _ in range(300):
            sim.step();_ras_initial(sim.last[1])
        for epoch,operations in enumerate((400,64)):
            stack=[]
            for tick in range(operations):
                push=not stack or (len(stack)<12 and rand.random()<0.57)
                pc=0x10000+epoch*0x10000+rand.randrange(4)*64
                if push and stack and rand.random()<0.4:pc=stack[-1]*2-8
                event={'io_enable':1,'io_specIn_valid':1,
                       'io_specIn_bits_attribute_rasAction':2 if push else 1,
                       'io_specIn_bits_startPc':pc,'io_specIn_bits_cfiPosition':3}
                before,after=sim.step(event)
                if stack:
                    assert before['io_topRetAddr_addr']==stack[-1],('before',seed,epoch,tick)
                if push:stack.append((pc+8)>>1)
                else:stack.pop()
                if stack:
                    assert after['io_topRetAddr_addr']==stack[-1],('after',seed,epoch,tick)
                sim.step({'io_enable':1})
                sim.step(_ras_commit(before,2 if push else 1));sim.step({'io_enable':1})
                if stack:
                    assert sim.last[1]['io_topRetAddr_addr']==stack[-1],('committed',seed,epoch,tick)
            sim.step({'io_contextFlush':1})
            for _ in range(3):sim.step();_ras_initial(sim.last[1])
        sim.step({'reset':1});_ras_initial(sim.last[1])
