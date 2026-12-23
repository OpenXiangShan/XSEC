"""Strict TAGE function-point evidence, independent of generic coverage bins."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import csv
import hashlib
import json
import os
from pathlib import Path
import re

WORKSPACE = Path(__file__).resolve().parents[6]
SPEC = WORKSPACE / 'XiangShan-BPU/function-list/tage.md'
DESIGN = WORKSPACE / 'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/08-TAGE设计分析与刷新方案.md'
CHECKLIST = WORKSPACE / 'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/08-TAGECheckList.md'


def contract_hashes():
    return {str(path.relative_to(WORKSPACE)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (SPEC, DESIGN, CHECKLIST)}

EXCLUDED_POINTS = frozenset()

# Local contracts belong to Tage; mask dispatch belongs to the real BPU.
REQUIREMENTS = {
    1: [('table', 'full_storage')],
    2: [('top', 'inactive_banks')], 3: [('table', 'boundaries')],
    4: [('table', 'exact_scan')], 5: [('table', 'full_window_contention')],
    6: [('table', 'trigger_write')], 7: [('table', 'all_useful')],
    8: [('table', 'collision_' + s) for s in ('start', 'mid', 'end')],
    9: [('table', s) for s in ('partial', 'full', 'shadow_rewrite')],
    10: [('table', s) for s in ('partial', 'full', 'wrapped')],
    11: [('top', s) for s in ('provider', 'alternate', 'allocation')] + [('table', 'useful_only')],
    12: [('table', 'trigger_write')], 13: [('table', 'periodic_write')],
    14: [('top', 'payload')], 15: [('top', 'full_window_reads')],
    16: [('top', 'zero_response')], 17: [('top', 'old_provider_isolation')],
    18: [('top', 'release_first_read')],
    19: [('top', 'flush_at_t' + str(i)) for i in range(4)] + [('top', 'payload')],
    20: [('top', s) for s in ('meta', 'reread')], 21: [('top', 'all_policy')],
    22: [('top', 'allocation_resume')],
    23: [('top', s) for s in ('counter', 'useful', 'provider', 'alternate', 'allocation', 'replacement', 'periodic')],
    24: [('top', 'exact_done')], 25: [('top', 'hold_global')],
    26: [('top', 'cold_lookup')],
    27: [('top', 'retrain')],
    28: [('table', 'repeat'), ('top', 'repeat')],
    30: [('top', 'external_result'), ('top', 'external_positions')],
}
SCOPE_NAMES = {'table': 'tage_table', 'top': 'tage_module'}
REQUIREMENTS = {point: [(SCOPE_NAMES.get(scope, scope), subcase) for scope, subcase in cases]
                for point, cases in REQUIREMENTS.items()}
MODULE_REQUIREMENTS = {point: cases for point, cases in REQUIREMENTS.items() if point != 29}
# BPU mask dispatch is an optional, independently gated supplement.  It is
# deliberately outside tage.md and therefore must not inflate the TAGE
# document/function-point summary.
BPU_REQUIREMENTS = {29: [('bpu_top', s) for s in ('quiet', 'active', 'selected_dispatch')]}
FRONTEND_REQUIREMENTS = {
    1: [('frontend', 'trained_all_tables')], 24: [('frontend', 'exact_done')],
    26: [('frontend', 'cold_lookup')], 27: [('frontend', 'retrain')],
    28: [('frontend', 'repeat')],
}
CAMPAIGNS = {'module': MODULE_REQUIREMENTS, 'bpu': BPU_REQUIREMENTS,
             'frontend': FRONTEND_REQUIREMENTS}


def campaign_for_testcase(nodeid):
    filename = nodeid.split('::', 1)[0].rsplit('/', 1)[-1]
    return {'test_tage_functions.py': 'module', 'test_bpu_tage_functions.py': 'bpu',
            'test_frontend_tage_integration.py': 'frontend'}.get(filename)


def specification_points():
    return tuple(re.findall(r'^\| (TAGE-\d+)\s', SPEC.read_text(), re.M))


def proof_directory(config=None):
    explicit = os.getenv('TB_TAGE_PROOF_DIR')
    if explicit:
        return Path(explicit)
    base = Path(os.getenv('TB_FUNCOV_DIR', str(WORKSPACE / 'XiangShan/src/test/python/Frontend/data/funcov')))
    return base / 'tage_proof'


class PreconditionBlocked(AssertionError):
    def __init__(self, message):
        super().__init__('PRECONDITION_BLOCKED: ' + message)


class Evidence:
    def __init__(self, record):
        self.record = record

    def precondition(self, name, value):
        self.record['preconditions'][name] = bool(value)
        if not value:
            raise PreconditionBlocked(name)

    def event(self, name, count=1):
        if count <= 0:
            raise PreconditionBlocked('coverage event absent: ' + name)
        self.record['coverage_events'][name] = int(count)

    def check(self, name, condition):
        self.record['assertions'][name] = 'PASS' if condition else 'FAIL'
        if not condition:
            raise AssertionError('TAGE assertion failed: ' + name)

    def details(self, **values):
        self.record.setdefault('details', {}).update(values)


class ProofRecorder:
    def __init__(self, testcase, output_dir, *, run_id, campaign='module'):
        self.testcase, self.output_dir, self.run_id = testcase, Path(output_dir), run_id
        if campaign not in CAMPAIGNS:
            raise ValueError('unknown TAGE proof campaign: ' + campaign)
        self.campaign = campaign
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.records = []
        self.build_id = None
        self.instances = []
        self.artifacts = {}
        self.file = self.output_dir / (hashlib.sha256((campaign + ':' + testcase).encode()).hexdigest()[:16] + '.proof.json')

    def bind(self, topology, directory):
        from .bpu_tage_observations import table_instances
        self.build_id = topology.build_id
        self.instances = [name for _, name in table_instances(topology.build_root)]
        self.artifacts['module_artifacts'] = str(directory)
        topology.save(Path(directory))

    @contextmanager
    def case(self, point, subcase, scope, *, instance=None, transaction=None):
        scope = SCOPE_NAMES.get(scope, scope)
        pid = f'TAGE-{point:02d}' if isinstance(point, int) else point
        record = {'point': pid, 'subcase': subcase, 'scope': scope, 'campaign': self.campaign,
                  'instance_path': instance, 'transaction_id': transaction or f'{self.run_id}:{self.file.stem}:{len(self.records)}',
                  'build_id': self.build_id, 'preconditions': {}, 'coverage_events': {},
                  'assertions': {}, 'status': 'NOT_RUN', 'artifacts': dict(self.artifacts)}
        self.records.append(record)
        evidence = Evidence(record)
        try:
            yield evidence
            # A callable that forgot to check anything cannot claim a proof.
            if not record['preconditions'] or not record['coverage_events'] or not record['assertions']:
                raise PreconditionBlocked('missing preconditions, coverage events or assertions')
            if not record['build_id']:
                raise PreconditionBlocked('missing build identity')
            record['status'] = 'PROVED'
        except BaseException as exc:
            text = str(exc)
            record['status'] = ('OBSERVABILITY_BLOCKED' if 'OBSERVABILITY_BLOCKED' in text else
                                'PRECONDITION_BLOCKED' if 'PRECONDITION_BLOCKED' in text else 'FAIL')
            record['reason'] = text
            raise
        finally:
            self.write()

    @contextmanager
    def cases(self, cases, scope, *, instance=None):
        """One real stimulus, separate point records, one shared transaction."""
        transaction = f'{self.run_id}:{self.file.stem}:shared:{len(self.records)}'
        with ExitStack() as stack:
            evidence = [stack.enter_context(self.case(point, subcase, scope,
                        instance=instance, transaction=transaction)) for point, subcase in cases]
            group = SharedEvidence(evidence)
            try:
                yield group
            finally:
                for item in evidence[1:]:
                    if 'flush_transactions' in group.record:
                        item.record['flush_transactions'] = list(group.record['flush_transactions'])

    def write(self, outcomes=None):
        payload = {'schema': 'tage-function-proof/v2', 'campaign': self.campaign, 'run_id': self.run_id,
                   'testcase': self.testcase, 'spec_sha256': hashlib.sha256(SPEC.read_bytes()).hexdigest(),
                   'contract_hashes': contract_hashes(),
                   'table_instances': self.instances, 'build_id': self.build_id,
                   'records': self.records, 'outcomes': outcomes or {}}
        self.file.write_text(json.dumps(payload, indent=2) + '\n')


class SharedEvidence:
    """Broadcast checks while keeping one record for each covered point."""
    def __init__(self, evidence):
        self.evidence = evidence
        self.record = evidence[0].record

    def precondition(self, name, value):
        for item in self.evidence:
            item.precondition(name, value)

    def event(self, name, count=1):
        for item in self.evidence:
            item.event(name, count)

    def check(self, name, condition):
        for item in self.evidence:
            item.check(name, condition)

    def details(self, **values):
        for item in self.evidence:
            item.details(**values)


def _campaign_summary(campaign, payloads, outcomes):
    records = [record for data in payloads for record in data['records']]
    instances = {instance for data in payloads for instance in data['table_instances']}
    builds = {data['build_id'] for data in payloads if data['build_id']}
    report = []
    for number, requirements in CAMPAIGNS[campaign].items():
        pid = f'TAGE-{number:02d}'
        relevant = [record for record in records if record['point'] == pid]
        missing = []
        for scope, subcase in requirements:
            paths = (sorted(instances) or ['<topology not bound>']) if scope == 'tage_table' else [None]
            for instance in paths:
                if not any(r['scope'] == scope and r['subcase'] == subcase
                           and r['instance_path'] == instance and r['status'] == 'PROVED'
                           for r in relevant):
                    missing.append({'scope': scope, 'subcase': subcase, 'instance': instance})
        status = 'PROVED' if not missing and len(builds) == 1 else 'PARTIAL' if relevant else 'NOT_RUN'
        if any(r['status'] == 'FAIL' for r in relevant):
            status = 'FAIL'
        elif any(r['status'].endswith('BLOCKED') for r in relevant):
            status = 'BLOCKED'
        associated = [o for o in outcomes if pid in o.get('points', [])]
        failed = [o for o in associated if o['outcome'] in {'error', 'failed'}]
        if failed:
            status = ('BLOCKED' if all(any(tag in (o.get('reason') or '') for tag in
                      ('PRECONDITION_BLOCKED', 'OBSERVABILITY_BLOCKED')) for o in failed) else 'FAIL')
        elif any(o['outcome'] == 'skipped' for o in associated):
            status = 'BLOCKED'
        report.append({'point': pid, 'campaign': campaign, 'status': status, 'missing': missing,
                       'records': relevant, 'pytest_outcomes': associated})
    return {'campaign': campaign, 'build_ids': sorted(builds), 'points': report,
            'proved_points': sum(p['status'] == 'PROVED' for p in report),
            'total_points': len(report), 'pytest_outcomes': outcomes}


def _write_summary(directory, name, summary):
    (directory / (name + '.json')).write_text(json.dumps(summary, indent=2) + '\n')
    with (directory / (name + '.csv')).open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['point', 'campaign', 'status', 'missing'])
        writer.writerows((p['point'], p['campaign'], p['status'], json.dumps(p['missing']))
                         for p in summary['points'])


def summarize(directory, run_id, outcomes=()):
    """Keep module, BPU and optional Frontend evidence in separate gates."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(SPEC.read_bytes()).hexdigest()
    grouped = {campaign: [] for campaign in CAMPAIGNS}
    for path in directory.glob('*.proof.json'):
        data = json.loads(path.read_text())
        if (data.get('schema') != 'tage-function-proof/v2' or data['run_id'] != run_id
                or data['spec_sha256'] != digest or data.get('contract_hashes') != contract_hashes()):
            continue
        campaign = data.get('campaign')
        if campaign not in grouped:
            raise ValueError('unknown proof campaign in ' + str(path))
        grouped[campaign].append(data)
    summaries = {}
    for campaign in CAMPAIGNS:
        associated = [o for o in outcomes if
                      (o.get('proof_campaign') or campaign_for_testcase(o['testcase'])) == campaign]
        summary = _campaign_summary(campaign, grouped[campaign], associated)
        summary.update(schema='tage-campaign-proof-summary/v2', run_id=run_id, spec_sha256=digest, contract_hashes=contract_hashes())
        _write_summary(directory, 'tage_' + campaign + '_proof', summary)
        summaries[campaign] = summary
    # The main TAGE document contains TAGE-01..28 and TAGE-30.  Keep the BPU campaign in
    # its own report, but do not merge its optional TAGE-29 point into the
    # document result or document gate.
    points = summaries['module']['points']
    builds = set(summaries['module']['build_ids'])
    if not builds:
        # An explicit --suite bpu run has no module campaign.  Preserve its
        # provenance in the aggregate metadata without turning BPU-29 into a
        # document point.
        builds = set(summaries['bpu']['build_ids'])
    result = {'schema': 'tage-function-proof-summary/v2', 'run_id': run_id,
              'spec_sha256': digest, 'contract_hashes': contract_hashes(), 'build_ids': sorted(builds), 'points': points,
              'proved_points': sum(p['status'] == 'PROVED' for p in points),
              'total_points': len(points), 'excluded_points': [], 'pytest_outcomes': list(outcomes),
              'campaigns': {name: {'proved_points': value['proved_points'],
                                  'total_points': value['total_points'],
                                  'report': str(directory / ('tage_' + name + '_proof.json'))}
                            for name, value in summaries.items()}}
    if len(builds) != 1:
        result['build_error'] = 'exactly one coherent build identity is required'
    _write_summary(directory, 'tage_function_point_proof', result)
    return result
