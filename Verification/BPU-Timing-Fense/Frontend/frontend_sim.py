"""Simulator selection shared by shell entry points and the existing flat env.

This module deliberately has no env/toffee/native imports: it is also used before
pytest collection and by the parent process after VCS $finish exits Python.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from bpu8.artifacts import CURRENT_SOURCE



def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()

def simulator() -> str:
    value = os.getenv('TB_FRONTEND_SIM', 'verilator').strip().lower()
    if value not in {'verilator', 'vcs'}:
        raise ValueError('TB_FRONTEND_SIM must be verilator or vcs')
    return value


def build_root() -> Path:
    return Path(os.getenv('TB_DUT_BUILD_ROOT', str(Path(__file__).resolve().parents[4] / 'build-frontend'))).expanduser().resolve()


def pylib_path() -> Path:
    root = build_root()
    split = root / f'pylib-{simulator()}'
    # VCS may use the upstream layout or a separate user-selected build root.
    # Never fall back from a missing selected simulator to the other one.
    return split if split.is_dir() else root / 'pylib'


def library_path() -> Path:
    return pylib_path() / 'Frontend/libUTFrontend.so'


def validate_build(*, required: bool = False) -> dict:
    root = build_root()
    library = library_path()
    manifest = root / 'bpu_function_build.json'
    metadata = json.loads(manifest.read_text()) if manifest.is_file() else {}
    expected_source = os.getenv('TB_BPU8_SOURCE_ROOT') or os.getenv('TB_BPU_SOURCE_ROOT')
    if not expected_source and os.getenv('TB_ENABLE_DUT_TESTS') == '1':
        expected_source = str(CURRENT_SOURCE)
    if expected_source:
        actual_source = metadata.get('source_root')
        if not actual_source or Path(actual_source).resolve() != Path(expected_source).resolve():
            raise RuntimeError(f'Frontend source identity mismatch: expected={expected_source}, '
                               f'build={actual_source or "unrecorded"}: {manifest}')
    recorded_sim = metadata.get('simulator')
    if recorded_sim and recorded_sim != simulator():
        raise RuntimeError(f'Frontend simulator mismatch: selected={simulator()}, build={recorded_sim}: {manifest}')
    if required or simulator() == 'vcs':
        if not library.is_file() or not (library.parent / '__init__.py').is_file():
            raise RuntimeError(f'Compiled {simulator()} Frontend not found: {library}')
        if simulator() == 'vcs' and recorded_sim != 'vcs':
            raise RuntimeError(f'VCS requires bpu_function_build.json with simulator=vcs; rebuild the selected RTL: {root}')
    expected = metadata.get('dut_library_sha256')
    if expected and library.is_file() and file_sha256(library) != expected:
        raise RuntimeError(f'Frontend library differs from its build manifest: {library}')
    for name, expected in metadata.get('runtime_file_sha256', {}).items():
        path = root / name
        if not path.is_file() or file_sha256(path) != expected:
            raise RuntimeError(f'Frontend runtime differs from its build manifest: {path}')
    for name, expected in metadata.get('input_file_sha256', {}).items():
        path = Path(name)
        if not path.is_file() or file_sha256(path) != expected:
            raise RuntimeError(f'Frontend input differs from its build manifest: {path}')
    if simulator() == 'vcs' and not metadata.get('vcs_fsdb_runtime_hooks'):
        raise RuntimeError('Selected VCS build is missing the required FSDB runtime hooks; rebuild with build_bpu_function_observe.py --sim vcs')
    for name, expected in metadata.get('rtl_file_sha256', {}).items():
        path = root / 'rtl' / name
        if not path.is_file() or file_sha256(path) != expected:
            raise RuntimeError(f'Frontend RTL differs from its build manifest: {path}')
    for name, expected in metadata.get('source_file_sha256', {}).items():
        path = Path(metadata['source_root']) / name
        if not path.is_file() or file_sha256(path) != expected:
            raise RuntimeError(f'Frontend source differs from its build manifest: {path}')
    return metadata


def install_path() -> None:
    selected = str(pylib_path())
    if selected in sys.path:
        sys.path.remove(selected)
    sys.path.insert(0, selected)


def runtime_environment() -> dict[str, str]:
    environment = dict(os.environ)
    paths = [str(Path(__file__).resolve().parent), str(pylib_path())]
    if environment.get('PYTHONPATH'):
        paths.append(environment['PYTHONPATH'])
    environment['PYTHONPATH'] = os.pathsep.join(paths)
    if simulator() == 'vcs':
        validate_build(required=True)
        libs = environment.get('LD_PRELOAD', '').split(':')
        library = str(library_path())
        environment['LD_PRELOAD'] = ':'.join([library] + [x for x in libs if x and x != library])
        package = str(library_path().parent)
        environment['LD_LIBRARY_PATH'] = os.pathsep.join([package, environment.get('LD_LIBRARY_PATH', '')]).rstrip(os.pathsep)
    return environment


def relative_vpi_name(name: str) -> str:
    name = str(name)
    if name.startswith('TOP.'):
        name = name[4:]
    if name.startswith('Frontend_top.'):
        name = name[len('Frontend_top.'):]
    return name.replace('__Vtogcov__', '')



def vpi_array_elements(dut, name: str) -> list[str]:
    """Enumerate memory words through VPI; picker lists only array containers."""
    native = dut.dut
    handle = native.GetVPIHandleObj(name)
    if not handle:
        return []
    iterate = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)(int(native.GetVPIFuncPtr('vpi_iterate')))
    scan = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(int(native.GetVPIFuncPtr('vpi_scan')))
    get_string = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)(int(native.GetVPIFuncPtr('vpi_get_str')))
    # IEEE vpiMemoryWord=30, vpiReg=48, vpiNet=36, vpiFullName=3.
    for kind in (30, 48, 36):
        iterator = iterate(kind, handle)
        if not iterator:
            continue
        result = []
        while True:
            element = scan(iterator)
            if not element:
                break
            value = get_string(3, element)
            if value:
                result.append(value.decode())
        if result:
            return result
    return []

class _VpiValueUnion(ctypes.Union):
    _fields_ = [('string', ctypes.c_char_p), ('integer', ctypes.c_int),
                ('real', ctypes.c_double), ('pointer', ctypes.c_void_p)]


class _VpiValue(ctypes.Structure):
    _fields_ = [('format', ctypes.c_int), ('value', _VpiValueUnion)]


class VcsUnknownValueError(ValueError):
    """A VCS vector contains X/Z and cannot serve as two-state evidence."""


class _VcsVpiSignal:
    """Read VCS vectors directly, avoiding Picker's truncated VPI vector cache."""

    def __init__(self, dut, name, pin):
        self._pin = pin
        self._name = name
        native = dut.dut
        self._handle = native.GetVPIHandleObj(name)
        if not self._handle:
            raise RuntimeError(f'VCS VPI signal is unavailable: {name}')
        self._get_value = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(_VpiValue))(
            int(native.GetVPIFuncPtr('vpi_get_value')))

    def String(self):
        value = _VpiValue()
        value.format = 4  # IEEE vpiHexStrVal; supports arbitrary vector width.
        self._get_value(self._handle, ctypes.byref(value))
        if value.value.string is None:
            raise RuntimeError(f'VCS VPI did not return a value: {self._name}')
        return value.value.string.decode()

    @property
    def value(self):
        raw = self.String()
        if any(c in raw.lower() for c in 'xz'):
            raise VcsUnknownValueError(f'VCS VPI unknown bits in {self._name}: {raw}')
        return int(raw, 16)

    @value.setter
    def value(self, value):
        self._pin.value = value

    def __getattr__(self, name):
        return getattr(self._pin, name)


def install_vpi_adapter(dut) -> None:
    get_signal = dut.GetInternalSignal
    list_signals = dut.VPIInternalSignalList
    cache = {}

    def scalar(name):
        if name not in cache:
            pin = get_signal(name, use_vpi=True)
            # Picker's single-word VPI path remains valid. Its multiword
            # cache returned zero for 49-bit addresses and 112-bit SRAM words.
            cache[name] = _VcsVpiSignal(dut, name, pin) if pin.W() > 32 else pin
        return cache[name]

    def get(name, index=-1, is_array=False, use_vpi=False):
        relative = relative_vpi_name(name)
        if '.' not in relative and index < 0 and not is_array:
            pin = vars(dut).get(relative)
            if pin is not None:
                return pin
        if is_array:
            # Picker's VPI API accepts scalar elements, not MEM_DIRECT arrays.
            # Enumerate actual elaborated elements; never guess depth or width.
            names = list(list_signals(relative, 1))
            if not any('[' in str(name) for name in names):
                names = vpi_array_elements(dut, relative)
            elements = []
            for raw in names:
                candidate = relative_vpi_name(raw)
                if candidate.startswith(relative + '[') and candidate.endswith(']'):
                    try:
                        position = int(candidate[len(relative) + 1:-1])
                    except ValueError:
                        continue
                    elements.append((position, candidate))
            if not elements:
                raise RuntimeError(f'VCS VPI cannot enumerate required array {name}; retain array visibility in the selected RTL/tool build')
            return [scalar(element) for _, element in sorted(elements)]
        if index >= 0:
            relative += f'[{index}]'
        return scalar(relative)

    def names(prefix='', deep=99, use_vpi=False):
        # Existing white-box code compares fully qualified names.
        result = list_signals(relative_vpi_name(prefix), deep)
        return ['Frontend_top.' + relative_vpi_name(name) for name in result]

    dut.GetInternalSignal = get
    dut.GetInternalSignalList = names


def install_fsdb_adapter(dut) -> None:
    """The selected builder exports these tasks even with older picker versions."""
    library = ctypes.CDLL(str(library_path()), mode=ctypes.RTLD_GLOBAL)
    get_scope = library.svGetScopeFromName
    get_scope.argtypes = [ctypes.c_char_p]
    get_scope.restype = ctypes.c_void_p
    set_scope = library.svSetScope
    set_scope.argtypes = [ctypes.c_void_p]
    set_scope.restype = ctypes.c_void_p
    scope = get_scope(b'Frontend_top')
    if not scope:
        raise RuntimeError('VCS DPI scope Frontend_top is missing')

    def task(name, string_argument=False):
        function = getattr(library, name)
        function.argtypes = [ctypes.c_char_p] if string_argument else []
        function.restype = None
        def invoke(*args):
            set_scope(scope)
            return function(*(os.fsencode(x) for x in args))
        return invoke

    opened = task('xs_fe_wave_open', True)
    pause = task('xs_fe_wave_pause')
    resume = task('xs_fe_wave_resume')
    flush = task('xs_fe_wave_flush')
    dut._frontend_wave_paused = 0
    def set_wave(path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        opened(str(Path(path).resolve()))
        dut._frontend_wave_paused = 0
    def set_pause():
        pause()
        dut._frontend_wave_paused = 1
    def set_resume():
        resume()
        dut._frontend_wave_paused = 0
    dut.SetWaveform = set_wave
    dut.GetWaveFormat = lambda: 'fsdb'
    dut.FlushWaveform = flush
    dut.PauseWaveformDump = set_pause
    dut.ResumeWaveformDump = set_resume
    dut.WaveformPaused = lambda: dut._frontend_wave_paused


def prepare_vcs_coverage() -> Path:
    directory = Path(os.environ.get('TB_COVERAGE_DIR', str(build_root() / 'artifacts/coverage'))).resolve()
    destination = directory / 'Frontend.vdb'
    template_name = validate_build(required=True).get('vcs_coverage_template', 'pylib/Frontend/Frontend.vdb')
    template = build_root() / template_name
    if destination.exists():
        raise RuntimeError(f'VCS coverage output already exists; select a fresh run: {destination}')
    if not template.is_dir():
        raise RuntimeError(f'VCS coverage template missing: {template}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(template, destination)
    testdata = destination / 'snps/coverage/db/testdata'
    if testdata.exists():
        shutil.rmtree(testdata)
    return destination


_VCS_DUT = None
_VCS_FINISH = None
_VCS_ROOT = None


def cached_vcs_dut():
    if _VCS_DUT is not None and _VCS_ROOT != build_root():
        raise RuntimeError('Cannot load two VCS Frontend builds in one Python process')
    return _VCS_DUT


def register_vcs_dut(dut) -> None:
    global _VCS_DUT, _VCS_FINISH, _VCS_ROOT
    _VCS_DUT, _VCS_FINISH, _VCS_ROOT = dut, dut.Finish, build_root()
    # A generated __del__ calls $finish. Hold the DUT until pytest has written
    # its JUnit/outcome reports, then finalize once in pytest_unconfigure.
    type(dut).__del__ = lambda self: None


def clear_vcs_callbacks(dut) -> None:
    for name in ('ClearRisCallBacks', 'ClearFalCallBacks'):
        method = getattr(dut.xclock, name, None)
        if not callable(method):
            raise RuntimeError(f'VCS session reuse requires xspcomm XClock.{name}')
        method()
    dut.xclock.exceptions = None


def finish_vcs_session() -> None:
    global _VCS_FINISH
    finish = _VCS_FINISH
    _VCS_FINISH = None
    if finish is not None:
        finish()  # VCS may exit the host here; the parent checks the sentinel.


def finalize_vcs_evidence(process_returncode: int, status_file: Path) -> int:
    """Called in the parent, after VCS has closed its session-level VDB."""
    status = json.loads(status_file.read_text()) if status_file.is_file() else {}
    rc = process_returncode or int(status.get('pytest_exitstatus', 2))
    if not status.get('reports_complete'):
        rc = rc or 2
    root = os.getenv('TB_MODULE_RUN_ROOT')
    if root:
        from env.module_run_evidence import finish_frontend
        for ledger in sorted((Path(root) / 'proof/simulations').glob('*.json')):
            record = json.loads(ledger.read_text())
            if record.get('status') != 'PENDING_VCS_FINISH':
                continue
            testdata = Path(record['coverage']) / 'snps/coverage/db/testdata'
            if not any(p.is_file() and p.stat().st_size for p in testdata.rglob('*')):
                rc = rc or 2
            error = None if rc == 0 else f'VCS/pytest session failed, runtime coverage missing, or reports incomplete (exit={rc})'
            finish_frontend(ledger, observations=record.get('pending_observations'), error=error,
                            completion='VCS process exited after pytest reports; session VDB finalized')
            if json.loads(ledger.read_text()).get('status') != 'PASS':
                rc = rc or 2
    return rc
