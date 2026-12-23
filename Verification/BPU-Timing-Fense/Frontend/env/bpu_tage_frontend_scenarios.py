"""Full Frontend proof: real training, cold lookup, recovery and mask isolation."""
from __future__ import annotations
import json
import os
import time
import math
from pathlib import Path

from .bpu_tage_build_receipt import sha256
from .bpu_tage_config_scenarios import rtl_hashes
from .bpu_tage_observations import TageTopology, ObservabilityBlocked
from .bpu_tage_proof import PreconditionBlocked


def validate_observation_build(root, module, topology):
    """Use the existing picker build record without requiring a new receipt."""
    from .bpu_rtl_dut import SOURCE_ROOT, SOURCE_ROOT_PROVENANCE
    manifest = root / 'bpu_function_build.json'
    if not manifest.is_file():
        raise PreconditionBlocked('Frontend build provenance unavailable: ' + str(manifest))
    data = json.loads(manifest.read_text())
    rtl_root = Path(data['rtl_root']).resolve()
    config = Path(data['observation_config'])
    log = Path(data['build_log'])
    library = module.parent / 'libUTFrontend.so'
    checks = {
        'source_root_matches': Path(data['source_root']).resolve() == SOURCE_ROOT.resolve(),
        'source_commit_matches': data['source_commit'] == SOURCE_ROOT_PROVENANCE['source_head'],
        'runtime_library_matches': data['dut_library_sha256'] == sha256(library),
        'observation_config_matches': config.is_file() and data['observation_config_sha256'] == sha256(config),
        'recorded_rtl_is_loaded_rtl': rtl_root == (root / 'rtl').resolve(),
        'runtime_rtl_matches_selected_build': rtl_hashes(root, 'FrontendTop') == rtl_hashes(topology.build_root, 'FrontendTop'),
        'picker_build_success_recorded': log.is_file() and 'All complete' in log.read_text(),
        'signal_inventory_available': (module.parent / 'signals.json').is_file(),
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise PreconditionBlocked('Frontend observation build provenance mismatch: ' + ', '.join(failed))
    return {'manifest': str(manifest), 'checks': checks, 'build_id': topology.build_id,
            'library_sha256': sha256(library),
            'signals_sha256': sha256(module.parent / 'signals.json'),
            'rtl_hashes': rtl_hashes(root, 'FrontendTop')}


def bind_frontend(env, proof, directory):
    topology = TageTopology()
    proof.bind(topology, directory)
    if getattr(env.dut, '_is_fake_frontend_dut', False):
        raise ObservabilityBlocked('compiled Frontend is required')
    module = Path(getattr(env.dut, '_frontend_module_path', '')).resolve()
    if not module.is_file():
        raise ObservabilityBlocked('compiled Frontend module path is unavailable')
    root = module.parents[2]
    receipt_path = Path(os.getenv('TB_TAGE_FRONTEND_BUILD_RECEIPT', str(root / 'tage_frontend_build_receipt.json')))
    if not receipt_path.is_file():
        if os.getenv('TB_TAGE_FRONTEND_BUILD_RECEIPT'):
            raise PreconditionBlocked('explicit Frontend build receipt is missing: ' + str(receipt_path))
        provenance = validate_observation_build(root, module, topology)
        evidence_path = directory / 'frontend_build_provenance.json'
        evidence_path.write_text(json.dumps(provenance, indent=2) + '\n')
        proof.artifacts['frontend_build_provenance'] = str(evidence_path)
        return topology
    receipt = json.loads(receipt_path.read_text())
    if (receipt.get('build_id') != topology.build_id or receipt.get('returncode') != 0
            or receipt.get('rtl_hashes') != rtl_hashes(topology.build_root, 'FrontendTop')
            or receipt.get('rtl_hashes') != rtl_hashes(root, 'FrontendTop')
            or receipt.get('library_sha256') != sha256(module.parent / 'libUTFrontend.so')
            or receipt.get('signals_sha256') != sha256(module.parent / 'signals.json')):
        raise PreconditionBlocked('Frontend compiled receipt, runtime library and selected RTL are incoherent')
    proof.artifacts['frontend_receipt'] = str(receipt_path)
    return topology


def _probe(env, topology):
    from .bpu_predictor_flush_whitebox import FullFrontendPredictorFlushProbe
    probe = FullFrontendPredictorFlushProbe(env.dut, 'tage')
    if not probe.available:
        raise ObservabilityBlocked(', '.join(probe.missing))
    expected = {m.path: m.rows for m in topology.memories}
    actual = {name: len(signals) for name, signals in probe._core_arrays.items()}
    if actual != expected:
        raise ObservabilityBlocked('Frontend SRAM bindings do not match all generated TAGE instances')
    probe.required_reset_offset = topology.completion_offset
    env.dut.StepRis(probe.on_clock_edge)
    return probe


def _all_words(probe):
    return {name: [probe._read(signal) for signal in signals]
            for name, signals in probe._core_arrays.items()}


def _trained_tables(topology, words):
    details = {}
    for table in topology.tables:
        coordinates = []
        for memory in topology.storage(table, 'entry'):
            for row, word in enumerate(words[memory.path]):
                valid = (word >> (table.tag_width + table.entry_counter_width)) & 1
                # Tag zero and a saturated not-taken counter are valid trained
                # entries. Neither is an indication of an unoccupied lane.
                if valid:
                    coordinates.append([memory.bank, row, memory.way])
        details[table.path] = coordinates
    return details


def _train_all_tables(env, directory, probe, topology):
    from .bpu_flush_scenarios import _POST_RESET_BASE, _train_tage_sc
    timeout = float(os.getenv('TB_TAGE_TRAIN_TIMEOUT_SECS', '900'))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('TB_TAGE_TRAIN_TIMEOUT_SECS must be finite and positive')
    started = time.monotonic()
    progress = []
    progress_path = directory / 'tage_training_progress.json'

    def checkpoint(target_env, cycles):
        if cycles % 256 == 0 and time.monotonic() - started >= timeout:
            raise PreconditionBlocked(
                f'Frontend training exceeded {timeout:g}s stimulus budget; '
                f'coverage progress: {progress_path}')

    # Use several real branch PCs and halfword offsets, rather than relying on
    # one branch per phase to cover every bank/set/way. Coverage remains checked
    # from actual valid SRAM entries; no coverage requirement is relaxed.
    state = 0x7A6E0001
    history = [False] * 397
    best_score = -1
    stagnant_phases = 0
    for phase, delay in enumerate((4, 9, 17, 29, 56, 109, 211, 397), 1):
        checkpoint(env, 0)
        outcomes = []
        for index in range(max(1024, delay * 2)):
            state = (1664525 * state + 1013904223) & 0xffffffff
            taken = bool((state >> 31) & 1) if index < delay else history[-delay]
            if index % (delay + 7) == 0:
                taken = not taken
            outcomes.append(taken)
            history.append(taken)
        # Different aligned code blocks exercise distinct bank/way/set contexts.
        base = _POST_RESET_BASE + phase * 0x1000 + (phase % 4) * 4
        try:
            _train_tage_sc(env, directory, phase, base_addr=base, outcomes=outcomes,
                           branch_sites=16, cycle_observer=checkpoint)
        finally:
            detail = _trained_tables(topology, _all_words(probe))
            coverage = {
                table.path: {'entries': len(detail[table.path]),
                             'banks': sorted({c[0] for c in detail[table.path]}),
                             'sets': sorted({c[1] for c in detail[table.path]}),
                             'ways': sorted({c[2] for c in detail[table.path]})}
                for table in topology.tables}
            progress.append({'phase': phase, 'delay': delay, 'base': hex(base),
                             'elapsed_seconds': time.monotonic() - started,
                             'coverage': coverage})
            progress_path.write_text(json.dumps(progress, indent=2) + '\n')
        if all(len({c[0] for c in coords}) >= min(2, table.banks)
               and len({c[1] for c in coords}) >= 2
               and len({c[2] for c in coords}) == table.ways
               for table, coords in ((t, detail[t.path]) for t in topology.tables)):
            return base, detail
        score = sum(min(2, len(c['banks'])) + min(2, len(c['sets'])) + len(c['ways'])
                    for c in coverage.values())
        stagnant_phases = stagnant_phases + 1 if score <= best_score else 0
        best_score = max(best_score, score)
        if stagnant_phases >= 2:
            raise PreconditionBlocked(
                'Frontend training coverage did not advance for two phases; '
                f'coverage progress: {progress_path}')
    raise PreconditionBlocked('directed Frontend training did not occupy multiple banks/sets and every way of every table: '
                              + json.dumps({name: len(coords) for name, coords in detail.items()}))


def observe_frontend_completion(env, probe, topology):
    access = env.dut.GetInternalSignal
    paths = {table.path + '.' + pin: access(probe.prefix + '.' + table.path + '.' + pin)
             for table in topology.tables for pin in ('io_entryResetDone', 'io_usefulResetInFlight')}
    missing = [path for path, signal in paths.items() if signal is None]
    if missing:
        raise ObservabilityBlocked('Frontend per-table completion signals missing: ' + ', '.join(missing))
    samples = []

    def observe(cycle):
        if probe._active is not None:
            samples.append({'cycle': int(cycle),
                            'context': probe._read(probe._fc['context_flush']),
                            'flushing': probe._read(probe._fc['bpu_flushing']),
                            'done': probe._read(probe._reset_done),
                            'tables': {path: probe._read(signal) for path, signal in paths.items()}})

    env.dut.StepRis(observe)
    return samples


def prove_frontend_completion(proof, topology, samples, transaction):
    with proof.case(24, 'exact_done', 'frontend') as evidence:
        triggers = [sample for sample in samples if sample['context']]
        evidence.precondition('one_real_frontend_context_pulse', len(triggers) == 1)
        evidence.precondition('default_tage_mask_selected', transaction.get('expected_mask') == 0x59)
        trigger = triggers[0]
        window = [sample for sample in samples
                  if 0 <= sample['cycle'] - trigger['cycle'] <= topology.completion_offset]
        evidence.precondition('real_global_flush_window_observed', any(sample['flushing'] for sample in window))
        evidence.event('frontend_flush_window_samples', len(window))
        evidence.check('frontend_T_resetDone_low', trigger['done'] == 0)
        offsets = {sample['cycle'] - trigger['cycle'] for sample in window}
        evidence.precondition('complete_frontend_scan_window_observed',
                              set(range(topology.completion_offset + 1)) <= offsets)
        for sample in window:
            offset = sample['cycle'] - trigger['cycle']
            storage_done = all(sample['tables'][table.path + '.io_entryResetDone'] == 1
                               and sample['tables'][table.path + '.io_usefulResetInFlight'] == 0
                               for table in topology.tables)
            evidence.check(f'frontend_done_equals_all_tables_{offset}',
                           sample['done'] == int(not sample['context'] and storage_done))
            evidence.check(f'frontend_done_exact_offset_{offset}',
                           sample['done'] == int(offset >= topology.completion_offset))
        completion = transaction.get('predictor_completion', {}).get('tage', {})
        evidence.check('observer_and_per_table_completion_agree',
                       completion.get('low_seen') and completion.get('high_after_low')
                       and completion.get('completion_cycle') == trigger['cycle'] + topology.completion_offset)
        evidence.details(transaction=transaction, per_table_completion_samples=samples)


def run_frontend_proof(env, directory, request, proof):
    from .bpu_flush_scenarios import _power_on_idle_image, _train_tage_sc, _run_flush, _training_idle_pc
    from .sequences import LoadProgramSequence
    topology = None
    # Record even provenance/observability failures, rather than returning PASS.
    with proof.case(1, 'trained_all_tables', 'frontend') as evidence:
        topology = bind_frontend(env, proof, directory)
        evidence.record['build_id'] = topology.build_id
        evidence.record['artifacts'] = dict(proof.artifacts)
        LoadProgramSequence(image=_power_on_idle_image(), step_cycles=1).run(env)
        env.step(topology.completion_offset + 16)
        probe = _probe(env, topology)
        completion_samples = observe_frontend_completion(env, probe, topology)
        evidence.precondition('all_bound_arrays_initially_zero', all(not any(v) for v in _all_words(probe).values()))
        evidence.record['artifacts']['training_progress'] = str(directory / 'tage_training_progress.json')
        base, coordinates = _train_all_tables(env, directory, probe, topology)
        trained = probe.assert_trained()
        evidence.event('real_frontend_training', trained['training_events'])
        evidence.check('every_actual_table_trained', set(coordinates) == {t.path for t in topology.tables}
                       and all(coordinates.values()))
        before_retrain = _run_flush(env, probe, base, idle_pc=_training_idle_pc(base))
        record = probe.records[-1]
        evidence.event('all_tables_frontend_flush')
        evidence.check('every_frontend_array_fully_zero', record['full_array_clear']
                       and all(not any(v) for v in _all_words(probe).values()))
        evidence.details(trained_coordinates=coordinates)
    prove_frontend_completion(proof, topology, completion_samples, env.bpu_flush_observer.transactions[-1])
    with proof.case(26, 'cold_lookup', 'frontend') as evidence:
        evidence.precondition('normally_trained_provider_before_flush', trained['prediction_events'] > 0)
        cold = record['stale_lookup']
        evidence.event('isolated_lookup', cold['lookups'])
        evidence.check('no_training_or_stale_hit', cold['training_events'] == 0 and cold['stale_hits'] == 0)
        evidence.check('every_array_cold', all(not any(v) for v in _all_words(probe).values()))
        evidence.details(transaction=env.bpu_flush_observer.transactions[-1], record=record)
    with proof.case(27, 'retrain', 'frontend') as evidence:
        evidence.precondition('cold_state_before_retrain', all(not any(v) for v in _all_words(probe).values()))
        _train_tage_sc(env, directory, 20, base_addr=base)
        retrained = probe.assert_retrained(before_retrain)
        evidence.event('new_training', retrained['new_training_events'])
        evidence.event('new_provider_prediction', retrained['new_prediction_events'])
        evidence.check('new_context_writes_storage', retrained['core_nonzero'] > 0)
        evidence.details(retrain=retrained)
    with proof.case(28, 'repeat', 'frontend') as evidence:
        evidence.precondition('second_flush_starts_nonempty', any(any(v) for v in _all_words(probe).values()))
        _run_flush(env, probe, base, idle_pc=_training_idle_pc(base))
        evidence.event('distinct_completed_flushes', len(probe.records))
        evidence.check('two_complete_nonempty_transactions', len(probe.records) == 2
                       and all(r['full_array_clear'] and r['trained_core_points'] > 0 for r in probe.records))
        evidence.check('second_all_storage_zero', all(not any(v) for v in _all_words(probe).values()))
        evidence.check('monitor_has_no_error', not env.monitor.get_errors())
        evidence.details(records=probe.records)
    env.bpu_predictor_flush_evidence = probe.evidence(retrained, probe.assert_boundary_coverage())
