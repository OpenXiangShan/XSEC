"""Required CommonHR v3 semantic bins, recomputed from hash-bound DUT traces.

A bin is verified only after the complete recorded trace passes the independent
reference checker. Test names, manually supplied hit lists and model-only runs
are not accepted as coverage. No disabled-configuration requirements.
"""
from __future__ import annotations

import hashlib
import re
from .bpu_commonhr_reference import check_commonhr_trace


def _clear_fields(groups, fields):
    return {f'clear:{group}_{field}' for group in groups for field in fields}


def required_commonhr_bins(point):
    core = _clear_fields(['commonHR', 'debugCommonHR'], ['valid', 'ghr', 'bw'])
    snapshots = _clear_fields([f's{s}_commonHR' for s in range(1, 4)], ['valid', 'ghr', 'bw'])
    imli = {f'clear:{f}' for f in ['imli', 's1_imli', 's2_imli', 's3_imli']}
    candidates = {f'clear:s3_{kind}_{i}' for kind in ['hitMask', 'numLessCandidate', 'bwTakenCandidate'] for i in range(8)} | {'clear:s3_numHit'}
    matrix = {f'candidate:{i}' for i in range(8)} | {'dedup:keep', 'dedup:drop'} | {f'hit_count:{i}' for i in [0, 1, 4, 8]}
    matrix |= {'conditional:0', 'conditional:1', 'backward:0', 'backward:1', 'taken:0', 'taken:1'}
    rules = {
        'CHR-01': core,
        'CHR-02': imli,
        'CHR-03': _clear_fields([f'histQueue_{i}' for i in range(8)], ['valid', 'ghr', 'bw']) | {'pc:retained_A_B', 'boundary:s0:0', 'boundary:s0:1'},
        'CHR-04': {f'clear:{p}_flag' for p in ['enqPtr', 'predPtr', 'writePtr', 'recoverPtr']} | {'boundary:s0:0', 'boundary:s0:1'},
        'CHR-05': snapshots | (imli - {'clear:imli'}),
        'CHR-06': candidates | matrix,
        'CHR-07': {'boundary:concurrent', 'boundary:s0:1'},
        'CHR-08': {'window:progress', 'pipeline:stall', 'queue:wrap'},
        'CHR-09': {'override:filtered', 'priority:override_over_s1', 'window:override'},
        'CHR-10': {'redirect:old_r1_cleared', 'redirect:trigger_filtered', 'window:redirect'},
        'CHR-11': {'pc:retained_A_B', 'pc:writeback_matched', 'queue:wrap'},
        'CHR-12': {'s0:isolated', 's0:resumed'},
        'CHR-13': {'s3:isolated', 's3:released'},
        'CHR-14': {'frontend:prediction_wiring_and_epoch'},
        'CHR-15': {'window:new_ghr_bw_imli', 's3:released'},
        'CHR-16': {'done:clear_low', 'done:window_high'},
        'CHR-17': {'window:progress', 'window:override', 'window:redirect', 's3:isolated'},
        'CHR-18': {'frontend:runtime_disable'},
        'CHR-19': {'repeat:trained_clear_twice'},
        'CHR-20': {'priority:override_over_s1', 'priority:redirect_over_override_and_s1',
                   'priority:override_with_s3', 'imli:saturation'} | {f's0_mux:{p}' for p in ['r0', 'r1', 'override', 'bypass', 'queue']} | {f'candidate:{i}' for i in range(8)},
        'CHR-21': {'enabled:smoke'},
        'CHR-24': core,
    }
    return set(rules[point])


def collect_commonhr_bins(cycles, samples):
    """Returns bin -> real cycle/phase references; raises on any bad result."""
    check_commonhr_trace(cycles, samples)
    hits = {}
    def hit(name, tick, phase='after'):
        hits.setdefault(name, []).append({'cycle': tick, 'phase': phase})
    clear_epochs = []
    pcs = {f'observe_histQueue_{i}_predStartPc_addr' for i in range(8)}
    for n, (c, (b, a)) in enumerate(zip(cycles, samples, strict=True)):
        if c.get('reset'):
            continue
        fire = [bool(c.get(f'io_stageCtrl_s{i}_fire')) for i in range(4)]
        context, flushing = bool(c.get('io_contextFlush')), bool(c.get('io_bpuFlushing'))
        r0, r1, override = b['observe_r0_valid'], b['observe_r1_valid'], b['observe_s3_override']
        if context:
            for key, value in b.items():
                if key.startswith('observe_') and value and a[key] == 0:
                    hit('clear:' + key.removeprefix('observe_'), n)
            pointer_ok = all(a[f'observe_{p}_{part}'] == (int(fire[0]) if p == 'enqPtr' and part == 'value' else 0)
                             for p in ['enqPtr', 'predPtr', 'writePtr', 'recoverPtr'] for part in ['flag', 'value'])
            if pointer_ok:
                hit('boundary:s0:' + str(int(fire[0])), n)
            if all(fire) and c.get('io_redirect_valid') and c.get('io_update_s3Override') and not r0 and not override:
                hit('boundary:concurrent', n)
            if c.get('io_update_s3Override') and not override:
                hit('override:filtered', n, 'before')
            if c.get('io_redirect_valid') and not r0 and n + 1 < len(samples) and samples[n + 1][0]['observe_r1_valid'] == 0:
                hit('redirect:trigger_filtered', n)
            if r1 and a['observe_r1_valid'] == 0 and a['observe_commonHR_ghr'] == 0:
                hit('redirect:old_r1_cleared', n)
            if all(not v for k, v in b.items() if k.startswith('io_s0_')):
                hit('s0:isolated', n, 'before')
            if b['io_resetDone'] == 0:
                hit('done:clear_low', n, 'before')
            if b['observe_commonHR_ghr'] and b['observe_imli'] and not a['observe_commonHR_ghr'] and not a['observe_imli']:
                clear_epochs.append(n)
            if fire[0] and pcs <= a.keys() and n + 1 < len(samples):
                next_c = cycles[n + 1]
                nb, na = samples[n + 1]
                A, B = c.get('io_s0_startPc_addr', 0), next_c.get('io_s0_startPc_addr', 0)
                if next_c.get('io_stageCtrl_s0_fire') and A != B and a['observe_histQueue_0_predStartPc_addr'] == A and na['observe_histQueue_0_predStartPc_addr'] == A and na['observe_histQueue_1_predStartPc_addr'] == B:
                    hit('pc:retained_A_B', n + 1)
            continue
        path = ('r0' if r0 else 'r1' if r1 else 'override' if override else
                'bypass' if fire[0] and fire[3] and (b['observe_predPtr_flag'], b['observe_predPtr_value']) == (b['observe_writePtr_flag'], b['observe_writePtr_value']) else 'queue' if fire[0] else 'zero')
        hit('s0_mux:' + path, n, 'before')
        if not any(fire) and not r0 and not override and not r1 and n > 3:
            hit('pipeline:stall', n)
        if any(a[f'observe_{p}_flag'] != b[f'observe_{p}_flag'] for p in ['enqPtr', 'writePtr']):
            hit('queue:wrap', n)
        if any(v for k, v in b.items() if k.startswith('io_s0_')):
            hit('s0:resumed', n, 'before')
        if flushing:
            if b['io_resetDone'] == 1:
                hit('done:window_high', n, 'before')
            if any(a[k] != b[k] for k in a if k.startswith('observe_') and not k.endswith('predStartPc_addr')):
                hit('window:progress', n)
            if a['observe_commonHR_ghr'] and a['observe_commonHR_bw'] and a['observe_imli']:
                hit('window:new_ghr_bw_imli', n)
            if override:
                hit('window:override', n, 'before')
            if r0:
                hit('window:redirect', n, 'before')
        if flushing and all(v == 0 for k, v in b.items() if k.startswith('io_s3')) and all(v == 0 for k, v in a.items() if k.startswith('io_s3')):
            hit('s3:isolated', n)
        if not flushing and n and cycles[n - 1].get('io_bpuFlushing') and any(v for k, v in b.items() if k.startswith('io_s3')):
            hit('s3:released', n, 'before')
        if fire[2]:
            hit('hit_count:' + str(a['observe_s3_numHit']), n)
            for i in range(8):
                if c.get(f'io_s2CondHitMask_{i}'):
                    hit('dedup:keep' if a[f'observe_s3_hitMask_{i}'] else 'dedup:drop', n)
        if fire[3]:
            taken = int(bool(c.get('io_update_taken')))
            hit('taken:' + str(taken), n)
            if taken:
                for i in range(8):
                    if c.get(f'io_update_firstTakenBranchOH_{i}'):
                        hit(f'candidate:{i}', n)
                        hit('conditional:' + str(int(c.get(f'io_update_attributes_{i}_branchType') == 1)), n)
                        hit('backward:' + str(b[f'observe_s3_bwTakenCandidate_{i}']), n)
            if pcs <= b.keys() and b[f"observe_histQueue_{b['observe_writePtr_value']}_predStartPc_addr"] == c.get('io_update_startPc_addr', 0):
                hit('pc:writeback_matched', n, 'before')
        active_override = (c.get('io_update_taken') and c.get('io_update_firstTakenBranch_bits_attribute_branchType') == 1
                           and (c.get('io_update_startPc_addr', 0) & 0xfffff) > (c.get('io_update_target_addr', 0) & 0xfffff))
        s3_imli = min(b['observe_s3_imli'] + 1, 255) if active_override else 0
        s1_imli = min(b['observe_s1_imli'] + 1, 255) if c.get('io_s1_imliTaken') else 0
        if override and fire[1] and not r0 and s3_imli != s1_imli and a['observe_imli'] == s3_imli:
            hit('priority:override_over_s1', n)
        redirect_imli = min(c.get('io_redirect_meta_imli', 0) + 1, 255)
        if r0 and override and fire[1] and redirect_imli not in [s3_imli, s1_imli] and a['observe_imli'] == redirect_imli:
            hit('priority:redirect_over_override_and_s1', n)
        if override and fire[3] and not r0 and a['observe_writePtr_value'] == (b['observe_writePtr_value'] + 1) % 8:
            hit('priority:override_with_s3', n)
        if r0 and c.get('io_redirect_meta_imli') == 255 and a['observe_imli'] == 255:
            hit('imli:saturation', n)
    if len(clear_epochs) >= 2:
        hit('repeat:trained_clear_twice', clear_epochs[-1])
    if any(c.get('io_contextFlush') for c in cycles) and any('io_resetDone' in s[0] for s in samples):
        hit('enabled:smoke', 0)
    return hits


def frontend_commonhr_bins(observations, point):
    """Use full-Frontend semantic evidence for its own two integration points."""
    if observations.get('checker_status') != 'PASS':
        return {}
    if point == 'CHR-14':
        evidence = observations.get('bpu_history_flush_evidence') or {}
        local = evidence.get('histories', {}).get('commonhr', {})
        external = evidence.get('external', {}).get('commonhr', {})
        if local.get('status') == external.get('status') == 'PASS' and external.get('consumer_signal_count') == 4:
            return {'frontend:prediction_wiring_and_epoch': [{'evidence': 'bpu_history_flush_evidence'}]}
    if point == 'CHR-18':
        semantic = observations.get('bpu_flush_semantic_evidence') or {}
        samples = semantic.get('samples', [])
        # The runtime test also asserts the selected control configuration,
        # commits and absence of any flush transaction. Retain the semantic
        # counter's direct no-pulse evidence as the report's required bin.
        if semantic.get('available') and semantic.get('context_flush_cycles') == 0 and samples and not any(s.get('context_flush') for s in samples):
            return {'frontend:runtime_disable': [{'evidence': 'bpu_flush_semantic_evidence'}]}
    return {}


def unreachable_r1_s3(source_root):
    """Structural implication under this exact top-level wiring, not a waiver."""
    from pathlib import Path
    bpu = Path(source_root) / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala'
    common = Path(source_root) / 'src/main/scala/xiangshan/frontend/bpu/history/commonhr/CommonHR.scala'
    if not bpu.is_file() or not common.is_file():
        return None
    normalize = lambda s: re.sub(r'\s+', '', re.sub(r'//[^\n]*|/\*[\s\S]*?\*/', '', s))
    b, c = normalize(bpu.read_text()), normalize(common.read_text())
    required = ['s3_flush:=redirect.valid', 'when(s3_flush)(s3_valid:=false.B)',
                's3_fire:=s3_valid', 'stageCtrl.s3_fire:=s3_fire',
                'commonHR.io.stageCtrl:=stageCtrl', 'commonHR.io.redirect.valid:=redirect.valid']
    if all(t in b for t in required) and 'RegNext(r0_valid,false.B)' in c and 'privatevalr0_valid=io.redirect.valid&&' in c:
        return {'bin': 'r1_valid_and_s3_fire', 'classification': 'UNREACHABLE_UNDER_RECORDED_TOPLEVEL',
                'basis': 'redirect(t) clears s3_valid(t+1); r1_valid(t+1) is filtered redirect(t)',
                'sources': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in [bpu, common]}}
    return None
