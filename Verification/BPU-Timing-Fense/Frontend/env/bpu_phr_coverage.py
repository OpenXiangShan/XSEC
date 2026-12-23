"""PHR requirements coverage from verified build-bound stimuli and samples.

Passing a tagged testcase is insufficient: every required bin needs a concrete
cycle after an independent reference comparison (or its own checked proof).
"""
from __future__ import annotations
import gzip
import json
import re
from pathlib import Path
from .bpu_phr_reference import PhrReference, default_fold_infos


def required_phr_bins(point):
    folds = {f'clear:s{s}_foldedPhrReg_hist_{i}_foldedHist' for s in range(4) for i in range(33)}
    oldest = {f'clear:s3_oldestBits_hist_{i}_bits_{j}' for i, (h, w) in enumerate(default_fold_infos()) for j in range(2) if h > w and (h-j-1)//w > 0}
    snapshots = {f'clear:{field}' for field in ('s1_phrPtr_value', 's2_phrMeta_phrPtr_value', 's2_phrMeta_phrLowBits', 's3_phrMeta_phrPtr_value', 's3_phrMeta_phrLowBits')}
    source = {'redirect', 'override', 's1'}
    rules = {
        'PHR-01': {'physical:all_bits_dirty_clear:52', 'physical:all_bits_dirty_clear:532'},
        'PHR-02': {'clear:phrPtr_value', 'clear:phrPtr_flag', 'postflush:first_taken_from_zero'},
        'PHR-03': {f'clear:pending{x}' for x in ['Valid', 'Taken', 'LowBits', 'ShiftBits']} | {f'pending_boundary:{x}' for x in ['s1_taken', 'override_taken', 'override_not_taken']},
        'PHR-04': folds | {'boundary:fire_stall_disabled'},
        'PHR-05': snapshots | oldest | {'boundary:fire_stall_disabled'},
        'PHR-06': {'boundary:concurrent_sources_and_pending'},
        'PHR-07': {'gate:redirect:trigger', 'gate:redirect:window'},
        'PHR-08': {'gate:override:trigger', 'gate:override:window'},
        'PHR-09': {'gate:s1:trigger', 'gate:s1:window'},
        'PHR-10': {'redirect:direct_T_minus_1'} | {f'pending_boundary:{x}' for x in ['s1_taken', 'override_taken', 'override_not_taken']},
        'PHR-11': {'window:state_and_output_zero'},
        'PHR-12': {f'output:trigger_dirty_isolated:{x}' for x in ['phr', 'phrMeta', 's0_foldedPhr', 's1_foldedPhr', 's2_foldedPhr', 's3_foldedPhr', 'oldFoldedPhr', 'trainFoldedPhr']},
        'PHR-13': {'train:commit_meta_window_isolated', 'train:released_nonzero'},
        'PHR-14': {f'frontend:post:{name}' for name in ['tage_prediction', 'tage_training', 'sc_prediction', 'sc_training', 'ittage_prediction', 'ittage_training', 'utage_normal', 'utage_s1', 'utage_override']},
        'PHR-15': {f'postflush:{s}:{t}' for s in source for t in [0, 1]} | {'reference:all_folded_meta_training'},
        'PHR-16': {'done:trigger_low', 'done:window_high'},
        'PHR-17': {'frontend:local_done_waiting_global', 'window:state_and_output_zero'},
        'PHR-18': {'repeat:dirty_clear_twice'},
        'PHR-19': {'frontend:runtime_disable'},
        'PHR-20': {f'normal:{s}:{t}' for s in source for t in [0, 1]} | {'normal:stall', 'normal:priority_redirect', 'normal:priority_override', 'normal:pending_bypass', 'normal:pointer_wrap', 'reference:all_folded_meta_training'},
        'PHR-21': {'configuration:enabled_elaboration_and_run'},
        'PHR-24': {'debug:commit_history_retained'},
    }
    return set(rules[point])


def read_trace(record):
    stimulus = Path(record['files']['stimulus']['path'])
    samples = Path(record['files']['samples']['path'])
    if record.get('session'):
        with stimulus.open() as stim, gzip.open(samples, 'rt') as data:
            first = json.loads(next(data))
            outputs = first['outputs'] if first.get('schema') == 'bpu-module-samples/v2' else None
            assert outputs, 'missing compact trace output schema'
            for row, sample in zip(stim, data, strict=True):
                x, values = json.loads(row), json.loads(sample)
                yield x['inputs'], dict(zip(outputs, values[1], strict=True)), dict(zip(outputs, values[2], strict=True))
    else:
        cycles = json.loads(stimulus.read_text())['cycles']
        with samples.open() as data:
            for inputs, line in zip(cycles, data, strict=True):
                row = json.loads(line)
                yield inputs, row['before'], row['after']


def collect_phr_bins(record, identity):
    geometry = identity.get('build_manifest', {}).get('geometry', {})
    length = geometry.get('history_length', 532)
    infos = geometry.get('fold_infos')
    model = PhrReference(length, infos, geometry.get('align_halfwords', 16))
    bins = {}
    def hit(name, tick, phase='after'):
        rows = bins.setdefault(name, [])
        if len(rows) < 4:
            rows.append({'cycle': tick, 'phase': phase})
    clear_epochs, seen_flush = [], False
    previous = None
    compared = 0
    for tick, (x, b, a) in enumerate(read_trace(record)):
        model.check(b, x, cycle=tick, phase='before')
        old_ptr = model.ptr
        c = model.combinational(x)
        unmasked = model.expected(x | {'io_contextFlush': 0, 'io_bpuFlushing': 0})
        model.edge(x)
        model.check(a, x, cycle=tick, phase='after')
        compared += 1
        if x.get('reset'):
            previous = x
            continue
        context, flushing = bool(x.get('io_contextFlush')), bool(x.get('io_bpuFlushing'))
        raw = {'redirect': bool(x.get('io_train_redirect_valid')), 'override': bool(x.get('io_train_s3_override')), 's1': bool(x.get('io_s1Train_valid'))}
        gate = {'redirect': 'observe_redirectData_valid', 'override': 'observe_s3_override', 's1': 'observe_s1_valid'}
        if context:
            seen_flush = True
            physical = sum(b.get(f'observe_phr_{i}', 0) << i for i in range(length))
            observed = all(f'observe_phr_{i}' in b for i in range(length))
            if observed and physical == (1 << length) - 1 and all(a[f'observe_phr_{i}'] == 0 for i in range(length)):
                hit(f'physical:all_bits_dirty_clear:{length}', tick)
            if observed and physical:
                clear_epochs.append(tick)
            for key, value in b.items():
                if key.startswith('observe_') and value and a.get(key) == 0:
                    hit('clear:' + key.removeprefix('observe_'), tick)
            if x.get('io_train_s0_stall') and not any(x.get(f'io_train_stageCtrl_s{i}_fire') for i in range(3)):
                hit('boundary:fire_stall_disabled', tick)
            if all(raw.values()) and b.get('observe_pendingValid'):
                hit('boundary:concurrent_sources_and_pending', tick)
            if previous and b.get('observe_pendingValid'):
                if previous.get('io_train_s3_override') and not previous.get('io_train_redirect_valid'):
                    kind = 'override_taken' if b['observe_pendingTaken'] else 'override_not_taken'
                    hit('pending_boundary:' + kind, tick)
                elif previous.get('io_s1Train_valid') and previous.get('io_s1Train_prediction_taken') and not previous.get('io_train_redirect_valid'):
                    hit('pending_boundary:s1_taken', tick)
            if previous and previous.get('io_train_redirect_valid') and not b.get('observe_pendingValid'):
                hit('redirect:direct_T_minus_1', tick)
            for family in ['phr', 'phrMeta', 's0_foldedPhr', 's1_foldedPhr', 's2_foldedPhr', 's3_foldedPhr', 'oldFoldedPhr', 'trainFoldedPhr']:
                keys = [k for k in b if k == 'io_' + family or k.startswith('io_' + family + '_')]
                if keys and all(b[k] == 0 for k in keys) and any(unmasked.get(k, 0) for k in keys):
                    hit('output:trigger_dirty_isolated:' + family, tick, 'before')
            if b.get('io_resetDone') == 0:
                hit('done:trigger_low', tick, 'before')
            debug = {k: v for k, v in b.items() if k.startswith('observe_commitHist')}
            if debug and any(debug.values()) and all(a[k] == v for k, v in debug.items()):
                hit('debug:commit_history_retained', tick)
        if flushing:
            for name in raw:
                if raw[name] and not any(raw[other] for other in raw if other != name) and gate[name] in b and b[gate[name]] == 0:
                    hit(f'gate:{name}:' + ('trigger' if context else 'window'), tick, 'before')
            keys = [k for k in a if k.startswith('observe_') or (k.startswith('io_') and k != 'io_resetDone')]
            if not context and keys and all(a[k] == 0 for k in keys) and b.get('io_resetDone') == 1:
                hit('window:state_and_output_zero', tick)
                hit('done:window_high', tick, 'before')
            train = [k for k in b if k.startswith('io_trainFoldedPhr_')]
            if x.get('io_commit_bits_meta_phr_phrLowBits') and train and all(b[k] == a[k] == 0 for k in train):
                hit('train:commit_meta_window_isolated', tick)
        else:
            if any(v for k, v in b.items() if k.startswith('io_trainFoldedPhr_')) and seen_flush:
                hit('train:released_nonzero', tick, 'before')
            if c['selected']:
                hit(f'normal:{c["selected"]}:{int(bool(c["taken"]))}', tick)
                if seen_flush:
                    hit(f'postflush:{c["selected"]}:{int(bool(c["taken"]))}', tick)
                if c['taken'] and c['ptr'] > old_ptr:
                    hit('normal:pointer_wrap', tick)
                if seen_flush and old_ptr == 0 and c['selected'] == 's1' and c['taken'] and c['ptr'] == length - 2:
                    hit('postflush:first_taken_from_zero', tick)
            if x.get('io_train_s0_stall'):
                hit('normal:stall', tick)
            if all(raw.values()):
                hit('normal:priority_redirect', tick)
            if raw['override'] and raw['s1'] and not raw['redirect']:
                hit('normal:priority_override', tick)
            if b.get('observe_pendingValid') and any(b.get(k, 0) for k in ['observe_pendingLowBits', 'observe_pendingShiftBits']):
                hit('normal:pending_bypass', tick)
        previous = x
    if compared > 64:
        hit('reference:all_folded_meta_training', compared - 1)
    if len(clear_epochs) >= 2:
        hit('repeat:dirty_clear_twice', clear_epochs[-1])
    params = identity.get('build_manifest', {}).get('parameters', {})
    if params.get('HasBpuFlush') is True and identity.get('build_manifest', {}).get('geometry') and compared >= 5:
        hit('configuration:enabled_elaboration_and_run', 0)
    return bins


def frontend_phr_bins(observations):
    if observations.get('checker_status') != 'PASS':
        return {}
    evidence = observations.get('bpu_history_flush_evidence') or {}
    if evidence.get('status') != 'PASS':
        return {}
    result = {}
    strict = evidence.get('phr_contract') or {}
    if strict.get('status') == 'PASS':
        for name in strict.get('required_groups', []):
            if strict.get('bound_field_counts', {}).get(name, 0) and strict.get('events', {}).get('post:' + name, 0):
                result['frontend:post:' + name] = [{'phase': 'postflush_valid_consumer', 'count': strict['events']['post:' + name]}]
        if strict.get('events', {}).get('local_done_waiting_global', 0):
            result['frontend:local_done_waiting_global'] = strict['completion_samples'][:4]
    disabled = evidence.get('runtime_disable') or {}
    if disabled.get('global_enable') == 0 and disabled.get('history_nonzero') and disabled.get('transactions_before') == disabled.get('transactions_after'):
        result['frontend:runtime_disable'] = [disabled]
    return result
