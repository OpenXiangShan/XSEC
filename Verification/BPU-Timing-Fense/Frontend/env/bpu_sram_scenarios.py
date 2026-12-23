"""Physical SRAM scan checks using the existing generated MBIST input ports.

MBIST only seeds old physical content before a context flush. All MBIST
controls are removed before the pulse; the production scanner does the clear.
The source does not gain synthetic reset or data-write paths.
"""
from __future__ import annotations

from .bpu_rtl_dut import ModuleDut, memory_observations


def make_scan_dut(module, directory):
    return ModuleDut(module, directory, memory_observations(module))


def check_buffer_boundary(dut, *, rows: int, seed: dict, hold: dict, allow_trigger_write: bool,
                          trigger_extra: dict | None = None):
    """Seed via normal updates, flush queued/shadow writes, then rewrite."""
    memories = [name for name in dut.outputs if name.startswith('observe_memory_')]
    initialization = [{'reset': 1}] * 2 + [{}] * (rows + 4)
    quiet = {'io_req_bits_readIndex': 1} if 'io_train_t0_trainIndex_bits' in dut.inputs else {}
    warmup = [seed] * 2 + [quiet] * 16
    queued_seed = dict(seed)
    queued_hold = dict(hold)
    # Keep the first address as a clean shadow and queue a DIFFERENT address.
    # Repeating the already-written payload would be suppressed by hitWritten
    # and would never establish the required pending-write precondition.
    if 'io_update_startPc_addr' in dut.inputs:
        queued_seed['io_update_startPc_addr'] = 2
        queued_hold['io_req_bits_startPc_addr'] = 2
    elif 'io_train_t0_trainIndex_bits' in dut.inputs:
        queued_seed['io_train_t0_trainIndex_bits'] = 1
        queued_hold['io_req_bits_readIndex'] = 1
    else:
        addresses = [name for name in dut.inputs if name.endswith('setIdx')
                     and ('write' in name.lower() or name.startswith('io_update'))]
        assert addresses, (dut.module, 'cannot address the pending-write stimulus')
        for name in addresses:
            queued_seed[name] = 1
    queued = [queued_seed | queued_hold] * 3
    if 'io_train_t0_trainIndex_bits' in dut.inputs:
        # The latest update cleans the previous matching slot. Give the
        # dequeue pointer one held-read cycle to advance to the dirty head;
        # its tryWrite must actually be valid on the flush boundary.
        queued.append(queued_hold)
    trigger = {'io_contextFlush': 1, 'io_bpuFlushing': 1} | (trigger_extra or {})
    window = [{'io_bpuFlushing': 1}] * (rows + 8)
    tail = [{}] * 2 + [seed] * 2 + [{}] * 16
    samples = dut.run(initialization + warmup + queued + [trigger] + window + tail)
    t = len(initialization) + len(warmup) + len(queued)
    assert any(samples[t][0][name] for name in memories), (dut.module, 'normal update failed to seed SRAM')
    buffer = [name for name in dut.outputs if name.startswith('observe_buffer_')]
    dirty = [name for name in buffer if 'dirty' in name.lower()]
    assert dirty and any(samples[t][0][name] for name in dirty), (dut.module, 'no pending dirty write at T')
    writes = [name for name in dut.outputs if name.startswith('observe_write_handshake_')]
    assert writes, (dut.module, 'normal SRAM write handshake is not observable')
    if allow_trigger_write:
        assert any(samples[t][0][name] for name in writes), (dut.module, 'no permitted old write at T')
    else:
        assert not any(samples[t][0][name] for name in writes), (dut.module, 'T-cycle write must be blocked')
    assert not any(samples[t][1][name] for name in buffer), (dut.module, 'buffer not cleared at T edge')
    # A T-cycle old dequeue is permitted for all but ITTAGE. Do not assert
    # SRAM is empty until its own scan has completed.
    for before, after in samples[t + rows + 1:t + len(window) + 1]:
        assert all(after[name] == 0 for name in memories), (dut.module, 'late old writeback')
        assert not any(before[name] for name in writes), (dut.module, 'write handshake after local done')
    assert any(samples[-1][1][name] for name in memories), (dut.module, 'same-address shadow suppressed the new write')


def check_utage_scan_boundary(dut, *, rows: int, seed: dict, hold: dict) -> None:
    """Exercise UTAGE-04/05's normal read/write acceptance at the flush edge.

    The ordinary lookup is deliberately held high on T and throughout the
    reset window.  The SRAM must expose the request but accept neither read
    nor write while reset scanning owns the macro.  A dirty shadow write is
    allowed on T itself and must be blocked from T+1 onward.
    """
    memories = [name for name in dut.outputs if name.startswith('observe_memory_')]
    assert len(memories) == 4 and set(dut.outputs[n] for n in memories) == {rows}
    read_handshakes = [n for n in dut.outputs if n.startswith('observe_read_handshake_')]
    write_handshakes = [n for n in dut.outputs if n.startswith('observe_write_handshake_')]
    assert len(read_handshakes) == len(write_handshakes) == 4, (dut.module, read_handshakes, write_handshakes)
    initialization = [{'reset': 1}] * 2 + [{}] * (rows + 4)
    warmup = [seed] * 2 + [{}] * 8
    queued_seed = dict(seed)
    queued_hold = dict(hold)
    queued_seed['io_train_t0_trainIndex_bits'] = 1
    queued_hold['io_req_bits_readIndex'] = 1
    queued = [queued_seed | queued_hold] * 3 + [queued_hold]
    trigger = {'io_contextFlush': 1, 'io_bpuFlushing': 1} | queued_hold
    window = [{'io_bpuFlushing': 1} | queued_hold for _ in range(rows + 8)]
    tail = [{}] * 2 + [seed] * 2 + [{}] * 16
    samples = dut.run(initialization + warmup + queued + [trigger] + window + tail)
    t = len(initialization) + len(warmup) + len(queued)
    before_t, after_t = samples[t]
    assert any(before_t[n] for n in memories), (dut.module, 'SRAM was not seeded')
    assert any(before_t[n] for n in write_handshakes), (dut.module, 'no dirty writeback accepted at T')
    # The read request is present, but the simultaneous old write/reset owns
    # the macro, so no ordinary read handshake may occur at the boundary.
    assert not any(before_t[n] for n in read_handshakes), (dut.module, 'ordinary read accepted on T')
    assert not any(after_t[n] for n in read_handshakes + write_handshakes), (dut.module, 'handshake survived T')
    assert all(after_t[n] == 0 for n in memories), (dut.module, 'T-edge scan did not clear first row')
    for before, after in samples[t + 1:t + len(window) + 1]:
        assert not any(before[n] for n in read_handshakes + write_handshakes)
        assert not any(after[n] for n in read_handshakes + write_handshakes)
        assert all(after[n] == 0 for n in memories), (dut.module, 'late writeback restored cleared SRAM')
    assert any(samples[-1][1][n] for n in memories), (dut.module, 'post-flush rewrite did not reach SRAM')


def check_utage_read_backpressure(dut, *, rows: int, seed: dict, hold: dict) -> None:
    """Keep an ordinary lookup active while the physical scan owns the SRAM.

    The dirty-write boundary is intentionally covered by ``check_buffer_boundary``
    with its original timing.  This companion run adds the A0 request and checks
    the actual SRAM handshake signals during T+1..T+128, where reset scanning
    must back-pressure both normal reads and writes.
    """
    memories = [name for name in dut.outputs if name.startswith('observe_memory_')]
    reads = [name for name in dut.outputs if name.startswith('observe_read_handshake_')]
    writes = [name for name in dut.outputs if name.startswith('observe_write_handshake_')]
    assert len(memories) == 4 and set(dut.outputs[n] for n in memories) == {rows}
    assert len(reads) == len(writes) == 4, (dut.module, reads, writes)

    initialization = [{'reset': 1}] * 2 + [{}] * (rows + 4)
    # Establish nonzero physical contents and exercise every normal read bank
    # before the flush.  The request is held in the scan run below as well.
    warmup = [seed] * 2 + [{}] * 8
    read_probe = [{**hold, 'io_req_bits_readIndex': bank} for bank in range(4)]
    queued_seed = dict(seed)
    queued_seed['io_train_t0_trainIndex_bits'] = 1
    queued_hold = dict(hold)
    queued_hold['io_req_bits_readIndex'] = 0
    queued = [queued_seed | queued_hold] * 3 + [queued_hold]
    trigger = {'io_contextFlush': 1, 'io_bpuFlushing': 1} | queued_hold
    window = [{'io_bpuFlushing': 1} | queued_hold for _ in range(rows + 8)]
    tail = [{}] * 2 + [seed] * 2 + [{}] * 16
    samples = dut.run(initialization + warmup + read_probe + queued + [trigger] + window + tail)
    t = len(initialization) + len(warmup) + len(read_probe) + len(queued)

    assert any(samples[t][0][name] for name in memories), (dut.module, 'SRAM was not seeded')
    assert all(any(pair[0][name] for pair in samples[:t]) for name in reads), (
        dut.module, 'not every SRAM bank accepted a normal read before flush')

    # T may still expose a pre-existing combinational request.  Once the
    # context-flush edge has been taken, the scanner owns the macro until the
    # final row, so no ordinary read or write handshake may occur.
    scan_pairs = samples[t + 1:t + rows + 1]
    assert len(scan_pairs) == rows
    for offset, (before, after) in enumerate(scan_pairs, 1):
        # At the last row's ending edge resetDone becomes visible and the
        # combinational read path may resume in ``after``.  The request must
        # still be blocked for the complete pre-edge scan interval.
        assert not any(before[name] for name in reads + writes), (
            dut.module, offset, 'normal SRAM handshake during scan')
        if offset < rows:
            assert not any(after[name] for name in reads + writes), (
                dut.module, offset, 'normal SRAM handshake during scan')
        assert all(after[name] == 0 for name in memories), (
            dut.module, offset, 'late writeback restored a scanned row')

    # The local scanner may accept a normal read again after resetDone; verify
    # that post-scan recovery still permits the ordinary path to make progress.
    assert any(any(pair[0][name] for name in reads) for pair in samples[t + rows + 1:]), (
        dut.module, 'normal read did not resume after local scan completion')
    assert any(samples[-1][1][name] for name in memories), (
        dut.module, 'post-flush rewrite did not reach SRAM')


def mbist_seed(dut, row, *, distinct_last=False):
    result = {}
    for name, width in dut.inputs.items():
        if not name.startswith('boreChildrenBd_'):
            continue
        if name.endswith(('_ack', '_selectedOH', '_we', '_req', '_writeen', '_all')):
            result[name] = 1
        elif name.endswith(('_wdata', '_wmask', '_indata', '_be')):
            result[name] = (1 << width) - 1
            if distinct_last and name.endswith(('_wdata', '_indata')):
                # A repeated 01 pattern differs in every physical data slice;
                # MBIST may pack several banks into one input bus.
                result[name] //= 3
        elif name.endswith(('_addr', '_addr_rd')):
            result[name] = row % (1 << width)
    assert any(name.endswith(('_we', '_writeen')) for name in result), 'No MBIST write input exported'
    return result


def check_full_scan(dut, *, rows, arrays, restart=False, activity=None, restart_timing=False,
                    distinct_boundaries=False):
    memories = {name: width for name, width in dut.outputs.items() if name.startswith('observe_memory_')}
    assert len(memories) == arrays, (dut.module, len(memories), arrays)
    assert set(memories.values()) == {rows}, (dut.module, memories)
    initialization = [{'reset': 1}] * 2 + [{}] * (rows + 4)
    # Folded ITTAGE macros route a shared MBIST request through a pipeline.
    seed_latency = 10 if any(name.endswith('_writeen') for name in dut.inputs) else 1
    seed = [mbist_seed(dut, row, distinct_last=distinct_boundaries and row == rows - 1)
            for row in range(rows) for _ in range(seed_latency)] + [{}] * (seed_latency + 2)
    trigger = {'io_contextFlush': 1, 'io_bpuFlushing': 1}
    window = [{'io_bpuFlushing': 1} | (activity or {}) for _ in range(rows + 8)]
    if restart:
        window[5]['reset'] = 1
        window += [{'io_bpuFlushing': 1}] * 8
    # Repeat with all rows seeded afresh; second scan must not be optimized out.
    cycles = initialization + seed + [trigger] + window + [{}] * 2 + seed + [trigger] + window
    samples = dut.run(cycles)
    boundaries = [len(initialization) + len(seed), len(initialization) + 2 * len(seed) + 3 + len(window)]
    for t in boundaries:
        before, after = samples[t]
        for name in memories:
            assert before[name] == (1 << rows) - 1, (dut.module, name, 'precondition: not every row seeded')
        if distinct_boundaries:
            first = sorted(n for n in dut.outputs if n.startswith('observe_boundary_memory_') and n.endswith('_first'))
            assert len(first) == arrays, ('missing physical boundary observations', first, arrays)
            for name in first:
                last = name.removesuffix('_first') + '_last'
                assert before[name] and before[last] and before[name] != before[last], (
                    dut.module, name, 'first/last rows need distinct nonzero data', before[name], before[last])
        if 'io_resetDone' in dut.outputs:
            assert before['io_resetDone'] == 0
        assert after['io_sramResetDone'] == 0
        if not restart:
            for k in range(1, rows + 1):
                before, after = samples[t + k]
                assert before['io_sramResetDone'] == 0, (dut.module, k, 'early done')
                for name in memories:
                    assert after[name] == (((1 << rows) - 1) ^ ((1 << k) - 1)), (dut.module, k, name)
            assert samples[t + rows + 1][0]['io_sramResetDone'] == 1
        elif restart_timing:
            # The reset at window[5] starts a fresh power-on scan. Finishing
            # at the interrupted runtime transaction's old deadline is wrong.
            reset_tick = t + 6
            for k in range(1, rows + 1):
                assert samples[reset_tick + k][0]['io_sramResetDone'] == 0, (dut.module, k, 'old completion deadline reused')
            assert samples[reset_tick + rows][1]['io_sramResetDone'] == 1
        for _, after in samples[t + len(window) - 2:t + len(window) + 1]:
            assert after['io_sramResetDone'] == 1
            for name in memories:
                assert after[name] == 0, (dut.module, name, 'old row remained or was rewritten')
