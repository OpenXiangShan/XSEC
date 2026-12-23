"""PHR mathematical reference: physical ring, snapshots and XOR-polynomial folding.

Reference values come only from stimulus and the previous reference state.
The fold update uses linearity over GF(2), not the RTL's bitset/Mux implementation.
Port addresses are PrunedAddr.addr (halfword addresses). DefaultConfig's 33
(history length, fold width) pairs are independently derived from predictor parameters.
"""
from __future__ import annotations
import re


def default_fold_infos():
    info = set()
    for h in (4, 9, 17, 29, 56, 109, 211, 397):
        info.update((h, min(h, f)) for f in (9, 12, 13))
    for size, h in ((256, 4), (256, 8), (512, 13), (512, 16), (512, 32)):
        info.update((h, min(h, f)) for f in ((size // 2).bit_length() - 1, 8, 9))
    info.update((h, min(h, 7)) for h in (8, 16))
    for h, tag in ((5, 5), (9, 8)):
        info.update((h, min(h, f)) for f in (9, tag, tag - 1))
    return tuple(sorted(info))


def fold(bits, history, width):
    """XOR each chronological history bit into its polynomial residue position."""
    bits &= (1 << history) - 1
    result, mask = 0, (1 << width) - 1
    while bits:
        result ^= bits & mask
        bits >>= width
    return result


class PhrReference:
    def __init__(self, length, infos=None, align_halfwords=16):
        self.align_halfwords = align_halfwords
        self.length = length
        self.mask = (1 << length) - 1
        self.infos = default_fold_infos() if infos is None else tuple(infos)
        assert max(h for h, _ in self.infos) <= length
        self.reset()

    def reset(self):
        self.physical = self.ptr = self.s1ptr = 0
        self.pending_valid = self.pending_taken = self.pending_low = self.pending_shift = 0
        self.folded = [[0] * len(self.infos) for _ in range(4)]
        self.meta2 = self.meta3 = (0, 0)
        self.oldest3 = [0] * len(self.infos)

    def ring(self, ptr):
        offset = ptr % self.length + 1
        return ((self.physical >> offset) | (self.physical << (self.length - offset))) & self.mask

    def logical(self):
        bits = self.ring(self.ptr)
        if self.pending_valid:
            width = 15 if self.pending_taken else 13
            payload = (self.pending_low << 2 | self.pending_shift) if self.pending_taken else self.pending_low
            bits = (bits & ~((1 << width) - 1)) | payload
        return bits

    def restore(self, ptr, low):
        return (self.ring(ptr) & ~8191) | low

    def all_fold(self, bits):
        return [fold(bits, h, w) for h, w in self.infos]

    def next_folds(self, base, oldest, path_hash):
        result = []
        for i, (history, width) in enumerate(self.infos):
            mask = (1 << width) - 1
            if history == width:
                moved = (base[i] << 2) & mask
            else:
                # Rotate a folded polynomial, then remove the two old terms
                # that moved beyond the finite history window.
                # Residues with only one representative inside the finite
                # window disappear when that representative shifts out. Drop
                # those coefficients before cyclic multiplication; only old
                # bits whose exponents wrapped into another residue need XOR
                # removal. This also defines isolated-port traffic whose
                # independently supplied snapshot is not pipeline-coherent.
                retained = base[i] & ((1 << min(width, history - 2)) - 1)
                moved = ((retained << 2) | (retained >> (width - 2))) & mask
                for j in range(2):
                    if history - j - 1 >= width:
                        moved ^= ((oldest[i] >> j) & 1) << ((history + 1 - j) % width)
            result.append((moved ^ fold(path_hash, history, width)) & mask)
        return result

    def controls(self, x):
        blocked = bool(x.get('io_bpuFlushing'))
        return (bool(x.get('io_train_redirect_valid')) and not blocked,
                bool(x.get('io_train_s3_override')) and not blocked,
                bool(x.get('io_s1Train_valid')) and not blocked)

    def combinational(self, x):
        redirect, override, valid = self.controls(x)
        logical = self.logical()
        selected = 'redirect' if redirect else 'override' if override else 's1' if valid else None
        ptr, low, taken, path_hash = self.ptr, 0, 0, 0
        current = self.folded[0].copy()
        old = self.folded[1].copy()
        if selected:
            if selected == 'redirect':
                prefix = 'io_train_redirect_bits_'
                ptr, low = x.get(prefix + 'meta_phr_phrPtr_value', 0), x.get(prefix + 'meta_phr_phrLowBits', 0)
                pc, target = x.get(prefix + 'cfiPc_addr', 0), x.get(prefix + 'target_addr', 0)
                taken = x.get(prefix + 'taken', 0)
                restored = self.restore(ptr, low)
                old = self.all_fold(restored)
                oldest = [(restored >> (h - 2)) & 3 for h, _ in self.infos]
                # oldest format bit0 = history[-1], bit1 = history[-2]
                oldest = [((v & 1) << 1) | (v >> 1) for v in oldest]
                base = old
            elif selected == 'override':
                prefix = 'io_train_s3_'
                ptr, low = x.get(prefix + 'phrMeta_phrPtr_value', 0), x.get(prefix + 'phrMeta_phrLowBits', 0)
                pc = (x.get(prefix + 'startPc_addr', 0) & ~(self.align_halfwords - 1)) + x.get(prefix + 'prediction_cfiPosition', 0)
                target, taken = x.get(prefix + 'prediction_target_addr', 0), x.get(prefix + 'prediction_taken', 0)
                base, oldest = self.folded[3], self.oldest3
                old = base.copy()
            else:
                prefix = 'io_s1Train_'
                ptr, low = self.s1ptr, logical & 8191
                pc = (x.get(prefix + 'startPc_addr', 0) & ~(self.align_halfwords - 1)) + x.get(prefix + 'prediction_cfiPosition', 0)
                target, taken = x.get(prefix + 'prediction_target_addr', 0), x.get(prefix + 'prediction_taken', 0)
                base = self.folded[1]
                oldest = [((logical >> (h - 1)) & 1) | (((logical >> (h - 2)) & 1) << 1) for h, _ in self.infos]
            path_hash = (((pc & 511) << 4) ^ ((target >> 1) & 32767)) & 32767
            if taken:
                ptr = (ptr - 2) % self.length
                low ^= path_hash >> 2
            if selected != 's1' or taken:
                current = self.next_folds(base, oldest, path_hash) if taken else base.copy()
        return dict(redirect=redirect, override=override, valid=valid, selected=selected,
                    ptr=ptr, low=low, taken=taken, path_hash=path_hash, logical=logical,
                    current=current, old=old)

    def edge(self, x):
        c = self.combinational(x)
        previous_folded = self.folded
        next_folded = [v.copy() for v in previous_folded]
        if not x.get('io_train_s0_stall'):
            next_folded[0] = c['current'].copy()
        for s in range(1, 4):
            if x.get(f'io_train_stageCtrl_s{s-1}_fire'):
                next_folded[s] = (c['current'] if s == 1 else previous_folded[s-1]).copy()
        newmeta2 = (self.s1ptr, c['logical'] & 8191) if x.get('io_train_stageCtrl_s1_fire') else self.meta2
        newmeta3 = self.meta2 if x.get('io_train_stageCtrl_s2_fire') else self.meta3
        oldest3 = self.oldest3
        if x.get('io_train_stageCtrl_s2_fire'):
            restored = self.restore(*self.meta2)
            oldest3 = [((restored >> (h-1)) & 1) | (((restored >> (h-2)) & 1) << 1) for h, _ in self.infos]
        if c['redirect'] or self.pending_valid:
            ptr = c['ptr'] if c['redirect'] else self.ptr
            taken = c['taken'] if c['redirect'] else self.pending_taken
            low = c['low'] if c['redirect'] else self.pending_low
            shift = c['path_hash'] & 3 if c['redirect'] else self.pending_shift
            width = 15 if taken else 13
            payload = low << 2 | shift if taken else low
            for bit in range(width):
                position = (ptr + bit + 1) % self.length
                self.physical = (self.physical & ~(1 << position)) | (((payload >> bit) & 1) << position)
        self.pending_valid = int(c['selected'] == 'override' or (c['selected'] == 's1' and c['taken']))
        if self.pending_valid:
            self.pending_low, self.pending_shift, self.pending_taken = c['low'], c['path_hash'] & 3, c['taken']
        self.ptr = c['ptr']
        if x.get('io_train_stageCtrl_s0_fire'):
            self.s1ptr = c['ptr']
        self.folded, self.meta2, self.meta3, self.oldest3 = next_folded, newmeta2, newmeta3, oldest3
        if x.get('reset') or x.get('io_contextFlush'):
            self.reset()

    def expected(self, x):
        c = self.combinational(x)
        out = {'io_phr': self.physical, 'io_phrMeta_phrPtr_value': self.s1ptr,
               'io_phrMeta_phrLowBits': c['logical'] & 8191,
               'io_resetDone': int(not x.get('io_contextFlush')),
               'observe_phrPtr_value': self.ptr, 'observe_s1_phrPtr_value': self.s1ptr,
               'observe_pendingValid': self.pending_valid, 'observe_pendingTaken': self.pending_taken,
               'observe_pendingLowBits': self.pending_low, 'observe_pendingShiftBits': self.pending_shift,
               'observe_s1_valid': int(c['valid']), 'observe_s3_override': int(c['override']),
               'observe_redirectData_valid': int(c['redirect'])}
        train = self.all_fold(self.restore(x.get('io_commit_bits_meta_phr_phrPtr_value', 0), x.get('io_commit_bits_meta_phr_phrLowBits', 0)))
        for stage, values in enumerate([c['current'], *self.folded[1:]]):
            out.update({f'io_s{stage}_foldedPhr_hist_{i}_foldedHist': v for i, v in enumerate(values)})
        for prefix, values in [('oldFoldedPhr', c['old']), ('trainFoldedPhr', train)]:
            out.update({f'io_{prefix}_hist_{i}_foldedHist': v for i, v in enumerate(values)})
        for stage, values in enumerate(self.folded):
            out.update({f'observe_s{stage}_foldedPhrReg_hist_{i}_foldedHist': v for i, v in enumerate(values)})
        for stage, (ptr, low) in [(2, self.meta2), (3, self.meta3)]:
            out[f'observe_s{stage}_phrMeta_phrPtr_value'] = ptr
            out[f'observe_s{stage}_phrMeta_phrLowBits'] = low
        for i, value in enumerate(self.oldest3):
            for bit in range(2):
                out[f'observe_s3_oldestBits_hist_{i}_bits_{bit}'] = (value >> bit) & 1
        if x.get('io_contextFlush'):
            for key in out:
                if key.startswith('io_') and key != 'io_resetDone':
                    out[key] = 0
        if x.get('io_bpuFlushing'):
            for key in out:
                if key.startswith('io_trainFoldedPhr_'):
                    out[key] = 0
        return out

    def check(self, actual, x, *, cycle, phase):
        expected = self.expected(x)
        compared = 0
        for name, value in expected.items():
            if name in actual:
                assert actual[name] == value, ('PHR_REFERENCE', cycle, phase, name, actual[name], value)
                compared += 1
        assert compared >= 100, 'insufficient PHR scalar outputs for semantic reference'
        # Check physical bits independently of the T combinational output mask.
        if x.get('io_contextFlush') or x.get('io_bpuFlushing'):
            for name, value in actual.items():
                if re.fullmatch(r'observe_phr_\d+', name):
                    assert value == ((self.physical >> int(name.rsplit('_', 1)[1])) & 1), (cycle, phase, name)


def check_phr_trace(cycles, samples, length, infos=None):
    model = PhrReference(length, infos)
    for tick, (x, (before, after)) in enumerate(zip(cycles, samples, strict=True)):
        model.check(before, x, cycle=tick, phase='before')
        model.edge(x)
        model.check(after, x, cycle=tick, phase='after')
