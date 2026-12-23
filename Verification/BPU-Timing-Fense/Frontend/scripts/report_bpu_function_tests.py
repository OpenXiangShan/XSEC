#!/usr/bin/env python3
"""Map recursive function-list documents to collected pytest nodes.

A collected node is an implementation mapping, never a simulation PASS.
The report keeps static checks and artifact-dependent acceptance distinct.
"""
from __future__ import annotations
import argparse
import csv
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


FRONTEND = Path(__file__).resolve().parents[1]
WORKSPACE = FRONTEND.parents[4]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--documents', type=Path, default=WORKSPACE / 'XiangShan-BPU/function-list')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    documents = []
    for path in sorted(args.documents.rglob('*.md')):
        points = []
        for number, line in enumerate(path.read_text().splitlines(), 1):
            match = re.match(r'^\|\s*([A-Z]+-\d+)\s+([^|]+)\|', line)
            if match:
                points.append((match[1], match[2].strip(), number))
        if points:
            documents.append((path, points))
    assert documents, f'no functional documents found: {args.documents}'
    files = []
    files_by_document = []
    sys.path.insert(0, str(FRONTEND))
    from ucagent_delta.module_campaign import MODULES, test_files
    for doc, _ in documents:
        relative = doc.relative_to(args.documents).with_suffix('')
        module = relative.name
        selected = test_files(module) if module in MODULES else (
            FRONTEND / 'tests' / ('test_' + '_'.join(relative.parts) + '_functions.py'),)
        for file in selected:
            assert file.exists(), f'missing test file for {doc}: {file}'
            if file not in files:
                files.append(file)
        files_by_document.append(selected)
    # Use the same declarations as the campaign planner: node names alone
    # omit function_points markers and semantic uBTB numeric function names.
    collector = """
import json
from pathlib import Path
import sys
import pytest

class MappingCollector:
    def pytest_collection_finish(self, session):
        from ucagent_delta.module_campaign import item_points
        Path(sys.argv[1]).write_text(json.dumps([
            {'nodeid': item.nodeid, 'points': item_points(item)}
            for item in session.items
        ]))

raise SystemExit(pytest.main(
    ['-p', 'no:rerunfailures', '--collect-only', '-q', *sys.argv[2:]],
    plugins=[MappingCollector()]))
"""
    with tempfile.TemporaryDirectory(prefix='bpu-function-map-') as directory:
        collected = Path(directory) / 'collection.json'
        result = subprocess.run(
            [sys.executable, '-c', collector, str(collected), *map(str, files)],
            cwd=FRONTEND.parents[3], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
        assert result.returncode == 0, result.stdout
        nodes = json.loads(collected.read_text())
    rows = []
    missing = []
    for (doc, points), testfiles in zip(documents, files_by_document, strict=True):
        for point, title, line in points:
            matches = [entry['nodeid'] for entry in nodes
                       if any(testfile.name + '::' in entry['nodeid'] for testfile in testfiles)
                       and point in entry['points']]
            if not matches:
                missing.append(point)
            for node in matches or ['']:
                method = ('source' if any(key in node for key in ('source_contract', 'source_clear', 'configuration_and_wiring', 'optional_configuration_source', 'bpu_connections'))
                          else 'implementation_gate' if 'global_isolation_is_implemented' in node
                          else 'configuration_acceptance' if any(key in node for key in ('disabled_', 'three_mode_'))
                          else 'generated_rtl_compile' if 'enabled_generated_rtl' in node
                          else 'protocol_monitor' if 'illegal_protocol_detection' in node
                          else 'dut')
                rows.append({'document': str(doc.relative_to(args.documents)), 'line': line,
                             'point': point, 'title': title,
                             'test_file': ', '.join(testfile.name for testfile in testfiles),
                             'nodeid': node, 'method': method, 'result': 'NOT_RUN_BY_THIS_REPORT'})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f'{len(documents)} documents; {sum(len(points) for _,points in documents)} points; '
          f'{len(nodes)} test items; {len(missing)} unmapped; {args.output}')
    if missing:
        print('Missing: ' + ', '.join(missing))
    return int(bool(missing))


if __name__ == '__main__':
    raise SystemExit(main())
