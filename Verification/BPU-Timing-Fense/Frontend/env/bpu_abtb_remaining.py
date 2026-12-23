"""Boundary evidence for ABTB window, training, counters, PHR and repeat flush.

Every observation is read-only. Counter read bits bind the actual generated
S2 data expression; no replacement flush gate is added to the verification RTL.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, scalar_observations, instance_modules, module_ports
from .bpu_abtb_payload import payload_observations
from .bpu_abtb_scan import scan_observations
from .bpu_abtb_multihit import multihit_observations
from .bpu_abtb_touch import touch_observations


def remaining_observations():
    obs, config = payload_observations()
    scan, instances, scan_config = scan_observations()
    obs.update(scan)
    obs.update(multihit_observations()[0])
    obs.update(touch_observations())
    obs.update(scalar_observations('AheadBtb', (
        r'phrIsolated', r't[12]_fire_REG', r's1_(?:setIdx|bankIdx|bankMask)',
        r't1_(?:condMask|positionEqualMask|positionBeforeMask)_[0-3]',
    )))
    rtl = (BUILD_ROOT / 'rtl/AheadBtb.sv').read_text()
    counters = re.findall(r'reg\s+\[1:0\]\s+takenCounter_(\d+)_(\d+)_(\d+)_value;', rtl)
    assert len(set(counters)) == 1024, 'review counter geometry/width for this generated configuration'
    config['counter_width'] = 2
    config['weak_positive'] = 2
    config['counter_read_bindings'] = {}
    for way in range(4):
        rhs = re.search(rf's2_ctrResult_{way}\s*<=\s*io_overrideValid\s*\?\s*s3_ctrResult_{way}\s*:\s*([^;]+);', rtl)
        assert rhs, f'cannot bind real counter read cone for way {way}'
        expression = rhs[1].strip()
        raw = re.search(r'(_GEN_\d+)\[s1_setIdx\]\[1\]', expression)
        assert raw and 'io_bpuFlushing' in expression
        config['counter_read_bindings'][str(way)] = expression
        qualified = re.sub(r'\b(io_bpuFlushing|_GEN_\d+|s1_setIdx)\b', r'subject.\1', expression)
        obs[f'observe_ctrReadBit{way}'] = (1, '@' + qualified)
        obs[f'observe_ctrRaw{way}'] = (2, '@subject.' + raw[1] + '[subject.s1_setIdx]')
    # Recover the effective PHR contribution from the actual generated XOR cone.
    mix = re.search(r'wire\s+\[3:0\]\s+(\w+)\s*=\s*\{io_startPc_addr\[2:0\], 1\'h0\}\s*\^', rtl)
    assert mix, 'unsupported generated PHR/index cone'
    obs['observe_phrContribution'] = (4, '@subject.' + mix[1] + " ^ {subject.io_startPc_addr[2:0], 1'b0}")
    config['phr_contribution_note'] = 'actual generated hash XOR PC bits; no new isolation Mux'
    for bank in range(4):
        b = f'banks_{bank}.'
        p = f'observe_bank{bank}_'
        for key, path, width in (
            ('writeReq_valid', 'io_writeReq_valid', 1), ('writeReq_entry_valid', 'io_writeReq_bits_entry_valid', 1),
            ('writeReq_needResetCtr', 'io_writeReq_bits_needResetCtr', 1),
            ('writeResp', 'io_writeResp_valid', 1), ('needResetCtr', 'io_writeResp_bits_needResetCtr', 1),
            ('writeSetIdx', 'io_writeResp_bits_setIdx', 6), ('writeWayIdx', 'io_writeResp_bits_wayIdx', 2),
        ):
            obs[p + key] = (width, b + path)
        for slot in range(4):
            obs[p + f'dirty{slot}'] = (1, b + f'writeBuffer.dirty_0_{slot}')
            obs[p + f'shadow{slot}'] = (1, b + f'writeBuffer.shadowValid_0_{slot}')
        for row in range(64):
            obs[f'observe_ctr_b{bank}_s{row}'] = (8, '@{' + ','.join(
                f'subject.takenCounter_{bank}_{row}_{way}_value' for way in reversed(range(4))) + '}')
            obs[f'observe_replacer{bank}_state{row}'] = (3, f'replacers_{bank}.states.states_{row}')
            obs[f'observe_replacer{bank}_shadow{row}'] = (3, f'replacers_{bank}.state_vec_{row}')
    # ABTB-25/26: raw held SRAM entries and the actual S2 load expressions.
    # Observe generated expressions rather than adding a new verification Mux.
    bank_kind, = instance_modules('AheadBtb', r'banks_[0-3]')
    entry_fields = {name.removeprefix('io_readResp_entries_0_'): width
                    for direction, width, name in module_ports(bank_kind)
                    if direction == 'output' and name.startswith('io_readResp_entries_0_')}
    assert entry_fields and 'valid' in entry_fields
    declared = set(re.findall(r'^\s*(?:reg|wire)\s*(?:\[[^]\n]+\]\s*)?(\w+)\b', rtl, re.M))
    declared.update(name for _, _, name in module_ports('AheadBtb'))
    bindings = {}
    for way in range(4):
        for field, width in entry_fields.items():
            assignments = re.findall(rf'\bs2_entries_{way}_{field}\s*<=\s*([^;]+);', rtl)
            assert assignments, f'missing S2 load expression: way={way}, field={field}'
            expression = assignments[-1].strip()
            qualified = re.sub(r'\b[A-Za-z_]\w*\b',
                               lambda m: 'subject.' + m[0] if m[0] in declared else m[0], expression)
            alias = f'observe_s1Entry_{way}_{field}'
            obs[alias] = (width, '@' + qualified)
            bindings[alias] = expression
            for bank in range(4):
                obs[f'observe_bank{bank}_held_{way}_{field}'] = (width, f'banks_{bank}.io_readResp_entries_{way}_{field}')
    for bank in range(4):
        obs[f'observe_bank{bank}_readReq'] = (1, f'banks_{bank}.io_readReq_valid')
    config.update(entry_fields=entry_fields, s1_entry_load_bindings=bindings)
    config.update(scan_config=scan_config, instances=instances)
    return obs, config


def counter(sample, bank, row, way):
    return (sample[f'observe_ctr_b{bank}_s{row}'] >> (2 * way)) & 3


def counter_vector(sample):
    return {(b, s, w): counter(sample, b, s, w) for b in range(4) for s in range(64) for w in range(4)}


def no_effective_writes(sample):
    for bank in range(4):
        assert sample[f'observe_bank{bank}_buffer_writeValid'] == 0, 'effective write reached buffer during flush'
        if sample[f'observe_bank{bank}_writeReq_valid']:
            assert sample[f'observe_bank{bank}_writeReq_entry_bits'] == 0, 'training payload escaped flush'


def check_window(samples, cycles, t, end):
    assert cycles[t]['io_contextFlush'] == cycles[t]['io_bpuFlushing'] == 1
    assert end - t >= 66
    for tick in range(t, end):
        assert cycles[tick].get('io_bpuFlushing') == 1
        for phase, sample in enumerate(samples[tick]):
            no_effective_writes(sample)
            # T-before still carries the old prediction invalidated by redirect.
            if tick > t or phase == 1:
                assert not any(sample[f'io_prediction_{w}_valid'] for w in range(4)), 'stale public prediction'
                assert not any(sample[f'observe_bank{b}_{kind}{slot}'] for b in range(4)
                               for kind in ('dirty', 'shadow') for slot in range(4)), 'buffer state resurrected'
    return {'flush_cycle': t, 'window_cycles': end - t, 'effective_writes_blocked': True}


def check_counter_edges(samples, start, end, *, allow_training=False):
    """All 1024 counters: exact before->after update and writeResp address pairing."""
    pairs = []
    for tick in range(start, end):
        before, after = samples[tick]
        resets = {}
        for b in range(4):
            if before[f'observe_bank{b}_writeResp'] and before[f'observe_bank{b}_needResetCtr']:
                key = (b, before[f'observe_bank{b}_writeSetIdx'], before[f'observe_bank{b}_writeWayIdx'])
                assert before[f'observe_bank{b}_dequeue_valid'] == before[f'observe_bank{b}_dequeue_ready'] == 1
                resets[key] = 2
                pairs.append({'cycle': tick, 'bank': b, 'set': key[1], 'way': key[2],
                              'before': counter(before, *key), 'after': counter(after, *key)})
        for key, old in counter_vector(before).items():
            b, row, way = key
            expected = old
            if key in resets:
                expected = 2
            elif allow_training and before['observe_t1_fire'] and before['observe_t1_train_abtbMeta_bankMask'] & (1 << b) and row == before['observe_t1_train_abtbMeta_setIdx']:
                cond = before[f'observe_t1_condMask_{way}']
                taken = before['observe_t1_train_finalPrediction_taken']
                pos = before[f'observe_t1_train_abtbMeta_entries_{way}_position']
                final_pos = before['observe_t1_train_finalPrediction_cfiPosition']
                if cond and (not taken or pos < final_pos):
                    expected = max(0, old - 1)
                elif cond and taken and pos == final_pos:
                    expected = min(3, old + 1)
            assert counter(after, *key) == expected, f'counter edge mismatch cycle={tick} key={key}: {old}->{counter(after, *key)}, expected={expected}'
    return pairs


def check_scan_clear(samples, t, instances):
    """A repeat flush must write all rows again, including banks currently idle."""
    for instance in instances:
        p = instance['prefix']
        for offset in range(1, 65):
            before = samples[t + offset][0]
            assert before[p + 'RW0_en'] == before[p + 'RW0_wmode'] == 1
            assert before[p + 'RW0_addr'] == offset - 1 and before[p + 'RW0_wmask'] == 3
            assert before[p + 'RW0_wdata'] == 0
        assert samples[t + 64][1][p + 'rows'] == 0
        assert samples[t + 65][0][p + 'done'] == 1
    after = samples[t][1]
    for b in range(4):
        assert all(after[f'observe_replacer{b}_{kind}{s}'] == 0 for kind in ('state', 'shadow') for s in range(64))
        assert all(after[f'observe_bank{b}_{kind}{slot}'] == 0 for kind in ('dirty', 'shadow') for slot in range(4))


def snapshot_sources(directory, config):
    root = Path(__file__).resolve().parents[6]
    files = [Path(__file__), Path(__file__).parent / 'bpu_rtl_dut.py',
             Path(__file__).parent / 'bpu_abtb_payload.py', Path(__file__).parent / 'bpu_abtb_scan.py',
             Path(__file__).parent / 'bpu_abtb_multihit.py', Path(__file__).parent / 'bpu_abtb_touch.py',
             Path(__file__).parent / 'bpu_source_contracts.py', Path(__file__).parent / 'bpu_abtb_source_rules.py',
             Path(__file__).parent / 'bpu_predictor_flush_whitebox.py', Path(__file__).parent / 'bpu_flush_scenarios.py',
             Path(__file__).parent / 'bpu_signal_access.py',
             Path(__file__).parent.parent / 'tests/test_abtb_cold_lookup_contract.py',
             Path(__file__).parent.parent / 'tools/check_abtb_remaining_faults.py',
             Path(__file__).parent.parent / 'tests/test_abtb_functions.py',
             root / 'XiangShan-BPU/function-list/abtb.md',
             SOURCE_ROOT / 'src/main/scala/xiangshan/frontend/bpu/abtb/AheadBtb.scala']
    from .bpu_abtb_source_rules import design_inputs
    files += [Path(__file__).parent / "bpu_abtb_source_rules.py", *design_inputs()]
    hashes = {}
    for path in files:
        target = directory / 'source_snapshot' / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    rtl = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (BUILD_ROOT / 'rtl').glob('*.sv')}
    (directory / 'source_binding.json').write_text(json.dumps({'source_sha256': hashes, 'rtl_sha256': rtl,
                                                              'config': config}, indent=2) + '\n')


def check_case(point, variant, samples, cycles, meta, config, control=None):
    t, end = meta['t'], meta['end']
    result = check_window(samples, cycles, t, end)
    before, after = samples[t]
    if point in ('ABTB-25', 'ABTB-26'):
        fields = config['entry_fields']
        bank = meta['lookup_bank']
        # One actual old row suffices; no all-set/all-bank nonzero precondition.
        old = samples[t - 1][0]
        assert old['observe_s1_bankMask'] & (1 << bank), 'old row was not selected'
        assert any(old[f'observe_s2_hitMask_{w}'] for w in range(4)), 'hash-aligned seed was never read back'
        held = {f'observe_bank{bank}_held_{w}_{f}': before[f'observe_bank{bank}_held_{w}_{f}']
                for w in range(4) for f in fields}
        assert any(before[f'observe_bank{bank}_held_{w}_valid'] for w in range(4)), 'no valid old held SRAM row'
        if point == 'ABTB-25':
            assert before['observe_s1_bankMask'] & (1 << bank), 'T bank mask did not select the held row'
            for i in range(t, end):
                assert not cycles[i].get('io_overrideValid', 0)
                for phase, sample in enumerate(samples[i]):
                    assert all(sample[f'observe_bank{b}_readReq'] == 0 for b in range(4)), 'new SRAM read during hold window'
                    assert all(sample[f'observe_s1Entry_{w}_{f}'] == 0 for w in range(4) for f in fields), 'held entry escaped normal S1 gate'
                    if i > t or phase == 1:
                        assert all(sample[f'observe_s2_entries_{w}_{f}'] == 0 for w in range(4) for f in fields), 'old held entry reached S2'
            # Record the retained raw data, without requiring physical hold
            # registers to be reset or every held bit to remain unchanged.
            retained = [i for i in range(t, end)
                        if any(samples[i][0][f'observe_bank{bank}_held_{w}_valid'] for w in range(4))]
            assert retained, 'no old row remained while the S1 gate was active'
            assert any(samples[i][0]['observe_s1_fire'] for i in range(t + 2, end)), 'normal S2 load path was not exercised'
            result.update(raw_held_entry_at_T=held, held_valid_cycles=retained,
                          normal_S1_bundle_zero=True, no_new_SRAM_reads=True)
        else:
            assert cycles[t]['io_overrideValid'] == 1 and before['observe_s1_fire'] == 1, 'T override load condition missing'
            assert any(before[f'observe_s3_entries_{w}_valid'] for w in range(4)), 'no valid old S3 entry'
            assert all(before[f'observe_s1Entry_{w}_{f}'] == before[f'observe_s3_entries_{w}_{f}']
                       for w in range(4) for f in fields), 'T override did not select old S3'
            old_s3 = {f'observe_s3_entries_{w}_{f}': before[f'observe_s3_entries_{w}_{f}']
                      for w in range(4) for f in fields}
            for i in range(t, end):
                assert cycles[i]['io_overrideValid'] == 1, 'override not continued in window'
                for phase, sample in enumerate(samples[i]):
                    if i == t and phase == 0:
                        continue  # Old S3 is intentionally visible before T edge.
                    assert all(sample[f'observe_s{stage}_entries_{w}_{f}'] == 0
                               for stage in (2, 3) for w in range(4) for f in fields), 'override recovered stale S3/S2 data'
                    assert all(sample[f'observe_s1Entry_{w}_{f}'] == 0 for w in range(4) for f in fields), 'cleared S3 bypass was nonzero'
            assert any(samples[i][0]['observe_s1_fire'] for i in range(t + 2, end)), 'post-T override load path was not exercised'
            result.update(old_S3_entry_at_T=old_s3, actual_T_override_load=True,
                          T_clear_overrides_load=True, continued_override_cannot_restore=True)
    elif point == 'ABTB-39':
        reset_at, release = meta['reset_at'], meta['reset_release']
        assert t + 1 <= reset_at <= t + 64 and release == reset_at + 1
        assert cycles[reset_at].get('reset') == 1 and not cycles[release].get('reset', 0)
        pre_reset = samples[reset_at - 1][1]
        assert pre_reset['observe_phrIsolated'] == 1, 'sticky isolation was not set before reset'
        assert any(before[item['prefix'] + 'rows'] for item in config['instances']), 'table was never written before flush/reset'
        for kind in ('state', 'shadow'):
            assert any(before[f'observe_replacer{b}_{kind}{s}'] for b in range(4) for s in range(64)), 'no legal replacement-state history'
        for instance in config['instances']:
            p = instance['prefix']
            assert pre_reset[p + 'reset_state'] == 1 and pre_reset[p + 'done'] == 0, 'hardware reset did not interrupt active scan'
            assert 0 < pre_reset[p + 'reset_set'] < 63, 'old scan had not progressed'
            first = samples[release][0]
            assert first[p + 'reset_state'] == 1 and first[p + 'reset_set'] == 0, 'reset did not restart normal scan control'
            for i in range(release, release + 64):
                assert samples[i][0][p + 'done'] == 0, 'post-reset SRAM initialization completed early'
            assert samples[release + 63][0][p + 'reset_set'] == 63, 'post-reset last row not reached'
            assert samples[release + 63][1][p + 'rows'] == 0
            assert samples[release + 64][0][p + 'done'] == 1, 'post-reset SRAM initialization did not complete'
        assert samples[t + 65][0]['io_sramResetDone'] == 0, 'old transaction deadline was incorrectly reused'
        assert samples[release + 64][0]['io_sramResetDone'] == 1
        for i in range(reset_at, len(samples)):
            for sample in samples[i]:
                assert sample['observe_phrIsolated'] == 0, 'hardware reset did not clear sticky isolation'
                for b in range(4):
                    assert all(sample[f'observe_replacer{b}_{kind}{s}'] == 0 for kind in ('state', 'shadow') for s in range(64)), 'replacement state did not initialize'
                    assert all(sample[f'observe_bank{b}_{kind}{slot}'] == 0 for kind in ('dirty', 'shadow') for slot in range(4)), 'buffer did not initialize'
        result.update(hardware_reset_cycle=reset_at, reset_release_cycle=release,
                      new_init_done_cycle=release + 64, old_T65_deadline_cancelled=True,
                      scan_control_buffer_replacers_and_sticky_reset=True)
    elif point == 'ABTB-27':
        assert any(before[f'observe_s2_hitMask_{w}'] for w in range(4)), 'old hit not seeded before moving-window isolation'
        window = range(t + 3, end)
        assert all(samples[i][0][f'observe_s{s}_fire'] == 1 for i in window for s in (0, 1, 2)), 'window prediction did not really advance'
        pcs = [cycles[i]['io_startPc_addr'] for i in window]
        assert all(a != b for a, b in zip(pcs, pcs[1:])), 'PC did not continue changing'
        assert len({samples[i][0]['observe_s0_setIdx'] for i in window}) > 4, 'set index did not vary'
        assert len({samples[i][0]['observe_s0_bankMask'] for i in window}) > 1, 'bank selection did not vary'
        for i in window:
            for sample in samples[i]:
                assert all(sample[f'observe_s2_hitMask_{w}'] == 0 and sample[f'observe_s1_realEntries_{w}_valid'] == 0 for w in range(4)), 'raw hit/entry survived moving lookup'
                assert all(value == 0 for name, value in sample.items() if name.startswith('io_predCtrl_')), 'predCtrl survived moving lookup'
        result.update(continuous_fire_cycles=len(window), distinct_pcs=len(set(pcs)),
                      distinct_sets=len({samples[i][0]['observe_s0_setIdx'] for i in window}))
    elif point in ('ABTB-29', 'ABTB-31'):
        assert control is not None
        ctrl = control[t][0]
        assert all(samples[i][0]['observe_t0_fire'] == 1 for i in (t - 2, t - 1)), 'two accepted T0 transactions missing'
        assert before['observe_t1_fire_REG'] == before['observe_t2_fire_REG'] == 1, 'T1/T2 not both in flight at T'
        assert ctrl['observe_t1_fire'] == ctrl['observe_t2_fire'] == 1
        high, low = config['target_lower_bit_range']
        assert ((before['observe_t1_train_finalPrediction_target_addr'] >> low) & ((1 << (high - low + 1)) - 1)) != before['observe_t2_writeEntry_targetLowerBits'], 'training transactions not distinguishable'
        kind = 't2_needCorrectTarget' if variant == 'correct' else 't2_needWriteNewEntry'
        assert before['observe_' + kind] == 1, 'old T2 write type missing'
        assert before['observe_t2_bankMask'] != 0 and before['observe_t2_writeEntry_valid'] == 1
        assert before['observe_s2_valid'] == 1
        hits = [w for w in range(4) if before[f'observe_s2_hitMask_{w}']]
        assert len(hits) >= 2 and len({before[f'observe_s2_entries_{w}_position'] for w in hits}) == 1, 'real simultaneous S2 multi-hit missing'
        selected = [b for b in range(4) if before['observe_s2_bankMask'] & (1 << b)]
        for b in selected:
            assert ctrl[f'observe_bank{b}_writeReq_valid'] == ctrl[f'observe_bank{b}_writeReq_entry_valid'] == 1, 'control training write missing'
            assert before[f'observe_bank{b}_writeReq_valid'] == 1 and before[f'observe_bank{b}_writeReq_entry_bits'] == 0, 'independent multi-hit zero request missing'
        assert before['observe_t0_fire'] == before['observe_t1_fire'] == before['observe_t2_fire'] == 0
        assert after['observe_t1_fire_REG'] == after['observe_t2_fire_REG'] == 0
        assert samples[t + 1][0]['observe_t1_fire_REG'] == samples[t + 1][0]['observe_t2_fire_REG'] == 0
        check_counter_edges(samples, t, end)
        if point == 'ABTB-31':
            assert after['observe_t2_writeEntry_valid'] == 0
            assert all(samples[i][1]['observe_t2_writeEntry_valid'] == 1 for i in range(t + 2, end)), 'unconditional T2 resampling was not demonstrated'
            assert all(samples[i][phase]['observe_t2_fire'] == 0 for i in range(t, end + 6) for phase in (0, 1)), 'cleared T2 replayed'
            assert not any(samples[i][0][f'observe_bank{b}_writeResp'] for i in range(end, end + 6) for b in range(4)), 'old transaction replay after release'
        result.update(both_training_tokens_at_T=True, old_T2_kind=variant, independent_multi_hit_request=True,
                      unconditional_resample_checked=point == 'ABTB-31')
    elif point == 'ABTB-32':
        b, row, way = meta['counter_key']
        old = counter(before, b, row, way)
        assert old == 2 and before['observe_ctrRaw0'] == old, 'nonzero selected old counter not read'
        assert before['observe_t1_fire_REG'] == 1 and before['observe_t1_condMask_0'] == 1
        assert before['observe_t1_positionEqualMask_0'] == 1
        assert before['observe_t1_fire'] == 0
        assert control[t][0]['observe_t1_fire'] == 1
        expected = old + (1 if variant == 'increase' else -1)
        assert counter(control[t][1], b, row, way) == expected, 'normal training control did not change counter'
        assert all(before[f'observe_ctrReadBit{w}'] == 0 for w in range(4)), 'old counter read was not isolated'
        assert control[t][0]['observe_ctrReadBit0'] == 1
        for i in range(t + 2, end):
            for sample in samples[i]:
                assert sample['observe_ctrRaw0'] == old
                assert all(sample[f'observe_ctrReadBit{w}'] == 0 for w in range(4))
        assert not check_counter_edges(samples, t, end), 'unexpected counter reset in isolation scenario'
        result.update(counter_key=meta['counter_key'], retained_value=old, normal_control_value=expected,
                      counter_read_scope='physical raw 2-bit value and actual gated MSB cone; full Chisel Vec source-checked')
    elif point == 'ABTB-33':
        pairs = check_counter_edges(samples, t, end)
        assert len(pairs) == 1 and pairs[0]['cycle'] == t, 'needResetCtr dequeue must occur exactly on T'
        assert pairs[0]['before'] != 2 and pairs[0]['after'] == 2
        pair = pairs[0]
        instance = next(item for item in config['instances'] if item['bank'] == pair['bank'] and item['array'] == pair['way'] // 2)
        p = instance['prefix']
        assert any(before[f"observe_bank{pair['bank']}_dirty{s}"] for s in range(4))
        assert before[p + 'RW0_en'] == before[p + 'RW0_wmode'] == 1
        assert before[p + 'RW0_addr'] == pair['set'] and before[p + 'RW0_wmask'] & (1 << (pair['way'] % 2))
        assert before[p + 'RW0_wdata'] != 0, 'old data never wrote SRAM on T'
        assert sum(value != 0 for value in counter_vector(after).values()) > 0, 'counter array wrongly assumed cleared'
        check_scan_clear(samples, t, config['instances'])
        result.update(counter_reset_pairs=pairs, counter_array_preserved=True)
    elif point in ('ABTB-34', 'ABTB-35'):
        assert before['observe_phrIsolated'] == 0, 'not the first flush'
        assert cycles[t]['io_normalPathHist_hist_2_foldedHist'] & 15
        assert before['observe_phrContribution'] == 0, 'PHR not isolated combinationally on first T'
        assert control[t][0]['observe_phrIsolated'] == 0 and control[t][0]['observe_phrContribution'] != 0
        zero = meta['pc_only_index']
        assert [before['observe_s0_setIdx'], before['observe_s0_bankMask']] == zero
        assert [control[t][0]['observe_s0_setIdx'], control[t][0]['observe_s0_bankMask']] != zero
        assert after['observe_phrIsolated'] == 1
        reset_at = meta.get('reset_at', len(cycles))
        for i in range(t + 1, reset_at):
            for sample in samples[i]:
                assert sample['observe_phrIsolated'] == 1 and sample['observe_phrContribution'] == 0, 'sticky cleared before hardware reset'
                if cycles[i].get('io_startPc_addr') == cycles[t]['io_startPc_addr']:
                    assert [sample['observe_s0_setIdx'], sample['observe_s0_bankMask']] == zero
        if point == 'ABTB-35':
            assert cycles[reset_at]['reset'] == 1
            # Production phrIsolated uses asynchronous hardware reset.
            assert samples[reset_at - 1][1]['observe_phrIsolated'] == 1
            assert samples[reset_at][0]['observe_phrIsolated'] == samples[reset_at][1]['observe_phrIsolated'] == 0
            second = meta['second_t']
            assert cycles[second]['io_contextFlush'] == 1 and cycles[second - 1].get('io_bpuFlushing', 0) == 0
            check_window(samples, cycles, second, second + 73)
            last = meta['restored_phr_at']
            assert samples[last][0]['observe_phrIsolated'] == 0 and samples[last][0]['observe_phrContribution'] != 0
            assert any(not cycles[i].get('io_enable', 0) for i in range(end, second))
        result.update(first_T_combinational_isolation=True, hardware_reset_cycle=meta.get('reset_at'),
                      sticky_lifecycle_checked=point == 'ABTB-35')
    elif point == 'ABTB-37':
        accepted = meta['new_train_at']
        assert all(samples[i][0][f'observe_t{s}_fire'] == 0 for i in range(t, end) for s in range(3))
        assert accepted >= end + 6
        assert all(samples[accepted + offset][0][f'observe_t{stage}_fire'] == int(stage == offset)
                   for offset in range(3) for stage in range(3)), 'T0/T1/T2 latency changed'
        assert not any(samples[i][0][f'observe_bank{b}_writeResp'] or samples[i][0][f'observe_bank{b}_buffer_writeValid']
                       for i in range(end, accepted + 2) for b in range(4)), 'withdrawn request replayed before legal new T2'
        pairs = check_counter_edges(samples, end, len(samples), allow_training=True)
        assert len(pairs) == 4 and {p['bank'] for p in pairs} == set(range(4))
        for p in pairs:
            assert p['cycle'] == accepted + 3 and p['set'] == meta['new_row'], 'SRAM/Counter write not on expected dequeue edge'
            assert p['before'] != 2 and p['after'] == 2, 'WeakPositive initialized late or not paired per bank'
            bank, way = p['bank'], p['way']
            sample = samples[p['cycle']][0]
            instance = next(item for item in config['instances'] if item['bank'] == bank and item['array'] == way // 2)
            prefix = instance['prefix']
            assert sample[prefix + 'RW0_en'] == sample[prefix + 'RW0_wmode'] == 1
            assert sample[prefix + 'RW0_addr'] == p['set'] and sample[prefix + 'RW0_wmask'] & (1 << (way % 2))
            assert sample[prefix + 'RW0_wdata'] != 0
        result.update(counter_reset_pairs=pairs, new_training_cycle=accepted, exact_latency=True)
    elif point in ('ABTB-36', 'ABTB-38'):
        assert meta['old_hit_cycle'] < t
        assert any(samples[meta['old_hit_cycle']][0][f'io_prediction_{w}_valid'] for w in range(4)), 'old same-PC hit not established'
        windows = [(end, meta.get('cold_end', len(samples)))]
        if point == 'ABTB-38':
            second = meta['second_t']
            check_window(samples, cycles, second, second + 73)
            check_scan_clear(samples, second, config['instances'])
            check_scan_clear(samples, t, config['instances'])
            pre = samples[second][0]
            assert pre['observe_phrIsolated'] == 1
            assert meta['same_train_reused'] and cycles[meta['retrain_at']] == cycles[meta['old_train_at']]
            assert any(pre[item['prefix'] + 'rows'] for item in config['instances']), 'new same-address entry not installed'
            assert any(pre[f'observe_bank{b}_dirty{s}'] for b in range(4) for s in range(4)), 'second flush buffer prestate empty'
            for kind in ('state', 'shadow'):
                assert any(pre[f'observe_replacer{b}_{kind}{s}'] for b in range(4) for s in range(64)), 'second flush PLRU prestate empty'
            assert any(samples[meta['new_hit_cycle']][0][f'io_prediction_{w}_valid'] for w in range(4)), 'same-address retrain never hit'
            fields = ('valid', 'tag', 'position', 'targetLowerBits', 'attribute_branchType', 'attribute_rasAction')
            old = [samples[meta['old_hit_cycle']][0][f'observe_s2_entries_0_{field}'] for field in fields]
            new = [samples[meta['new_hit_cycle']][0][f'observe_s2_entries_0_{field}'] for field in fields]
            assert old == new and old[0] == 1, 'retraining did not restore identical entry contents'
            windows.append((second + 73, len(samples)))
        responses = []
        for lo, hi in windows:
            found = []
            for i in range(lo, hi):
                pre, post = samples[i]
                assert all(pre[f'observe_t{s}_fire'] == 0 for s in range(3)), 'training overlaps isolated lookup'
                assert not any(pre[f'observe_bank{b}_writeResp'] or pre[f'observe_bank{b}_buffer_writeValid'] for b in range(4))
                if pre['observe_s2_fire'] and pre['observe_s2_startPc_addr'] == meta['lookup_pc']:
                    found.append(i)
                    assert pre['io_meta_valid'] == 1, 'cold response not valid/aligned'
                    assert not any(pre[f'observe_s2_hitMask_{w}'] or pre[f'io_prediction_{w}_valid'] or pre[f'observe_s3_entries_{w}_valid'] for w in range(4)), 'stale aligned cold response'
            assert len(found) >= 2, 'missing actual aligned cold responses before retrain'
            responses.append(found)
        result.update(aligned_cold_response_cycles=responses, cold_training_events=0,
                      repeated_full_scan=point == 'ABTB-38')
    else:
        raise ValueError(point)
    return dict(result, status='PASS', point=point, variant=variant)
