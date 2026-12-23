"""Current 8b59bf5 fallthrough.md contracts and module RTL scenarios.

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

MODULE = 'fallthrough'

f = 'bpu/FallThroughPredictor.scala'
sequential = R(f, 'io.prediction.taken := false.B', 'io.prediction.attribute := BranchAttribute.None')
pc = R(f, 'RegEnable(s0_startPc, s0_fire)', 'private val s0_fire = io.stageCtrl.s0_fire')
no_flush = A(f, 'contextFlush', 'bpuFlushing')
CASES = {
    'FT8-01': (sequential, R(f, 'io.prediction.target := s1_fallThroughPc')),
    'FT8-02': (R(f, 'getAlignedPc(s1_startPc + FetchBlockSize.U)'),),
    'FT8-03': (R(f, 'isCrossPage(s1_startPc, s1_nextBlockAlignedPc)', 'getPageAlignedAddr(s1_nextBlockAlignedPc)'),),
    'FT8-04': (R(f, '(FetchBlockInstNum - 1).U', '~(s1_nextBlockAlignedPc - s1_nextPageAlignedPc)'),),
    'FT8-05': (pc,),
    'FT8-06': (R(f, 'io.resetDone.get := true.B', 'io.sramResetDone := true.B', 'io.trainReady := true.B'),),
    'FT8-07': (no_flush, pc),
    'FT8-08': (no_flush, A(f, 'io.enable'), pc),
    'FT8-09': (no_flush, pc),
    'FT8-10': (A(f, 'io.train.', 'RegInit'), pc),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark


@pytest.fixture(scope='module')
def fallthrough_dut(tmp_path_factory):
    return make_dut('FallThroughPredictor', tmp_path_factory)


@RTL
@pytest.mark.parametrize('offset', [0, 2, 16, 30, 32, 48, 62, 0xFC0, 0xFD0, 0xFE0, 0xFF0, 0xFFE])
def test_rtl_sequential_pc_and_flush(fallthrough_dut, request, offset):
    """Check accepted byte PCs, halfword port encoding, stalls and both flush edges."""
    dut = fallthrough_dut
    mark(request, ['FT8-01', 'FT8-02', 'FT8-03', 'FT8-04', 'FT8-05', 'FT8-06', 'FT8-07', 'FT8-08', 'FT8-09', 'FT8-10'])
    first, second = 0x80000000 + offset, 0x80002020
    cycles = [
        {'reset': 1},
        {'io_enable': 1, 'io_stageCtrl_s0_fire': 1, 'io_startPc_addr': first >> 1},
        {'io_enable': 1, 'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_startPc_addr': second >> 1},
        *[{'io_enable': 1, 'io_bpuFlushing': 1, 'io_stageCtrl_s1_fire': 1, 'io_startPc_addr': second >> 1}] * 8,
        {'io_enable': 1, 'io_startPc_addr': second >> 1},
        {'io_enable': 1, 'io_stageCtrl_s0_fire': 1, 'io_startPc_addr': second >> 1},
        {'io_enable': 1},
    ]
    if 'reset' not in dut.inputs:
        cycles[0] = {}  # Its sole PC register has no reset behavior.
    # Whole-core elaboration prunes unused inputs. Only these documented,
    # functionally unread controls may be absent; ModuleDut remains strict.
    allowed = {'io_enable', 'io_contextFlush', 'io_bpuFlushing', 'io_stageCtrl_s1_fire'}
    missing = set().union(*(event.keys() - dut.inputs.keys() for event in cycles))
    assert missing <= allowed, missing
    request.node.user_properties.append(('elided_inputs', ','.join(sorted(missing))))
    cycles = [{key: value for key, value in event.items() if key not in missing} for event in cycles]
    samples = dut.run(cycles)
    retained_pc = None
    for event, (_, after) in zip(cycles, samples, strict=True):
        # Removed constant outputs receive source/structure evidence only.
        for name in ('io_resetDone', 'io_sramResetDone', 'io_trainReady'):
            if name in dut.outputs:
                assert after[name] == 1
        if event.get('io_stageCtrl_s0_fire'):
            retained_pc = event['io_startPc_addr'] << 1
        if retained_pc is None:
            continue  # RegEnable PC has no reset value contract.
        next_block = (retained_pc + 64) & ~31
        target = next_block if (retained_pc >> 12) == (next_block >> 12) else next_block & ~0xFFF
        aligned_start = retained_pc & ~31
        position = (target - aligned_start) // 2 - 1
        assert after['io_prediction_target_addr'] == target >> 1
        assert after['io_prediction_cfiPosition'] == position
        for name in ('io_prediction_taken', 'io_prediction_attribute_branchType',
                     'io_prediction_attribute_rasAction'):
            if name in dut.outputs:
                assert after[name] == 0
