"""BPU v3 controller contract, expressed using the trigger-cycle deadline.

DefaultConfig has minWindow=256: T+256 is still protected, T+257 is
first allowed release. This reference never learns the deadline from DUT output.
"""
from __future__ import annotations

DEFAULT_MIN_WINDOW = 256


def check_controller_trace(cycles, samples, *, min_window=DEFAULT_MIN_WINDOW):
    assert min_window >= 2
    state = mask = 0
    trigger = None
    visited = set()
    releases = []
    for tick, (inputs, (before, after)) in enumerate(zip(cycles, samples, strict=True)):
        if inputs.get('reset'):
            state = mask = 0
            trigger = None
            # Both synchronous and asynchronous generated resets are supported.
            assert after['observe_state'] == 0, (tick, 'reset state', after)
            assert after['io_activeFlushMask'] == 0, (tick, 'reset mask', after)
            continue
        visited.add(state)
        context = int(state == 1 and bool(inputs.get('io_redirectEn')))
        expected = {'observe_state': state, 'io_contextFlush': context,
                    'io_bpuFlushing': int(bool(context) or state == 2),
                    'io_activeFlushMask': mask}
        for name, value in expected.items():
            assert before[name] == value, (
                'BPU v3 controller before edge', tick, name, before[name], value,
                'trigger', trigger, 'minWindow', min_window)
        next_state = state
        if state == 0 and inputs.get('io_flush') and inputs.get('io_bpuFlushEn'):
            next_state, mask = 1, inputs.get('io_flushMask', 0)
        elif context:
            next_state, trigger = 2, tick
        elif state == 2:
            assert trigger is not None
            if inputs.get('io_resetDone') and tick - trigger >= min_window:
                next_state = 3
                releases.append({'trigger': trigger, 'completion_edge': tick,
                                 'release_cycle': tick + 1, 'mask': mask})
        elif state == 3:
            next_state = 0
        assert after['observe_state'] == next_state, (
            'BPU-04: controller exit requires resetDone AND minimum window',
            {'cycle': tick, 'trigger_cycle': trigger, 'min_window': min_window,
             'earliest_completion_edge': None if trigger is None else trigger + min_window,
             'expected_state': next_state, 'actual_state': after['observe_state'],
             'resetDone': inputs.get('io_resetDone', 0), 'sample': after})
        assert after['io_activeFlushMask'] == mask, (tick, 'active mask', after, mask)
        state = next_state
    return {'visited_states': sorted(visited), 'releases': releases,
            'min_window': min_window}
