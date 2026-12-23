"""Interface protocol checks; violations are testbench errors, not RTL traps."""


def check_flush_protocol(events, *, minimum_window=256):
    trigger = None
    active_mask = None
    previous_window = False
    for tick, event in enumerate(events):
        context = bool(event.get('context'))
        window = bool(event.get('window'))
        if context:
            assert event.get('redirect') and event.get('stall') and window, (
                'contextFlush requires redirect, stall and bpuFlushing', tick)
            assert not previous_window, ('contextFlush must be a single pulse per window', tick)
            trigger, active_mask = tick, event.get('mask')
        if window:
            assert trigger is not None, ('window began without contextFlush', tick)
            assert event.get('stall'), ('window without stall', tick)
            assert event.get('mask') == active_mask, ('active mask changed inside window', tick)
        if previous_window and not window:
            assert tick - trigger >= minimum_window + 1, ('window released early', tick, trigger)
            trigger = active_mask = None
        previous_window = window
