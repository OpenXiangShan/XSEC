#!/usr/bin/env python3
"""Check current source/RTL and distinguish RTL from a compiled Frontend DUT."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys

FRONTEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRONTEND))
from bpu8.artifacts import (CURRENT_SOURCE, DEFAULT_FULLCORE_BUILD, DEFAULT_OFF_BUILD,
                            inspect_build, selected_module_build)
from bpu8.rtl import module_ports
from bpu8.contracts import MODULES, rows

TOPS = ('FallThroughPredictor', 'MicroBtb', 'AheadBtb', 'MicroTage', 'MicroRas',
        'MainBtb', 'Tage', 'Sc', 'Ittage', 'Ras', 'Phr', 'CommonHR', 'Bpu')


def audit(module_build, fullcore_build, off_build):
    selected_source = Path(os.getenv('TB_BPU8_SOURCE_ROOT', CURRENT_SOURCE)).resolve()
    builds = {}
    module_interfaces = {}
    for name, root, enabled in (('module', module_build, True),
                                ('fullcore', fullcore_build, True), ('off', off_build, False)):
        info = inspect_build(root, source_root=selected_source, enabled=enabled)
        for top in TOPS:
            selected = root / top if name == 'module' and (root / top / 'bpu8-build.json').is_file() else root
            if selected != root:
                inspect_build(selected, source_root=selected_source, enabled=enabled)
            ports = module_ports(top, selected)
            assert ports and any(n == 'clock' for _, _, n in ports), f'{top}: missing interface'
            if name == 'module':
                module_interfaces[top] = {'build_root': str(selected), 'ports': len(ports)}
        builds[name] = {k: v for k, v in info.items() if k not in ('source_sha256', 'rtl_sha256')}
    pins = {n for _, _, n in module_ports('Frontend', fullcore_build)}
    # Full-Frontend traffic checking needs these signals; zero-valued dummy
    # pins cannot replace values removed by whole-core optimization.
    missing = [n for n in ('io_backend_cfVec_0_bits_pc',
                           'io_backend_cfVec_0_bits_isLastInFtqEntry',
                           'io_frontendInfo_ibufFull') if n not in pins]
    import frontend_sim
    try:
        native = frontend_sim.validate_build(required=True)
        assert Path(native.get('source_root', '')).resolve() == selected_source, 'Native Frontend source is not current'
        native_status, detail = 'AVAILABLE', str(frontend_sim.library_path())
    except (AssertionError, RuntimeError, OSError) as error:
        native_status, detail = 'NEEDS_CURRENT_BINDING', str(error)
    return {'status': 'PASS', 'scope': 'module environment and RTL identity; not a functional coverage result',
            'source_root': str(selected_source), 'builds': builds,
            'module_interfaces': module_interfaces,
            'module_checklists': {m: len(rows(m)) for m in MODULES},
            'native_frontend': {'status': native_status, 'detail': detail},
            'fullcore_frontend': {'ports': len(pins), 'missing_monitor_ports': missing,
                                  'note': 'Whole-core RTL is available. Full Frontend traffic tests need a compiled binding and direct observation of missing monitor fields.'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--module-build', type=Path, default=selected_module_build())
    parser.add_argument('--fullcore-build', type=Path, default=DEFAULT_FULLCORE_BUILD)
    parser.add_argument('--off-build', type=Path, default=DEFAULT_OFF_BUILD)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = audit(args.module_build.resolve(), args.fullcore_build.resolve(), args.off_build.resolve())
    except (AssertionError, OSError, ValueError) as error:
        report = {'status': 'FAIL', 'error': str(error)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
