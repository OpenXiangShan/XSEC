"""Read native VCS line points; keep build/source identity and changed lines."""
from __future__ import annotations

from collections import defaultdict
import difflib
import gzip
from pathlib import Path
import xml.etree.ElementTree as ET


def xml(path):
    data = Path(path).read_bytes()
    return ET.fromstring(gzip.decompress(data) if data[:2] == b'\x1f\x8b' else data)


def read_line_points(vdb):
    db = Path(vdb) / 'snps/coverage/db'
    source = xml(db/'auxiliary/verilog.sourceinfo.xml')
    cwd = Path(source.attrib['name'])
    files = {n.attrib['id']: str((cwd / n.attrib['name']).resolve()) for n in source.findall('fileinfo')}
    design = xml(db/'design/verilog.design.xml')
    instances = {}
    for definition in design.findall('srcdef'):
        for instance in definition.findall('srcinst'):
            instances[instance.attrib['id']] = (instance.attrib['name'], instance.attrib['pid'], definition.attrib['id'])
    names = {}
    def full_name(key):
        if key not in names:
            name, parent, _ = instances[key]
            names[key] = full_name(parent)+'.'+name if parent in instances else name
        return names[key]
    instance_defs = {full_name(key): value[2] for key,value in instances.items()}
    shapes = {}
    for definition in xml(db/'shape/line.verilog.shape.xml').findall('linedef'):
        shapes[definition.attrib['id']] = list(definition.iter('linebb'))
    hits = {}
    runtime = sorted((db/'testdata').glob('*/line.verilog.data.xml'))
    if not runtime:
        raise ValueError(f'No native runtime line coverage: {vdb}')
    for path in runtime:
        for node in xml(path).findall('instance_data'):
            name, bits = node.attrib['name'], node.attrib['value']
            if set(bits)-{'0','1'}:
                raise ValueError(f'Unsupported VCS line vector: {path}: {name}')
            definition = instance_defs[name]
            blocks = shapes[definition]
            if blocks and max(int(n.attrib['index']) for n in blocks) >= len(bits):
                raise ValueError(f'VCS shape/data index mismatch: {path}: {name}')
            for block in blocks:
                index = int(block.attrib['index'])
                key = definition, index
                hits[key] = hits.get(key,False) or bits[index]=='1'
    points = []
    for definition, blocks in shapes.items():
        for block in blocks:
            if block.attrib.get('line_ignore','0') != '0':
                continue
            index = int(block.attrib['index'])
            statements = [n for n in block.findall('linestmt') if n.attrib.get('line_ignore','0')=='0']
            if not statements:
                continue
            locations = sorted({(files[n.attrib['file_id']],int(n.attrib['line_num'])) for n in statements})
            points.append({'definition':definition,'index':index,'hit':hits.get((definition,index),False),
                           'locations':locations})
    return points


def changed_lines(baseline, modified):
    if baseline is None or not Path(baseline).is_file():
        return set(range(1,len(Path(modified).read_text().splitlines())+1))
    before=Path(baseline).read_text().splitlines()
    after=Path(modified).read_text().splitlines()
    return {line for op,_,_,start,end in difflib.SequenceMatcher(a=before,b=after,autojunk=False).get_opcodes()
            if op in ('replace','insert') for line in range(start+1,end+1)}


def summarize(vdbs, identity, baseline_root, selected_rtl):
    """OR tests/instances per native block, then require all blocks on a line."""
    from env.module_run_evidence import digest
    native={}
    for vdb in vdbs:
        for point in read_line_points(vdb):
            key=(point['definition'],point['index'],tuple(point['locations']))
            native[key]=native.get(key,False) or point['hit']
    lines=defaultdict(list)
    for (_,_,locations),hit in native.items():
        for filename,line in locations:
            lines[filename,line].append(hit)
    rtl=Path(identity['rtl_root']).resolve()
    registered={(rtl/name).resolve():sha for name,sha in identity['rtl_sha256'].items()}
    files=[]
    for filename in sorted({name for name,_ in lines}):
        path=Path(filename)
        if path not in registered:
            continue
        expected=registered[path]
        if digest(path)!=expected:
            raise ValueError(f'RTL changed since simulation: {path}')
        exact=Path(selected_rtl)/path.name
        selected=exact.is_file() and digest(exact)==expected
        baseline=Path(baseline_root)/path.name
        changed=changed_lines(baseline if baseline.is_file() else None,path)
        rows=[{'line':line,'hit':all(hits),'native_block_count':len(hits)}
              for (name,line),hits in sorted(lines.items()) if name==filename]
        delta=[row for row in rows if row['line'] in changed]
        files.append({'source':filename,'source_sha256':expected,'matches_selected_rtl':selected,
                      'baseline_source':str(baseline) if baseline.is_file() else None,
                      'line':{'hit':sum(r['hit'] for r in rows),'total':len(rows)},
                      'delta_line':{'hit':sum(r['hit'] for r in delta),'total':len(delta)},
                      'changed_lines_without_native_point':sorted(changed-{r['line'] for r in rows}),
                      'lines':rows,'delta_lines':delta})
    return files
