#!/usr/bin/env python3
"""生成 HasBpuFlush=true 的生产 Phr 验证配置，保存来源、参数与 RTL 哈希。"""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile

FRONTEND = Path(__file__).resolve().parents[1]
HARNESS = FRONTEND.parents[1] / 'scala/xiangshan/frontend/bpu/PhrConfigurationMain.scala'


def configuration_inputs(source: Path, *, debug=False, config="DefaultConfig"):
    source = Path(source).resolve()
    harness_text = HARNESS.read_text()
    digest = hashlib.sha256(harness_text.encode() + str((True, debug, config)).encode())
    for path in sorted((source / 'src/main/scala').rglob('*.scala')):
        digest.update(str(path.relative_to(source)).encode())
        digest.update(path.read_bytes())
    return harness_text, digest.hexdigest()


def build(source: Path, output: Path, *, debug=False, config="DefaultConfig"):
    source, output = source.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    harness_text, identity = configuration_inputs(source, debug=debug, config=config)
    manifest = output / 'bpu_function_build.json'
    if manifest.is_file():
        old = json.loads(manifest.read_text())
        if old.get('identity') == identity and old.get('rtl_sha256') and all(
                (output / name).is_file() and hashlib.sha256((output / name).read_bytes()).hexdigest() == value
                for name, value in old['rtl_sha256'].items()):
            return output
    lock_name = hashlib.sha256(str(source).encode()).hexdigest()[:16]
    with (Path(tempfile.gettempdir()) / f'ubtb-elaborate-{lock_name}.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = source / 'src/test/scala/xiangshan/frontend/bpu' / HARNESS.name
        if target.exists():
            raise RuntimeError(f'Refusing to replace test harness: {target}')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(harness_text)
        cmd = ['mill', '-i', 'xiangshan.test.runMain', 'xiangshan.frontend.bpu.PhrConfigurationMain',
               '--config', config, '--num-cores', '1', '--issue', 'E.b',
               '--target-dir', str(output / 'rtl'), '--target', 'systemverilog', '--split-verilog', '--fpga-platform',
               '--firtool-opt', '--disable-all-randomization --strip-debug-info --lowering-options=disallowPortDeclSharing' + (' --preserve-values=named' if debug else '')]
        try:
            with (output / 'elaboration.log').open('w') as log:
                subprocess.run(cmd, cwd=source, env=dict(os.environ, TB_PHR_ELAB_DEBUG=str(int(debug))),
                               stdout=log, stderr=subprocess.STDOUT, timeout=1800, check=True)
        finally:
            target.unlink()
    assert (output / 'rtl' / 'Phr.sv').is_file()
    geometry = re.findall(r'PHR_GEOMETRY (\{[^\n]+\})', (output / 'elaboration.log').read_text())
    assert geometry, 'elaboration did not emit PHR parameter geometry'
    manifest.write_text(json.dumps({'source_root': str(source), 'identity': identity,
        'parameters': {'HasBpuFlush': True, 'EnableCommitGHistDiff': debug, 'config': config}, 'geometry': json.loads(geometry[-1]), 'top': 'Phr', 'evidence_scope': 'phr_configuration_validation',
        'command': cmd, 'production_sources_modified': False,
        'harness_sha256': hashlib.sha256(harness_text.encode()).hexdigest(), 'baseline_reference': False,
        'rtl_sha256': {str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted((output / 'rtl').glob('*.sv'))}}, indent=2) + '\n')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--config', default='DefaultConfig')
    args = parser.parse_args()
    print(build(args.source, args.output, debug=args.debug, config=args.config))
