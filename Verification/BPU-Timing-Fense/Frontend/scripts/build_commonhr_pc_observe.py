#!/usr/bin/env python3
"""Elaborate an enabled-only CommonHR verification copy retaining queue PCs.

The production source is read, never edited. The verification copy differs only
in its Scala class name and read-only dontTouch annotations. No disabled build.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

RELATIVE_SOURCE = 'src/main/scala/xiangshan/frontend/bpu/history/commonhr/CommonHR.scala'


def verification_source(text):
    assert text.count('class CommonHR(implicit p: Parameters)') == 1
    text = text.replace('class CommonHR(implicit p: Parameters)',
                        'class CommonHRPcVerification(implicit p: Parameters)', 1)
    anchor = '  val io = IO(new CommonHRIO)'
    assert text.count(anchor) == 1
    text = text.replace(anchor, anchor + '\n  override def desiredName: String = "CommonHR"', 1)
    anchor = '  dontTouch(diffCommonHR)'
    assert text.count(anchor) == 1
    return text.replace(anchor, '  histQueue.foreach(entry => dontTouch(entry.predStartPc.get))\n' + anchor, 1)


def build(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    original = source / RELATIVE_SOURCE
    text = original.read_text()
    verification = verification_source(text)
    main = '''package xiangshan.frontend.bpu
import top.{ArgParser, Generator}
import xiangshan._
import xiangshan.frontend.bpu.history.commonhr.CommonHRPcVerification
object CommonHRPcVerificationMain extends App {
  val (config, firrtlOpts, firtoolOpts) = ArgParser.parse(args)
  val params = config.alter((site, here, up) => {
    case XSCoreParamsKey => up(XSTileKey).head.copy(HasBpuFlush = true)
  })
  Generator.execute(firrtlOpts, new CommonHRPcVerification()(params), firtoolOpts)
}
'''
    files = {'CommonHRPcVerification.scala': verification, 'CommonHRPcVerificationMain.scala': main}
    for name, content in files.items():
        (output / name).write_text(content)
    original_sha = hashlib.sha256(original.read_bytes()).hexdigest()
    lock = Path(tempfile.gettempdir()) / ('commonhr-pc-' + hashlib.sha256(str(source).encode()).hexdigest()[:16] + '.lock')
    target = source / 'src/test/scala/xiangshan/frontend/bpu'
    command = ['mill', '-i', 'xiangshan.test.runMain', 'xiangshan.frontend.bpu.CommonHRPcVerificationMain',
               '--config', 'DefaultConfig', '--num-cores', '1', '--issue', 'E.b',
               '--target-dir', str(output / 'rtl'), '--target', 'systemverilog', '--split-verilog', '--fpga-platform',
               '--firtool-opt', '--disable-all-randomization --strip-debug-info --lowering-options=disallowPortDeclSharing']
    with lock.open('w') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        installed = []
        try:
            target.mkdir(parents=True, exist_ok=True)
            for name, content in files.items():
                path = target / name
                with path.open('x') as handle:
                    handle.write(content)
                installed.append(path)
            with (output / 'elaboration.log').open('w') as log:
                subprocess.run(command, cwd=source, env=os.environ.copy(), stdout=log,
                               stderr=subprocess.STDOUT, check=True, timeout=1800)
        finally:
            for path in installed:
                path.unlink()
    assert hashlib.sha256(original.read_bytes()).hexdigest() == original_sha
    rtl = (output / 'rtl/CommonHR.sv').read_text()
    assert all(re.search(r'\bhistQueue_' + str(i) + r'_predStartPc_addr\b', rtl) for i in range(8))
    manifest = {'source_root': str(source), 'parameters': {'HasBpuFlush': True},
                'evidence_scope': 'commonhr_pc_observation', 'production_sources_modified': False,
                'production_source': str(original), 'production_source_sha256': original_sha,
                'verification_source_sha256': hashlib.sha256(verification.encode()).hexdigest(),
                'command': command, 'rtl_sha256': {str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
                                                 for p in sorted((output / 'rtl').glob('*.sv'))}}
    (output / 'bpu_function_build.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(build(args.source, args.output))
