"""Requirement evidence for sc.md, independent of pytest labels/pilot bins."""
from __future__ import annotations

from contextlib import contextmanager
import csv
import hashlib
import json
import os
from pathlib import Path
import re

WORKSPACE = Path(__file__).resolve().parents[6]
SPEC = WORKSPACE / 'XiangShan-BPU/function-list/sc.md'

# Each tuple names a real scenario and its scope. A static source match never
# satisfies any of these requirements. Per-table scenarios require all eight
# instance paths, including bias's 32-way specialization.
REQUIREMENTS = {
    1: [('sc_module', 'trained_flush'), ('frontend', 'trained_flush')],
    2: [('sc_table', 'distinct_boundaries')],
    3: [('sc_module', 'parallel_scan')],
    4: [('sc_table', 'scan_contention')],
    5: [('sc_table', 'pending_write')],
    6: [('sc_table', 'buffer_slots')],
    7: [('sc_module', f'pending_t{i}') for i in range(3)],
    8: [('sc_table', 'pending_write')],
    9: [('sc_module', 'all_thresholds')],
    10: [('sc_module', 'pending_t1')],
    11: [('sc_module', 'prediction_payload')],
    12: [('sc_table', 'bank_masks')],
    13: [('sc_module', f'read_gates_hr{i}') for i in range(2)],
    14: [('sc_module', 'response_alignment'), ('sc_module', 'response_no_previous_read')],
    15: [('sc_module', 'output_invalidation')],
    16: [('sc_module', 'first_read')],
    17: [('sc_module', f'train_block_conflict{i}') for i in range(2)],
    18: [('sc_module', 'pending_t1')],
    19: [('sc_module', 'pending_t2')],
    20: [('sc_module', 'training_payload')],
    21: [('sc_module', 'training_matrix')] + [('sc_module', f'train_block_conflict{i}') for i in range(2)],
    22: [('sc_module', 'parallel_scan'), ('frontend', 'exact_done')],
    23: [('sc_module', 'hold_global')],
    24: [('sc_module', 'cold_original_pc'), ('frontend', 'cold_lookup')],
    25: [('sc_module', 'relearn'), ('frontend', 'retrain')],
    26: [('bpu', 'unselected_quiet'), ('bpu', 'unselected_active')],
    27: [('sc_module', 'repeat'), ('frontend', 'repeat')],
    28: [('sc_module', 'external_mbtb'), ('sc_module', 'external_provider')] + [
        ('bpu', f'external_sources_mbtb{m}_tage{t}') for m, t in ((0, 0), (1, 0), (0, 1), (1, 1))],
}


def proof_directory():
    return Path(os.getenv('TB_SC_PROOF_DIR', str(Path(os.getenv('TB_FUNCOV_DIR',
                str(WORKSPACE / 'XiangShan/src/test/python/Frontend/data/funcov'))) / 'sc_proof')))


class PreconditionBlocked(AssertionError):
    def __init__(self, message):
        super().__init__('PRECONDITION_BLOCKED: ' + message)


class Evidence:
    def __init__(self, record):
        self.record = record

    def precondition(self, name, condition):
        self.record['preconditions'][name] = bool(condition)
        if not condition:
            raise PreconditionBlocked(name)

    def check(self, name, condition):
        self.record['assertions'][name] = bool(condition)
        if not condition:
            raise AssertionError('SC assertion failed: ' + name)

    def event(self, name, count=1):
        self.precondition('event_present:' + name, count > 0)
        self.record['events'][name] = int(count)

    def details(self, **values):
        self.record['details'].update(values)


class ScProof:
    def __init__(self, testcase, run_id):
        self.directory, self.run_id, self.testcase = proof_directory(), run_id, testcase
        self.directory.mkdir(parents=True, exist_ok=True)
        self.records = []
        self.file = self.directory / (hashlib.sha256(testcase.encode()).hexdigest()[:16] + '.sc-proof.json')

    @contextmanager
    def case(self, points, scenario, scope, *, topology, directory, instance=None):
        points = [points] if isinstance(points, int) else list(points)
        record = {'points': [f'SC-{p:02d}' for p in points], 'scenario': scenario,
                  'scope': scope, 'instance': instance, 'build_id': topology.build_id,
                  'artifacts': str(directory), 'preconditions': {}, 'assertions': {},
                  'events': {}, 'details': {}, 'status': 'NOT_RUN'}
        self.records.append(record)
        evidence = Evidence(record)
        try:
            yield evidence
            if not all(record[k] for k in ('preconditions', 'assertions', 'events')):
                raise PreconditionBlocked('no checked runtime evidence')
            record['status'] = 'PROVED'
        except BaseException as exc:
            record['status'] = ('BLOCKED' if 'BLOCKED:' in str(exc) else 'FAIL')
            record['reason'] = str(exc)
            raise
        finally:
            self.write()

    def write(self):
        source_dir = Path(__file__).resolve().parents[1]
        sources = list((source_dir / 'env').glob('bpu_sc_*.py')) + [
            source_dir / p for p in ('tests/test_sc_functions.py', 'env/bpu_flush_scenarios.py',
                                      'env/bpu_predictor_flush_whitebox.py', 'env/funcov.py')]
        self.file.write_text(json.dumps({
            'schema': 'sc-function-proof/v1', 'run_id': self.run_id,
            'testcase': self.testcase, 'spec_sha256': hashlib.sha256(SPEC.read_bytes()).hexdigest(),
            'records': self.records,
            'test_source_sha256': {str(p.relative_to(source_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in sources if p.is_file()},
        }, indent=2) + '\n')


def summarize(run_id, outcomes=()):
    from .bpu_sc_observations import table_instances
    directory = proof_directory()
    directory.mkdir(parents=True, exist_ok=True)
    spec_points = re.findall(r'^\| (SC-\d+)\s', SPEC.read_text(), re.M)
    expected = [f'SC-{p:02d}' for p in REQUIREMENTS]
    if spec_points != expected:
        raise AssertionError(f'SC requirement manifest differs from current sc.md: {spec_points}')
    digest = hashlib.sha256(SPEC.read_bytes()).hexdigest()
    records = []
    for path in directory.glob('*.sc-proof.json'):
        data = json.loads(path.read_text())
        if data.get('run_id') == run_id and data.get('spec_sha256') == digest:
            records.extend(data['records'])
    builds = {r['build_id'] for r in records}
    instances = [p for _, p in table_instances()]
    points = []
    for number, requirements in REQUIREMENTS.items():
        pid = f'SC-{number:02d}'
        relevant = [r for r in records if pid in r['points']]
        missing = []
        for scope, scenario in requirements:
            for instance in instances if scope == 'sc_table' else [None]:
                if not any(r['scope'] == scope and r['scenario'] == scenario and
                           r['instance'] == instance and r['status'] == 'PROVED' for r in relevant):
                    missing.append({'scope': scope, 'scenario': scenario, 'instance': instance})
        associated = [o for o in outcomes if pid in o.get('points', [])]
        status = 'PROVED' if not missing and len(builds) == 1 else 'PARTIAL' if relevant else 'NOT_RUN'
        if any(r['status'] == 'FAIL' for r in relevant) or any(o['outcome'] in {'failed', 'error'} for o in associated):
            status = 'FAIL'
        elif any(r['status'] == 'BLOCKED' for r in relevant) or any(o['outcome'] == 'skipped' for o in associated):
            status = 'BLOCKED'
        points.append({'point': pid, 'status': status, 'missing': missing})
    result = {'schema': 'sc-requirement-summary/v1', 'run_id': run_id, 'spec_sha256': digest,
              'build_ids': sorted(builds), 'total_points': len(points),
              'proved_points': sum(p['status'] == 'PROVED' for p in points),
              'points': points, 'pytest_outcomes': list(outcomes)}
    (directory / 'sc_requirement_summary.json').write_text(json.dumps(result, indent=2) + '\n')
    with (directory / 'sc_requirement_summary.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['point', 'status', 'missing'])
        writer.writerows((p['point'], p['status'], json.dumps(p['missing'])) for p in points)
    return result
