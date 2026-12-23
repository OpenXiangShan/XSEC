"""Run-local attribution for real module simulations (no behavioral model)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import uuid

_CURRENT_TEST = None
_CURRENT_FIXTURE = None


def run_root():
    value = os.getenv('TB_MODULE_RUN_ROOT')
    return Path(value).resolve() if value else None


def set_current_test(nodeid):
    global _CURRENT_TEST
    _CURRENT_TEST = nodeid


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def artifact_size(path):
    path = Path(path)
    return sum(p.stat().st_size for p in path.rglob('*') if p.is_file()) if path.is_dir() else path.stat().st_size


def digest(path):
    path = Path(path)
    if path.is_dir():
        # Hash names and file contents; directory mtimes are not evidence.
        entries = [(str(p.relative_to(path)), digest(p)) for p in sorted(path.rglob('*')) if p.is_file()]
        return hashlib.sha256(json.dumps(entries, separators=(',', ':')).encode()).hexdigest()
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def _reference(path):
    root = run_root()
    path = Path(path).resolve()
    if not root or not path.is_relative_to(root):
        raise ValueError(f'module evidence outside this run: {path}')
    return {'path': str(path), 'sha256': digest(path), 'size': artifact_size(path)}


def start_simulation(dut, prefix, coverage, waveform):
    root = run_root()
    if root is None:
        return
    interface = dut.directory / 'interface.json'
    binding = getattr(dut, '_module_build_binding', None)
    if binding is None:
        info = json.loads(interface.read_text())
        rtl_root = Path(info['rtl_root']).resolve()
        # Bind the concrete generated files, not just a shared source-tree label.
        paths = sorted(rtl_root.glob('*.sv'))
        identity = {'rtl_root': str(rtl_root), 'source_root': info.get('source_root'),
                    'module': dut.module, 'simulator': getattr(dut, 'simulator', 'verilator'), 'rtl_sha256': {p.name: digest(p) for p in paths},
                    'runtime_sha256': {str(p.resolve()): digest(p) for p in
                        [dut.directory / name for name in ('BpuFunctionDut.sv', 'main.cpp', 'ModuleVcsHarness.sv', 'build_command.json', 'obj/VBpuFunctionDut', 'obj/simv')]
                        if p.is_file()}}
        build_manifest = dut.build_root / 'bpu_function_build.json'
        if build_manifest.is_file():
            identity['build_manifest'] = json.loads(build_manifest.read_text())
        identity_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        binding = root / 'proof/builds' / (identity_id + '.json')
        if not binding.exists():
            write_json(binding, identity)
        dut._module_build_binding = binding
    token = uuid.uuid4().hex
    record = {'schema': 'module-simulation-evidence/v1', 'run_id': root.name,
              'testcase': _CURRENT_TEST, 'fixture_id': _CURRENT_FIXTURE,
              'module': dut.module, 'status': 'STARTED',
              'build': _reference(binding), 'interface': _reference(interface),
              'coverage': str(coverage) if coverage else None,
              'waveform': str(waveform) if waveform else None,
              'prefix': str(prefix), 'session': prefix.name.startswith('session_')}
    ledger = root / 'proof/simulations' / (token + '.json')
    write_json(ledger, record)
    dut._module_evidence_record = ledger


def finish_simulation(dut, *, error=None):
    ledger = getattr(dut, '_module_evidence_record', None)
    if ledger is None:
        return
    record = json.loads(ledger.read_text())
    prefix = Path(record['prefix'])
    if record['session']:
        stimulus, samples = prefix.with_suffix('.stimulus.jsonl'), prefix.with_suffix('.samples.jsonl.gz')
    else:
        number = prefix.name.removeprefix('run_')
        stimulus = prefix.parent / f'stimulus_{number}.json'
        samples = prefix.parent / f'samples_{number}.jsonl'
    paths = {'stimulus': stimulus, 'samples': samples, 'exit': prefix.with_suffix('.exit.json'),
             'artifacts': prefix.with_suffix('.artifacts.json')}
    for kind in ('coverage', 'waveform'):
        if record[kind]:
            paths[kind] = Path(record[kind])
    problems = []
    record['files'] = {}
    for key, path in paths.items():
        try:
            record['files'][key] = _reference(path)
            if not path.stat().st_size:
                problems.append(f'empty {key}: {path}')
        except (OSError, ValueError) as exc:
            problems.append(str(exc))
    if error:
        problems.append(error)
    record['errors'] = problems
    record['status'] = 'PASS' if not problems else 'INCOMPLETE'
    write_json(ledger, record)
    dut._module_evidence_record = None


_FRONTEND_BINDINGS = {}


def start_frontend(dut, build_root, *, coverage, waveform, testcase):
    """Bind the loaded full Frontend to its real library and generated RTL."""
    root = run_root()
    if root is None:
        return None
    from .bpu_rtl_dut import _manifest_source_root
    build_root = Path(build_root).resolve()
    package = Path(dut._frontend_module_path).resolve()
    import frontend_sim
    selected_pylib = frontend_sim.pylib_path() if frontend_sim.build_root() == build_root else build_root / 'pylib'
    if not package.is_relative_to(selected_pylib):
        raise ValueError(f'loaded Frontend package differs from selected build: {package}')
    binding = _FRONTEND_BINDINGS.get((str(root), str(build_root)))
    if binding is None:
        rtl = (build_root / 'rtl').resolve()
        library = package.parent / 'libUTFrontend.so'
        identity = {'rtl_root': str(rtl), 'source_root': str(_manifest_source_root(build_root) or ''),
                    'module': 'Frontend', 'simulator': frontend_sim.simulator(), 'rtl_sha256': {p.name: digest(p) for p in sorted(rtl.glob('*.sv'))},
                    'binary_sha256': {str(p): digest(p) for p in (package, library)},
                    'frontend_wrapper_sha256': {str(p.resolve()): digest(p)
                        for p in sorted(package.parent.glob('Frontend_top.sv'))}}
        manifest = build_root / 'bpu_function_build.json'
        if manifest.is_file():
            identity['build_manifest'] = json.loads(manifest.read_text())
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        binding = root / 'proof/builds' / (key + '.json')
        write_json(binding, identity)
        _FRONTEND_BINDINGS[(str(root), str(build_root))] = binding
    token = uuid.uuid4().hex
    prefix = root / 'proof/frontend' / token
    interface = prefix.with_suffix('.interface.json')
    write_json(interface, {'module': 'Frontend', 'package': str(package), 'build_root': str(build_root)})
    ledger = root / 'proof/simulations' / (token + '.json')
    write_json(ledger, {'schema': 'module-simulation-evidence/v1', 'kind': 'frontend',
                       'run_id': root.name, 'testcase': testcase, 'module': 'Frontend',
                       'status': 'STARTED', 'build': _reference(binding), 'interface': _reference(interface),
                       'coverage': str(coverage), 'waveform': str(waveform), 'prefix': str(prefix)})
    return ledger


def finish_frontend(ledger, *, observations=None, error=None, completion='DUT.Finish returned'):
    """Frontend event reports and waves are observations, not module step samples."""
    if ledger is None:
        return
    record = json.loads(ledger.read_text())
    exit_path = Path(record['prefix']).with_suffix('.exit.json')
    write_json(exit_path, {'returncode': 0 if error is None else 1, 'timed_out': False,
                           'completion': completion if error is None else str(error)})
    files = {'coverage': record['coverage'], 'waveform': record['waveform'], 'exit': exit_path}
    if observations:
        files['frontend_observations'] = observations
    problems = [str(error)] if error else []
    if not observations:
        problems.append('Frontend recorder observations missing')
    record['files'] = {}
    for kind, path in files.items():
        try:
            record['files'][kind] = _reference(path)
            if not artifact_size(path):
                problems.append(f'empty {kind}: {path}')
        except (OSError, ValueError) as exc:
            problems.append(str(exc))
    record['errors'] = problems
    record['status'] = 'INCOMPLETE' if problems else 'PASS'
    write_json(ledger, record)
