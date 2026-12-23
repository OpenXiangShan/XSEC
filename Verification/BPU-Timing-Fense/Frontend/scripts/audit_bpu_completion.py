#!/usr/bin/env python3
"""Replay retained participant-boundary samples, independently of test counters."""
from __future__ import annotations
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys

FRONTEND = Path(__file__).resolve().parents[1]
if str(FRONTEND) not in sys.path:
    sys.path.insert(0, str(FRONTEND))

NAMES = ('ubtb', 'abtb', 'utage', 'uras', 'mbtb', 'tage', 'sc', 'ittage', 'ras', 'phr', 'commonHR')
OPTIONAL = (1, 2, 5, 6, 7, 8, 9)
CASES = {'matrix': 'test_bpu_real_completion_boolean_matrix',
         'timing': 'test_bpu_real_completion_exit_timing',
         'native': 'test_bpu_completion_probe_native_bypass'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    from env.module_run_evidence import digest
    return digest(Path(path))


def samples(path):
    with gzip.open(path, 'rt') as stream:
        header = json.loads(next(stream))
        require(header['schema'] == 'bpu-module-samples/v2', 'unexpected sample schema')
        names = header['outputs']
        for line in stream:
            cycle, before, after = json.loads(line)
            yield cycle, dict(zip(names, before, strict=True)), dict(zip(names, after, strict=True))


def audit(run):
    result = {'status': 'FAIL', 'scope': 'HasBpuFlush=true, current default Bpu, participant completion boundary',
              'errors': [], 'cases': {}, 'limits': ['Injected completion values validate aggregation consumers; native producer completion is checked separately.',
              'BPU-16..21 are verification monitor obligations; this audit is not all-RTL code coverage.']}
    masks = {0x19 | sum(((v >> i) & 1) << b for i, b in enumerate(OPTIONAL)) for v in range(128)}
    found = {kind: [] for kind in CASES}
    for path in sorted((run / 'proof/simulations').glob('*.json')):
        record = json.loads(path.read_text())
        for kind, name in CASES.items():
            if record.get('testcase', '').split('::')[-1] == name:
                found[kind].append((path, record))
    for kind in CASES:
        try:
            require(len(found[kind]) == 1, f'{kind}: expected one completed real simulation, got {len(found[kind])}')
            ledger, record = found[kind][0]
            require(record['status'] == 'PASS', f'{kind}: incomplete simulation')
            for ref in [record['build'], record['interface'], *record['files'].values()]:
                p = Path(ref['path']).resolve()
                require(p.is_relative_to(run), f'proof outside run: {p}')
                require(sha(p) == ref['sha256'], f'evidence hash mismatch: {p}')
            identity = json.loads(Path(record['build']['path']).read_text())
            manifest = identity['build_manifest']
            require(manifest['parameters']['HasBpuFlush'] is True, 'completion build disabled')
            require(manifest['evidence_scope'] == 'bpu_participant_completion_boundary', 'wrong boundary build')
            derivation = manifest['derivation']
            rtl = Path(identity['rtl_root'])
            parent = Path(derivation['parent_build']) / 'rtl'
            from env.bpu_completion_probe import instrument_completion
            expected, _ = instrument_completion((parent / 'Bpu.sv').read_text())
            require(expected == (rtl / 'Bpu.sv').read_text(), 'undeclared changes in derived Bpu')
            require(derivation['production_sources_modified'] is False, 'production source modified')
            require(set(identity['rtl_sha256']) == set(derivation['parent_rtl_sha256']), 'derived RTL inventory differs')
            for filename, digest in derivation['parent_rtl_sha256'].items():
                require(sha(parent / filename) == digest, f'production RTL changed: {filename}')
                require(sha(rtl / filename) == identity['rtl_sha256'][filename], f'derived RTL changed: {filename}')
                if filename != 'Bpu.sv':
                    require(identity['rtl_sha256'][filename] == digest, f'non-Bpu RTL modified: {filename}')
            stimulus = Path(record['files']['stimulus']['path'])
            sample = Path(record['files']['samples']['path'])
            seen = {mask: bytearray(2048) for mask in masks}
            blockers, ignored, native_lows, native_highs = set(), set(), set(), set()
            state, expected_mask, trigger = 0, 0, None
            checked = rows = releases = 0
            with stimulus.open() as inputs:
                for row, (cycle, before, after) in zip(inputs, samples(sample), strict=True):
                    event = json.loads(row)
                    require(event['cycle'] == cycle, 'stimulus/sample cycle mismatch')
                    pins = event['inputs']
                    enabled = bool(pins.get('probe_completion_enable'))
                    done = pins.get('probe_completion_done', 0)
                    for edge in (before, after):
                        mask = edge['observe_mask']
                        contributions = []
                        for i, name in enumerate(NAMES):
                            actual = edge[f'observe_done_{name}']
                            require(actual == ((done >> i) & 1) if enabled else actual == edge[f'observe_native_{name}'], f'{kind}:{cycle}: producer boundary mismatch {name}')
                            selected = i >= 9 or bool(mask & (1 << (i + 1)))
                            contributions.append(not selected or bool(actual))
                            for suffix, global_key in (('context', 'observe_context'), ('window', 'observe_window')):
                                require(edge[f'observe_{suffix}_{name}'] == int(selected) * edge[global_key], f'{kind}:{cycle}: dispatch mismatch {name}')
                            if not enabled:
                                if not actual:
                                    native_lows.add(name)
                                elif name in native_lows:
                                    native_highs.add(name)
                        require(edge['observe_aggregate'] == int(all(contributions)), f'{kind}:{cycle}: incorrect completion reduction')
                    if pins.get('reset'):
                        state, expected_mask, trigger = 0, 0, None
                        require(after['observe_state'] == after['observe_mask'] == 0, 'reset state/mask')
                        rows += 1
                        continue
                    require(before['observe_state'] == state and before['observe_mask'] == expected_mask, f'{kind}:{cycle}: state/mask changed unexpectedly')
                    nxt = state
                    context = int(state == 1 and bool(pins.get('io_fromFtq_redirect_valid')))
                    require(before['observe_context'] == context and before['observe_window'] == int(bool(context) or state == 2), f'{kind}:{cycle}: invalid window outputs')
                    if state == 0 and pins.get('io_flush') and pins.get('io_ctrl_bpuFlushEn'):
                        nxt = 1
                        expected_mask = 0x19 | sum(int(pins.get('io_ctrl_' + name + 'FlushEnable', 0)) << bit for bit, name in ((1,'ubtb'),(2,'abtb'),(5,'mbtb'),(6,'tage'),(7,'sc'),(8,'ittage'),(9,'ras')))
                    elif context:
                        nxt, trigger = 2, cycle
                    elif state == 2:
                        require(trigger is not None, 'missing transaction trigger')
                        elapsed = cycle - trigger
                        if elapsed >= 256 and before['observe_aggregate']:
                            nxt = 3
                            releases += 1
                            if expected_mask == 0x19 and enabled:
                                ignored.add(2047 ^ done)
                        elif elapsed >= 256 and enabled and expected_mask == 0x3ff:
                            low = 2047 ^ done
                            if low and low & (low - 1) == 0:
                                blockers.add(NAMES[low.bit_length()-1])
                    elif state == 3:
                        nxt = 0
                    require(after['observe_state'] == nxt and after['observe_mask'] == expected_mask, f'{kind}:{cycle}: exit timing or mask mismatch')
                    if kind == 'matrix' and state == 1 and nxt == 1:
                        require(enabled and expected_mask in masks, 'matrix has no effective boundary stimulus')
                        require(seen[expected_mask][done] == 0, 'duplicate matrix input')
                        seen[expected_mask][done] = 1
                        checked += 1
                    state = nxt
                    rows += 1
            if kind == 'matrix':
                require(checked == 262144 and all(all(bits) for bits in seen.values()), 'missing completion truth-table combinations')
            if kind == 'timing':
                require(blockers == set(NAMES), f'missing independent blockers: {set(NAMES)-blockers}')
                expected_ignored = {1 << (b-1) for b in OPTIONAL}
                expected_ignored.add(sum(expected_ignored))
                require(expected_ignored <= ignored, f'missing masked-off low cases: {expected_ignored-ignored}')
                require(releases >= 20, 'missing completion timing transactions')
            if kind == 'native':
                require(native_highs == set(NAMES) and releases >= 1, 'missing native completion handshakes/release')
            result['cases'][kind] = {'status': 'PASS', 'sample_cycles': rows,
                'matrix_combinations': checked, 'independent_blockers': sorted(blockers),
                'masked_off_low_cases': sorted(ignored), 'native_handshakes': sorted(native_highs),
                'release_edges': releases,
                'ledger': str(ledger), 'samples': str(sample), 'samples_sha256': sha(sample),
                'stimulus': str(stimulus), 'stimulus_sha256': sha(stimulus)}
        except (OSError, ValueError, KeyError, AssertionError, StopIteration) as error:
            result['errors'].append(f'{kind}: {error}')
    if not result['errors'] and len(result['cases']) == len(CASES):
        result['status'] = 'PASS'
    return result


if __name__ == '__main__':
    root = Path(sys.argv[1]).resolve()
    report = audit(root)
    (root / 'bpu_completion_audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report['status'] == 'PASS' else 2)
