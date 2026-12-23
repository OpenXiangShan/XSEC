"""Read generated interfaces without loading the simulation environment."""
from pathlib import Path
import re


def module_ports(module, build_root):
    path = Path(build_root) / 'rtl' / f'{module}.sv'
    text = path.read_text(encoding='utf-8')
    match = re.search(r'\bmodule\s+' + re.escape(module) + r'\s*\(([\s\S]*?)\);', text)
    assert match, f'unsupported module header in {path}'
    header = re.sub(r'/\*[\s\S]*?\*/|//[^\n]*', '', match[1])
    ports = []
    direction, width = None, None
    for declaration in header.split(','):
        declaration = declaration.strip()
        if not declaration:
            continue
        field = re.fullmatch(r'(?:(input|output)\s+)?(?:(?:wire|reg|logic)\s+)?'
                             r'(?:\[(\d+):(\d+)\]\s*)?(\w+)', declaration)
        assert field, f'unsupported ANSI port declaration in {path}: {declaration!r}'
        new_direction, high, low, name = field.groups()
        if new_direction:
            direction, width = new_direction, 1
        if high is not None:
            width = abs(int(high) - int(low)) + 1
        assert direction and width, f'port without a direction in {path}: {declaration!r}'
        ports.append((direction, width, name))
    assert ports, f'no supported ports in {path}'
    return ports


def frontend_observation_config(build_root, output):
    """Export only existing current-RTL BPU signals, with actual widths.

    Missing optimized ports are recorded, never invented. This config provides
    observation, not a claim that historical full-Frontend checkers are covered.
    """
    root, output = Path(build_root), Path(output)
    frontend = (root / 'rtl/Frontend.sv').read_text()
    match = re.search(r'^\s*Bpu\s+(\w+)\s*\(', frontend, re.M)
    assert match, 'Frontend.sv has no retained Bpu instance'
    instance = match[1]
    bpu = (root / 'rtl/Bpu.sv').read_text()
    children = [(kind, name) for kind, name in re.findall(r'^\s*(\w+)\s+(\w+)\s*\(', bpu, re.M)
                if name in ('fc', 'fallThrough', 'ubtb', 'abtb', 'utage', 'uras', 'mbtb',
                            'tage', 'sc', 'ittage', 'ras', 'phr', 'commonHR')]
    lines = ['# Generated from actual selected RTL; no production RTL edits.',
             'Frontend_top:', '  Frontend:', f'    {instance}:']
    exports = {}
    for kind, name in children:
        paths = {n: w for _, w, n in module_ports(kind, root) if n.startswith('io_')}
        if name == 'fc':
            text = (root / 'rtl' / (kind + '.sv')).read_text()
            for hi, lo, field in re.findall(r'^\s*(?:reg|wire)\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*[;=]', text, re.M):
                if field in ('flushState', 'activeFlushMask', 'flushCounter'):
                    paths[field] = abs(int(hi) - int(lo)) + 1 if hi else 1
        if paths:
            lines.append(f'      {name}:')
            for signal, width in sorted(paths.items()):
                lines.append(f'        - "output [{width - 1}:0] {signal}"')
                exports[f'Frontend_top.Frontend.{instance}.{name}.{signal}'] = width
    assert exports, 'No current BPU observation signals found'
    output.write_text('\n'.join(lines) + '\n')
    return exports
