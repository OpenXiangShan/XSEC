#!/usr/bin/env python3
"""Build a separate Frontend binding with the documented read-only BPU exports."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import re
import shlex
import sys

FRONTEND = Path(__file__).resolve().parents[1]
WORKSPACE = FRONTEND.parents[4]
if str(FRONTEND) not in sys.path:
    sys.path.insert(0, str(FRONTEND))
from bpu8.artifacts import DEFAULT_FULLCORE_BUILD, inspect_build
from bpu8.rtl import frontend_observation_config


def rtl_provenance(args):
    root = args.rtl_build.resolve()
    original = root / 'bpu_function_build.json'
    provenance = json.loads(original.read_text()) if original.is_file() else {}
    if (root / 'bpu8-build.json').is_file() or (root / 'build-info.json').is_file():
        identity = inspect_build(root, source_root=args.source_root)
        provenance.update(source_root=identity['source_root'], source_commit=identity['source_head'],
                          source_file_sha256=identity['source_sha256'],
                          source_evidence=identity['source_evidence'], rtl_build_identity=identity,
                          parameters={'HasBpuFlush': identity['has_bpu_flush'],
                                      'HasBpuFlushDefault': identity['has_bpu_flush_default']})
    source = Path(args.source_root).resolve() if args.source_root else None
    if source is None and provenance.get('source_root'):
        source = Path(provenance['source_root']).resolve()
    if source is None:
        raise SystemExit('Build requires --source-root or a source-identified RTL build manifest')
    if provenance.get('source_root') and Path(provenance['source_root']).resolve() != source:
        raise SystemExit('Selected source root differs from the supplied RTL manifest')
    provenance['source_root'] = str(source)
    return provenance


def observation_config(rtl_build, output, provenance):
    if 'rtl_build_identity' not in provenance:
        return FRONTEND / 'config/bpu_function_observe.yaml'
    config = output / 'bpu8-observe.yaml'
    exports = frontend_observation_config(rtl_build, config)
    (output / 'observation-exports.json').write_text(json.dumps(exports, indent=2) + '\n')
    return config



# Only this generated picker wrapper is extended. Production RTL is read-only.
VCS_WAVE_TASKS = r"""
  export "DPI-C" task xs_fe_wave_open;
  export "DPI-C" task xs_fe_wave_pause;
  export "DPI-C" task xs_fe_wave_resume;
  export "DPI-C" task xs_fe_wave_flush;
  bit xs_fe_wave_started = 0;
  task xs_fe_wave_open(input string filename);
    if (xs_fe_wave_started) begin
      $fsdbSwitchDumpfile(filename);
    end else begin
      $fsdbDumpfile(filename);
      $fsdbDumpvars(0, Frontend_top);
      xs_fe_wave_started = 1;
    end
    $fsdbDumpon;
  endtask
  task xs_fe_wave_pause; $fsdbDumpoff; endtask
  task xs_fe_wave_resume; $fsdbDumpon; endtask
  task xs_fe_wave_flush; $fsdbDumpflush; endtask
"""


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()



def picker_executable(value):
    path = Path(value).resolve()
    # The pip console script in this environment joins argv with spaces before
    # invoking os.system(), losing quoting in --vflag and paths. Invoke its
    # packaged native executable directly so subprocess preserves argv.
    try:
        launcher = path.read_bytes()[:1024]
    except OSError:
        return path
    if b'from picker import cmd' in launcher:
        import importlib.util
        spec = importlib.util.find_spec('picker')
        if spec and spec.origin:
            native = Path(spec.origin).parent / 'bin/picker'
            if native.is_file():
                return native.resolve()
        raise RuntimeError('Cannot locate native picker executable; pass --picker /path/to/picker/bin/picker')
    return path

def vcs_build(args):
    """Compile only the caller's existing RTL; never run Scala elaboration."""
    if args.resume:
        raise SystemExit('VCS builds require a fresh output; --resume is currently Verilator-only')
    rtl_build = args.rtl_build.resolve()
    rtl = rtl_build / 'rtl'
    output = args.output.resolve()
    original = rtl_build / 'bpu_function_build.json'
    provenance = rtl_provenance(args)
    source = Path(provenance['source_root'])
    if not source.is_dir() or not (rtl / 'Frontend.sv').is_file():
        raise SystemExit('Missing selected source directory or rtl/Frontend.sv')
    if output.exists() and any(output.iterdir()):
        raise SystemExit('Use a new empty VCS output directory')
    if output == rtl_build or output.is_relative_to(rtl):
        raise SystemExit('Use a separate VCS output directory')
    environment = dict(os.environ, CCACHE_DISABLE='1', NPROC=str(args.jobs))
    for variable in ('VCS_HOME', 'VERDI_HOME'):
        value = environment.get(variable)
        if not value or not Path(value).is_dir():
            raise SystemExit(f'{variable} must name an installed tool directory')
    environment['PATH'] = os.pathsep.join([str(picker_executable(args.picker).parent),
                                         environment.get('PATH', ''),
                                         str(Path(environment['VCS_HOME']) / 'bin')])
    if not shutil.which('vcs', path=environment['PATH']):
        raise SystemExit('vcs executable not found in VCS_HOME/bin or PATH')
    xspcomm = args.xspcomm_python.resolve() if args.xspcomm_python else None
    if xspcomm is None or not (xspcomm / 'xspcomm/_pyxspcomm.so').is_file():
        raise SystemExit('VCS requires --xspcomm-python pointing to the parent of a compatible xspcomm/_pyxspcomm.so')
    before = {p.name: file_digest(p) for p in sorted(rtl.glob('*.sv'))}
    # Chisel's generated filelist is one path per line. Resolve relative paths
    # against its own directory. Reject unsupported directives explicitly.
    source_list = args.filelist.resolve() if args.filelist else rtl / 'filelist.f'
    sources = []
    for line in source_list.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('//'):
            continue
        if line.startswith(('+', '-')):
            raise SystemExit(f'Unsupported filelist directive: {line}; supply a flattened list of RTL paths')
        path = Path(line)
        path = path if path.is_absolute() else source_list.parent / path
        path = path.resolve()
        if not path.is_file():
            raise SystemExit(f'Filelist input missing: {path}')
        sources.append(path)
    if not sources:
        raise SystemExit('Empty RTL filelist')
    input_hashes = {str(p): file_digest(p) for p in sources}
    output.mkdir(parents=True, exist_ok=True)
    config = observation_config(rtl_build, output, provenance)
    (output / 'rtl').symlink_to(rtl.resolve(), target_is_directory=True)
    filelist = output / 'rtl-files.txt'
    filelist.write_text('\n'.join(map(str, sources)) + '\n')
    project = output / 'pylib/Frontend'
    environment['LD_LIBRARY_PATH'] = os.pathsep.join([str(project), environment.get('LD_LIBRARY_PATH', '')]).rstrip(os.pathsep)
    commands = []
    with (output / 'build.log').open('w') as log:
        def execute(command, cwd, timeout):
            commands.append(command)
            subprocess.run(command, cwd=cwd, env=environment, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=timeout)
        execute([str(picker_executable(args.picker)), 'export', str(rtl / 'Frontend.sv'),
                 '--sname', 'Frontend', '--tname', 'Frontend', '--filelist', str(filelist),
                 '--sim', 'vcs', '--access-mode', 'dpi', '--vpi', '--coverage', '--verbose',
                 '--vflag=-cm line+cond+fsm+tgl+branch+assert -cm_dir ' + shlex.quote(str(project / 'Frontend.vdb')),
                 '--lang', 'python', '--autobuild', 'false', '--cp_lib', 'true',
                 '--internal', str(config), '--tdir', str(project)], output, 300)
        wrapper = project / 'Frontend_top.sv'
        text = wrapper.read_text()
        if not text.rstrip().endswith('endmodule'):
            raise RuntimeError(f'Unexpected picker wrapper structure: {wrapper}')
        wrapper.write_text(text[:text.rfind('endmodule')] + VCS_WAVE_TASKS + '\nendmodule\n')
        # Older picker versions call example.py as part of make, before the
        # release layout is installed. Use the same VCS preload/xspcomm pair.
        smoke = project / 'python/Makefile'
        text = smoke.read_text()
        text = re.sub(r'(?m)^\t@cp -r .*?/xspcomm xspcomm$',
                      lambda _: '\t@cp -r ' + shlex.quote(str(xspcomm / 'xspcomm')) + ' xspcomm', text)
        preload = shlex.quote(str(project / 'UT_Frontend/libUTFrontend.so'))
        text = text.replace('PYTHONPATH=', f'LD_PRELOAD={preload} PYTHONPATH={shlex.quote(str(xspcomm))}:')
        smoke.write_text(text)
        python_vcs = project / 'python/cmake/vcs.cmake'
        if python_vcs.is_file():
            # GCC 13 treats -no-pie after -shared as an executable link,
            # causing missing main/Python symbols for the SWIG extension.
            text = python_vcs.read_text()
            python_vcs.write_text(re.sub(r'(?m)^\s*-no-pie\s*$', '', text))
        execute(['make', f'NPROC={args.jobs}'], project, args.timeout)
        # Some picker templates keep the Python package in UT_Frontend
        # instead of installing it at the exported Frontend package root.
        package = project / 'UT_Frontend'
        if (package / '_UT_Frontend.so').is_file():
            for name in ('__init__.py', '_UT_Frontend.so', 'libUT_Frontend.py',
                         'libUTFrontend.so', 'libDPIFrontend.so'):
                shutil.copy2(package / name, project / name)
            for name in ('xspcomm', 'libDPIFrontend.so.daidir'):
                if (package / name).is_dir():
                    shutil.copytree(package / name, project / name, dirs_exist_ok=True)
        library = project / 'libUTFrontend.so'
        if not library.is_file():
            raise RuntimeError('VCS build did not produce libUTFrontend.so')
        # Keep VCS's native database. It is not a Verilator .dat file.
        # The explicit -cm_dir above selects this database. The picker
        # example can also create a runtime copy beside its nested .so.
        template = project / 'Frontend.vdb'
        if not template.is_dir():
            raise RuntimeError(f'Native VCS coverage template missing: {template}; see {output / "build.log"}')
        inventory_environment = dict(environment, LD_PRELOAD=str(library))
        command = [sys.executable, str(FRONTEND / 'tools/export_vcs_signal_inventory.py'),
                   '--pylib', str(project.parent), '--output', str(project / 'Frontend_offset.yaml')]
        commands.append(command)
        subprocess.run(command, cwd=output, env=inventory_environment, stdout=log,
                       stderr=subprocess.STDOUT, check=True, timeout=300)
    if before != {p.name: file_digest(p) for p in sorted(rtl.glob('*.sv'))}:
        raise RuntimeError('Selected production RTL changed during VCS build')
    if any(file_digest(Path(p)) != expected for p, expected in input_hashes.items()):
        raise RuntimeError('An input file changed during VCS build')
    receipt = dict(provenance)
    receipt.pop('rtl_sha256', None)
    runtime_files = [p for p in project.rglob('*') if p.is_file() and (p.suffix in {'.so', '.sv', '.json', '.yaml'} or p.name == '__init__.py') and '.vdb' not in str(p) and 'build' not in p.relative_to(project).parts]
    receipt.update(runtime_file_sha256={str(p.relative_to(output)): file_digest(p) for p in runtime_files},
                   simulator='vcs', source_root=str(source), rtl_root=str(rtl.resolve()),
                   rtl_file_sha256=before, input_file_sha256=input_hashes,
                   commands=commands, production_rtl_modified=False,
                   observation_config=str(config), observation_sha256=file_digest(config),
                   dut_library_sha256=file_digest(library), vcs_fsdb_runtime_hooks=True,
                   vcs_coverage_template=str(template.relative_to(output)),
                   xspcomm_python=str(xspcomm))
    # Carry actual parameters from the caller's RTL receipt; never infer true
    # simply because a directory happens to be named "flush".
    receipt.setdefault('parameters', {})
    info = rtl_build / 'build-info.json'
    if not original.is_file() and info.is_file():
        metadata = json.loads(info.read_text())
        receipt['rtl_build_info'] = metadata
        if 'rtl_build_identity' not in receipt and metadata.get('status') == 'success' and metadata.get('config') in ('BPUFlushConfig', 'BPUFlushDefaultOnConfig'):
            receipt['parameters']['HasBpuFlush'] = True
    (output / 'bpu_function_build.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(f'TB_FRONTEND_SIM=vcs TB_DUT_BUILD_ROOT={output}')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sim', choices=('verilator', 'vcs'), default='verilator')
    parser.add_argument('--source-root', type=Path, help='source identity of the supplied RTL (required for VCS without a manifest)')
    parser.add_argument('--filelist', type=Path, help='flat RTL filelist; paths are relative to this file')
    parser.add_argument('--xspcomm-python', type=Path, help='parent directory of the compatible VCS xspcomm package')
    parser.add_argument('--rtl-build', type=Path, default=DEFAULT_FULLCORE_BUILD)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--picker', default=shutil.which('picker'))
    parser.add_argument('--jobs', type=int, default=8)
    parser.add_argument('--timeout', type=int, default=7200, help='maximum seconds for compilation and binding')
    parser.add_argument('--resume', action='store_true', help='resume the generated project without re-exporting it')
    args = parser.parse_args()
    assert args.picker and args.jobs > 0 and args.timeout > 0
    if args.sim == 'vcs':
        vcs_build(args)
        return
    output = args.output.resolve()
    rtl = args.rtl_build.resolve() / 'rtl'
    provenance = rtl_provenance(args)
    assert (rtl / 'Frontend.sv').is_file()
    assert output != args.rtl_build.resolve(), 'use a separate output directory'
    output.mkdir(parents=True, exist_ok=True)
    config = observation_config(args.rtl_build.resolve(), output, provenance)
    link = output / 'rtl'
    if not link.exists():
        link.symlink_to(rtl, target_is_directory=True)
    assert link.resolve() == rtl
    sources = [rtl / name.strip() for name in (rtl / 'filelist.f').read_text().splitlines()
               if name.strip() and not name.lstrip().startswith('//')]
    assert all(path.is_file() for path in sources)
    filelist = output / 'rtl-files.txt'
    filelist.write_text('\n'.join(map(str, sources)) + '\n')
    project = output / 'pylib/Frontend'
    environment = dict(os.environ, CCACHE_DISABLE='1')
    # Add executable tools only. Do not source an activation script that can
    # replace the shared library search path of an existing Frontend package.
    picker = picker_executable(args.picker)
    environment.pop('LD_LIBRARY_PATH', None)
    environment.pop('LD_PRELOAD', None)
    environment['PATH'] = str(picker.parent) + os.pathsep + environment.get('PATH', '')
    commands = []
    print(f'Build log: {output / "build.log"}', flush=True)
    with (output / 'build.log').open('a', encoding='utf-8') as log:
        if not args.resume:
            assert not project.exists(), 'project exists; use --resume or a fresh output directory'
            command = [str(picker), 'export', '--sname', 'Frontend', '--tname', 'Frontend',
                       '--fs', str(filelist), '--tdir', str(output / 'pylib') + '/',
                       '--internal', str(config), '--rw', 'mem_direct', '--vpi', '-c',
                       '-w', 'function_test.fst', '--autobuild', 'false']
            commands.append(command)
            subprocess.run(command, env=environment, cwd=output, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=300)
        header = project / 'build/DPIFrontend/VFrontend___024root.h'
        if args.resume and header.is_file() and not (project / 'mem_direct').is_dir():
            # The older picker Makefile tests header existence at parse time;
            # a resumed build may have the header without an offset project.
            template = picker.parent.parent / 'share/picker/template/mem_direct'
            command = [str(picker), 'export', str(header), '--source_dir', str(template),
                       '--target_dir', './mem_direct', '--source_module_name', 'Frontend', '--sim', 'verilator']
            commands.append(command)
            subprocess.run(command, env=environment, cwd=project, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=300)
        command = ['make', f'NPROC={args.jobs}', 'SIMULATOR_FLAGS=']
        commands.append(command)
        subprocess.run(command, env=environment, cwd=project, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=args.timeout)
    assert (project / 'libUTFrontend.so').is_file(), 'picker did not produce the DUT library'
    digest = hashlib.sha256()
    for path in sources:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    receipt = dict(provenance)
    receipt.update({
        'rtl_root': str(rtl), 'rtl_sha256': digest.hexdigest(), 'commands': commands,
        'simulator': 'verilator', 'dut_library_sha256': file_digest(project / 'libUTFrontend.so'),
        'rtl_file_sha256': {p.name: file_digest(p) for p in sorted(rtl.glob('*.sv'))},
        'input_file_sha256': {str(p): file_digest(p) for p in sources},
        'observation_config': str(config), 'observation_sha256': hashlib.sha256(config.read_bytes()).hexdigest(),
        'production_rtl_modified': False,
    })
    (output / 'bpu_function_build.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(f'TB_DUT_BUILD_ROOT={output}')


if __name__ == '__main__':
    main()
