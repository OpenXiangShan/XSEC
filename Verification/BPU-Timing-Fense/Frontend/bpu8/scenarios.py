"""Shared stimuli for internal structures owned by the module test files."""
from __future__ import annotations

import re

from .runtime import build_root, driver, make_dut, group, zero, nonzero, restored


def specializations(owner, prefix):
    """Find every distinct generated child specialization in the owner hierarchy."""
    root = build_root(owner)
    visited, buffers = set(), set()

    def visit(module):
        if module in visited:
            return
        visited.add(module)
        if module.startswith(prefix):
            buffers.add(module)
            return
        path = root / 'rtl' / (module + '.sv')
        assert path.is_file(), f'Missing generated child: {path}'
        for kind, name in re.findall(r'^\s*(\w+)\s+(\w+)\s*\(', path.read_text(), re.M):
            if kind not in ('if', 'for', 'case', 'module') and (root / 'rtl' / (kind + '.sv')).is_file():
                visit(kind)

    visit(owner)
    assert buffers, f'{owner}: no generated {prefix} specializations'
    return sorted(buffers)


def owned_buffers(owner, factory):
    """Exercise every distinct generated WriteBuffer specialization in an owner."""
    return [make_dut(kind, factory, (r'(?:dirty|shadowValid)_\d+_\d+',), registers_only=True)
            for kind in specializations(owner, 'WriteBuffer')]


def buffer_roundtrip(dut, *, pending=4, concurrent_write=False, concurrent_drain=False):
    """Use real writes to seed all ports/slots; retain only flag-based assertions."""
    write_ports = sorted({int(m[1]) for name in dut.inputs
                          if (m := re.fullmatch(r'io_write_(\d+)_valid', name))})
    assert write_ports, f'{dut.module}: no generated write ports'
    readies = {name: 1 for name in dut.inputs if re.fullmatch(r'io_read_\d+_ready', name)}
    assert readies

    def write(slot):
        result = {}
        for port in write_ports:
            prefix = f'io_write_{port}_'
            result[prefix + 'valid'] = 1
            for name, width in dut.inputs.items():
                if name.startswith(prefix + 'bits_'):
                    result[name] = ((port * 8 + slot) % (1 << width)
                                    if name.endswith('_setIdx') else (1 << width) - 1)
            assert prefix + 'bits_setIdx' in result
        return result

    # pending=0 explicitly exercises clean shadows, rather than calling a
    # still-dirty slot a clean-shadow test.
    cycles = [{'reset': 1}] + [write(i) for i in range(pending or 4)]
    if pending == 0:
        cycles += [readies] * 8 + [write(0), {}]
    trigger = len(cycles)
    pulse = {'io_contextFlush': 1}
    if concurrent_write:
        pulse |= write(7)
    if concurrent_drain:
        pulse |= readies
    cycles += [pulse] + [readies] * 8 + [write(0), {}, readies, {'io_contextFlush': 1}]
    samples = dut.run(cycles)
    if pending:
        nonzero(samples[trigger][0], r'observe_dirty_\d+_\d+')
    else:
        zero(samples[trigger][0], r'observe_dirty_\d+_\d+')
        zero(samples[trigger][0], r'io_read_\d+_valid')
    nonzero(samples[trigger][0], r'observe_shadowValid_\d+_\d+')
    if pending == 4:
        restored(*samples[trigger], r'observe_(?:dirty|shadowValid)_\d+_\d+')
    elif pending == 0:
        # All four drained slots retain valid clean shadows before T.
        restored(*samples[trigger], r'observe_shadowValid_\d+_\d+')
    else:
        # The partial-occupancy case has one known allocated slot per port.
        restored(*samples[trigger], r'observe_shadowValid_\d+_0')
        if pending:
            restored(*samples[trigger], r'observe_dirty_\d+_0')
    for before, after in samples[trigger:trigger + 9]:
        zero(after, r'observe_(?:dirty|shadowValid)_\d+_\d+')
    for before, _ in samples[trigger + 1:trigger + 9]:
        zero(before, r'io_read_\d+_valid')
    # The same payload/address must become dirty again after invalidating its
    # old shadow; otherwise the old hitWritten optimization lost the new write.
    nonzero(samples[-4][1], r'observe_dirty_\d+_\d+')
    zero(samples[-1][1], r'observe_(?:dirty|shadowValid)_\d+_\d+')
