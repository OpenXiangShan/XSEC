#!/usr/bin/env python3
"""Elaborate unchanged production BPU modules and record source/RTL identity.

The temporary Scala main is removed even on failure.  Never adopt an old RTL
build by merely writing a new manifest beside it.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

WORKSPACE = Path(__file__).resolve().parents[6]
DEFAULT_SOURCE = WORKSPACE / 'XiangShan-timing-fense-8b59bf5'
TOPS = {
    'BpuFlushCtrl': 'new BpuFlushCtrl(10, 256)',
    'FallThroughPredictor': 'new FallThroughPredictor',
    'MicroBtb': 'new ubtb.MicroBtb',
    'AheadBtb': 'new abtb.AheadBtb',
    'MicroTage': 'new utage.MicroTage',
    'MicroRas': 'new ras.MicroRas',
    'MainBtb': 'new mbtb.MainBtb',
    'VictimBtb': 'new mbtb.VictimBtb',
    'Tage': 'new tage.Tage',
    'Sc': 'new sc.Sc',
    'Ittage': 'new ittage.Ittage',
    'Ras': 'new ras.Ras',
    'Phr': 'new history.phr.Phr',
    'CommonHR': 'new history.commonhr.CommonHR',
    'Bpu': 'new Bpu',
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--top', choices=TOPS, nargs='+', default=['Bpu'])
    parser.add_argument('--flush-enabled', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--default-enabled', action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()
    root, output = args.source_root.resolve(), args.output.resolve()
    # Make the required resource information part of the build record.
    output.mkdir(parents=True, exist_ok=True)
    with (output / 'resources.log').open('w') as stream:
        for cmd in (['free', '-h'], ['nproc'], ['lscpu', '-e'], ['uptime']):
            subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, check=True)
    inputs = sorted((root / 'src/main/scala').rglob('*.scala'))
    inputs += [root / 'build.mill', root / '.mill-version']
    hashes = {str(p.relative_to(root)): sha(p) for p in inputs}
    head = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    environment = dict(os.environ, NOOP_HOME=str(root))
    # Some local checkouts contain extra gitlinks with no .gitmodules entry.
    # Mill's resource metadata asks for all submodules and aborts on those.
    # Query the explicitly declared paths; this changes only metadata collection.
    git = shutil.which('git')
    declared = subprocess.check_output(
        [git, '-C', str(root), 'config', '--file', '.gitmodules', '--get-regexp', r'^submodule\..*\.path$'],
        text=True).splitlines()
    submodule_paths = [line.split(None, 1)[1] for line in declared]
    for relative in submodule_paths:
        base = root / relative
        for path in (base / 'src/main').rglob('*.scala'):
            hashes[str(path.relative_to(root))] = sha(path)
        if (base / 'build.mill').is_file():
            hashes[str((base / 'build.mill').relative_to(root))] = sha(base / 'build.mill')
    probe = subprocess.run([git, '-C', str(root), 'submodule', 'status'], capture_output=True, text=True)
    if probe.returncode:
        (output / 'submodule-metadata.log').write_text(probe.stdout + probe.stderr)
        toolbin = output / 'metadata-tools'
        toolbin.mkdir(exist_ok=True)
        shim = toolbin / 'git'
        shim.write_text('#!/bin/sh\n'
                        'if [ "$#" = 2 ] && [ "$1" = submodule ] && [ "$2" = status ]; then\n'
                        '  exec ' + shlex.join([git, '-C', str(root), 'submodule', 'status', '--', *submodule_paths]) + '\n'
                        'fi\nexec ' + shlex.quote(git) + ' "$@"\n')
        shim.chmod(0o755)
        environment['PATH'] = str(toolbin) + os.pathsep + environment['PATH']
    java_home = Path('/usr/lib/jvm/java-21-openjdk-amd64')
    if java_home.is_dir():
        environment['JAVA_HOME'] = str(java_home)
        environment['PATH'] = str(java_home / 'bin') + os.pathsep + environment['PATH']
    for top in args.top:
        directory = output / top
        directory.mkdir(parents=True, exist_ok=True)
        manifest = directory / 'bpu8-build.json'
        if manifest.exists():
            raise SystemExit(f'Refusing to overwrite an existing build: {directory}')
        # A wrapper supplies the same ordinary clock-gate/DFT sources as the
        # production parent.  The module itself is unchanged.
        body = f'''package xiangshan.frontend.bpu
import chisel3._
import org.chipsalliance.cde.config.Parameters
import xiangshan._
import top.{{ArgParser, Generator}}
import utility.{{ClockGate, Constantin, ChiselDB}}
import utility.sram.SramHelper
class Bpu8SelectedTop(implicit p: Parameters) extends Module {{
  val dut = Module({TOPS[top]})
  val io = IO(chiselTypeOf(dut.io))
  io <> dut.io
  dontTouch(io)
  dontTouch(dut.io)
  val broadcast = SramHelper.genBroadCastBundleTop()
  broadcast := DontCare
  val te = ClockGate.genTeSrc
  te.cgen := false.B
}}
object Bpu8VerificationMain extends App {{
  val (config, firrtlOpts, firtoolOpts) = ArgParser.parse(args)
  val selectedCore = config(XSTileKey).head.copy(HasBpuFlush = {str(args.flush_enabled).lower()}, HasBpuFlushDefault = {str(args.default_enabled).lower()})
  val selectedDft = config(DFTOptionsKey).copy(EnableMbist = false, EnableSramCtl = false)
  implicit val params: Parameters = config.alter((site, here, up) => {{
    case XSCoreParamsKey => selectedCore
    case DFTOptionsKey => selectedDft
  }})
  Constantin.init(false)
  ChiselDB.init(false)
  Generator.execute(firrtlOpts, new Bpu8SelectedTop, firtoolOpts)
}}
'''
        temporary = root / 'src/test/scala/xiangshan/frontend/bpu/Bpu8VerificationMain.scala'
        temporary.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open('x') as stream:
            stream.write(body)
        (directory / 'Bpu8VerificationMain.scala').write_text(body)
        command = ['mill', '-i', 'xiangshan.test.runMain',
                   'xiangshan.frontend.bpu.Bpu8VerificationMain',
                   '--target', 'systemverilog', '--config', 'DefaultConfig', '--target-dir', str(directory / 'rtl'),
                   '--firtool-opt', f'--split-verilog -o={directory / "rtl"} --preserve-values=all']
        result = None
        try:
            with (directory / 'elaboration.log').open('w') as stream:
                result = subprocess.run(command, cwd=root, env=environment, stdout=stream,
                                        stderr=subprocess.STDOUT, timeout=1800)
        finally:
            temporary.unlink()
            (directory / 'command.json').write_text(json.dumps(command, indent=2) + '\n')
        if result.returncode:
            raise SystemExit(f'{top}: elaboration failed, see {directory / "elaboration.log"}')
        assert all(sha(root / name) == digest for name, digest in hashes.items()), 'Source changed during build'
        rtl = sorted((directory / 'rtl').glob('*.sv'))
        assert rtl and (directory / 'rtl' / (top + '.sv')).is_file(), 'Missing generated module RTL'
        manifest.write_text(json.dumps({
            'schema': 'bpu8-build/v1', 'source_root': str(root), 'source_head': head,
            'has_bpu_flush': args.flush_enabled, 'has_bpu_flush_default': args.default_enabled,
            'top': top, 'configuration': 'DefaultConfig; MBIST/SRAM control off',
            'source_sha256': hashes, 'rtl_sha256': {p.name: sha(p) for p in rtl},
            'command': command, 'returncode': result.returncode,
        }, indent=2) + '\n')
        print(directory, flush=True)


if __name__ == '__main__':
    main()
