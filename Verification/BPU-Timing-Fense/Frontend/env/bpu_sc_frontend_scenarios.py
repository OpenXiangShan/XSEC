"""Bind SC Frontend evidence to the same RTL as the directed module tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .bpu_sc_observations import ScTopology, ObservabilityBlocked
from .bpu_sc_proof import PreconditionBlocked


def run_frontend_case(env, directory, request, proof):
    from .bpu_flush_scenarios import run_predictor_flush

    topology = ScTopology()
    if getattr(env.dut, '_is_fake_frontend_dut', False):
        raise ObservabilityBlocked('SC Frontend contract requires a compiled DUT')
    module = Path(getattr(env.dut, '_frontend_module_path', '')).resolve()
    if not module.is_file():
        raise ObservabilityBlocked('runtime Frontend module path unavailable')
    provenance = validate_sc_frontend_build(module.parents[2], module, topology)
    (directory / 'sc_frontend_build_provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
    topology.save(directory)
    run_predictor_flush(env, directory, request, 'sc')
    evidence = getattr(env, 'bpu_predictor_flush_evidence', None)
    if not evidence or evidence.get('status') != 'PASS':
        raise PreconditionBlocked('SC Frontend contract did not pass: ' + str(evidence))
    transactions = evidence.get('transactions', [])
    cases = [(1, 'trained_flush'), (22, 'exact_done'), (24, 'cold_lookup'),
             (25, 'retrain'), (27, 'repeat')]
    for point, scenario in cases:
        with proof.case(point, scenario, 'frontend', topology=topology, directory=directory) as item:
            item.precondition('two_completed_SC_transactions', len(transactions) == 2)
            item.precondition('all_16_arrays_and_8_thresholds_bound',
                              evidence['observability']['core_arrays'] == 16 and evidence['observability']['core_scalars'] == 8)
            for i, transaction in enumerate(transactions):
                item.check(f'round_{i + 1}_all_SRAM_words_zero', transaction['full_array_clear'] is True)
                item.check(f'round_{i + 1}_exact_T129', transaction['reset_completion']['cycles'] == 129)
                item.check(f'round_{i + 1}_SC_selected', transaction['expected_mask'] == 0x99)
                item.check(f'round_{i + 1}_buffers_and_pipeline_clear',
                           transaction['auxiliary_state_clear'] and transaction['first_window_state_clear'])
                cold = transaction['stale_lookup']
                item.check(f'round_{i + 1}_independent_cold_lookup',
                           cold['lookups'] > 0 and cold['stale_hits'] == cold['training_events'] == 0)
            item.check('new_learning_after_flush', evidence['retrain']['new_training_events'] > 0 and evidence['retrain']['new_prediction_events'] > 0)
            item.event('full_Frontend_SC_flush_transactions', 2)
            item.details(runtime_evidence=evidence, build_provenance=provenance)


def validate_sc_frontend_build(root, module, topology):
    """Bind both old FrontendTop and current Frontend observation builds.

    Check the real reachable Frontend RTL and the compiled library, rather
    than treating an old wrapper name or a log success phrase as provenance.
    """
    from .bpu_rtl_dut import SOURCE_ROOT, SOURCE_ROOT_PROVENANCE
    from .bpu_tage_config_scenarios import rtl_hashes
    root, module = Path(root).resolve(), Path(module).resolve()
    manifest = root / 'bpu_function_build.json'
    if not manifest.is_file():
        raise PreconditionBlocked('SC Frontend manifest unavailable: ' + str(manifest))
    data = json.loads(manifest.read_text())
    rtl_root = Path(data['rtl_root']).resolve()
    top = 'FrontendTop' if (topology.build_root / 'rtl/FrontendTop.sv').is_file() else 'Frontend'
    config = Path(data['observation_config'])
    library = module.parent / 'libUTFrontend.so'
    signals = module.parent / 'signals.json'
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    current_rtl = rtl_hashes(topology.build_root, top)
    loaded_build = rtl_root.parent
    loaded_rtl = rtl_hashes(loaded_build, top)
    recorded = data.get('rtl_sha256', data.get('rtl_file_sha256'))
    source_commit = data.get('source_commit', data.get('rtl_build_info', {}).get('commit'))
    config_sha = data.get('observation_config_sha256', data.get('observation_sha256'))
    checks = {
        'source_root_matches': Path(data['source_root']).resolve() == SOURCE_ROOT.resolve(),
        'source_commit_matches': source_commit is not None and source_commit == SOURCE_ROOT_PROVENANCE['source_head'],
        'runtime_library_matches': library.is_file() and data['dut_library_sha256'] == digest(library),
        'observation_config_matches': config.is_file() and config_sha is not None and config_sha == digest(config),
        'recorded_rtl_is_loaded_rtl': (
            rtl_root == (root / 'rtl').resolve() if data.get('simulator') != 'vcs'
            else rtl_root == (topology.build_root / 'rtl').resolve()
                 and isinstance(recorded, dict)
                 and all(data.get('input_file_sha256', {}).get(str(rtl_root / name)) == value
                         for name, value in loaded_rtl.items())),
        'runtime_rtl_matches_selected_build': loaded_rtl == current_rtl,
        'recorded_reachable_rtl_matches': (all(recorded.get(name) == value for name, value in loaded_rtl.items())
                                           if isinstance(recorded, dict) else False),
        'refresh_enabled': data.get('parameters', {}).get('HasBpuFlush') is True
                           if 'parameters' in data else 'io_contextFlush' in (rtl_root / 'Sc.sv').read_text(),
        'signal_inventory_available': signals.is_file(),
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise PreconditionBlocked('SC Frontend build provenance mismatch: ' + ', '.join(failed))
    return {'manifest': str(manifest), 'manifest_sha256': digest(manifest),
            'checks': checks, 'build_id': topology.build_id, 'top': top,
            'library_sha256': digest(library), 'signals_sha256': digest(signals),
            'rtl_hashes': loaded_rtl}
