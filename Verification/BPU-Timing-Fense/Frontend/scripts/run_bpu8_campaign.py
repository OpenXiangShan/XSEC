#!/usr/bin/env python3
"""Run one immutable BPU regression round and preserve inputs, results and edits."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

if __name__ == '__main__' and (os.getenv('LD_LIBRARY_PATH') or os.getenv('LD_PRELOAD')):
    clean = dict(os.environ)
    clean.pop('LD_LIBRARY_PATH', None)
    clean.pop('LD_PRELOAD', None)
    os.execve(sys.executable, [sys.executable, *sys.argv], clean)

import xml.etree.ElementTree as ET

FRONTEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRONTEND))
from bpu8.contracts import MODULES, PLAN_ROOT


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def source_identity(frontend):
    frontend = frontend.resolve()
    assert frontend.name == 'frontend' and frontend.is_dir(), frontend
    repo = next(parent for parent in frontend.parents if (parent / '.git').exists())
    head = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    return {'frontend': str(frontend), 'repository': str(repo), 'commit': head,
            'sha256': {str(p.relative_to(frontend)): digest(p) for p in sorted(frontend.rglob('*.scala'))}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--campaign', type=Path, required=True)
    parser.add_argument('--round', type=int, required=True)
    parser.add_argument('--baseline-source-root', type=Path, required=True,
                        help='Baseline src/main/scala/xiangshan/frontend directory')
    parser.add_argument('--build-root', type=Path, required=True)
    parser.add_argument('--changes', required=True, help='Plain-language reason for this round')
    parser.add_argument('--jobs', type=int, default=8)
    args, extra = parser.parse_known_args()
    assert args.round > 0 and args.jobs > 0
    directory = args.campaign.resolve() / f'round-{args.round:03d}'
    directory.mkdir(parents=True, exist_ok=False)
    snapshot = directory / 'snapshot'
    snapshot.mkdir()
    resources = {}
    for name, command in [('memory', ['free', '-h']), ('cpus', ['nproc']),
                          ('topology', ['lscpu', '-e=CPU,NODE,SOCKET,CORE,ONLINE']),
                          ('load', ['uptime'])]:
        result = subprocess.run(command, capture_output=True, text=True)
        resources[name] = {'command': command, 'returncode': result.returncode, 'output': result.stdout}
    for name in ('memory.max', 'cpu.max', 'cpuset.cpus.effective'):
        path = Path('/sys/fs/cgroup') / name
        if path.exists():
            resources[name] = path.read_text().strip()
    write(directory / 'resources.json', resources)
    baseline = source_identity(args.baseline_source_root)
    build = args.build_root.resolve()
    target = source_identity(build.parent / 'src/main/scala/xiangshan/frontend')
    inputs = [FRONTEND / f'tests/test_{mod}_functions.py' for mod in MODULES]
    inputs += sorted((FRONTEND / 'bpu8').glob('*.py'))
    inputs += [FRONTEND / f'env/{name}.py' for name in ('bpu_rtl_dut', 'module_run_evidence')]
    inputs += [FRONTEND / 'scripts/run_bpu8_tests.py', Path(__file__).resolve()]
    for path in inputs:
        dest = snapshot / path.relative_to(FRONTEND)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    plans = directory / 'function-list'
    plans.mkdir()
    for mod in MODULES:
        shutil.copy2(PLAN_ROOT / f'{mod}.md', plans / f'{mod}.md')
    write(directory / 'identity.json', {'baseline': baseline, 'target': target,
          'rtl_build_root': str(build), 'input_sha256': {str(p.relative_to(FRONTEND)): digest(p) for p in inputs},
          'plan_sha256': {p.name: digest(p) for p in sorted(plans.glob('*.md'))}})
    (directory / 'changes.md').write_text(f'# 第 {args.round} 轮\n\n{args.changes}\n', encoding='utf-8')
    previous = args.campaign.resolve() / f'round-{args.round - 1:03d}' / 'snapshot'
    differences = []
    if previous.exists():
        for path in inputs:
            rel = path.relative_to(FRONTEND)
            old = previous / rel
            before = old.read_text() if old.exists() else ''
            differences.extend(difflib.unified_diff(before.splitlines(True), path.read_text().splitlines(True),
                               fromfile=f'round-{args.round - 1:03d}/{rel}', tofile=f'round-{args.round:03d}/{rel}'))
    (directory / 'test-changes.patch').write_text(''.join(differences))
    env = dict(os.environ)
    env.pop('LD_LIBRARY_PATH', None)
    env.pop('LD_PRELOAD', None)
    env.update(TB_BPU8_BASELINE_SOURCE_ROOT=baseline['repository'],
               TB_BPU_SOURCE_ROOT=target['repository'], TB_BPU8_SOURCE_ROOT=target['repository'],
               TB_BPU_RTL_BUILD_ROOT=str(build),
               TB_BPU_BUILD_JOBS=str(args.jobs), TB_ENABLE_DUT_COVERAGE='1', TB_ENABLE_FST_DUMP='1',
               PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
    command = [sys.executable, str(FRONTEND / 'scripts/run_bpu8_tests.py'), '--rtl',
               '--build-root', str(build), '--output', str(directory / 'results'), '--tb=short', *extra]
    write(directory / 'command.json', command)
    started = time.monotonic()
    stamp = datetime.now(timezone.utc).isoformat()
    print(f'{directory}: running all {len(MODULES)} modules', flush=True)
    with (directory / 'console.log').open('w') as log:
        result = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
    from bpu8.model_reuse import record_models
    reuse_receipt = record_models(directory / 'results', build / 'rtl')
    unchanged = all(digest(path) == digest(snapshot / path.relative_to(FRONTEND)) for path in inputs)
    record = {'started_at': stamp, 'ended_at': datetime.now(timezone.utc).isoformat(),
              'elapsed_seconds': time.monotonic() - started, 'returncode': result.returncode,
              'inputs_unchanged': unchanged, 'model_reuse_receipt': str(reuse_receipt),
              'target_sources_unchanged': source_identity(Path(target['frontend'])) == target,
              'baseline_sources_unchanged': source_identity(Path(baseline['frontend'])) == baseline}
    junit = directory / 'results/junit.xml'
    if junit.exists():
        cases = list(ET.parse(junit).getroot().iter('testcase'))
        record['tests'] = len(cases)
        record['failed'] = sum(c.find('failure') is not None for c in cases)
        record['errors'] = sum(c.find('error') is not None for c in cases)
        record['skipped'] = sum(c.find('skipped') is not None for c in cases)
        record['passed'] = record['tests'] - record['failed'] - record['errors'] - record['skipped']
        failures = [{'module': c.get('classname'), 'test': c.get('name'),
                     'message': (list(c.findall('failure')) + list(c.findall('error')))[0].get('message'),
                     'detail': (list(c.findall('failure')) + list(c.findall('error')))[0].text}
                    for c in cases if c.find('failure') is not None or c.find('error') is not None]
        write(directory / 'failures.json', failures)
    write(directory / 'exit.json', record)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    valid = unchanged and record['target_sources_unchanged'] and record['baseline_sources_unchanged']
    return result.returncode if valid else 1


if __name__ == '__main__':
    raise SystemExit(main())
