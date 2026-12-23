#!/usr/bin/env python3
"""Canonicalize source aliases in line/branch LCOV without merging distinct files."""
from __future__ import annotations
import argparse
from collections import defaultdict
import hashlib,json
from pathlib import Path


def normalize(input_path: Path, output_path: Path, report_path: Path):
    raw = defaultdict(lambda: defaultdict(int))
    branches = defaultdict(dict)
    current = None
    for line in input_path.read_text().splitlines():
        if line.startswith('SF:'):
            current = line[3:]
        elif line.startswith('DA:'):
            if current is None: raise ValueError('DA without SF')
            fields = line[3:].split(',')
            if len(fields) != 2: raise ValueError('Only line/count DA records are supported')
            raw[current][int(fields[0])] += int(fields[1])
        elif line.startswith('BRDA:'):
            if current is None: raise ValueError('BRDA without SF')
            fields = line[5:].split(',')
            if len(fields) != 4: raise ValueError('Invalid BRDA record')
            key = (int(fields[0]), fields[1], fields[2])
            value = None if fields[3] == '-' else int(fields[3])
            old = branches[current].get(key)
            branches[current][key] = value if old is None else old + (value or 0)
        elif line == 'end_of_record': current = None
        elif line and not line.startswith(('TN:', 'LF:', 'LH:', 'BRF:', 'BRH:')):
            raise ValueError(f'Unexpected non-line LCOV record: {line[:80]}')
    canonical = defaultdict(lambda: defaultdict(int))
    canonical_branches = defaultdict(dict)
    aliases = {}
    for source, lines in raw.items():
        path = Path(source).resolve(strict=True)
        aliases[source] = str(path)
        for number, count in lines.items(): canonical[str(path)][number] += count
        for key, value in branches[source].items():
            old = canonical_branches[str(path)].get(key)
            canonical_branches[str(path)][key] = value if old is None else old + (value or 0)
    with output_path.open('w') as stream:
        for source, lines in sorted(canonical.items()):
            stream.write('TN:\nSF:'+source+'\n')
            for number, count in sorted(lines.items()):stream.write(f'DA:{number},{count}\n')
            for (number, block, branch), count in sorted(canonical_branches[source].items()):
                stream.write(f'BRDA:{number},{block},{branch},{count if count is not None else "-"}\n')
            stream.write(f'BRF:{len(canonical_branches[source])}\nBRH:{sum((n or 0)>0 for n in canonical_branches[source].values())}\n')
            stream.write(f'LF:{len(lines)}\nLH:{sum(n>0 for n in lines.values())}\nend_of_record\n')
    def metric(data):
        return {'files':len(data),'total':sum(map(len,data.values())),
                'hit':sum(v>0 for lines in data.values() for v in lines.values())}
    result={'schema':'canonical-lcov-sources/v1','input':str(input_path),'output':str(output_path),
      'input_sha256':hashlib.sha256(input_path.read_bytes()).hexdigest(),
      'output_sha256':hashlib.sha256(output_path.read_bytes()).hexdigest(),
      'raw':metric(raw),'canonical':metric(canonical),'source_aliases':aliases,
      'definition':'Resolve exact existing source paths and sum DA counts for identical resolved file/line; distinct configuration files remain separate.'}
    report_path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--report',required=True,type=Path)
    args=parser.parse_args()
    print(json.dumps(normalize(args.input,args.output,args.report)['canonical']))
