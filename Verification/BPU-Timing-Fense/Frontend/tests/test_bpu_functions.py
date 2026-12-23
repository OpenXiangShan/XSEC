"""Current 8b59bf5 bpu.md contracts and module RTL scenarios.

Source contracts guard the implementation subset of each checklist item.
A passing source contract is not evidence of dynamic functional coverage.
No FENCE instructions are executed.  See bpu8.runtime for RTL provenance.
"""
from __future__ import annotations

import pytest
from bpu8.contracts import (
    rule as R, flush as F, absent as A, retained as K, external as X,
    assert_mapping, check_case, write_buffer_rules, replacer_rules,
)

MODULE = 'bpu'

f = 'bpu/Bpu.scala'
c = 'bpu/BpuFlushCtrl.scala'
p = 'xiangshan/Parameters.scala'
csr = 'xiangshan/backend/fu/NewCSR/CSRCustom.scala'
newcsr = 'xiangshan/backend/fu/NewCSR/NewCSR.scala'
mask = R(f, 'val currentFlushMask = VecInit(predictors.map(p => getSubFlushEnable(p))).asUInt', 'case _: FallThroughPredictor => true.B', 'case _: MicroTage => true.B', 'case _: MicroRas => true.B')
dispatch = R(f, 'p.io.contextFlush.get := fc.io.contextFlush && fc.io.activeFlushMask(i)', 'p.io.bpuFlushing.get := fc.io.bpuFlushing && fc.io.activeFlushMask(i)')
aggregate = R(f, '!fc.io.activeFlushMask(i) || p.io.resetDone.get', 'fc.io.resetDone := predictorsDone && phr.io.resetDone.get && commonHR.io.resetDone.get')
force = R(f, 'when(s1_forceFt) { s1_prediction := fallThrough.io.prediction }', 'when(s2_forceFt) { s2_takenMask.foreach(_ := false.B) }', 'when(s3_forceFt) { s3_takenMask.foreach(_ := false.B) }')
tag = R(f, 'RegEnable(flushStall, false.B, s0_fire)', 'RegEnable(s1_flushTag, false.B, s1_fire)', 'RegEnable(s2_flushTag, false.B, s2_fire)')
ctrl = R(c, '(flushState === s_idle) && io.flush && io.bpuFlushEn', 'when(acceptFlush)', 'activeFlushMask := io.flushMask')
window = R(c, 'windowCnt === (minWindow - 1).U', 'flushState === s_flushing && !windowMet', 'flushState === s_flushing && io.resetDone && windowMet')
optional = R('bpu/Abstracts.scala', 'Option.when(HasBpuFlush)')
CASES = {
    'BPU8-01': (R('Frontend.scala', 'bpu.io.flush.get := RegNext(io.bpuFlush.get', 'icache.io.fencei := RegNext(io.fencei'),),
    'BPU8-02': (ctrl,),
    'BPU8-03': (ctrl, R(c, 'io.contextFlush := (flushState === s_waiting) && io.redirectEn')),
    'BPU8-04': (R(c, '(flushState === s_waiting) || (flushState === s_flushing)', 'flushState === s_waiting && io.redirectEn'), window),
    'BPU8-05': (R(f, 'fc.io.redirectEn := io.fromFtq.redirect.valid'), R(c, 'io.contextFlush := (flushState === s_waiting) && io.redirectEn')),
    'BPU8-06': (mask, R(f, 'throw new IllegalArgumentException')),
    'BPU8-07': (ctrl, dispatch, aggregate),
    'BPU8-08': (dispatch, aggregate, R(f, 'phr.io.contextFlush.get := fc.io.contextFlush', 'commonHR.io.contextFlush.get := fc.io.contextFlush')),
    'BPU8-09': (R(f, 'fallThrough.io.enable := true.B', '!flushStall'),),
    'BPU8-10': (R(f, 'io.fromFtq.train.ready := predictors.map(_.io.trainReady).reduce(_ && _)'),),
    'BPU8-11': (force, R(f, 's1_forceFt: Bool = flushStall || s1_flushTag')),
    'BPU8-12': (force, R(f, 's2_forceFt: Bool = flushStall || s2_flushTag', 's3_forceFt: Bool = flushStall || s3_flushTag')),
    'BPU8-13': (tag,),
    'BPU8-14': (tag, force),
    'BPU8-15': (window, R(f, 'val bpuFlushMinWindow = 256')),
    'BPU8-16': (aggregate, window),
    'BPU8-17': (ctrl, R(c, 'flushState === s_done', 'flushState := s_idle')),
    'BPU8-18': (aggregate, R('bpu/ras/MicroRas.scala', 'io.resetDone.get := true.B'), R('bpu/history/commonhr/CommonHR.scala', '!RegNext(contextFlush, false.B)')),
    'BPU8-19': (R(f, 'firstBlock.valid := true.B', 'fromStage'), X(p, 'def MaxPredictionNum = coreParams.frontendParameters.MaxPredictionNum')),
    'BPU8-20': (force, R(f, 'abtb.io.normalPathHist := phr.io.oldFoldedPhr', 'commonHR.io', 'uras.io.fullRetAddr')),
    'BPU8-21': (mask, dispatch, aggregate, force),
    'BPU8-22': (tag, R(f, 'io.fromFtq.train', 'fastTrain'), R('ftq/Ftq.scala', 'train', 'meta')),
    'BPU8-23': (R(c, 'RegInit(s_idle)', 'RegInit(0.U(numPredictors.W))', 'RegInit(0.U(log2Ceil(minWindow).W))'),),
    'BPU8-24': (R(c, 'io.bpuFlushing := io.contextFlush || (flushState === s_flushing)', 'io.contextFlush := (flushState === s_waiting) && io.redirectEn'),),
    'CSR8-01': (X(csr, 'RW(7)', 'RW(8)', 'RW(9)', 'RW(10)', 'RW(11)', 'RW(12)', 'RW(13)', 'RW(14)'),),
    'CSR8-02': (X(csr, 'UBTB_FLUSH_ENABLE', 'RAS_FLUSH_ENABLE', 'withReset(true.B)'),),
    'CSR8-03': (X(csr, 'reg.BPU_FLUSH_EN.get := 1.U'),),
    'CSR8-04': (X(csr, 'if (!HasBpuFlushDefault)', 'Mux(wen && !bpuFlushLock, wdata.BPU_FLUSH_EN.get, reg.BPU_FLUSH_EN.get)'),),
    'CSR8-05': (X(csr, 'val bpuFlushLock = reg.BPU_FLUSH_EN.get.asBool', 'val RAS_FLUSH_ENABLE = Option.when(HasBpuFlush)(RW(14)'),),
    'CSR8-06': (X(newcsr, 'io.status.custom.bpCtrl.bpuFlushEn', 'io.status.custom.bpCtrl.ubtbFlushEnable', 'io.status.custom.bpCtrl.rasFlushEnable'),),
    'CSR8-07': (R('bpu/Bundles.scala', 'class BpuCtrl', 'class BpuConstCtrl', 'Option.when(HasBpuFlush)'),),
    'CSR8-08': (R(f, 'DelayN(io.ctrl, 2)'), ctrl),
    'CSR8-09': (R(f, 'EnableConstantin', 'constCtrl.use', 'csrCtrl'),),
    'CSR8-11': (R(f, 'DelayN(io.ctrl, 2)'), ctrl, mask),
    'CSR8-12': (X(csr, 'if (HasBpuFlush)', 'withReset(false.B)', 'reg.BPU_FLUSH_EN.get := 1.U'),),
    'CFG8-01': (X(p, 'HasBpuFlush: Boolean = true', 'HasBpuFlushDefault: Boolean = true', 'def HasBpuFlush: Boolean = coreParams.HasBpuFlush', 'def HasBpuFlushDefault: Boolean = coreParams.HasBpuFlushDefault'),),
    'CFG8-02': (X('top/YamlParser.scala', 'yamlConfig.EnableBpuFlush.foreach', 'copy(HasBpuFlush = enable)', 'yamlConfig.EnableBpuFlushDefault.foreach', 'copy(HasBpuFlushDefault = enable)'),),
    'CFG8-03': (X('top/Configs.scala', 'class BPUFlushCompile', 'class BPUFlushConfig', 'HasBpuFlush = true', 'HasBpuFlushDefault = true'),),
    'CFG8-04': (optional, dispatch, aggregate,
                R('bpu/history/phr/Phr.scala', 'Option.when(HasBpuFlush)'),
                R('bpu/history/commonhr/CommonHR.scala', 'Option.when(HasBpuFlush)'),
                R(f, 'if (HasBpuFlush)', 'Module(new BpuFlushCtrl'),
                R('Frontend.scala', 'if (HasBpuFlush)')),
    'CFG8-08': (R('bpu/mbtb/MainBtbInternalBank.scala', 'hasFlush = HasBpuFlush', 'hasContextFlush = HasBpuFlush'), R('bpu/abtb/AheadBtbReplacer.scala', 'hasContextFlush = HasBpuFlush')),
    'CFG8-11': (R(f, 'flushStall || s1_flushTag', 'flushStall || s2_flushTag', 'flushStall || s3_flushTag'),),
    'CFG8-12': (R(f, 'predictors.map(_.io.sramResetDone).reduce(_ && _)', 's0_fire := s1_ready && sramResetDone'), aggregate),
    'CFG8-13': (R('bpu/ubtb/MicroBtb.scala', 'EnableTargetFix'), R('bpu/abtb/AheadBtbReplacer.scala', 'EnableCommitGHistDiff')),
    'CFG8-14': (X(p, 'HasBpuFlush', 'HasBpuFlushDefault'),),
    'BPU8-25': write_buffer_rules()['clear'],
    'BPU8-26': (R(f, 'private val sramResetDone = RegInit(false.B)', 'when(predictors.map(_.io.sramResetDone).reduce(_ && _))', 's0_fire := s1_ready && sramResetDone'),),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, mark


@pytest.fixture(scope='module')
def controller_dut(tmp_path_factory):
    return make_dut('BpuFlushCtrl', tmp_path_factory, (r'flushState', r'windowCnt'))


@RTL
@pytest.mark.parametrize('delay,completion', [(0, 1), (1, 1), (17, 1), (0, 257), (17, 513)])
def test_rtl_controller_snapshot_and_deadline(controller_dut, request, delay, completion):
    """Exercise real FSM; completion is relative to the accepted phase-2 pulse."""
    mark(request, ['BPU8-02', 'BPU8-03', 'BPU8-04', 'BPU8-05', 'BPU8-07', 'BPU8-15', 'BPU8-17', 'BPU8-23'])
    accept = {'io_flush': 1, 'io_redirectEn': 1, 'io_bpuFlushEn': 1, 'io_flushMask': 0x59, 'io_resetDone': 1}
    cycles = [{'reset': 1}, {'io_redirectEn': 1}, accept]
    cycles += [{'io_resetDone': 1, 'io_flushMask': 0x399}] * delay
    trigger = len(cycles)
    cycles += [{'io_redirectEn': 1, 'io_flushMask': 0x399}]
    for offset in range(1, max(256, completion) + 5):
        cycles.append({'io_resetDone': int(offset >= completion), 'io_flush': int(offset < 200),
                       'io_bpuFlushEn': 1, 'io_flushMask': 0x399, 'io_redirectEn': int(offset % 7 == 0)})
    samples = controller_dut.run(cycles)
    assert samples[2][0]['io_contextFlush'] == 0  # idle redirect cannot serve as phase-2.
    assert samples[2][1]['io_activeFlushMask'] == 0x59
    for tick in range(3, trigger):
        before, _ = samples[tick]
        assert before['observe_flushState'] == 1
        assert before['io_stall'] == 1 and before['io_bpuFlushing'] == 0
    assert samples[trigger][0]['io_contextFlush'] == 1
    release = trigger + max(256, completion) + 1
    for tick in range(trigger + 1, release):
        before, _ = samples[tick]
        assert before['observe_flushState'] == 2 and before['io_stall'] == 1
        assert before['io_contextFlush'] == 0
        assert before['io_activeFlushMask'] == 0x59
    assert samples[release][0]['observe_flushState'] == 3
    assert samples[release][0]['io_stall'] == 0
    assert samples[release + 1][0]['observe_flushState'] == 0
    assert sum(before['io_contextFlush'] for before, _ in samples) == 1


@RTL
@pytest.mark.parametrize('flush,enabled', [(0, 0), (0, 1), (1, 0), (1, 1)])
def test_rtl_controller_accept_truth_table(controller_dut, request, flush, enabled):
    mark(request, ['BPU8-02'])
    samples = controller_dut.run([{'reset': 1}, {'io_flush': flush, 'io_bpuFlushEn': enabled,
                                   'io_flushMask': 0x3FF}, {}])
    assert samples[1][1]['observe_flushState'] == int(flush and enabled)
    assert samples[1][1]['io_activeFlushMask'] == (0x3FF if flush and enabled else 0)


@pytest.fixture(scope='module')
def bpu_top_dut(tmp_path_factory):
    child = driver().scalar_observations('MicroBtb', (r'entries_0_(?:tag|usefulCnt_value)',), build_root('Bpu'))
    trained_state = {'observe_trained_' + name.removeprefix('observe_'): (width, 'ubtb.' + path)
                     for name, (width, path) in child.items()}
    return make_dut('Bpu', tmp_path_factory, (
        r's[123]_flushTag', r's[123]_forceFt', r's[01]_fire',
        r'sramResetDone'), extra={
        # These are source-equivalent nodes retained by whole-core lowering.
        'observe_flushStall': (1, 'fc.io_stall'),
        'observe_s1_prediction_taken': (1, 's1_prediction_taken'),
        'observe_s2_prediction_taken': (1, 's2_taken'),
        'observe_s3_prediction_taken': (1, 's3_taken'),
        'observe_s2_fire': (1, 's2_valid'),
        'observe_s3_fire': (1, 's3_valid'),
        'observe_context': (1, 'fc.io_contextFlush'),
        'observe_window': (1, 'fc.io_bpuFlushing'),
        'observe_mask': (10, 'fc.io_activeFlushMask'),
        'observe_done': (1, 'fc.io_resetDone'),
        'observe_flushState': (2, 'fc.flushState'),
        **trained_state,
    })


@RTL
@pytest.mark.parametrize('mask', [0x019, 0x059, 0x099, 0x079, 0x3FF])
def test_rtl_bpu_mask_dispatch_force_and_release(bpu_top_dut, request, mask):
    """Actual BPU hierarchy, no FENCE execution and no mocked completion inputs."""
    mark(request, ['BPU8-06', 'BPU8-08', 'BPU8-09', 'BPU8-10', 'BPU8-11', 'BPU8-12',
                   'BPU8-13', 'BPU8-14', 'BPU8-15', 'BPU8-16', 'BPU8-18', 'BPU8-19',
                   'BPU8-20', 'BPU8-21', 'BPU8-26'])
    ctrl = {f'io_ctrl_{name}Enable': 1 for name in ['ubtb', 'abtb', 'mbtb', 'tage', 'sc', 'ittage', 'ras']}
    ctrl['io_ctrl_bpuFlushEn'] = 1
    for bit, name in [(1, 'ubtb'), (2, 'abtb'), (5, 'mbtb'), (6, 'tage'), (7, 'sc'), (8, 'ittage'), (9, 'ras')]:
        ctrl[f'io_ctrl_{name}FlushEnable'] = (mask >> bit) & 1
    base = ctrl | {'io_toFtq_prediction_ready': 1, 'io_toFtq_meta_ready': 1,
                   'io_resetVector_addr': 0x40000000}
    cycles = [{'reset': 1}] + [base] * 600
    accept = len(cycles)
    cycles += [base | {'io_flush': 1}]
    cycles += [base | {'io_toFtq_prediction_ready': 0}] * 5
    trigger = len(cycles)
    cycles += [base | {'io_fromFtq_redirect_valid': 1,
                      'io_fromFtq_redirect_bits_target_addr': 0x40000020}]
    cycles += [base | {'io_toFtq_prediction_ready': int(i % 7 != 0)} for i in range(540)]
    if 'io_toFtq_meta_ready' not in bpu_top_dut.inputs:
        # The metadata producer has no ready-dependent logic in this version.
        cycles = [{key: value for key, value in event.items() if key != 'io_toFtq_meta_ready'}
                  for event in cycles]
    samples = bpu_top_dut.run(cycles)
    assert samples[accept][1]['observe_mask'] == mask
    assert samples[accept + 1][0]['observe_flushStall'] == 1
    assert samples[trigger][0]['observe_context'] == 1
    pulses = sum(before['observe_context'] for before, _ in samples)
    assert pulses == 1
    earliest = trigger + (514 if mask & (1 << 6) else 258 if mask & (1 << 5) else 257)
    releases = []
    for tick in range(1, len(samples)):
        before, after = samples[tick]
        if before['observe_flushStall']:
            assert before['observe_mask'] == mask
            for stage in (1, 2, 3):
                assert before[f'observe_s{stage}_forceFt'] == 1
                assert before[f'observe_s{stage}_prediction_taken'] == 0
        if before['observe_flushState'] == 2 and after['observe_flushState'] == 3:
            releases.append(tick + 1)
    assert releases == [earliest]
    from bpu8.protocol import check_flush_protocol
    check_flush_protocol([{'context': before['observe_context'], 'window': before['observe_window'],
                           'stall': before['observe_flushStall'], 'mask': before['observe_mask'],
                           'redirect': event.get('io_fromFtq_redirect_valid', 0)}
                          for event, (before, _) in zip(cycles, samples, strict=True)])
    for before, _ in samples[1:accept]:
        if not before['observe_sramResetDone']:
            assert before['observe_s0_fire'] == 0


@RTL
@pytest.mark.parametrize('clear_ubtb', [False, True])
def test_rtl_bpu_trained_prediction_isolated_and_selected_state_restored(bpu_top_dut, request, clear_ubtb):
    """Seed a real predictor through FTQ training before the two-phase flush."""
    from bpu8.runtime import restored, group
    mark(request, ['BPU8-06', 'BPU8-08', 'BPU8-09', 'BPU8-10', 'BPU8-18', 'BPU8-19'])
    dut = bpu_top_dut
    ctrl = {f'io_ctrl_{name}Enable': int(name == 'ubtb')
            for name in ('ubtb', 'abtb', 'mbtb', 'tage', 'sc', 'ittage', 'ras')}
    ctrl |= {f'io_ctrl_{name}FlushEnable': int(name == 'ubtb' and clear_ubtb)
             for name in ('ubtb', 'abtb', 'mbtb', 'tage', 'sc', 'ittage', 'ras')}
    base = ctrl | {'io_ctrl_bpuFlushEn': 1, 'io_toFtq_prediction_ready': 1,
                   'io_resetVector_addr': 0x40000000}
    pc = 0x2000  # Halfword encoded interface value.
    train = {'io_fromFtq_train_valid': 1,
             'io_fromFtq_train_bits_branches_0_valid': 1,
             'io_fromFtq_train_bits_branches_0_bits_mispredict': 1,
             'io_fromFtq_train_bits_branches_0_bits_taken': 1,
             'io_fromFtq_train_bits_branches_0_bits_cfiPosition': 3,
             'io_fromFtq_train_bits_branches_0_bits_attribute_branchType': 2,
             'io_fromFtq_train_bits_branches_0_bits_target_addr': pc}
    train |= {name: pc for name in dut.inputs
              if name.startswith('io_fromFtq_train_bits_startPcVec_') and name.endswith('_addr')}
    with dut.session() as sim:
        sim.step({'reset': 1})
        for _ in range(600):
            sim.step(base)
        before, _ = sim.step(base | train)
        assert before['io_fromFtq_train_ready'] == 1
        sim.step(base)
        sim.step(base | {'io_fromFtq_redirect_valid': 1, 'io_fromFtq_redirect_bits_target_addr': pc})
        for _ in range(40):
            _, predicted = sim.step(base)
            if predicted['observe_s1_prediction_taken']:
                break
        else:
            raise AssertionError('No real old-context taken prediction was established')
        state = r'observe_trained_entries_0_(?:tag|usefulCnt_value)'
        assert all(group(predicted, state).values())
        sim.step(base | {'io_flush': 1})
        for _ in range(5):
            sim.step(base | {'io_toFtq_prediction_ready': 0})
        before, after = sim.step(base | {'io_fromFtq_redirect_valid': 1,
                                         'io_fromFtq_redirect_bits_target_addr': pc})
        assert before['observe_context'] == 1
        assert before['observe_mask'] == (0x1B if clear_ubtb else 0x19)
        if clear_ubtb:
            restored(before, after, state)
        else:
            assert group(before, state) == group(after, state)
            assert all(group(before, state).values())
        released = False
        for tick in range(300):
            before, after = sim.step(base | {'io_toFtq_prediction_ready': int(tick % 7 != 0)})
            if before['observe_flushStall']:
                for stage in (1, 2, 3):
                    assert before[f'observe_s{stage}_forceFt'] == 1
                    assert before[f'observe_s{stage}_prediction_taken'] == 0
                if clear_ubtb:
                    assert set(group(after, state).values()) == {0}
            released |= before['observe_flushState'] == 3
        assert released


@RTL
def test_generated_flush_on_ports_and_controller_exist(request):
    """Current CFG8-04 checks the actual enabled whole-core elaboration."""
    root = build_root('Bpu')
    request.node.user_properties.extend([('function_points', 'CFG8-04'),
                                         ('coverage_kind', 'generated_structure'),
                                         ('requirement_complete', 'false')])
    for module in ('MicroBtb', 'AheadBtb', 'MicroTage', 'MainBtb', 'Tage',
                   'Sc', 'Ittage', 'Ras', 'Phr', 'CommonHR'):
        ports = {name for _, _, name in driver().module_ports(module, root)}
        assert 'io_contextFlush' in ports, module
    ports = {name for _, _, name in driver().module_ports('Bpu', root)}
    assert {'io_flush', 'io_ctrl_bpuFlushEn'} <= ports
    assert (root / 'rtl/BpuFlushCtrl.sv').is_file()


@RTL
def test_generated_flush_off_ports_are_removed(request):
    """OFF comparison reference; the current CFG checklist only accepts ON."""
    import os
    from pathlib import Path
    from bpu8.runtime import driver, validate_build
    value = os.getenv('TB_BPU8_OFF_BUILD_ROOT')
    if not value:
        pytest.skip('set TB_BPU8_OFF_BUILD_ROOT to an independently generated disabled build')
    root = Path(value)
    if (root / 'Bpu' / 'bpu8-build.json').is_file():
        root /= 'Bpu'
    root = validate_build(root, enabled=False)
    request.node.user_properties.extend([('coverage_kind', 'generated_structure'),
                                         ('comparison_only', 'true')])
    for module in ('Bpu', 'MicroBtb', 'AheadBtb', 'MicroTage', 'MicroRas', 'MainBtb',
                   'Tage', 'Sc', 'Ittage', 'Ras', 'Phr', 'CommonHR'):
        ports = {name for _, _, name in driver().module_ports(module, root)}
        assert not {'io_contextFlush', 'io_bpuFlushing', 'io_resetDone'} & ports
        if module == 'Bpu':
            assert 'io_flush' not in ports
    assert not (root / 'rtl/BpuFlushCtrl.sv').exists()


@pytest.mark.parametrize('fault', ['repeated_pulse', 'missing_redirect', 'early_release', 'changed_mask'])
def test_protocol_monitor_reports_invalid_sequences(request, fault):
    from bpu8.protocol import check_flush_protocol
    request.node.user_properties.extend([('function_points', 'BPU8-24'), ('coverage_kind', 'protocol_model')])
    events = [{'context': 1, 'window': 1, 'stall': 1, 'redirect': 1, 'mask': 0x19}]
    events += [{'window': 1, 'stall': 1, 'mask': 0x19} for _ in range(256)]
    events += [{}]
    check_flush_protocol(events)
    if fault == 'repeated_pulse':
        events[1] |= {'context': 1, 'redirect': 1}
    elif fault == 'missing_redirect':
        events[0]['redirect'] = 0
    elif fault == 'early_release':
        events[16] = {}
    else:
        events[8]['mask'] = 0x59
    with pytest.raises(AssertionError):
        check_flush_protocol(events)


from bpu8.runtime import build_root, driver


def _csr_outputs(root):
    return {'observe_' + name: (width, name) for direction,width,name in
            driver().module_ports('SbpctlModule', root) if direction == 'output'}


@pytest.fixture(scope='module')
def sbpctl_dut(tmp_path_factory):
    return make_dut('SbpctlModule', tmp_path_factory,
                    extra=_csr_outputs(build_root('SbpctlModule')))


@RTL
def test_rtl_sbpctl_default_true_layout_independent_bits_and_reset(sbpctl_dut, request):
    mark(request, ['CSR8-01','CSR8-02','CSR8-03','CSR8-05','CSR8-12'])
    request.node.user_properties.append(('complete_function_points', 'CSR8-02,CSR8-03'))
    bits = {'UBTB_ENABLE':0,'ABTB_ENABLE':1,'MBTB_ENABLE':2,'TAGE_ENABLE':3,
            'SC_ENABLE':4,'ITTAGE_ENABLE':5,'RAS_ENABLE':6,'BPU_FLUSH_EN':7,
            'UBTB_FLUSH_ENABLE':8,'ABTB_FLUSH_ENABLE':9,'MBTB_FLUSH_ENABLE':10,
            'TAGE_FLUSH_ENABLE':11,'SC_FLUSH_ENABLE':12,'ITTAGE_FLUSH_ENABLE':13,
            'RAS_FLUSH_ENABLE':14}
    assert not any('UTAGE_FLUSH' in n or 'URAS_FLUSH' in n for n in sbpctl_dut.outputs)
    def check(sample, expected):
        assert sample['observe_rdata'] == expected
        for name,bit in bits.items():
            assert sample['observe_regOut_' + name] == (expected >> bit) & 1, (name,expected)
    with sbpctl_dut.session() as sim:
        sim.step({'reset': 1});check(sim.last[1],0x7F7F)
        sim.step();expected=0x7FFF;check(sim.last[1],expected)
        values=[0,(1<<64)-1]+[1<<bit for bit in range(15)]+[0x7FFF^(1<<bit) for bit in range(15)]
        values += [0x7F00,0x7F,0x7F80,0x80,0,0x7FFF]
        for value in values:
            sim.step({'w_wen': 1, 'w_wdata': value})
            expected=(value&0x7FFF)|0x80;check(sim.last[1],expected)
            sim.step({'w_wdata': value ^ ((1<<64)-1)})
            check(sim.last[1],expected)
        sim.step({'reset':1,'w_wen':1,'w_wdata':0});check(sim.last[1],0x7F7F)
        sim.step();check(sim.last[1],0x7FFF)


@pytest.fixture(scope='module')
def sbpctl_off_and_baseline(tmp_path_factory):
    import os
    from pathlib import Path
    from bpu8.artifacts import inspect_build, DEFAULT_OFF_BUILD
    baseline=Path(os.getenv('TB_BPU8_BASELINE_SOURCE_ROOT',
                  str(build_root('Bpu').parent.parent/'XiangShan-kunminghu-v3-6053167'))).resolve()
    if baseline.name=='frontend':baseline=next(p for p in baseline.parents if (p/'.git').exists())
    off=Path(os.getenv('TB_BPU8_OFF_BUILD_ROOT',str(DEFAULT_OFF_BUILD))).resolve()
    roots=[baseline/'build',off]
    result=[]
    for root in roots:
        inspect_build(root,source_root=root.parent,enabled=False)
        directory=tmp_path_factory.mktemp('bpu8_Sbpctl_'+root.parent.name)
        result.append(driver().ModuleDut('SbpctlModule',directory,_csr_outputs(root),build_root=root))
    return result


@RTL
def test_rtl_sbpctl_off_matches_6053167_baseline(sbpctl_off_and_baseline,request):
    request.node.user_properties.extend([('coverage_kind', 'rtl_comparison'),
                                         ('comparison_only', 'true')])
    cycles=[{'reset':1},{}]
    for value in range(128):
        cycles += [{'w_wen':1,'w_wdata':value},{'w_wdata':((1<<64)-1)^value}]
    cycles += [{'w_wen':1,'w_wdata':(1<<64)-1},{},{'reset':1},{}]
    baseline,off=[dut.run(cycles) for dut in sbpctl_off_and_baseline]
    assert baseline==off
    expected=0x7F
    for event,(_,sample) in zip(cycles,baseline,strict=True):
        expected=0x7F if event.get('reset') else event['w_wdata']&0x7F if event.get('w_wen') else expected
        assert sample['observe_rdata']==expected
