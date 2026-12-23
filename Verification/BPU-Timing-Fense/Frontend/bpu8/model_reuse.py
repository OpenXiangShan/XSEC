"""Reuse an identical archived model; bind the complete RTL tree and binary hashes."""
from __future__ import annotations
import hashlib
from functools import lru_cache
import json
import os
from pathlib import Path
import shutil
import subprocess


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=None)
def identity(root):
    root = Path(root).resolve()
    version = subprocess.check_output(['verilator', '--version'], text=True).strip()
    return {'rtl_root': str(root), 'verilator': version,
            'rtl_sha256': {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob('*'))
                           if p.is_file() and p.suffix in ('.sv', '.v', '.svh', '.vh')},
            'compiler_environment': {name: os.getenv(name) for name in
                ('CXX', 'CC', 'CXXFLAGS', 'CPPFLAGS', 'LDFLAGS', 'VERILATOR_ROOT')}}


def record_models(results, rtl_root):
    results = Path(results).resolve()
    models = []
    for interface in sorted(results.glob('pytest-*/*/interface.json')):
        if interface.parent.is_symlink():
            continue
        directory = interface.parent
        info = json.loads(interface.read_text())
        if Path(info['rtl_root']).resolve() != Path(rtl_root).resolve():
            continue
        files = {key: directory / name for key, name in
                 [('binary', 'obj/VBpuFunctionDut'), ('wrapper', 'BpuFunctionDut.sv'), ('main', 'main.cpp')]}
        if not all(p.is_file() for p in files.values()):
            continue
        models.append({'interface': str(interface.relative_to(results)),
                       'files': {key: {'path': str(p.relative_to(results)), 'sha256': sha(p)}
                                 for key, p in files.items()}})
    report = {'schema': 'bpu-identical-models/v1', 'identity': identity(rtl_root), 'models': models}
    path = results / 'model-reuse-identity.json'
    path.write_text(json.dumps(report, indent=2) + '\n')
    return path


def reuse(dut):
    value = os.getenv('TB_BPU_MODEL_REUSE_ROOT')
    if not value or getattr(dut, 'simulator', 'verilator') != 'verilator':
        return None
    base = Path(value).resolve()
    receipt = base / 'model-reuse-identity.json'
    if not receipt.is_file():
        return None
    data = json.loads(receipt.read_text())
    assert data['schema'] == 'bpu-identical-models/v1', receipt
    if data['identity'] != identity(dut.build_root / 'rtl'):
        return None
    wrapper = sha(dut.directory / 'BpuFunctionDut.sv')
    main = sha(dut.directory / 'main.cpp')
    for model in data['models']:
        files = model['files']
        if files['wrapper']['sha256'] != wrapper or files['main']['sha256'] != main:
            continue
        interface = base / model['interface']
        assert interface.resolve().is_relative_to(base)
        info = json.loads(interface.read_text())
        if (info['module'] != dut.module or info['coverage_enabled'] != dut.coverage_enabled or
                info['waveform_enabled'] != dut.waveform_enabled):
            continue
        for file in files.values():
            path = (base / file['path']).resolve()
            assert path.is_relative_to(base) and path.is_file() and sha(path) == file['sha256'], path
        binary = dut.directory / 'obj/VBpuFunctionDut'
        binary.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base / files['binary']['path'], binary)
        proof = {'receipt': str(receipt), 'receipt_sha256': sha(receipt),
                 'original_interface': str(interface), 'model': model,
                 'note': 'Only compilation is reused. Stimulus, simulation, waveforms and coverage are rerun.'}
        (dut.directory / 'model-reuse.json').write_text(json.dumps(proof, indent=2) + '\n')
        return proof
    return None
