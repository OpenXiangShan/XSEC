"""在当前生产 Phr RTL 上核对三路更新、pending bypass 与指针环绕。"""
from __future__ import annotations
import random


def run_phr_redirect_override_abtb_ubtb_pointer_wrap_and_stall(dut, seed):
    """独立逐拍参考模型核对物理历史与指针；不依赖失效的 PhrCoverage 包。"""
    from .bpu_phr_reference import PhrReference
    reference = PhrReference(dut.outputs["io_phr"])
    rng = random.Random(seed)
    length = dut.outputs['io_phr']
    mask = (1 << length) - 1
    physical = ptr = s1_ptr = 0
    pending = False
    pending_taken = False
    pending_low = pending_shift = 0
    signatures = set()
    counts = dict(redirect=0, override=0, s1=0, not_taken=0, wrap=0)
    with dut.session(timeout=120) as session:
        session.step({'reset': 1})
        for cycle in range(16000):
            mode = cycle % 16
            redirect = mode in (1, 5, 9, 13)
            override = mode in (2, 5, 6, 10, 13)
            valid = mode in (3, 6, 9, 13, 15)
            taken = (cycle >> 2) & 1
            x = {
                'io_train_redirect_valid': int(redirect),
                'io_train_s3_override': int(override),
                'io_s1Train_valid': int(valid),
                'io_train_s0_stall': int(mode in (0, 7, 14)),
                'io_train_stageCtrl_s0_fire': int(mode not in (0, 8)),
                'io_train_stageCtrl_s1_fire': int(mode not in (4, 12)),
                'io_train_stageCtrl_s2_fire': int(mode not in (6, 14)),
                # s3_fire stays low when externally injecting override metadata;
                # the production assertion requires actual pipeline metadata if high.
                'io_train_redirect_bits_cfiPc_addr': 0x40000000 + rng.randrange(1 << 22),
                'io_train_redirect_bits_target_addr': 0x42000000 + rng.randrange(1 << 22),
                'io_train_redirect_bits_taken': taken,
                'io_train_redirect_bits_meta_phr_phrPtr_value': cycle % length,
                'io_train_redirect_bits_meta_phr_phrLowBits': rng.randrange(1 << 13),
                'io_train_s3_phrMeta_phrPtr_value': (length - 1 - cycle) % length,
                'io_train_s3_phrMeta_phrLowBits': rng.randrange(1 << 13),
                'io_train_s3_prediction_cfiPosition': rng.randrange(32),
                'io_train_s3_prediction_target_addr': 0x42000000 + rng.randrange(1 << 22),
                'io_train_s3_prediction_taken': taken,
                'io_train_s3_startPc_addr': 0x40000000 + rng.randrange(1 << 22),
                'io_s1Train_prediction_cfiPosition': rng.randrange(32),
                'io_s1Train_prediction_target_addr': 0x42000000 + rng.randrange(1 << 22),
                'io_s1Train_prediction_taken': (cycle >> 3) & 1,
                'io_s1Train_startPc_addr': 0x40000000 + rng.randrange(1 << 22),
            }
            logical = ((physical >> (ptr + 1)) | (physical << (length - ptr - 1))) & mask
            if pending:
                width = 15 if pending_taken else 13
                bits = (pending_low << 2) | pending_shift if pending_taken else pending_low
                logical = (logical & ~((1 << width) - 1)) | bits
            next_ptr = ptr
            next_pending = False
            next_low, next_shift, next_taken = pending_low, pending_shift, pending_taken
            selected = None
            if redirect:
                selected = 'redirect'; counts['redirect'] += 1
                base = x['io_train_redirect_bits_meta_phr_phrPtr_value']
                low = x['io_train_redirect_bits_meta_phr_phrLowBits']
                pc = x['io_train_redirect_bits_cfiPc_addr']
                target = x['io_train_redirect_bits_target_addr']
                chosen_taken = bool(x['io_train_redirect_bits_taken'])
            elif override:
                selected = 'override'; counts['override'] += 1
                base = x['io_train_s3_phrMeta_phrPtr_value']
                low = x['io_train_s3_phrMeta_phrLowBits']
                start = x['io_train_s3_startPc_addr']
                pc = ((start >> 4) << 4) + x['io_train_s3_prediction_cfiPosition'] 
                target = x['io_train_s3_prediction_target_addr']
                chosen_taken = bool(x['io_train_s3_prediction_taken'])
            elif valid:
                selected = 's1'; counts['s1'] += 1
                base, low = s1_ptr, logical & 0x1fff
                start = x['io_s1Train_startPc_addr']
                pc = ((start >> 4) << 4) + x['io_s1Train_prediction_cfiPosition'] 
                target = x['io_s1Train_prediction_target_addr']
                chosen_taken = bool(x['io_s1Train_prediction_taken'])
            if selected:
                path_hash = (((pc & 0x1ff) << 4) ^ ((target >> 1) & 0x7fff)) & 0x7fff
                next_ptr = (base - 2) % length if chosen_taken else base
                if chosen_taken:
                    low ^= path_hash >> 2
                shift = path_hash & 3
                counts['not_taken'] += int(not chosen_taken)
                counts['wrap'] += int(chosen_taken and base < 2)
                if selected != 'redirect' and (selected == 'override' or chosen_taken):
                    next_pending = True
                    next_low, next_shift, next_taken = low, shift, chosen_taken
            if redirect or pending:
                write_ptr = next_ptr if redirect else ptr
                write_taken = chosen_taken if redirect else pending_taken
                write_low = low if redirect else pending_low
                write_shift = shift if redirect else pending_shift
                width = 15 if write_taken else 13
                bits = (write_low << 2) | write_shift if write_taken else write_low
                for bit in range(width):
                    pos = (write_ptr + bit + 1) % length
                    physical = (physical & ~(1 << pos)) | (((bits >> bit) & 1) << pos)
            before, after = session.step(x)
            reference.check(before, x, cycle=cycle, phase="before")
            reference.edge(x)
            reference.check(after, x, cycle=cycle, phase="after")
            assert after['io_phr'] == physical, (seed, cycle, selected, 'physical PHR')
            assert after['observe_phrPtr_value'] == next_ptr, (seed, cycle, selected, 'pointer')
            assert after['observe_pendingValid'] == int(next_pending), (seed, cycle, selected, 'pending')
            if x['io_train_stageCtrl_s0_fire']:
                s1_ptr = next_ptr
            ptr, pending = next_ptr, next_pending
            pending_low, pending_shift, pending_taken = next_low, next_shift, next_taken
            if cycle % 127 == 0:
                signatures.add(physical)
    assert all(counts.values()), counts
    assert len(signatures) > 50
