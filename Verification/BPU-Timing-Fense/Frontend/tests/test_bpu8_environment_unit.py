"""Current interfaces, independent flush requests and source identity guards."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from toffee.bundle import DummySignal

from bpu8.artifacts import inspect_build, DEFAULT_FULLCORE_BUILD, DEFAULT_OFF_BUILD
from bpu8.rtl import module_ports, frontend_observation_config
from env.bundles import (bind_bundle_required, CSRControlBundle, ClockResetBundle,
                         BackendCtrlBundle, BackendFromFtqBundle)
from env.dut_factory import FakeSignal, FakeDUTFrontend
from env.frontend_env import FrontendEnv
from env import api
import frontend_sim
from env.interface_aliases import install_frontend_aliases, require_frontend_traffic_ports


@pytest.mark.parametrize('kind,attribute,pin', [
    (CSRControlBundle, 'io_csrCtrl_bp_ctrl_ubtbEnable', 'io_csrCtrl_bpCtrl_ubtbEnable'),
    (CSRControlBundle, 'io_csrCtrl_bp_ctrl_rasEnable', 'io_csrCtrl_bpCtrl_rasEnable'),
    (CSRControlBundle, 'io_csrCtrl_pf_ctrl_l1I_pf_enable', 'io_csrCtrl_pfCtrl_l1I_pf_enable'),
    (CSRControlBundle, 'io_csrCtrl_distribute_csr_w_valid', 'io_csrCtrl_distributeCsr_w_valid'),
    (BackendCtrlBundle, 'can_accept', 'io_backend_toIBuf_decodeCanAccept'),
    (BackendFromFtqBundle, 'io_backend_fromFtq_startPc_addr', 'io_backend_fromFtq_startPc_0_addr'),
])
def test_real_current_interface_aliases(kind, attribute, pin):
    root = DEFAULT_FULLCORE_BUILD
    if not (root / 'rtl/Frontend.sv').is_file():
        pytest.skip('current whole-core RTL not generated on this host')
    dut = SimpleNamespace(**{n: FakeSignal() for _, _, n in module_ports('Frontend', root)})
    interface = bind_bundle_required(kind, dut)
    signal = getattr(interface, attribute)
    assert signal is getattr(dut, pin)
    signal.value = 1
    assert getattr(dut, pin).value == 1


def test_bpu_request_keeps_fencei_low_and_cleans_up_after_exception():
    dut = FakeDUTFrontend()
    env = FrontendEnv(dut, register_callbacks=False)
    env.set_bp_context_flush_enable(bpu_flush_enable=1, ubtb_flush_enable=1)
    samples = []
    def step(cycles):
        samples.append((cycles, dut.io_bpuFlush.value, dut.io_fencei.value))
    env.step = step
    api.api_Frontend_arm_bpu_context_flush(env, ctrl_settle_cycles=0,
                                           flush_high_cycles=2, post_flush_cycles=3)
    assert samples == [(2, 1, 0), (3, 0, 0)]
    assert env.bpu_flush_observer.control_events[-1]['type'] == 'bpu_flush'
    def failure(cycles):
        raise RuntimeError('test step failure')
    env.step = failure
    with pytest.raises(RuntimeError, match='step failure'):
        env.pulse_bpu_flush()
    assert dut.io_bpuFlush.value == 0 and dut.io_fencei.value == 0


def test_disabled_frontend_binds_without_accepting_a_refresh_request():
    if not (DEFAULT_OFF_BUILD / 'rtl/Frontend.sv').is_file():
        pytest.skip('independent whole-core OFF RTL not generated on this host')
    dut = SimpleNamespace(**{n: FakeSignal() for _, _, n in module_ports('Frontend', DEFAULT_OFF_BUILD)})
    clocks = bind_bundle_required(ClockResetBundle, dut)
    controls = bind_bundle_required(CSRControlBundle, dut)
    assert isinstance(clocks.io_bpuFlush, DummySignal)
    env = FrontendEnv.__new__(FrontendEnv)
    env.clock_reset, env.csr_ctrl_if = clocks, controls
    with pytest.raises(RuntimeError, match='HasBpuFlush=false'):
        env.pulse_bpu_flush()
    with pytest.raises(RuntimeError, match='HasBpuFlush=false'):
        env.set_bp_context_flush_enable(bpu_flush_enable=1, ubtb_flush_enable=1)


@pytest.mark.parametrize('corrupt', [None, 'source', 'rtl', 'configuration', 'incomplete'])
def test_wholecore_receipt_requires_unchanged_inputs(tmp_path, monkeypatch, corrupt):
    from bpu8 import artifacts
    root, source = tmp_path / 'build', tmp_path / 'source'
    (root / 'rtl').mkdir(parents=True); source.mkdir()
    sf, rf = source / 'Test.scala', root / 'rtl/Bpu.sv'
    sf.write_text('source'); rf.write_text('module Bpu; endmodule')
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    (root / 'source-sha256.json').write_text(json.dumps({'Test.scala': digest(sf)}))
    (root / 'SHA256SUMS').write_text(f'{digest(rf)}  rtl/Bpu.sv\n')
    info = {'status': 'success', 'exit_status': 0, 'source_root': str(source),
            'commit': 'fixture', 'top': 'XSTop', 'has_bpu_flush': True}
    monkeypatch.setattr(artifacts, '_git', lambda *args: 'fixture')
    if corrupt == 'source': sf.write_text('changed')
    if corrupt == 'rtl': rf.write_text('changed')
    if corrupt == 'configuration': info['has_bpu_flush'] = False
    if corrupt == 'incomplete': info['status'] = 'building'
    (root / 'build-info.json').write_text(json.dumps(info))
    if corrupt:
        with pytest.raises(AssertionError): inspect_build(root, source_root=source, enabled=True)
    else:
        assert inspect_build(root, source_root=source, enabled=True)['top'] == 'XSTop'


def test_current_observation_exports_have_actual_signal_widths(tmp_path):
    root = DEFAULT_FULLCORE_BUILD
    if not (root / 'rtl/Bpu.sv').is_file(): pytest.skip('current whole-core RTL absent')
    exports = frontend_observation_config(root, tmp_path / 'observe.yaml')
    assert exports['Frontend_top.Frontend.inner_bpu.fc.activeFlushMask'] == 10
    assert exports['Frontend_top.Frontend.inner_bpu.fc.io_contextFlush'] == 1
    assert exports['Frontend_top.Frontend.inner_bpu.fc.flushState'] == 2


def test_native_frontend_source_mismatch_is_rejected_before_loading(tmp_path, monkeypatch):
    monkeypatch.setenv('TB_DUT_BUILD_ROOT', str(tmp_path))
    monkeypatch.setenv('TB_BPU8_SOURCE_ROOT', str(tmp_path / 'required-source'))
    (tmp_path / 'bpu_function_build.json').write_text(json.dumps({'source_root': str(tmp_path / 'old-source')}))
    with pytest.raises(RuntimeError, match='source identity mismatch'):
        frontend_sim.validate_build(required=True)


def test_direct_pin_aliases_write_current_pins_and_do_not_invent_observations():
    dut = SimpleNamespace(io_csrCtrl_distributeCsr_w_bits_addr=FakeSignal(),
                          io_backend_toIBuf_decodeCanAccept=FakeSignal())
    aliases = install_frontend_aliases(dut)
    assert aliases['io_csrCtrl_distribute_csr_w_bits_addr'] == 'io_csrCtrl_distributeCsr_w_bits_addr'
    dut.io_csrCtrl_distribute_csr_w_bits_addr.value = 0x5c0
    assert dut.io_csrCtrl_distributeCsr_w_bits_addr.value == 0x5c0
    assert not hasattr(dut, 'io_backend_cfVec_0_bits_pc')
    with pytest.raises(RuntimeError, match='dedicated Frontend verification'):
        require_frontend_traffic_ports(dut)


def test_fencei_event_cannot_count_as_a_bpu_refresh(tmp_path):
    from env.functional_coverage import FunctionalCoverageRecorder
    recorder = FunctionalCoverageRecorder([], testcase_name='request', artifact_tag='request', output_dir=tmp_path)
    seen = []
    recorder.mark = lambda group, name, *args: seen.append((group, name))
    recorder.handle_event({'type': 'control.bp_context_flush_enable', 'payload': {'bpu_flush_enable': 1}})
    recorder.handle_event({'type': 'control.fencei', 'payload': {'asserted': 1}})
    assert ('bpu_context_flush_flow', 'armed') not in seen
    recorder.handle_event({'type': 'control.bpu_flush', 'payload': {'asserted': 1}})
    assert ('bpu_context_flush_flow', 'armed') in seen


def test_verilator_binding_receipt_keeps_source_and_library_identity(tmp_path, monkeypatch):
    from scripts import build_bpu_function_observe as builder
    import sys
    source, root, output = tmp_path / 'source', tmp_path / 'rtl-build', tmp_path / 'binding'
    source.mkdir(); (root / 'rtl').mkdir(parents=True)
    rtl = root / 'rtl/Frontend.sv'
    rtl.write_text('module Frontend(input clock); endmodule\n')
    (root / 'rtl/filelist.f').write_text('Frontend.sv\n')
    (root / 'bpu_function_build.json').write_text(json.dumps({'source_root': str(source)}))
    project = output / 'pylib/Frontend'
    def fake_run(command, **kwargs):
        if 'export' in command:
            project.mkdir(parents=True)
        else:
            (project / 'libUTFrontend.so').write_bytes(b'fixture library')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(builder.subprocess, 'run', fake_run)
    monkeypatch.setattr(sys, 'argv', ['builder', '--rtl-build', str(root), '--output', str(output),
                                     '--picker', '/fixture/picker'])
    builder.main()
    receipt = json.loads((output / 'bpu_function_build.json').read_text())
    assert receipt['simulator'] == 'verilator' and receipt['source_root'] == str(source)
    assert receipt['dut_library_sha256'] == builder.file_digest(project / 'libUTFrontend.so')
    assert receipt['rtl_file_sha256']['Frontend.sv'] == builder.file_digest(rtl)
    monkeypatch.setenv('TB_DUT_BUILD_ROOT', str(output))
    monkeypatch.setenv('TB_BPU8_SOURCE_ROOT', str(source))
    monkeypatch.setenv('TB_FRONTEND_SIM', 'verilator')
    (project / '__init__.py').write_text('# fixture, no native DUT loaded\n')
    assert frontend_sim.validate_build(required=True)['source_root'] == str(source)
    (project / 'libUTFrontend.so').write_bytes(b'changed library')
    with pytest.raises(RuntimeError, match='library differs'):
        frontend_sim.validate_build(required=True)
