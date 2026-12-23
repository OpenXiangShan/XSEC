"""Read-only, instance-specific observations of the production SC RTL.

Only production ports (including MBIST) are driven. No force, deposit, added
state-write port, or replacement SRAM is used by the verification wrapper.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, module_ports

TABLE_PATTERN = r'(?:pathTable_\d+|globalTable_\d+|bwTable_\d+|imliTable|biasTable)'


class ObservabilityBlocked(AssertionError):
    def __init__(self, message):
        super().__init__('OBSERVABILITY_BLOCKED: ' + message)


@lru_cache(maxsize=None)
def text(module, build_root=BUILD_ROOT):
    path = Path(build_root) / 'rtl' / (module + '.sv')
    if not path.is_file():
        raise ObservabilityBlocked(str(path))
    return path.read_text()


def children(module, build_root=BUILD_ROOT):
    return re.findall(r'^  (\w+) (\w+) \(', text(module, build_root), re.M)


def table_instances(build_root=BUILD_ROOT):
    result = tuple((kind, path) for kind, path in children('Sc', build_root)
                   if re.fullmatch(TABLE_PATTERN, path))
    if len(result) != 8:
        raise ObservabilityBlocked(f'default SC requires eight tables, got {result}')
    return result


@lru_cache(maxsize=None)
def build_identity(build_root=BUILD_ROOT):
    """Hash all reachable SC RTL, plus the selected build's source manifest."""
    hashes = {}

    def visit(module):
        if module in hashes:
            return
        hashes[module] = hashlib.sha256(text(module, build_root).encode()).hexdigest()
        for kind, _ in children(module, build_root):
            visit(kind)

    visit('Sc')
    root = Path(build_root)
    manifests = [root / 'bpu_function_build.json', root / 'build-info.json', root / 'BUILD_MANIFEST.txt',
                 (root / 'rtl').resolve().parent / 'BUILD_MANIFEST.txt']
    manifest = next((p for p in manifests if p.is_file()), None)
    if manifest is None:
        raise ObservabilityBlocked('missing SC build/source manifest: ' + str(root))
    if manifest.name == 'build-info.json':
        data = json.loads(manifest.read_text())
        if data.get('status') != 'success' or data.get('config') not in {'BPUFlushConfig', 'BPUFlushDefaultOnConfig'}:
            raise ObservabilityBlocked('SC requires successful HasBpuFlush=true generation: ' + str(manifest))
    return hashlib.sha256(json.dumps({
        'rtl': hashes, 'manifest': hashlib.sha256(manifest.read_bytes()).hexdigest()
    }, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Memory:
    path: str
    root: str
    table: str
    bank: int
    rows: int
    width: int
    bitmap: str
    word: str


class ScTopology:
    def __init__(self, module='Sc', build_root=BUILD_ROOT):
        self.module, self.build_root = module, Path(build_root)
        self.observations, self.signals, self.widths = {}, {}, {}
        self.memories, self.registers, self.rtl_hashes = [], {}, {}
        self._visit(module, '')
        self.build_id = build_identity(self.build_root)
        expected = 16 if module == 'Sc' else 2
        if len(self.memories) != expected or any(m.rows != 128 for m in self.memories):
            raise ObservabilityBlocked(f'{module}: expected {expected} 128-row SRAMs')
        self.rows = 128
        self.completion_offset = self.rows + 1
        self.tables = tuple(path for _, path in table_instances(self.build_root)) if module == 'Sc' else ('',)

    def export(self, path, width, expression=None):
        alias = 'sc_observe_' + path.replace('.', '__')
        self.observations[alias] = (width, expression or path)
        self.signals[path], self.widths[path] = alias, width
        return alias

    def _visit(self, module, prefix):
        source = text(module, self.build_root)
        self.rtl_hashes[module] = hashlib.sha256(source.encode()).hexdigest()
        widths = {name: width for _, width, name in module_ports(module, self.build_root)}
        declarations = re.findall(
            r'^\s*(reg|wire|logic)\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*[;=]', source, re.M)
        for kind, high, low, name in declarations:
            widths[name] = int(high) - int(low) + 1 if high else 1
            if kind == 'reg':
                self.registers[prefix + name] = widths[name]
        for name, width in widths.items():
            if name in {'clock', 'reset'} or name.startswith(('bore', 'mbist', 'sigFrom')):
                continue
            if module == 'Sc':
                keep = re.match(r'(?:io_|s[012]_|s[01]ScReadValid|t[012]_|meta|debug|scThreshold)', name)
            else:
                keep = re.match(r'(?:io_|predictReadBankMaskNext$|trainReadBankMaskNext$|dirty_|shadowValid_|hitMask_|hitWritten|hitNotWritten|RW0_|_resetState$|_resetSet$|ren$|rckEn$|wckEn$|extra_reset$)', name)
            if keep:
                self.export(prefix + name, width)
        if module == 'Sc':
            # Some response vectors are inlined by firtool. Export their
            # actual generated mux RHS, not a model of the desired behavior.
            for family, index, expression in re.findall(
                    r's2_(bias|imli)PercsumRegs_(\d+)\s*<=\s*\{([^{};]+),\s*1\x27h1\};', source):
                expression = re.sub(r'\b[A-Za-z_]\w*\b',
                    lambda m: 'subject.' + m[0] if m[0] in widths else m[0], expression)
                self.export(f's1_{family}Resp_{index}_ctr_value', 6, '@(' + expression + ')')
            for table in range(2):
                for way in range(8):
                    generated = f's1_mergeResp_{table + 2}_{way}_ctr_value'
                    if generated not in widths:
                        raise ObservabilityBlocked('missing global response alias: ' + generated)
                    self.export(f's1_globalResp_{table}_{way}_ctr_value', 6, generated)
        if '_resetState' in widths and 'io_w_req_valid' in widths:
            for required in ('ren', 'io_w_req_ready', '_resetSet'):
                if required not in widths:
                    raise ObservabilityBlocked(f'{module}: missing {required}')
            self.export(prefix + 'ordinary_write_fire', 1,
                        f'@(subject.{prefix}io_w_req_valid && subject.{prefix}io_w_req_ready)')
        for high, low, name, first, last in re.findall(
                r'\breg\s*\[(\d+):(\d+)\]\s+(\w+)\s*\[(\d+):(\d+)\]', source):
            if name != 'Memory' or '.sram_' not in '.' + prefix:
                continue
            width, rows = int(high) - int(low) + 1, abs(int(last) - int(first)) + 1
            if min(int(first), int(last)) != 0:
                raise ObservabilityBlocked('nonzero SRAM base index')
            path = prefix + name
            bitmap = self.export(path + '_nonzero', rows, '@{' + ', '.join(
                f'(subject.{path}[{i}] != {width}\'d0)' for i in reversed(range(rows))) + '}')
            word = self.export(path + '_word', width, f'@subject.{path}[probe_memory_row % {rows}]')
            match = re.match(r'(.*?)(sram_(\d+))\.', prefix)
            if match is None:
                raise ObservabilityBlocked('unexpected SC SRAM hierarchy: ' + prefix)
            root = match[1] + match[2]
            self.memories.append(Memory(path, root, match[1].rstrip('.'), int(match[3]), rows, width, bitmap, word))
        for kind, instance in children(module, self.build_root):
            self._visit(kind, prefix + instance + '.')

    def name(self, path):
        if path not in self.signals:
            raise ObservabilityBlocked(f'{self.module}: missing signal {path}')
        return self.signals[path]

    def read(self, sample, path):
        return sample[self.name(path)]

    def paths(self, pattern):
        result = [p for p in self.signals if re.fullmatch(pattern, p)]
        if not result:
            raise ObservabilityBlocked(f'{self.module}: empty required group {pattern}')
        return result

    def save(self, directory):
        payload = {'module': self.module, 'build_root': str(self.build_root), 'build_id': self.build_id,
                   'rtl_hashes': self.rtl_hashes, 'tables': self.tables,
                   'memories': [asdict(m) for m in self.memories], 'observed_paths': self.widths,
                   'register_paths': self.registers}
        (Path(directory) / 'sc_topology.json').write_text(json.dumps(payload, indent=2) + '\n')


def make_sc_dut(directory, module='Sc'):
    from .bpu_rtl_dut import ModuleDut
    topology = ScTopology(module)
    dut = ModuleDut(module, directory, topology.observations, build_root=topology.build_root,
                    probe_inputs={'probe_memory_row': 7})
    topology.save(directory)
    return dut, topology
