"""Real-module simulation for current BPU tests, with explicit build identity.

Import the existing standalone driver without importing the full toffee env.
Production RTL is not patched, and internal probes are read-only.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
import importlib
import json
import os
from pathlib import Path
import re
import sys
import types

import pytest

from .contracts import SOURCE_ROOT, WORKSPACE
from .artifacts import inspect_build, selected_module_build

RTL = pytest.mark.skipif(os.getenv('TB_ENABLE_DUT_TESTS') != '1',
                         reason='RTL simulation disabled; set TB_ENABLE_DUT_TESTS=1 and TB_BPU8_BUILD_ROOT')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=None)
def _validate_immutable_build(root, enabled):
    info = inspect_build(root, source_root=SOURCE_ROOT, enabled=enabled)
    return Path(info['build_root'])


def validate_build(root, *, enabled=True):
    # A regression pins receipts before pytest and rehashes all source/RTL
    # inputs afterward. Repeating thousands of NFS reads per fixture adds no
    # evidence for that immutable artifact.
    return _validate_immutable_build(str(Path(root).resolve()), enabled)


def driver():
    # This namespace only exposes existing lightweight driver/evidence modules;
    # env.__init__ imports full-Frontend native bindings that module tests do not need.
    name = 'bpu8._drivers'
    if name not in sys.modules:
        package = types.ModuleType(name)
        package.__path__ = [str(Path(__file__).parents[1] / 'env')]
        sys.modules[name] = package
    return importlib.import_module(name + '.bpu_rtl_dut')


def build_root(top):
    root = selected_module_build()
    if (root / top / 'bpu8-build.json').is_file():
        root /= top
    elif (root / 'Bpu' / 'bpu8-build.json').is_file():
        root /= 'Bpu'  # Production BPU elaboration also emits its child modules.
    return validate_build(root)


def make_dut(top, tmp_path_factory, patterns=(), *, memories=False, registers_only=False, extra=None):
    root = build_root(top)
    module = driver()
    observations = module.scalar_observations(top, tuple(patterns), root) if patterns else {}
    if registers_only:
        text = (root / 'rtl' / (top + '.sv')).read_text()
        names = set(re.findall(r'^\s*reg\s*(?:\[\d+:\d+\])?\s+(\w+)\s*[;=]', text, re.M))
        observations = {name: pair for name, pair in observations.items() if pair[1] in names}
        for pattern in patterns:
            assert any(re.fullmatch(pattern, pair[1]) for pair in observations.values()), (
                f'{top}: no retained register matches {pattern}')
    if memories:
        observations.update(module.memory_observations(top, root, boundary_rows=True))
    observations.update(extra or {})
    directory = tmp_path_factory.mktemp('bpu8_' + top)
    return module.ModuleDut(top, directory, observations, build_root=root)


def group(sample, pattern):
    values = {name: value for name, value in sample.items() if re.fullmatch(pattern, name)}
    assert values, f'Missing required observation group: {pattern}'
    return values


def zero(sample, pattern):
    values = group(sample, pattern)
    assert not any(values.values()), {n: v for n, v in values.items() if v}


def nonzero(sample, pattern):
    values = group(sample, pattern)
    assert any(values.values()), f'Nonzero precondition missing: {pattern}'


def restored(before, after, pattern, expected=0):
    """Every selected field must change from an old value to its flush value.

    Select only the fields this scenario seeds. Empty slots and mutually
    exclusive states need separate scenarios, not a weakened ``any`` check.
    ``expected`` may be a nonzero initial value or a per-field mapping.
    """
    previous = group(before, pattern)
    targets = ({name: expected for name in previous} if isinstance(expected, int)
               else dict(expected))
    assert targets.keys() == previous.keys(), ('Flush target fields differ', targets.keys(), previous.keys())
    unchanged = {name: value for name, value in previous.items() if value == targets[name]}
    assert not unchanged, ('Flush precondition missing; already at target', unchanged)
    wrong = {name: (after[name], target) for name, target in targets.items() if after[name] != target}
    assert not wrong, ('Flush result differs from target (actual, expected)', wrong)


class RestoreCoverage:
    """Require a real old-to-initial transition for every field across scenarios."""
    def __init__(self, targets):
        assert targets, 'No flush targets'
        self.targets = dict(targets)
        self.witnesses = {}

    def check(self, before, after):
        for name, target in self.targets.items():
            assert after[name] == target, (name, after[name], target)
            if before[name] != target:
                self.witnesses[name] = {'before': before[name], 'after': after[name], 'target': target}

    def require_complete(self):
        missing = self.targets.keys() - self.witnesses.keys()
        assert not missing, ('No noninitial flush pre-state for fields', sorted(missing))
        return dict(self.witnesses)


def mark(request, points, *, complete=False):
    """Partial runtime evidence must not close the full checklist requirement."""
    request.node.user_properties.extend([
        ('function_points', ','.join(points)), ('coverage_kind', 'rtl_simulation'),
        ('requirement_complete', str(complete).lower()),
    ])


def done_trace(dut, *, latency, redirect=None, window=16):
    """IO timing smoke only; deliberately has no full functional-point credit."""
    quiet = {'io_enable': 0} if 'io_enable' in dut.inputs else {}
    pulse = quiet | {'io_contextFlush': 1}
    if 'io_bpuFlushing' in dut.inputs:
        pulse['io_bpuFlushing'] = 1
        quiet['io_bpuFlushing'] = 1
    if redirect:
        pulse |= redirect
    cycles = [{'reset': 1}] + [dict(quiet)] * 600 + [pulse] + [dict(quiet)] * (latency + window)
    samples = dut.run(cycles)
    trigger = 601
    assert samples[trigger][0]['io_resetDone'] == int(latency == 0)
    for offset in range(1, latency + window + 1):
        assert samples[trigger + offset][0]['io_resetDone'] == int(offset >= latency), (
            dut.module, offset, latency)
    return samples
