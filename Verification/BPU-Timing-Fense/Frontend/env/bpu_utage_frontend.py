"""Real Frontend aBTB-to-uTAGE isolation, with the source selected or retained."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .bpu_rtl_dut import BUILD_ROOT
from .bpu_signal_access import BpuObservationAccess
from .bpu_utage_directed import save_evidence


def check_frontend_external_inputs(env, tmp_path, source_mode):
    from .api import api_Frontend_arm_bpu_context_flush
    from .bpu_flush_scenarios import _image, _jal, _train_utage
    from .sequences import InjectRedirectSequence, LoadProgramSequence
    from .transactions import RedirectTxn

    selected = source_mode == 'participating'
    assert source_mode in ('participating', 'retained')
    access = BpuObservationAccess(env.dut)
    prefix = access.PREFIX
    paths = {
        'state': 'fc.flushState', 'context': 'fc.io_contextFlush',
        'window': 'fc.io_bpuFlushing', 'mask': 'fc.io_activeFlushMask',
        'source_context': 'abtb.io_contextFlush', 'source_window': 'abtb.io_bpuFlushing',
        'receiver_context': 'utage.io_contextFlush', 'receiver_window': 'utage.io_bpuFlushing',
    }
    for lane in range(4):
        for key, name in (
            ('raw_valid', f'io_abtbPrediction_{lane}_valid'),
            ('raw_taken', f'io_abtbPrediction_{lane}_bits_taken'),
            ('raw_position', f'io_abtbPosVec_{lane}'),
            ('isolated_valid', f'abtbPrediction_{lane}_valid'),
            ('isolated_position', f'abtbPosVec_{lane}'),
            ('meta_valid', f'io_meta_bits_abtbResult_{lane}_valid'),
            ('meta_base_taken', f'io_meta_bits_abtbResult_{lane}_baseTaken'),
            ('sampled_position', f'a2_fromAbtbPos_{lane}'),
        ):
            paths[f'{key}_{lane}'] = 'utage.' + name
    signals = {key: access.GetInternalSignal(prefix + '.' + path) for key, path in paths.items()}
    assert all(value is not None for value in signals.values()), [paths[k] for k,v in signals.items() if v is None]

    def read():
        return {key: int(value.value) for key, value in signals.items()}

    LoadProgramSequence(image=_image([_jal(0)] + [0x13] * 63), step_cycles=1).run(env)
    env.step(600)
    base = 0x84000000 if selected else 0x85000000
    pretraining = []
    def observe_training(_):
        sample = read()
        if any(sample[f'raw_valid_{lane}'] for lane in range(4)):
            pretraining.append(sample)
    env.dut.StepRis(observe_training)
    _train_utage(env, tmp_path, 1, base_addr=base)
    assert pretraining, 'source aBTB never produced a real trained prediction before the mask case'
    env.backend_model.set_golden_trace(None)
    samples = []
    enabled = [True]
    def observe_window(cycle):
        if enabled[0]:
            samples.append({'cycle': int(cycle), **read()})
    env.dut.StepRis(observe_window)
    previous = len(env.bpu_flush_observer.transactions)
    api_Frontend_arm_bpu_context_flush(env, bpu_flush_enable=1, ubtb_flush_enable=0,
        abtb_flush_enable=int(selected), mbtb_flush_enable=0, tage_flush_enable=0,
        sc_flush_enable=0, ittage_flush_enable=0, ras_flush_enable=0,
        ctrl_settle_cycles=3, post_fencei_cycles=2)
    assert InjectRedirectSequence(RedirectTxn(target_pc=base,
        reason='utage_external_' + source_mode, max_cycles=4096), flush_on_drive=True).run(env)
    for _ in range(4096):
        if len(env.bpu_flush_observer.transactions) > previous and read()['window'] == 0:
            break
        env.step(1)
    else:
        raise AssertionError('real mask transaction did not complete')
    env.step(32)
    enabled[0] = False

    window = [s for s in samples if s['window']]
    assert window and sum(s['context'] for s in window) == 1, 'missing or repeated context pulse'
    expected_mask = 0x1D if selected else 0x19
    problems = []
    for sample in window:
        if sample['mask'] != expected_mask:
            problems.append((sample['cycle'], 'mask', sample['mask']))
        if sample['source_window'] != int(selected) or sample['source_context'] != sample['context'] * int(selected):
            problems.append((sample['cycle'], 'source mask dispatch'))
        if sample['receiver_window'] != 1 or sample['receiver_context'] != sample['context']:
            problems.append((sample['cycle'], 'receiver mask dispatch'))
        for lane in range(4):
            for name in ('isolated_valid', 'isolated_position', 'meta_valid', 'meta_base_taken'):
                if sample[f'{name}_{lane}']:
                    problems.append((sample['cycle'], f'{name}_{lane}', sample[f'{name}_{lane}']))
        if not sample['context']:
            for lane in range(4):
                if sample[f'sampled_position_{lane}']:
                    problems.append((sample['cycle'], f'sampled_position_{lane}', sample[f'sampled_position_{lane}']))
    raw_hits = sum(any(s[f'raw_valid_{lane}'] for lane in range(4)) for s in window)
    # A retained source must actually remain live in the receiving window;
    # a source being cleared must be nonempty before the transaction.
    if not selected:
        assert raw_hits > 0, 'retained-source case is vacuous: no real aBTB valid inside the window'
    assert not problems, problems[:20]
    assert not env.monitor.get_errors(), env.monitor.get_errors()
    detail = {'status': 'PASS', 'source_mode': source_mode, 'mask': expected_mask,
        'preflush_source_valid_cycles': len(pretraining), 'raw_valid_window_cycles': raw_hits,
        'window_cycles': len(window), 'context_pulses': sum(s['context'] for s in window),
        'paths': paths, 'samples': 'Frontend_external_' + source_mode + '.samples.jsonl',
        'rtl_bpu_sha256': hashlib.sha256((BUILD_ROOT / 'rtl/Bpu.sv').read_bytes()).hexdigest()}
    directory = Path(os.environ['TB_UTAGE_PROOF_DIR'])
    directory.mkdir(parents=True, exist_ok=True)
    (directory / detail['samples']).write_text(''.join(json.dumps(sample) + '\n' for sample in samples))
    save_evidence('Frontend_external_' + source_mode, detail)
    return detail
