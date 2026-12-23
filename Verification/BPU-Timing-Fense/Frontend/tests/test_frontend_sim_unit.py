"""Simulator routing, native coverage attribution and VCS process supervision."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

import frontend_sim as sim
from env import module_run_evidence as evidence
from scripts import build_bpu_function_observe as builder

FE = Path(__file__).resolve().parents[1]


def vcs_build(tmp_path, monkeypatch, *, split=False):
    root = tmp_path / 'frontend-vcs'
    package = root / ('pylib-vcs' if split else 'pylib') / 'Frontend'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('# test fixture, not a native DUT\n')
    (package / 'libUTFrontend.so').write_bytes(b'fixture library')
    rtl = root / 'rtl'
    rtl.mkdir()
    (rtl / 'Frontend.sv').write_text('module Frontend; endmodule\n')
    template = package / 'Frontend.vdb'
    (template / 'snps/coverage/db/testdata/old').mkdir(parents=True)
    (template / 'design.xml').write_text('compiled coverage design')
    (template / 'snps/coverage/db/testdata/old/data').write_text('old samples')
    metadata = {'simulator': 'vcs', 'vcs_fsdb_runtime_hooks': True,
                'dut_library_sha256': evidence.digest(package / 'libUTFrontend.so'),
                'rtl_root': str(rtl), 'source_root': str(tmp_path),
                'rtl_file_sha256': {'Frontend.sv': evidence.digest(rtl / 'Frontend.sv')},
                'vcs_coverage_template': str(template.relative_to(root))}
    (root / 'bpu_function_build.json').write_text(json.dumps(metadata))
    monkeypatch.setenv('TB_FRONTEND_SIM', 'vcs')
    monkeypatch.setenv('TB_DUT_BUILD_ROOT', str(root))
    return root


@pytest.mark.parametrize('split', [False, True])
def test_selects_exact_vcs_build_and_keeps_preload_in_child(tmp_path, monkeypatch, split):
    root = vcs_build(tmp_path, monkeypatch, split=split)
    assert sim.validate_build(required=True)['simulator'] == 'vcs'
    old_preload = os.getenv('LD_PRELOAD')
    child = sim.runtime_environment()
    assert child['LD_PRELOAD'].split(':')[0] == str(sim.library_path())
    assert str(sim.pylib_path()) in child['PYTHONPATH'].split(':')
    assert os.getenv('LD_PRELOAD') == old_preload
    monkeypatch.setenv('TB_FRONTEND_SIM', 'verilator')
    with pytest.raises(RuntimeError, match='simulator mismatch'):
        sim.validate_build(required=True)


@pytest.mark.parametrize('problem', ['library', 'rtl', 'manifest', 'hooks'])
def test_refuses_mismatched_or_unidentified_vcs_build(tmp_path, monkeypatch, problem):
    root = vcs_build(tmp_path, monkeypatch)
    if problem == 'library':
        sim.library_path().write_bytes(b'changed binary')
    elif problem == 'rtl':
        (root / 'rtl/Frontend.sv').write_text('changed RTL')
    elif problem == 'manifest':
        (root / 'bpu_function_build.json').unlink()
    else:
        path = root / 'bpu_function_build.json'
        data = json.loads(path.read_text()); data.pop('vcs_fsdb_runtime_hooks')
        path.write_text(json.dumps(data))
    with pytest.raises(RuntimeError):
        sim.validate_build(required=True)


def test_default_verilator_path_and_invalid_simulator(tmp_path, monkeypatch):
    monkeypatch.delenv('TB_FRONTEND_SIM', raising=False)
    monkeypatch.setenv('TB_DUT_BUILD_ROOT', str(tmp_path))
    assert sim.simulator() == 'verilator'
    assert sim.pylib_path() == tmp_path / 'pylib'
    monkeypatch.setenv('TB_FRONTEND_SIM', 'invalid')
    with pytest.raises(ValueError, match='verilator or vcs'):
        sim.pylib_path()


def test_vpi_access_preserves_existing_hierarchy_and_array_api(monkeypatch):
    calls = []
    pin = SimpleNamespace(W=lambda: 49)
    monkeypatch.setattr(sim, "_VcsVpiSignal", lambda dut, name, raw: raw)
    class SignalName(str):
        def W(self):
            return 49
    class Native:
        def GetInternalSignal(self, name, **kwargs):
            calls.append((name, kwargs)); return SignalName(name)
        def VPIInternalSignalList(self, prefix='', deep=99):
            assert not prefix.startswith('Frontend_top.')
            return ['Frontend_top.Frontend.inner_bpu.mem']
    dut = Native()
    dut.reset = pin
    monkeypatch.setattr(sim, 'vpi_array_elements', lambda dut, name:
                        [f'Frontend_top.{name}[2]', f'Frontend_top.{name}[0]'])
    sim.install_vpi_adapter(dut)
    assert dut.GetInternalSignal('TOP.Frontend_top.reset') is pin
    assert dut.GetInternalSignal('Frontend_top.Frontend.__Vtogcov__valid') == 'Frontend.valid'
    assert dut.GetInternalSignal('Frontend_top.Frontend.mem', index=3) == 'Frontend.mem[3]'
    assert dut.GetInternalSignal('Frontend_top.Frontend.mem', is_array=True) == ['Frontend.mem[0]', 'Frontend.mem[2]']
    assert all(kwargs == {'use_vpi': True} for _, kwargs in calls)
    assert dut.GetInternalSignalList('Frontend_top.Frontend') == ['Frontend_top.Frontend.inner_bpu.mem']
    monkeypatch.setattr(sim, 'vpi_array_elements', lambda *args: [])
    with pytest.raises(RuntimeError, match='cannot enumerate'):
        dut.GetInternalSignal('Frontend_top.Frontend.mem', is_array=True)


def test_fsdb_runtime_adapter_sets_scope_and_controls_pause(tmp_path, monkeypatch):
    vcs_build(tmp_path, monkeypatch)
    events = []
    class Function:
        def __init__(self, name): self.name = name
        def __call__(self, *args):
            events.append((self.name, args))
            return 123 if self.name == 'svGetScopeFromName' else None
    library = SimpleNamespace(**{name: Function(name) for name in
        ['svGetScopeFromName', 'svSetScope', 'xs_fe_wave_open', 'xs_fe_wave_pause', 'xs_fe_wave_resume', 'xs_fe_wave_flush']})
    monkeypatch.setattr(sim.ctypes, 'CDLL', lambda *args, **kwargs: library)
    dut = SimpleNamespace()
    sim.install_fsdb_adapter(dut)
    wave = tmp_path / 'waveforms/case.fsdb'
    dut.SetWaveform(str(wave)); dut.PauseWaveformDump()
    assert dut.WaveformPaused() == 1
    dut.ResumeWaveformDump(); dut.FlushWaveform()
    assert dut.GetWaveFormat() == 'fsdb' and dut.WaveformPaused() == 0
    assert ('xs_fe_wave_open', (os.fsencode(wave),)) in events
    assert sum(name == 'svSetScope' for name, _ in events) == 4


def test_vcs_coverage_copy_removes_old_samples_and_refuses_reuse(tmp_path, monkeypatch):
    vcs_build(tmp_path, monkeypatch)
    monkeypatch.setenv('TB_COVERAGE_DIR', str(tmp_path / 'run/coverage'))
    target = sim.prepare_vcs_coverage()
    assert (target / 'design.xml').is_file()
    assert not (target / 'snps/coverage/db/testdata').exists()
    with pytest.raises(RuntimeError, match='already exists'):
        sim.prepare_vcs_coverage()


@pytest.mark.parametrize('pytest_rc,process_rc,reports,expected', [(0, 0, True, 0), (1, 0, True, 1),
                                                              (0, 4, True, 4), (0, 0, False, 2)])
def test_vcs_process_exit_cannot_hide_pytest_failure(tmp_path, monkeypatch, pytest_rc, process_rc, reports, expected):
    monkeypatch.delenv('TB_MODULE_RUN_ROOT', raising=False)
    path = tmp_path / 'status.json'
    path.write_text(json.dumps({'pytest_exitstatus': pytest_rc, 'reports_complete': reports}))
    assert sim.finalize_vcs_evidence(process_rc, path) == expected
    assert sim.finalize_vcs_evidence(0, tmp_path / 'missing.json') == 2


def test_vcs_evidence_is_hashed_after_session_and_detects_mutation(tmp_path, monkeypatch):
    run = tmp_path / 'run'; run.mkdir()
    monkeypatch.setenv('TB_MODULE_RUN_ROOT', str(run))
    coverage = run / 'coverage/Frontend.vdb'; coverage.mkdir(parents=True)
    (coverage / 'data').write_text('session native counters')
    testdata = coverage / 'snps/coverage/db/testdata/case'
    testdata.mkdir(parents=True)
    (testdata / 'counts').write_text('real runtime sample fixture')
    wave = run / 'waveforms/case.fsdb'; wave.parent.mkdir(); wave.write_bytes(b'FSDB')
    obs = run / 'funcov/case.json'; obs.parent.mkdir(); obs.write_text('{}')
    ledger = run / 'proof/simulations/case.json'
    evidence.write_json(ledger, {'status': 'PENDING_VCS_FINISH', 'coverage': str(coverage),
                                'waveform': str(wave), 'prefix': str(run / 'proof/case'),
                                'pending_observations': str(obs)})
    status = run / 'status.json'
    status.write_text(json.dumps({'pytest_exitstatus': 0, 'reports_complete': True}))
    assert sim.finalize_vcs_evidence(0, status) == 0
    record = json.loads(ledger.read_text())
    assert record['status'] == 'PASS'
    old = record['files']['coverage']['sha256']
    (coverage / 'data').write_text('changed counters')
    assert evidence.digest(coverage) != old



@pytest.mark.parametrize('selected', ['vcs', 'verilator'])
def test_runner_prepare_only_binds_selected_simulator_without_loading_native(tmp_path, monkeypatch, selected):
    monkeypatch.delenv("TB_MODULE_SIM", raising=False)
    root = vcs_build(tmp_path, monkeypatch)
    if selected == 'verilator':
        metadata = root / 'bpu_function_build.json'
        data = json.loads(metadata.read_text()); data['simulator'] = selected
        metadata.write_text(json.dumps(data))
    build = tmp_path / 'rtl-build'; (build / 'rtl').mkdir(parents=True)
    baseline = tmp_path / 'baseline'; (baseline / 'rtl').mkdir(parents=True)
    source = tmp_path / 'source'; source.mkdir()
    run = tmp_path / 'run'
    environment = dict(os.environ, PYTHON=sys.executable, FRONTEND_BUILD=str(root), BUILD=str(build),
                       BASELINE_BUILD=str(baseline), BPU_SOURCE_ROOT=str(source), RUN=str(run),
                       SKIP_STATIC_DELTA='1', ONLY_MODULE='phr')
    result = subprocess.run(['bash', str(FE / 'scripts/run_function_delta_coverage.sh'),
                             '--sim', selected, '--prepare-only'], env=environment,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    binding = json.loads((run / 'dut_binding.json').read_text())
    assert binding['frontend_simulator'] == selected
    assert binding['module_simulator'] == selected
    assert f'full_frontend_sim={selected}' in result.stdout
    assert not (run / 'junit/phr.xml').exists()


@pytest.mark.parametrize('arguments', [['--sim'], ['--sim', 'unknown'], ['--sim=bad']])
def test_runner_invalid_switch_exits_before_creating_run(tmp_path, arguments):
    run = tmp_path / 'run'
    result = subprocess.run(['bash', str(FE / 'scripts/run_function_delta_coverage.sh'), *arguments],
                            env=dict(os.environ, RUN=str(run)), text=True, capture_output=True)
    assert result.returncode == 2
    assert not run.exists()


def test_vcs_build_exports_supplied_rtl_and_keeps_production_bytes(tmp_path, monkeypatch):
    rtl_build = tmp_path / 'rtl-build'; rtl = rtl_build / 'rtl'; rtl.mkdir(parents=True)
    source = tmp_path / 'source'; source.mkdir()
    original = 'module Frontend(input clock); endmodule\n'
    (rtl / 'Frontend.sv').write_text(original)
    (rtl / 'filelist.f').write_text('Frontend.sv\n')
    (rtl_build / 'bpu_function_build.json').write_text(json.dumps({'source_root': str(source),
        'parameters': {'HasBpuFlush': True}}))
    xsp = tmp_path / 'python/xspcomm'; xsp.mkdir(parents=True)
    (xsp / '_pyxspcomm.so').write_bytes(b'fixture')
    vcs = tmp_path / 'tools/vcs'; (vcs / 'bin').mkdir(parents=True)
    executable = vcs / 'bin/vcs'; executable.write_text('#!/bin/sh\nexit 0\n'); executable.chmod(0o755)
    verdi = tmp_path / 'tools/verdi'; verdi.mkdir()
    monkeypatch.setenv('VCS_HOME', str(vcs)); monkeypatch.setenv('VERDI_HOME', str(verdi))
    output = tmp_path / 'output'; project = output / 'pylib/Frontend'
    calls = []
    def fake_run(command, **kwargs):
        calls.append(command)
        if 'export' in command:
            project.mkdir(parents=True)
            (project / 'Frontend_top.sv').write_text('module Frontend_top;\nendmodule\n')
            (project / 'python').mkdir()
            (project / 'python/Makefile').write_text('\t@cp -r /old/xspcomm xspcomm\n\t@cd ../ && PYTHONPATH=.:old python3 example.py\n')
        elif command[0] == 'make':
            wrapper = (project / 'Frontend_top.sv').read_text()
            assert 'xs_fe_wave_open' in wrapper and '$fsdbSwitchDumpfile' in wrapper
            assert 'LD_PRELOAD=' in (project / 'python/Makefile').read_text()
            (project / 'libUTFrontend.so').write_bytes(b'compiled fixture')
            (project / 'Frontend.vdb').mkdir()
            (project / 'Frontend.vdb/design.xml').write_text('design')
        else:
            (project / 'Frontend_offset.yaml').write_text('variables: []\n')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(builder.subprocess, 'run', fake_run)
    args = SimpleNamespace(rtl_build=rtl_build, output=output, source_root=None, resume=False,
                           jobs=2, timeout=60, picker='/fixture/picker', filelist=None,
                           xspcomm_python=xsp.parent)
    builder.vcs_build(args)
    metadata = json.loads((output / 'bpu_function_build.json').read_text())
    assert metadata['simulator'] == 'vcs'
    assert metadata['parameters']['HasBpuFlush'] is True
    assert metadata['production_rtl_modified'] is False
    assert (rtl / 'Frontend.sv').read_text() == original
    assert metadata['dut_library_sha256'] == evidence.digest(project / 'libUTFrontend.so')
    export = calls[0]
    assert export[export.index('--sim') + 1] == 'vcs'
    assert export[export.index('--access-mode') + 1] == 'dpi'
    assert '--vpi' in export and '--coverage' in export and '-w' not in export
    assert any(argument.startswith('--vflag=-cm ') for argument in export)
    assert (output / 'rtl').resolve() == rtl
    with pytest.raises(SystemExit, match='empty VCS output'):
        builder.vcs_build(args)


@pytest.mark.parametrize('mode,expected', [('normal', 0), ('failed', 1), ('early_exit', 2)])
def test_supervisor_checks_real_child_exit_and_saved_report_status(tmp_path, monkeypatch, mode, expected):
    from scripts import run_vcs_pytest as runner
    monkeypatch.setenv('TB_REG_LOG_DIR', str(tmp_path))
    monkeypatch.delenv('TB_MODULE_RUN_ROOT', raising=False)
    # Exercise a real subprocess without preloading native VCS during unit tests.
    monkeypatch.setattr(sim, 'runtime_environment', lambda: dict(os.environ))
    child = "import json,os; from pathlib import Path; "
    if mode != 'early_exit':
        child += "Path(os.environ['TB_VCS_SESSION_STATUS_FILE']).write_text(json.dumps({'reports_complete': True, 'pytest_exitstatus': " + ('1' if mode == 'failed' else '0') + "})); "
    child += 'os._exit(0)'
    monkeypatch.setattr(sys, 'argv', ['run_vcs_pytest.py', sys.executable, '-c', child])
    assert runner.main() == expected


def test_pytest_vcs_plugin_writes_final_status_after_real_test_session(tmp_path):
    path = tmp_path / 'test_status.py'
    path.write_text('def test_status():\n    assert True\n')
    status = tmp_path / 'status.json'
    environment = dict(os.environ, TB_FRONTEND_SIM='vcs', TB_VCS_SESSION_STATUS_FILE=str(status),
                       PYTHONPATH=str(FE), PYTEST_ADDOPTS='')
    environment.pop('TB_MODULE_RUN_ROOT', None)
    result = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:rerunfailures',
                             '-p', 'frontend_sim_pytest', '-o', 'addopts=', '-q', str(path)],
                            env=environment, cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(status.read_text()) == {'reports_complete': True, 'pytest_exitstatus': 0}


def test_module_subprocess_drops_only_vcs_frontend_preload(tmp_path, monkeypatch):
    from env.bpu_rtl_dut import _module_environment
    vcs_build(tmp_path, monkeypatch)
    selected = str(sim.library_path())
    monkeypatch.setenv('LD_PRELOAD', selected + ':/other/keep.so')
    monkeypatch.setenv('LD_LIBRARY_PATH', str(sim.library_path().parent) + ':/other/lib')
    assert _module_environment()['LD_LIBRARY_PATH'] == '/other/lib'
    assert _module_environment()['LD_PRELOAD'] == '/other/keep.so'
    assert os.environ['LD_PRELOAD'].startswith(selected)
    monkeypatch.setenv('LD_PRELOAD', selected)
    assert 'LD_PRELOAD' not in _module_environment()


def test_factory_reuses_one_vcs_context_and_finishes_only_at_session_end(tmp_path, monkeypatch):
    from env.dut_factory import create_frontend_dut
    root = vcs_build(tmp_path, monkeypatch)
    monkeypatch.setenv('TB_COVERAGE_DIR', str(tmp_path / 'coverage'))
    for name in ('_VCS_DUT', '_VCS_FINISH', '_VCS_ROOT'):
        monkeypatch.setattr(sim, name, None)
    monkeypatch.setattr(sim, 'install_fsdb_adapter', lambda dut: None)
    monkeypatch.setattr(sim, 'install_vpi_adapter', lambda dut: None)
    calls = []
    class Native:
        def __init__(self, arguments):
            calls.append(('construct', arguments, Path.cwd()))
        def Finish(self): calls.append(('finish',))
    package = sim.pylib_path() / 'Frontend/__init__.py'
    monkeypatch.setitem(sys.modules, 'Frontend', SimpleNamespace(DUTFrontend=Native, __file__=str(package)))
    old_cwd = Path.cwd()
    first = create_frontend_dut()
    second = create_frontend_dut()
    assert first is second
    assert calls[0][2] == package.parent
    assert '-cm_dir' in calls[0][1]
    assert not any(call[0] == 'finish' for call in calls)
    assert Path.cwd() == old_cwd
    assert first._frontend_module_path == str(package)
    sim.finish_vcs_session(); sim.finish_vcs_session()
    assert sum(call[0] == 'finish' for call in calls) == 1
