"""CommonHR v3 scoreboard over accepted events, independent of DUT state.

Addresses are PrunedAddr.addr units (one 16-bit instruction per unit).
Default kmh-v3 geometry is explicit; callers reject other generated geometries.
This is a verification oracle, never a replacement for RTL simulation evidence.
"""
from __future__ import annotations

from copy import deepcopy


class CommonHRReference:
    def __init__(self, *, entries=8, candidates=8, ghr_bits=16, bw_bits=8, imli_bits=8):
        self.entries, self.candidates = entries, candidates
        self.masks = {'ghr': (1 << ghr_bits) - 1, 'bw': (1 << bw_bits) - 1}
        self.imli_max = (1 << imli_bits) - 1
        self.state = {}
        for group in ['commonHR', 'debugCommonHR', 's1_commonHR', 's2_commonHR', 's3_commonHR'] + [f'histQueue_{i}' for i in range(entries)]:
            for field in ['ghr', 'bw', 'valid']:
                self.state[f'{group}_{field}'] = 0
        for name in ['imli', 's1_imli', 's2_imli', 's3_imli', 'r1_valid']:
            self.state[name] = 0
        for ptr in ['enqPtr', 'predPtr', 'writePtr', 'recoverPtr']:
            self.state[ptr + '_flag'] = self.state[ptr + '_value'] = 0
        for group in ['hitMask', 'numLessCandidate', 'bwTakenCandidate']:
            for i in range(candidates):
                self.state[f's3_{group}_{i}'] = 0
        self.state['s3_numHit'] = 0
        self.redirect = {}

    def _ptr(self, name):
        return self.state[name + '_value'] + self.entries * self.state[name + '_flag']

    def _put_ptr(self, target, name, value):
        value %= 2 * self.entries
        target[name + '_value'] = value % self.entries
        target[name + '_flag'] = value // self.entries

    def _entry(self, name):
        return {k: self.state[name + '_' + k] for k in ['valid', 'ghr', 'bw']}

    @staticmethod
    def _put_entry(target, name, entry):
        for field, value in entry.items():
            target[name + '_' + field] = value

    @staticmethod
    def _backward(pc, target):
        return (pc & 0xfffff) > (target & 0xfffff)

    @staticmethod
    def _pc(start, position):
        return ((start >> 4) + (position >> 4)) * 16 + (position & 15)

    def _new_history(self, old, less, hits, taken, conditional, backward):
        shift = less if taken else hits
        return {'valid': 0, **{field: (((old[field] << shift) << 1 | int(backward if field == 'bw' else taken))
                                      if taken and conditional else old[field] << shift) & mask
                                for field, mask in self.masks.items()}}

    def _redirect_entry(self, inputs, *, debug=False):
        g = lambda key: inputs.get('io_redirect_' + key, 0)
        kept = []
        for i in range(self.candidates):
            if g(f'meta_hitMask_{i}') and (not debug or g(f'meta_attribute_{i}_branchType') == 1):
                position = g(f'meta_position_{i}')
                if not debug or position not in kept:
                    kept.append(position)
        less = sum(p < (g('cfiPc_addr') & 15) for p in kept)
        return self._new_history({'ghr': g('meta_ghr'), 'bw': g('meta_bw')}, less, len(kept),
                                 g('taken'), g('attribute_branchType') == 1,
                                 self._backward(g('cfiPc_addr'), g('target_addr')) and bool(g('taken')))

    def combinational(self, inputs):
        g = lambda key: inputs.get('io_' + key, 0)
        s = self.state
        fire = [bool(g(f'stageCtrl_s{i}_fire')) for i in range(4)]
        r0 = bool(g('redirect_valid') and not g('contextFlush'))
        override = bool(g('update_s3Override') and not g('contextFlush'))
        old = self._entry('commonHR')
        hit = s['s3_numHit']
        new = {'valid': int(fire[3]), 'ghr': (old['ghr'] << hit) & self.masks['ghr'], 'bw': (old['bw'] << hit) & self.masks['bw']}
        if g('update_taken'):
            selected = [i for i in range(self.candidates) if g(f'update_firstTakenBranchOH_{i}')]
            new = {'valid': 0, 'ghr': 0, 'bw': 0}
            for i in selected:
                item = self._new_history(old, s[f's3_numLessCandidate_{i}'], hit, True,
                                         g(f'update_attributes_{i}_branchType') == 1,
                                         bool(s[f's3_bwTakenCandidate_{i}']))
                item['valid'] = int(fire[3])
                for field in new:
                    new[field] |= item[field]
        r1 = self._redirect_entry(self.redirect)
        enq, pred, write, recover = (self._ptr(k) for k in ['enqPtr', 'predPtr', 'writePtr', 'recoverPtr'])
        if r0:
            out = {'valid': 0, 'ghr': g('redirect_meta_ghr'), 'bw': g('redirect_meta_bw')}
        elif s['r1_valid']:
            out = r1
        elif override:
            out = self._entry(f'histQueue_{recover % self.entries}')
        elif fire[0] and fire[3] and pred == write:
            out = new
        elif fire[0]:
            out = self._entry(f'histQueue_{pred % self.entries}')
        else:
            out = {'valid': 0, 'ghr': 0, 'bw': 0}
        if r0:
            active = g('redirect_taken') and g('redirect_attribute_branchType') == 1 and self._backward(g('redirect_cfiPc_addr'), g('redirect_target_addr'))
            imli = min(g('redirect_meta_imli') + 1, self.imli_max) if active else 0
        elif override:
            pc = self._pc(g('update_startPc_addr'), g('update_firstTakenBranch_bits_cfiPosition'))
            active = g('update_taken') and g('update_firstTakenBranch_bits_attribute_branchType') == 1 and self._backward(pc, g('update_target_addr'))
            imli = min(s['s3_imli'] + 1, self.imli_max) if active else 0
        elif fire[1]:
            imli = min(s['s1_imli'] + 1, self.imli_max) if g('s1_imliTaken') else 0
        else:
            imli = s['imli']
        result = {'io_resetDone': int(not g('contextFlush')), 'io_s0_imli': 0 if g('contextFlush') else imli}
        result.update({'io_s0_commonHR_' + k: 0 if g('contextFlush') else v for k, v in out.items()})
        result.update({'io_s3ResolveMeta_' + k: 0 if g('bpuFlushing') else s['s3_commonHR_' + k] for k in ['valid', 'ghr', 'bw']})
        result['io_s3ResolveMeta_imli'] = 0 if g('bpuFlushing') else s['s3_imli']
        result.update({f'io_s3DedupHitMask_{i}': 0 if g('bpuFlushing') else s[f's3_hitMask_{i}'] for i in range(self.candidates)})
        result.update({'observe_' + k: v for k, v in s.items()})
        result.update({'observe_r0_valid': int(r0), 'observe_s3_override': int(override)})
        return result, (fire, r0, override, out, imli, new, r1, (enq, pred, write, recover))

    def step(self, inputs):
        before, (fire, r0, override, out, imli, new, r1, pointers) = self.combinational(inputs)
        g = lambda key: inputs.get('io_' + key, 0)
        s, d = self.state, deepcopy(self.state)
        enq, pred, write, recover = pointers
        for stage in range(1, 4):
            if fire[stage - 1]:
                self._put_entry(d, f's{stage}_commonHR', out if stage == 1 else self._entry(f's{stage - 1}_commonHR'))
                d[f's{stage}_imli'] = imli if stage == 1 else s[f's{stage - 1}_imli']
        if fire[2]:
            positions = [g(f's2CfiPositions_{i}') for i in range(self.candidates)]
            hits = [bool(g(f's2CondHitMask_{i}')) and not any(g(f's2CondHitMask_{j}') and positions[j] == positions[i] for j in range(i)) for i in range(self.candidates)]
            d['s3_numHit'] = sum(hits)
            for i, pos in enumerate(positions):
                d[f's3_hitMask_{i}'] = int(hits[i])
                d[f's3_numLessCandidate_{i}'] = sum(h and p < pos for h, p in zip(hits, positions))
                d[f's3_bwTakenCandidate_{i}'] = int(self._backward(self._pc(g('s2StartPc_addr'), pos), g(f's2CfiTargets_{i}_addr')))
        if s['r1_valid'] or fire[3]:
            self._put_entry(d, 'commonHR', r1 if s['r1_valid'] else new)
        if r0 or fire[3]:
            self._put_entry(d, 'debugCommonHR', self._redirect_entry(inputs, debug=True) if r0 else new)
        if s['r1_valid']:
            for stage in [1, 2]:
                self._put_entry(d, f's{stage}_commonHR', r1)
        d['imli'] = imli
        zero = {'valid': 0, 'ghr': 0, 'bw': 0}
        if r0:
            self._put_ptr(d, 'enqPtr', write + 1)
            self._put_ptr(d, 'predPtr', write - 1)
            self._put_ptr(d, 'recoverPtr', write - 1)
            self._put_entry(d, f'histQueue_{write % self.entries}', zero)
            self._put_entry(d, f'histQueue_{(write - 1) % self.entries}', {'valid': 0, 'ghr': g('redirect_meta_ghr'), 'bw': g('redirect_meta_bw')})
        elif override:
            has_history = (recover + 2) % (2 * self.entries) == write
            real = recover + int(has_history)
            self._put_entry(d, f'histQueue_{write % self.entries}', new)
            self._put_entry(d, f'histQueue_{(write + 1) % self.entries}', zero)
            for ptr, value in [('enqPtr', write + 2), ('predPtr', real), ('writePtr', write + 1), ('recoverPtr', real)]:
                self._put_ptr(d, ptr, value)
        else:
            if fire[0]:
                self._put_entry(d, f'histQueue_{enq % self.entries}', zero)
                self._put_ptr(d, 'enqPtr', enq + 1)
                self._put_ptr(d, 'predPtr', pred + int((pred + 3) % (2 * self.entries) == enq))
            if fire[3]:
                self._put_entry(d, f'histQueue_{write % self.entries}', new)
                self._put_ptr(d, 'writePtr', write + 1)
                self._put_ptr(d, 'recoverPtr', recover + int((recover + 2) % (2 * self.entries) == write))
        if s['r1_valid']:
            self._put_entry(d, f'histQueue_{recover % self.entries}', r1)
        d['r1_valid'] = int(r0)
        if inputs.get('reset') or g('contextFlush'):
            # Payload and r1_valid are controlled separately from last-connect clear.
            for key in d:
                if key != 'r1_valid':
                    d[key] = 0
            self._put_ptr(d, 'enqPtr', int(fire[0]) if not inputs.get('reset') else 0)
        if inputs.get('reset'):
            d['r1_valid'] = 0
            self.redirect = {}
        elif g('redirect_valid'):
            self.redirect = dict(inputs)
        self.state = d
        after, _ = self.combinational(inputs)
        return before, after


def check_commonhr_trace(cycles, samples, *, fields=None):
    """Compare both sides of every edge, with optional point-specific fields."""
    assert len(cycles) == len(samples)
    model = CommonHRReference()
    for tick, (inputs, actual) in enumerate(zip(cycles, samples, strict=True)):
        expected = model.step(inputs)
        # Uninitialized RegEnable latches need not have defined values before reset.
        for phase, got, want in zip(['before', 'after'], actual, expected, strict=True):
            if tick == 0 and phase == 'before':
                continue
            for name, value in want.items():
                if fields is not None and not fields(name):
                    continue
                assert name in got, ('missing required CommonHR observation', name)
                assert got[name] == value, (tick, phase, name, got[name], value)
    check_commonhr_pc_trace(cycles, samples)


def check_commonhr_pc_trace(cycles, samples):
    """Track actual PC payloads from accepted requests, including wrap/flush."""
    names = [f'observe_histQueue_{i}_predStartPc_addr' for i in range(8)]
    observed = any(name in sample for pair in samples for sample in pair for name in names)
    if not observed:
        return False
    assert all(all(name in sample for name in names) for pair in samples for sample in pair), 'partial PC inventory'
    queue = [0] * 8
    previous_redirect_pc = 0
    for tick, (inputs, (before, after)) in enumerate(zip(cycles, samples, strict=True)):
        if tick:
            assert [before[name] for name in names] == queue, (tick, 'before', 'queue PC')
        write = before['observe_writePtr_value']
        enq = before['observe_enqPtr_value']
        recover = before['observe_recoverPtr_value']
        start = inputs.get('io_s0_startPc_addr', 0)
        if before['observe_r0_valid']:
            queue[write] = start
            queue[(write - 1) % 8] = inputs.get('io_redirect_target_addr', 0)
        elif before['observe_s3_override']:
            queue[write] = inputs.get('io_update_startPc_addr', 0)
            queue[(write + 1) % 8] = start
        else:
            if inputs.get('io_stageCtrl_s0_fire'):
                queue[enq] = start
            if inputs.get('io_stageCtrl_s3_fire'):
                queue[write] = inputs.get('io_update_startPc_addr', 0)
        if before['observe_r1_valid']:
            queue[recover] = previous_redirect_pc
        if inputs.get('io_contextFlush'):
            queue = [0] * 8
            if inputs.get('io_stageCtrl_s0_fire'):
                queue[0] = start
        if inputs.get('reset'):
            queue = [0] * 8
            previous_redirect_pc = 0
        elif inputs.get('io_redirect_valid'):
            previous_redirect_pc = start
        assert [after[name] for name in names] == queue, (tick, 'after', 'queue PC')
    return True
