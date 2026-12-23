"""Independent generated-build requirements for disabled-mode acceptance.

Set TB_BPU_DISABLED_BUILD_ROOT and TB_BPU_BASELINE_BUILD_ROOT to independently
elaborated DUTs. The baseline is never silently substituted for a disabled build.
"""
from __future__ import annotations
import os
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, ModuleDut, module_ports


def require_build(variable):
    raw = os.getenv(variable)
    assert raw, f"{variable} is required: independently elaborate the requested configuration"
    root = Path(raw).resolve()
    assert (root / 'rtl').is_dir(), f'{variable}: missing rtl directory: {root}'
    return root


def reachable_rtl(module, root):
    seen = set()
    def visit(name):
        if name in seen:
            return
        seen.add(name)
        path = root / 'rtl' / (name + '.sv')
        assert path.exists(), f'missing generated module {path}'
        text = path.read_text()
        yield path, text
        for child, _ in re.findall(r'^  (\w+) (\w+) \(', text, re.M):
            if (root / 'rtl' / (child + '.sv')).exists():
                yield from visit(child)
    return list(visit(module))


def check_disabled_structure(module):
    disabled = require_build('TB_BPU_DISABLED_BUILD_ROOT')
    assert disabled != BUILD_ROOT, 'enabled and disabled builds must be independent'
    assert 'io_contextFlush' in (BUILD_ROOT / 'rtl' / (module + '.sv')).read_text()
    for path, text in reachable_rtl(module, disabled):
        code = re.sub(r'//[^\n]*|/\*[\s\S]*?\*/', '', text)
        assert not re.search(r'\b(?:io_contextFlush|io_bpuFlushing|activeFlushMask|BpuFlushCtrl)\b', code), path
    # Existing SRAM reset mechanisms are intentionally not rejected here.


def compare_disabled(module, directory, cycles):
    disabled = require_build('TB_BPU_DISABLED_BUILD_ROOT')
    baseline = require_build('TB_BPU_BASELINE_BUILD_ROOT')
    assert disabled != baseline and disabled != BUILD_ROOT
    left_ports = module_ports(module, disabled)
    right_ports = module_ports(module, baseline)
    assert left_ports == right_ports, f'{module}: disabled interface differs from baseline'
    left = ModuleDut(module, directory / 'disabled', {}, build_root=disabled)
    right = ModuleDut(module, directory / 'baseline', {}, build_root=baseline)
    # Every output is compared both before and after each edge, so a latency
    # difference cannot be hidden by comparing only final state.
    lhs, rhs = left.run(cycles), right.run(cycles)
    assert len(lhs) == len(rhs)
    for tick, (a, b) in enumerate(zip(lhs, rhs, strict=True)):
        assert a == b, (module, tick, a, b)


def check_disabled_replay(module, directory):
    """Replay an explicit, validated baseline vector stream on both real DUTs.

    The file contains concrete per-cycle port values, not expected results;
    expected results come from the independently compiled baseline model.
    """
    import json
    vectors_root = os.getenv('TB_BPU_EQUIVALENCE_VECTORS')
    assert vectors_root, 'TB_BPU_EQUIVALENCE_VECTORS must contain baseline <Module>.json cycle streams'
    path = Path(vectors_root) / (module + '.json')
    data = json.loads(path.read_text())
    cycles = data['cycles']
    assert len(cycles) >= 32 and any(c.get('reset') for c in cycles), path
    assert any(any(value and ('valid' in name or 'fire' in name) for name, value in cycle.items()) for cycle in cycles), 'equivalence stream has no requests'
    compare_disabled(module, directory, cycles)


def check_enabled_rtl(module, directory):
    import subprocess
    ports = module_ports(module)
    names = {name for _, _, name in ports}
    if module == 'Bpu':
        assert 'io_flush' in names, f'{module}: refresh-enabled top interface is absent'
    else:
        assert {'io_contextFlush', 'io_bpuFlushing', 'io_resetDone'} <= names, (module, names)
    directory.mkdir(parents=True, exist_ok=True)
    rtl = BUILD_ROOT / 'rtl'
    command = ['verilator', '--lint-only', '-Wno-fatal', '+define+SYNTHESIS',
               '--top-module', module, '-y', str(rtl), '+libext+.sv', str(rtl / (module + '.sv'))]
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    log = directory / (module + '.lint.log')
    log.write_text(result.stdout)
    assert result.returncode == 0, f'{module}: generated enabled RTL failed compilation: {log}'
