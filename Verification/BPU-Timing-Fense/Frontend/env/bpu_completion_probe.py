"""Bpu completion aggregation at real participant output boundaries.

A run-local Bpu.sv copy adds muxes only at resetDone producer outputs. The
production aggregate expression, controller, mask encoding and dispatch are
unchanged. Real participant completion is validated separately by Frontend.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, ModuleDut
from .bpu_controller_reference import DEFAULT_MIN_WINDOW

PARTICIPANTS = ('ubtb', 'abtb', 'utage', 'uras', 'mbtb', 'tage', 'sc', 'ittage', 'ras', 'phr', 'commonHR')
OPTIONAL_BITS = (1, 2, 5, 6, 7, 8, 9)
ALL_DONE = (1 << len(PARTICIPANTS)) - 1


def legal_masks():
    return tuple(0x19 | sum(((choice >> i) & 1) << bit
                            for i, bit in enumerate(OPTIONAL_BITS))
                 for choice in range(128))


def controls(mask):
    return {'io_ctrl_bpuFlushEn': 1, **{
        'io_ctrl_' + name + 'FlushEnable': (mask >> bit) & 1
        for bit, name in ((1, 'ubtb'), (2, 'abtb'), (5, 'mbtb'),
                          (6, 'tage'), (7, 'sc'), (8, 'ittage'), (9, 'ras'))}}


def selected_done_bits(mask):
    return (mask >> 1) | (3 << 9)


def expected_done(mask, done):
    required = selected_done_bits(mask)
    return int((done & required) == required)


def instrument_completion(text):
    """Fail closed unless each of the eleven producer outputs is unique."""
    original = text
    replacements = []
    for index, name in enumerate(PARTICIPANTS):
        signal = f'_{name}_io_resetDone'
        declaration = re.compile(r'^(\s*wire\s+)(' + re.escape(signal) + r');', re.M)
        found = list(declaration.finditer(text))
        assert len(found) == 1, (name, 'completion wire declarations', len(found))
        old = found[0].group(0)
        new = (f'{found[0][1]}{signal}_native;\n'
               f'{found[0][1]}{signal} = probe_completion_enable ? '
               f'probe_completion_done[{index}] : {signal}_native;')
        text = text.replace(old, new, 1)
        replacements.append((old, new))
        driver = re.compile(r'(\.io_resetDone\s*\(\s*)' + re.escape(signal) + r'(\s*\))')
        found = list(driver.finditer(text))
        assert len(found) == 1, (name, 'completion producer drivers', len(found))
        old = found[0].group(0)
        new = found[0][1] + signal + '_native' + found[0][2]
        text = text.replace(old, new, 1)
        replacements.append((old, new))
    header = re.search(r'\bmodule Bpu\(\s*', text)
    assert header is not None
    old = header.group(0)
    new = old + 'input probe_completion_enable,\ninput [10:0] probe_completion_done,\n'
    text = text.replace(old, new, 1)
    replacements.append((old, new))
    restored = text
    for old, new in reversed(replacements):
        assert restored.count(new) == 1, ('non-unique reverse transform', new)
        restored = restored.replace(new, old, 1)
    assert restored == original, 'completion probes changed RTL outside declared boundaries'
    original_fc = re.search(r'  BpuFlushCtrl fc \([\s\S]*?\n  \);', original)
    derived_fc = re.search(r'  BpuFlushCtrl fc \([\s\S]*?\n  \);', text)
    assert original_fc and derived_fc and original_fc[0] == derived_fc[0], 'controller/aggregate changed'
    return text, original_fc[0]


class CompletionDut(ModuleDut):
    def _build(self, ports, observations):
        # Thousands of unrelated prediction outputs need not be streamed for
        # each Boolean combination; all physical DUT ports remain connected.
        self.outputs = {name: width for name, width in self.outputs.items()
                        if name in observations}
        super()._build(ports, observations)


def make_completion_dut(directory):
    directory = Path(directory)
    rtl = directory / 'build/rtl'
    rtl.mkdir(parents=True)
    original = BUILD_ROOT / 'rtl/Bpu.sv'
    production = original.read_text()
    transformed, fc = instrument_completion(production)
    (rtl / 'Bpu.sv').write_text(transformed)
    parents = {}
    for path in sorted((BUILD_ROOT / 'rtl').glob('*.sv')):
        parents[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        if path.name != 'Bpu.sv':
            (rtl / path.name).symlink_to(path.resolve())
    binding = {'method': 'participant-output completion boundary muxes',
               'parent_build': str(BUILD_ROOT), 'source_root': str(SOURCE_ROOT),
               'production_sources_modified': False,
               'participants': list(PARTICIPANTS),
               'parent_rtl_sha256': parents,
               'original_bpu_sha256': parents['Bpu.sv'],
               'instrumented_bpu_sha256': hashlib.sha256(transformed.encode()).hexdigest(),
               'unchanged_controller_instance_sha256': hashlib.sha256(fc.encode()).hexdigest(),
               'reversible_transform_verified': True,
               'limit': 'injected completion tests validate aggregation consumers; native producer completion remains a separate integration obligation'}
    (directory / 'instrumentation.json').write_text(json.dumps(binding, indent=2) + '\n')
    (rtl.parent / 'bpu_function_build.json').write_text(json.dumps({
        'source_root': str(SOURCE_ROOT), 'parent_build': str(BUILD_ROOT),
        'parameters': {'HasBpuFlush': True},
        'evidence_scope': 'bpu_participant_completion_boundary',
        'derivation': binding}, indent=2) + '\n')
    observations = {
        'observe_state': (2, 'fc.flushState'),
        'observe_mask': (10, '_fc_io_activeFlushMask'),
        'observe_aggregate': (1, 'fc.io_resetDone'),
        'observe_context': (1, '_fc_io_contextFlush'),
        'observe_window': (1, '_fc_io_bpuFlushing'),
        'observe_count': (8, 'fc.windowCnt'),
    }
    for name in PARTICIPANTS:
        observations[f'observe_done_{name}'] = (1, f'_{name}_io_resetDone')
        observations[f'observe_native_{name}'] = (1, f'_{name}_io_resetDone_native')
        observations[f'observe_context_{name}'] = (1, f'{name}.io_contextFlush')
        observations[f'observe_window_{name}'] = (1, f'{name}.io_bpuFlushing')
    return CompletionDut('Bpu', directory, observations, build_root=rtl.parent)


def _check_sample(sample, mask, done, enabled=True):
    assert sample['observe_mask'] == mask, (sample, mask)
    observed = sum(sample[f'observe_done_{name}'] << i for i, name in enumerate(PARTICIPANTS))
    if enabled:
        assert observed == done, ('completion probe not effective', hex(observed), hex(done))
    else:
        assert all(sample[f'observe_done_{name}'] == sample[f'observe_native_{name}']
                   for name in PARTICIPANTS), 'native bypass mismatch'
    assert sample['observe_aggregate'] == expected_done(mask, observed), ('aggregate', mask, observed, sample)
    for index, name in enumerate(PARTICIPANTS):
        selected = index >= 9 or bool(mask & (1 << (index + 1)))
        assert sample[f'observe_context_{name}'] == sample['observe_context'] * int(selected), (name, 'context dispatch')
        assert sample[f'observe_window_{name}'] == sample['observe_window'] * int(selected), (name, 'window dispatch')


def _arm(session, mask, done, *, enabled=True):
    base = controls(mask) | {'probe_completion_enable': int(enabled), 'probe_completion_done': done}
    session.step(base | {'reset': 1})
    for _ in range(3):
        session.step(base)
    before, after = session.step(base | {'io_flush': 1})
    assert before['observe_state'] == 0 and after['observe_state'] == 1
    _check_sample(after, mask, done, enabled)
    return base


def run_completion_matrix(dut):
    checked = positives = 0
    with dut.session() as session:
        for mask in legal_masks():
            base = _arm(session, mask, ALL_DONE)
            for done in range(ALL_DONE + 1):
                before, after = session.step(base | {'probe_completion_done': done})
                for sample in (before, after):
                    _check_sample(sample, mask, done)
                    assert sample['observe_state'] == 1
                    assert sample['observe_context'] == sample['observe_window'] == 0
                checked += 1
                positives += expected_done(mask, done)
    assert checked == 128 * 2048
    return {'status': 'PASS', 'kind': 'completion_boolean_matrix',
            'masks': list(legal_masks()), 'combinations_per_mask': 2048,
            'combinations_checked': checked, 'aggregate_high_combinations': positives,
            'participants': list(PARTICIPANTS),
            'scope': 'all completion input values at each legal mask; real Bpu aggregate and controller, injected participant output boundary'}


def _trigger(session, base, mask, done):
    before, after = session.step(base | {'io_fromFtq_redirect_valid': 1})
    _check_sample(before, mask, done)
    _check_sample(after, mask, done)
    assert before['observe_state'] == 1 and before['observe_context'] == before['observe_window'] == 1
    assert after['observe_state'] == 2 and after['observe_context'] == 0


def run_completion_timing(dut):
    held = []
    ignored = []
    with dut.session() as session:
        for index, name in enumerate(PARTICIPANTS):
            mask, done = 0x3ff, ALL_DONE ^ (1 << index)
            base = _arm(session, mask, done)
            _trigger(session, base, mask, done)
            for _ in range(DEFAULT_MIN_WINDOW + 8):
                before, after = session.step(base)
                for sample in (before, after):
                    _check_sample(sample, mask, done)
                    assert sample['observe_state'] == 2 and sample['observe_window'] == 1
                    assert sample['observe_aggregate'] == 0
            assert after['observe_count'] == DEFAULT_MIN_WINDOW - 1
            before, after = session.step(base | {'probe_completion_done': ALL_DONE})
            _check_sample(before, mask, ALL_DONE)
            _check_sample(after, mask, ALL_DONE)
            assert before['observe_state'] == 2 and before['observe_window'] == 1
            assert after['observe_state'] == 3 and after['observe_window'] == 0
            before, after = session.step(base | {'probe_completion_done': ALL_DONE})
            assert before['observe_state'] == 3 and after['observe_state'] == 0
            held.append(name)
        # Each optional producer individually low, then all optional producers
        # low together: none may postpone release for the fixed-only mask.
        excluded = [1 << (bit - 1) for bit in OPTIONAL_BITS]
        excluded.append(sum(excluded))
        for blocked in excluded:
            mask, done = 0x19, ALL_DONE ^ blocked
            base = _arm(session, mask, done)
            _trigger(session, base, mask, done)
            for cycle in range(1, DEFAULT_MIN_WINDOW + 1):
                before, after = session.step(base)
                _check_sample(before, mask, done)
                _check_sample(after, mask, done)
                assert before['observe_state'] == 2 and before['observe_window'] == 1
                assert before['observe_aggregate'] == 1
                assert after['observe_state'] == (3 if cycle == DEFAULT_MIN_WINDOW else 2)
            assert after['observe_window'] == 0
            ignored.append(blocked)
        # A participant's completion cannot be latched independently: rotate
        # the sole unfinished participant after window expiry, never all done.
        base = _arm(session, 0x3ff, ALL_DONE ^ 1)
        _trigger(session, base, 0x3ff, ALL_DONE ^ 1)
        for _ in range(DEFAULT_MIN_WINDOW + 2):
            before, after = session.step(base)
            assert after['observe_state'] == 2
        for index in range(1, len(PARTICIPANTS)):
            done = ALL_DONE ^ (1 << index)
            before, after = session.step(base | {'probe_completion_done': done})
            _check_sample(before, 0x3ff, done)
            _check_sample(after, 0x3ff, done)
            assert before['observe_state'] == after['observe_state'] == 2
        before, after = session.step(base | {'probe_completion_done': ALL_DONE})
        assert before['observe_state'] == 2 and after['observe_state'] == 3
    return {'status': 'PASS', 'kind': 'completion_exit_timing',
            'independent_blockers_after_window': held,
            'unselected_low_cases': ignored, 'minimum_window': DEFAULT_MIN_WINDOW,
            'no_individual_done_latch': True,
            'scope': 'all eleven done inputs block independently after the window; seven excluded inputs do not block individually or together'}


def run_completion_native_bypass(dut):
    with dut.session() as session:
        mask = 0x3ff
        base = _arm(session, mask, 0, enabled=False)
        before, after = session.step(base | {'io_fromFtq_redirect_valid': 1})
        _check_sample(before, mask, 0, False)
        _check_sample(after, mask, 0, False)
        lows = {name for name in PARTICIPANTS if not before[f'observe_native_{name}']}
        highs = {name for name in lows if after[f'observe_native_{name}']}
        released = False
        for _ in range(2048):
            before, after = session.step(base)
            for sample in (before, after):
                _check_sample(sample, mask, 0, False)
                for name in PARTICIPANTS:
                    if not sample[f'observe_native_{name}']:
                        lows.add(name)
                    elif name in lows:
                        highs.add(name)
            if after['observe_state'] == 3:
                released = True
                break
        assert released and lows == highs == set(PARTICIPANTS), (released, lows, highs)
    return {'status': 'PASS', 'kind': 'native_completion_bypass',
            'native_handshakes': sorted(highs), 'probe_enabled': False,
            'scope': 'private-copy probe bypass smoke; original Frontend remains independent native integration evidence'}
