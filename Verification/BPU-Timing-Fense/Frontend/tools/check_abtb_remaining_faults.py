#!/usr/bin/env python3
"""Replay archived cases and reject synthetic evidence faults (no RTL mutation)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from env.bpu_abtb_remaining import check_case


def load_pairs(path):
    return [(d['before'], d['after']) for d in (json.loads(line) for line in path.read_text().splitlines())]


def main(directory):
    config = json.loads((directory / 'source_binding.json').read_text())['config']
    cases, detected = [], []
    for path in sorted(directory.glob('ABTB-*.proof.json')):
        proof = json.loads(path.read_text())
        assert proof['status'] == 'PASS', path
        point, variant, meta = proof['point'], proof['variant'], proof['meta']
        samples = load_pairs(directory / proof['samples'])
        cycles = json.loads((directory / proof['stimulus']).read_text())['cycles']
        control = load_pairs(directory / proof['control_samples']) if proof['control_samples'] else None
        check_case(point, variant, samples, cycles, meta, config, control)
        cases.append(path.name)
        t, end = meta['t'], meta['end']
        edits = [('effective_buffer_write', t + 1, 0, 'observe_bank0_buffer_writeValid', 1)]
        if point == 'ABTB-25':
            edits += [('missing_old_held_row', t, 0, f"observe_bank{meta['lookup_bank']}_held_0_valid", 0),
                      ('S1_held_row_not_gated', t, 0, 'observe_s1Entry_0_valid', 1),
                      ('old_row_reentered_S2', t + 3, 1, 'observe_s2_entries_0_valid', 1),
                      ('new_read_during_hold', t + 2, 0, f"observe_bank{meta['lookup_bank']}_readReq", 1)]
        elif point == 'ABTB-26':
            edits += [('missing_old_S3', t, 0, 'observe_s3_entries_0_valid', 0),
                      ('missing_T_override_load', t, 0, 'observe_s1_fire', 0),
                      ('T_override_escaped_clear', t, 1, 'observe_s2_entries_0_valid', 1),
                      ('old_S3_resurrected', t + 3, 1, 'observe_s3_entries_0_valid', 1)]
        elif point == 'ABTB-39':
            prefix = config['instances'][0]['prefix']
            edits += [('sticky_not_reset_during_scan', meta['reset_at'], 1, 'observe_phrIsolated', 1),
                      ('scan_control_did_not_restart', meta['reset_release'], 0, prefix + 'reset_set', 7),
                      ('reused_old_completion', t + 65, 0, 'io_sramResetDone', 1),
                      ('reset_shadow_residual', meta['reset_at'], 1, 'observe_replacer0_shadow0', 1)]
        elif point == 'ABTB-27':
            edits += [('missing_real_fire', t + 4, 0, 'observe_s1_fire', 0),
                      ('raw_hit', t + 4, 1, 'observe_s2_hitMask_0', 1)]
        elif point in ('ABTB-29', 'ABTB-31'):
            edits += [('missing_T2_token', t, 0, 'observe_t2_fire_REG', 0),
                      ('live_training_during_flush', t, 0, 'observe_t2_fire', 1),
                      ('pipeline_not_drained', t + 1, 0, 'observe_t1_fire_REG', 1),
                      ('T2_payload_wrong_kind', t, 0, 'observe_t2_needCorrectTarget' if variant == 'correct' else 'observe_t2_needWriteNewEntry', 0)]
            if point == 'ABTB-31':
                edits += [('no_unconditional_resample', t + 2, 1, 'observe_t2_writeEntry_valid', 0)]
        elif point == 'ABTB-32':
            edits += [('unisolated_counter_read', t, 0, 'observe_ctrReadBit0', 1),
                      ('counter_changed_without_write', t, 1, f"observe_ctr_b{meta['counter_key'][0]}_s{meta['counter_key'][1]}", 0)]
        elif point == 'ABTB-33':
            pair = proof['counter_reset_pairs'][0]
            edits += [('missing_T_dequeue', t, 0, f"observe_bank{pair['bank']}_writeResp", 0),
                      ('late_counter_reset', t, 1, f"observe_ctr_b{pair['bank']}_s{pair['set']}", 0)]
        elif point in ('ABTB-34', 'ABTB-35'):
            edits += [('late_first_PHR_isolation', t, 0, 'observe_phrContribution', 5)]
            if point == 'ABTB-35':
                edits += [('early_sticky_clear', meta['end'], 1, 'observe_phrIsolated', 0),
                          ('sticky_not_reset', meta['reset_at'], 1, 'observe_phrIsolated', 1)]
        elif point in ('ABTB-36', 'ABTB-38'):
            cold = proof['aligned_cold_response_cycles'][0][0]
            edits += [('training_before_cold_response', cold, 0, 'observe_t0_fire', 1),
                      ('stale_cold_response', cold, 0, 'observe_s3_entries_0_valid', 1)]
            if point == 'ABTB-38':
                second = meta['second_t']
                edits += [('second_scan_missed_row', second + 32, 0, config['instances'][0]['prefix'] + 'RW0_addr', 0),
                          ('second_shadow_residual', second, 1, 'observe_replacer0_shadow0', 1)]
        elif point == 'ABTB-37':
            pair = proof['counter_reset_pairs'][0]
            edits += [('missing_training_latency', meta['new_train_at'] + 1, 0, 'observe_t1_fire', 0),
                      ('one_bank_counter_late', pair['cycle'], 1, f"observe_ctr_b{pair['bank']}_s{pair['set']}", 0),
                      ('withdrawn_request_replayed', end + 1, 0, 'observe_bank0_writeResp', 1)]
        for label, tick, phase, name, value in edits:
            assert samples[tick][phase][name] != value, (path, label, 'mutation is a no-op')
            # Copy only changed sample; all checker inputs are read-only.
            mutant = list(samples)
            pair = list(samples[tick])
            pair[phase] = dict(pair[phase], **{name: value})
            mutant[tick] = tuple(pair)
            try:
                check_case(point, variant, mutant, cycles, meta, config, control)
            except AssertionError as error:
                detected.append({'case': path.name, 'synthetic_fault': label, 'cycle': tick,
                                 'phase': phase, 'field': name, 'rejection': str(error)})
            else:
                raise AssertionError(f'{path.name}: undetected synthetic fault {label}')
    output = {'status': 'PASS', 'original_cases_passed': len(cases), 'synthetic_faults_detected': len(detected),
              'note': 'Artificial evidence mutations, not observed production RTL failures.', 'cases': cases, 'detections': detected}
    (directory / 'fault_detection.json').write_text(json.dumps(output, indent=2) + '\n')
    print(f"{len(cases)} archived original cases PASS; {len(detected)} synthetic faults rejected")


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
