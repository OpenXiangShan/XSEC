"""Instance-specific, read-only observations for the generated TAGE hierarchy."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from .bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, SOURCE_ROOT_PROVENANCE, module_ports


class ObservabilityBlocked(AssertionError):
    def __init__(self, message):
        super().__init__(f"OBSERVABILITY_BLOCKED: {message}")


def alias(path):
    return 'observe_' + path.replace('.', '__')


@lru_cache(maxsize=None)
def rtl_text(module, build_root=BUILD_ROOT):
    path = Path(build_root) / 'rtl' / (module + '.sv')
    if not path.is_file():
        raise ObservabilityBlocked(f'missing generated module {path}')
    return path.read_text()


@lru_cache(maxsize=None)
def children(module, build_root=BUILD_ROOT):
    return tuple(re.findall(r'^  (\w+) (\w+) \(', rtl_text(module, build_root), re.M))


@lru_cache(maxsize=None)
def scalar_widths(module, build_root=BUILD_ROOT):
    text = rtl_text(module, build_root)
    result = {name: width for _, width, name in module_ports(module, build_root)}
    for high, low, name in re.findall(r'^\s*(?:wire|reg|logic)\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*[;=]', text, re.M):
        result[name] = int(high) - int(low) + 1 if high else 1
    return result



def build_manifest_identity(build_root):
    """Bind legacy manifests or a successful enabled RTL generation receipt.

    New full-core builds use build-info.json rather than the old Frontend
    BUILD_MANIFEST.txt. Reject invalid/disabled receipts; neither file name
    nor source HEAD alone substitutes for the reachable RTL/source hashes.
    """
    root = Path(build_root).resolve()
    manifest = root / 'BUILD_MANIFEST.txt'
    if not manifest.is_file():
        manifest = (root / 'rtl').resolve().parent / 'BUILD_MANIFEST.txt'
    if manifest.is_file():
        return hashlib.sha256(manifest.read_bytes()).hexdigest()
    receipt = root / 'build-info.json'
    if not receipt.is_file():
        raise ObservabilityBlocked('a build manifest or successful enabled build-info.json is required')
    info = json.loads(receipt.read_text())
    if info.get('status') != 'success' or info.get('exit_status') != 0:
        raise ObservabilityBlocked('build-info.json does not describe successful RTL generation')
    if info.get('config') not in {'BPUFlushConfig', 'BPUFlushDefaultOnConfig'}:
        raise ObservabilityBlocked('TAGE campaign requires a HasBpuFlush=true build receipt')
    if root.parent != SOURCE_ROOT.resolve():
        raise ObservabilityBlocked('build-info.json source parent differs from selected source')
    if info.get('commit') != SOURCE_ROOT_PROVENANCE.get('source_head'):
        raise ObservabilityBlocked('build-info.json commit differs from selected source HEAD')
    return hashlib.sha256(receipt.read_bytes()).hexdigest()


@lru_cache(maxsize=None)
def build_identity(build_root=BUILD_ROOT):
    """The same identity for table, Tage and Frontend evidence in this build."""
    hashes = {}
    def visit(module):
        if module in hashes:
            return
        hashes[module] = hashlib.sha256(rtl_text(module, build_root).encode()).hexdigest()
        for kind, _ in children(module, build_root):
            if (Path(build_root) / 'rtl' / (kind + '.sv')).is_file():
                visit(kind)
    visit('Tage')
    if (Path(build_root) / 'rtl/FrontendTop.sv').is_file():
        visit('FrontendTop')
    source_dir = SOURCE_ROOT / 'src/main/scala/xiangshan/frontend/bpu'
    source_hashes = {str(p.relative_to(SOURCE_ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in sorted(source_dir.rglob('*.scala'))}
    manifest_hash = build_manifest_identity(build_root)
    provenance = {k: v for k, v in SOURCE_ROOT_PROVENANCE.items()
                  if k not in {'build_root', 'build_manifest_source', 'source_mismatch'}}
    return hashlib.sha256(json.dumps({'rtl': hashes, 'source': source_hashes,
                                     'manifest_sha256': manifest_hash,
                                     'provenance': provenance}, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Memory:
    path: str
    rows: int
    width: int
    role: str
    table: str
    bank: int
    way: int
    bitmap: str
    word: str


@dataclass(frozen=True)
class Table:
    path: str
    module: str
    sets: int
    banks: int
    ways: int
    entry_counter_width: int
    useful_counter_width: int
    tag_width: int
    queue_depth: int


class TageTopology:
    """Compile cache keys may repeat; every instantiated path is retained."""
    def __init__(self, module='Tage', build_root=BUILD_ROOT):
        self.module, self.build_root = module, Path(build_root)
        self.observations = {}
        self.signals = {}  # exact relative path -> output alias
        self._path_cache = {}
        self.widths = {}
        self.nodes = {}
        self.tables = []
        self.memories = []
        self.rtl_hashes = {}
        self.mbist_lanes = {}
        self._visit(module, '', (), {name: name for direction, _, name in module_ports(module, self.build_root) if direction == 'input'})
        if not self.tables or not self.memories:
            raise ObservabilityBlocked(f'{module}: no TAGE table/storage instances')
        self.entry_rows = max(m.rows for m in self.memories if m.role == 'entry')
        self.logical_sets = max(t.sets for t in self.tables)
        self.completion_offset = max(self.entry_rows, self.logical_sets) + 1
        # This hash includes all reachable modules, not only the Tage shell.
        self.build_id = build_identity(self.build_root)

    def _export(self, path, width, expression=None):
        self._path_cache.clear()
        name = alias(path)
        self.observations[name] = (width, expression or path)
        self.signals[path] = name
        self.widths[path] = width
        return name

    def _visit(self, module, prefix, ancestors, bindings):
        if module in ancestors:
            raise ObservabilityBlocked(f'recursive module {module}')
        text = rtl_text(module, self.build_root)
        self.rtl_hashes[module] = hashlib.sha256(text.encode()).hexdigest()
        path = prefix.rstrip('.')
        self.nodes[path] = module
        role_node = (module == self.module or 'TageTable' in module or
                     any(part.startswith(('tage_entry_', 'tage_useful_')) for part in path.split('.')))
        widths = scalar_widths(module, self.build_root)
        if re.search(r'(?:^|\.)tage_(?:entry|useful)_sram_bank\d+_way\d+$', path):
            self.mbist_lanes[path] = {name: bindings[name] for name in bindings if name.startswith('boreChildrenBd_')}
        if 'TageTable' in module:
            bank_width = widths['io_writeReq_bits_bankMask']
            way_width = widths['io_writeReq_bits_wayMask']
            qnodes = [kind for kind, inst in children(module, self.build_root)
                      if inst.startswith('tage_useful_write_buffer_')]
            if not qnodes:
                raise ObservabilityBlocked(f'{path}: no useful queue')
            qwidth = scalar_widths(qnodes[0], self.build_root)['enq_ptr_value']
            self.tables.append(Table(path, module, 1 << widths['io_writeReq_bits_setIdx'],
                bank_width, way_width, widths['io_writeReq_bits_entries_0_takenCtr_value'],
                widths['io_writeReq_bits_usefulCtrs_0_value'], widths['io_writeReq_bits_entries_0_tag'],
                1 << qwidth))
        if role_node:
            for name, width in widths.items():
                # Avoid exporting opaque temporary datapath wires at the Tage top.
                if module == 'Tage' and not re.match(
                    r'(?:io_|s[012]_|t[0123]_|hasProvider|hasAlt|useAltOnNaVec_|usefulReset|provider|alt)', name):
                    continue
                if name in {'clock', 'reset'} or name.startswith(('bore', 'mbist')):
                    continue
                if module != 'Tage' and not re.match(
                    r'(?:io_|RW0_|usefulReset|dirty_|shadowValid_|enq_ptr_value|deq_ptr_value|maybe_full$|empty$|_resetState$|_resetSet$|finalRamWen$|[wr]ckEn$|extra_reset$)', name):
                    continue
                self._export(prefix + name, width)
            if '_resetState' in widths and 'io_w_req_valid' in widths:
                ready = 'io_w_req_ready' if 'io_w_req_ready' in widths else None
                if ready and 'tage_entry_sram_' in path:
                    self._export(prefix + 'ordinary_write_fire', 1,
                        f'@(subject.{prefix}io_w_req_valid && subject.{prefix}{ready} && !subject.{prefix}_resetState)')
                # Physical scan controls, selected after reset/MBIST arbitration.
                for name in ('finalRamWen', 'wckEn', '_resetState', '_resetSet'):
                    if name in widths:
                        self._export(prefix + name, widths[name])
        if module == 'Tage':
            if 's1_fire' not in self.signals:
                self._export('s1_fire', widths['io_stageCtrl_s1_fire'], '@subject.io_stageCtrl_s1_fire')
            # FIRRTL inlines s1_readResp. Observe the actual generated RHS
            # captured by S2 rather than reconstructing the intended mux.
            for name, expression in re.findall(r'\b(s2_readResp_\w+)\s*<=\s*([^;]+);', text):
                if 'io_bpuFlushing' not in expression or 's1_readRespValid' not in expression:
                    continue
                expression = re.sub(r'\b[A-Za-z_]\w*\b',
                    lambda m: 'subject.' + m[0] if m[0] in widths else m[0], expression)
                self._export(name.replace('s2_', 's1_', 1), widths[name], '@(' + expression + ')')
        for high, low, name, first, last in re.findall(
            r'\breg\s*\[(\d+):(\d+)\]\s+(\w+)\s*\[(\d+):(\d+)\]', text):
            if name != 'Memory':
                continue
            lane = re.search(r'(?:^|\.)(tage_(entry|useful)_sram_bank(\d+)_way(\d+))', path)
            if not lane:
                continue
            width = int(high) - int(low) + 1
            rows = abs(int(last) - int(first)) + 1
            if min(int(first), int(last)) != 0:
                raise ObservabilityBlocked('nonzero SRAM array base needs explicit index mapping')
            mem_path = prefix + name
            bitmap = self._export(mem_path + '_nonzero', rows, '@{' + ', '.join(
                f'(subject.{mem_path}[{i}] != {width}\'d0)' for i in reversed(range(rows))) + '}')
            word = self._export(mem_path + '_word', width,
                f'@subject.{mem_path}[probe_memory_row % {rows}]')
            table_path = path[:lane.start()].rstrip('.')
            self.memories.append(Memory(mem_path, rows, width, lane[2], table_path,
                                        int(lane[3]), int(lane[4]), bitmap, word))
        for kind, instance in children(module, self.build_root):
            if (self.build_root / 'rtl' / (kind + '.sv')).is_file():
                block = re.search(r'^  ' + re.escape(kind) + r' ' + re.escape(instance) + r' \(([\s\S]*?)^  \);', text, re.M)
                connections = dict(re.findall(r'\.(\w+)\s*\(\s*(\w+)\s*\)', block[1])) if block else {}
                child_bindings = {pin: bindings[signal] for pin, signal in connections.items() if signal in bindings}
                self._visit(kind, prefix + instance + '.', ancestors + (module,), child_bindings)

    def name(self, path):
        if path not in self.signals:
            raise ObservabilityBlocked(f'{self.module}: required signal missing: {path}')
        return self.signals[path]

    def read(self, sample, path):
        return sample[self.name(path)]

    def paths(self, pattern):
        # The hierarchy is fixed while simulating. Reusing group discovery
        # avoids re-running thousands of regex matches for every edge. Keep
        # sample reads and assertions unchanged, and invalidate on export.
        if pattern not in self._path_cache:
            matches = tuple(p for p in self.signals if re.fullmatch(pattern, p))
            if not matches:
                raise ObservabilityBlocked(f'{self.module}: required group missing: {pattern}')
            self._path_cache[pattern] = matches
        # Preserve the original list API without exposing the cached group to
        # mutation by a caller.
        return list(self._path_cache[pattern])

    def table_prefix(self, table):
        return table.path + '.' if table.path else ''

    def storage(self, table=None, role=None):
        return [m for m in self.memories if (table is None or m.table == table.path)
                and (role is None or m.role == role)]

    def save(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        data = {'module': self.module, 'build_id': self.build_id,
                'source': SOURCE_ROOT_PROVENANCE, 'rtl_hashes': self.rtl_hashes,
                'tables': [asdict(t) for t in self.tables],
                'memories': [asdict(m) for m in self.memories],
                'completion_offset': self.completion_offset, 'observed_paths': self.widths}
        data['observation_expressions'] = {name: expression for name, (_, expression) in self.observations.items()
                                           if expression.startswith('@')}
        sources = SOURCE_ROOT / 'src/main/scala/xiangshan/frontend/bpu'
        data['source_hashes'] = {str(p.relative_to(SOURCE_ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                 for p in sorted(sources.rglob('*.scala'))} if sources.is_dir() else {}
        (directory / 'tage_topology.json').write_text(json.dumps(data, indent=2) + '\n')
        return data


def table_instances(build_root=BUILD_ROOT):
    return tuple((kind, name) for kind, name in children('Tage', build_root) if re.fullmatch(r'tables_\d+', name))


def normal_observations(topology):
    """Normal update cases need results and storage, not the full scan wiring."""
    memories = {name for memory in topology.memories for name in (memory.bitmap, memory.word)}
    paths_by_name = {name: path for path, name in topology.signals.items()}
    return {name: value for name, value in topology.observations.items() if name in memories or re.fullmatch(
        r'(?:t0_fire|t0_useMeta|t3_cfiUseAltOnNaIdxVec_0|t3_trainInfoVec_0_.*|t3_(?:fire|needAllocate|allocate.*|canAllocate.*|usefulResetStart)|useAltOnNaVec_\d+_value|usefulResetCtr_value)',
        paths_by_name.get(name, ''))}
