#!/usr/bin/env python3
"""Elaborate production uRAS/BPU with an explicit source tree and flush setting."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

FRONTEND = Path(__file__).resolve().parents[1]
HARNESS = FRONTEND.parents[1] / 'scala/xiangshan/frontend/bpu/UrasConfigurationMain.scala'


def build(source: Path, output: Path, *, enabled=True, top='MicroRas'):
    source, output = source.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    harness = HARNESS.read_bytes()
    sources = {str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted((source / 'src/main/scala').rglob('*.scala'))}
    lock_name = hashlib.sha256(str(source).encode()).hexdigest()[:16]
    command = ['mill', '-i', 'xiangshan.test.runMain', 'xiangshan.frontend.bpu.UrasConfigurationMain',
               '--config', 'DefaultConfig', '--num-cores', '1', '--issue', 'E.b',
               '--target-dir', str(output / 'rtl'), '--target', 'systemverilog', '--split-verilog',
               '--fpga-platform', '--firtool-opt', '--disable-all-randomization --strip-debug-info '
               '--lowering-options=disallowPortDeclSharing']
    with (Path(tempfile.gettempdir()) / f'ubtb-elaborate-{lock_name}.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = source / 'src/test/scala/xiangshan/frontend/bpu' / HARNESS.name
        if target.exists():
            raise RuntimeError(f'Refusing to replace existing harness: {target}')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(harness)
        try:
            with (output / 'elaboration.log').open('w') as log:
                subprocess.run(command, cwd=source, check=True, timeout=1800, stdout=log,
                               stderr=subprocess.STDOUT, env=dict(os.environ,
                               TB_URAS_ELAB_FLUSH=str(int(enabled)), TB_URAS_ELAB_TOP=top))
        finally:
            target.unlink()
    assert (output / 'rtl' / f'{top}.sv').is_file()
    assert all(hashlib.sha256((source / path).read_bytes()).hexdigest() == digest
               for path, digest in sources.items()), 'production sources changed during elaboration'
    manifest = {'source_root': str(source), 'parameters': {'HasBpuFlush': enabled}, 'top': top,
                'command': command, 'production_sources_modified': False,
                'harness_sha256': hashlib.sha256(harness).hexdigest(), 'source_sha256': sources,
                'rtl_sha256': {str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in sorted((output / 'rtl').glob('*.sv'))}}
    (output / 'bpu_function_build.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--disabled', action='store_true')
    parser.add_argument('--top', choices=('MicroRas', 'Bpu'), default='MicroRas')
    args = parser.parse_args()
    print(build(args.source, args.output, enabled=not args.disabled, top=args.top))
