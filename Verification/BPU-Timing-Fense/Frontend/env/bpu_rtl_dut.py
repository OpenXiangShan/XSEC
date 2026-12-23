"""Compile a real generated BPU module with read-only verification outputs.

The wrapper is generated in the selected artifact directory. It exports existing
registers without overriding their values or changing the production RTL.
Inputs and widths come from the selected generated module, not guessed pins.
"""
from __future__ import annotations

import gzip
from collections import OrderedDict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import selectors
import time
import uuid
from bpu8.artifacts import CURRENT_SOURCE, selected_module_build
from bpu8.rtl import module_ports as _read_module_ports


WORKSPACE = Path(__file__).resolve().parents[6]
BUILD_ROOT = Path(os.getenv("TB_BPU_RTL_BUILD_ROOT") or selected_module_build()).resolve()



def _module_environment():
    """Keep VCS's Python-only preload out of standalone Verilator processes."""
    environment = dict(os.environ)
    if environment.get('TB_FRONTEND_SIM', '').lower() == 'vcs':
        import frontend_sim
        selected = str(frontend_sim.library_path())
        package = str(frontend_sim.library_path().parent)
        directories = [p for p in environment.get('LD_LIBRARY_PATH', '').split(os.pathsep) if p and p != package]
        if directories:
            environment['LD_LIBRARY_PATH'] = os.pathsep.join(directories)
        else:
            environment.pop('LD_LIBRARY_PATH', None)
        preloads = [p for p in re.split(r'[:\s]+', environment.get('LD_PRELOAD', '')) if p and p != selected]
        if preloads:
            environment['LD_PRELOAD'] = ':'.join(preloads)
        else:
            environment.pop('LD_PRELOAD', None)
    return environment

def _manifest_source_root(build_root: Path) -> Path | None:
    """Read the frozen source worktree from the build manifest, when present."""
    current_manifest = build_root / 'bpu8-build.json'
    if current_manifest.is_file():
        metadata = json.loads(current_manifest.read_text())
        if metadata.get('schema') == 'bpu8-build/v1':
            return Path(metadata['source_root']).resolve()
    observation_manifest = build_root / 'bpu_function_build.json'
    if observation_manifest.is_file():
        metadata = json.loads(observation_manifest.read_text())
        return Path(metadata['source_root']).resolve()
    build_info = build_root / "build-info.json"
    if build_info.is_file():
        metadata = json.loads(build_info.read_text())
        if metadata.get('status') == 'success' and _has_bpu_source(build_root.parent):
            return build_root.parent.resolve()
    manifest = build_root / "BUILD_MANIFEST.txt"
    if not manifest.is_file() and (build_root / "rtl").is_dir():
        manifest = (build_root / "rtl").resolve().parent / "BUILD_MANIFEST.txt"
    if not manifest.is_file():
        return None
    match = re.search(r"^Isolated source worktree:\s*(.+?)\s*$", manifest.read_text(), re.M)
    return Path(match.group(1)).resolve() if match else None


def _git_head(path: Path) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _has_bpu_source(path: Path) -> bool:
    return any((path / rel).is_file() for rel in (
        "src/main/scala/xiangshan/frontend/bpu/Bpu.scala",
        "src/main/scala/xiangshan/frontend/BPU.scala",
    ))


def _resolve_source_root() -> Path:
    """Bind static source checks to the same frozen tree as the generated DUT.

    A stale TB_BPU_SOURCE_ROOT must not silently pair the flattened checkout
    with an RTL build generated from the legacy BPU tree.
    """
    manifest_root = _manifest_source_root(BUILD_ROOT)
    explicit = Path(os.environ["TB_BPU_SOURCE_ROOT"]).resolve() if os.getenv("TB_BPU_SOURCE_ROOT") else None
    if manifest_root and _has_bpu_source(manifest_root):
        manifest_head = _git_head(manifest_root)
        explicit_head = _git_head(explicit) if explicit else None
        if explicit and explicit_head and manifest_head and explicit_head != manifest_head:
            # Keep the build/source pair coherent; expose the mismatch for the
            # provenance helper instead of using the stale explicit path.
            os.environ.setdefault("TB_BPU_SOURCE_MISMATCH", f"{explicit}:{explicit_head}!={manifest_root}:{manifest_head}")
        return manifest_root
    for candidate in (explicit, CURRENT_SOURCE):
        if candidate and _has_bpu_source(candidate):
            return candidate
    return manifest_root or explicit or CURRENT_SOURCE


SOURCE_ROOT = _resolve_source_root()
SOURCE_ROOT_PROVENANCE = {
    "source_root": str(SOURCE_ROOT),
    "source_head": _git_head(SOURCE_ROOT),
    "build_root": str(BUILD_ROOT),
    "build_manifest_source": str(_manifest_source_root(BUILD_ROOT) or ""),
    "source_mismatch": os.getenv("TB_BPU_SOURCE_MISMATCH"),
}


def module_artifact_directory(factory, name: str, *, proof_env: str | None = None) -> Path:
    """Keep simulation evidence beside the selected run's other artifacts."""
    root = os.getenv(proof_env) if proof_env else None
    root = root or os.getenv("TB_BPU_ARTIFACT_DIR")
    if not root:
        for variable, basename in (("TB_COVERAGE_DIR", "coverage"),
                                   ("TB_WAVEFORM_DIR", "waveforms"),
                                   ("TB_REG_LOG_DIR", "logs"), ("TB_FUNCOV_DIR", "funcov")):
            value = os.getenv(variable)
            if value and Path(value).resolve().name == basename:
                root = str(Path(value).resolve().parent / "proof")
                break
    if not root:
        return factory.mktemp(name)
    directory = Path(root).resolve()
    worker = os.getenv('PYTEST_XDIST_WORKER')
    if worker:
        directory = directory / worker
    directory.mkdir(parents=True, exist_ok=True)
    if proof_env:
        os.environ.setdefault(proof_env, str(directory))
    return directory / name


def _finalization_timeout(large_artifacts: bool) -> float | None:
    seconds = float(os.getenv("TB_BPU_CLOSE_TIMEOUT_SECS", "300" if large_artifacts else "30"))
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("TB_BPU_CLOSE_TIMEOUT_SECS must be finite and >= 0 (0 waits indefinitely)")
    return seconds or None


def instance_modules(parent: str, instance_pattern: str, build_root: Path = BUILD_ROOT) -> tuple[str, ...]:
    text = (build_root / "rtl" / f"{parent}.sv").read_text()
    modules = tuple(kind for kind, name in re.findall(r"^  (\w+) (\w+) \(", text, re.M)
                    if re.fullmatch(instance_pattern, name))
    assert modules, f"{parent}: no generated instance matches {instance_pattern}"
    return tuple(dict.fromkeys(modules))


def module_ports(module: str, build_root: Path = BUILD_ROOT) -> list[tuple[str, int, str]]:
    return _read_module_ports(module, build_root)


def scalar_observations(module: str, patterns: tuple[str, ...], build_root: Path = BUILD_ROOT) -> dict[str, tuple[int, str]]:
    """Export matching scalar registers/wires; fail on a missing required group."""
    text = (build_root / "rtl" / f"{module}.sv").read_text()
    declarations = re.findall(r"^\s*(?:reg|wire)\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*[;=]", text, re.M)
    result = {}
    for pattern in patterns:
        matches = [(high, low, name) for high, low, name in declarations if re.fullmatch(pattern, name)]
        if not matches:
            raise AssertionError(f"{module}: no retained scalar matches {pattern}")
        for high, low, name in matches:
            result["observe_" + name] = (int(high) - int(low) + 1 if high else 1, name)
    return result


def memory_observations(module: str, build_root: Path = BUILD_ROOT, *, boundary_rows=False) -> dict[str, tuple[int, str]]:
    """One nonzero bit per physical row, covering every bit of every SRAM."""
    result = {}

    def visit(kind: str, prefix: str, ancestors: tuple[str, ...]) -> None:
        assert kind not in ancestors, f"recursive RTL hierarchy: {ancestors + (kind,)}"
        path = build_root / "rtl" / f"{kind}.sv"
        if not path.is_file():
            return
        text = path.read_text()
        if kind.startswith("SRAMTemplate") and "io_w_req_valid" in text:
            ports = {name for _, _, name in module_ports(kind, build_root)}
            # Read and write ready ports are optimized independently. SC
            # retains write ready while its unused read ready is removed.
            if "io_w_req_ready" in ports:
                write_ready = f"subject.{prefix}io_w_req_ready"
            else:
                assert re.search(r"\breg\s+_resetState\s*;", text), f"{kind}: no write acceptance observation"
                write_ready = f"!subject.{prefix}_resetState"
            result["observe_write_handshake_" + str(len(result))] = (
                1, f"@(subject.{prefix}io_w_req_valid && {write_ready})"
            )
            if "io_r_req_ready" in ports:
                read_accept = f"subject.{prefix}io_r_req_valid && subject.{prefix}io_r_req_ready"
            elif re.search(r"\bwire\s+ren\s*=", text):
                # Use the retained normal-read enable, before the MBIST mux.
                read_accept = f"subject.{prefix}ren"
            else:
                # uTAGE removes both ready ports and inlines this condition.
                assert re.search(r"\breg\s+_resetState\s*;", text), f"{kind}: no read acceptance observation"
                read_accept = (f"subject.{prefix}io_r_req_valid && "
                               f"!subject.{prefix}io_w_req_valid && !subject.{prefix}_resetState")
            result["observe_read_handshake_" + str(len(result))] = (
                1, f"@({read_accept})"
            )
        if "WriteBuffer" in kind or "BypassShadowBuffer" in kind:
            for high, low, name in re.findall(r"^\s*reg\s*(?:\[(\d+):(\d+)\])?\s+(\w+)\s*;", text, re.M):
                if re.fullmatch(r"(?:dirty|shadowValid)_.*|statusEntries_\d+_(?:valid|dirty)", name):
                    result["observe_buffer_" + str(len(result)) + "_" + name] = (
                        int(high) - int(low) + 1 if high else 1, prefix + name
                    )
        for high, low, name, first, last in re.findall(
            r"\breg\s*\[(\d+):(\d+)\]\s+(\w+)\s*\[(\d+):(\d+)\]", text
        ):
            # A Queue's Mem payload is intentionally not context-cleared.
            # Only SRAM macro storage is part of the physical scan contract.
            if name != "Memory" or not any(token in prefix.lower() for token in ("sram", "ittage_table")):
                continue
            width = int(high) - int(low) + 1
            indices = range(min(int(first), int(last)), max(int(first), int(last)) + 1)
            terms = [f"(subject.{prefix}{name}[{i}] != {width}'d0)" for i in reversed(indices)]
            index = sum(name.startswith("observe_memory_") for name in result)
            result["observe_memory_" + str(index)] = (len(indices), "@{" + ", ".join(terms) + "}")
            if boundary_rows:
                for label, row in (('first', min(indices)), ('last', max(indices))):
                    result[f'observe_boundary_memory_{index}_{label}'] = (width, f'{prefix}{name}[{row}]')
        for child, instance in re.findall(r"^  (\w+) (\w+) \(", text, re.M):
            if child not in {"if", "for", "case"}:
                visit(child, prefix + instance + ".", ancestors + (kind,))

    visit(module, "", ())
    assert any(name.startswith("observe_memory_") for name in result), f"{module}: no physical Memory arrays found"
    return result


class ModuleDut:
    """Sample before/after each edge using a standalone Verilator build.

    Coverage and FST waveforms are enabled by default. TB_ENABLE_DUT_COVERAGE
    and TB_ENABLE_FST_DUMP can disable them. Each run exports to TB_COVERAGE_DIR
    and TB_WAVEFORM_DIR (or directory/coverage and directory/waveforms).
    A per-instance coverage_directory keeps verification RTL copies separate.
    """

    def __init__(self, module: str, directory: Path, observations: dict[str, tuple[int, str]], *, build_root: Path = BUILD_ROOT, probe_inputs=None, coverage_directory: Path | None = None):
        self.module = module
        self.simulator = os.getenv('TB_MODULE_SIM', 'verilator').lower()
        if self.simulator not in {'vcs', 'verilator'}:
            raise ValueError('TB_MODULE_SIM must be vcs or verilator')
        self.directory = directory
        self.run_index = 0
        self.build_root = build_root
        self.coverage_directory = Path(coverage_directory).resolve() if coverage_directory is not None else None
        self.coverage_enabled = os.getenv("TB_ENABLE_DUT_COVERAGE", "1").strip().lower() in {"1", "true", "on", "yes"}
        self.waveform_enabled = os.getenv("TB_ENABLE_FST_DUMP", "1").strip().lower() in {"1", "true", "on", "yes"}
        self._coverage_prefix = f"{module}_{uuid.uuid4().hex}"
        ports = module_ports(module, build_root)
        self.probe_inputs = dict(probe_inputs or {})
        if self.probe_inputs.keys() & {name for _, _, name in ports}:
            raise AssertionError("verification probe inputs collide with DUT ports")
        ports += [("input", width, name) for name, width in self.probe_inputs.items()]
        self.inputs = {name: width for direction, width, name in ports if direction == "input" and name != "clock"}
        self.outputs = {name: width for direction, width, name in ports
                        if direction == "output" and name.startswith("io_")}
        if "clock" not in {name for _, _, name in ports}:
            raise AssertionError(f"{module} has no clock")
        self.outputs.update({name: width for name, (width, _) in observations.items()})
        self._build(ports, observations)

    def _build(self, ports, observations):
        self.directory.mkdir(parents=True, exist_ok=True)
        # Verilator encodes '__' in public C++ identifiers. Keep the external
        # Python/sample names, but give every wrapper pin a simple identifier
        # that is identical in SystemVerilog and C++.
        names = [name for _, _, name in ports] + list(observations)
        if len(names) != len(set(names)):
            raise AssertionError("observation names collide with DUT/probe ports")
        self.wrapper_ports = {name: f"bpuPin{index}" for index, name in enumerate(names)}
        wire = self.wrapper_ports
        declarations = [f"{direction} logic [{width - 1}:0] {wire[name]}" for direction, width, name in ports]
        declarations += [f"output wire [{width - 1}:0] {wire[name]}" for name, (width, _) in observations.items()]
        connections = ", ".join(f".{name}({wire[name]})" for _, _, name in ports if name not in self.probe_inputs)
        wrapper = "module BpuFunctionDut(\n" + ",\n".join(declarations) + ");\n"
        wrapper += f"{self.module} subject({connections});\n"
        assignments = []
        for name, (_, path) in observations.items():
            expression = path[1:] if path.startswith('@') else 'subject.' + path
            # Probe selectors refer to wrapper inputs, while all subject
            # references must retain the production hierarchy names.
            for probe in self.probe_inputs:
                expression = re.sub(r'(?<![\w.])' + re.escape(probe) + r'\b', wire[probe], expression)
            assignments.append(f"assign {wire[name]} = {expression};")
        wrapper += "\n".join(assignments)
        wrapper += "\nendmodule\n"
        (self.directory / "BpuFunctionDut.sv").write_text(wrapper)
        if self.simulator == 'vcs':
            from .vcs_module_backend import build
            build(self, ports, observations)
            return
        loads = []
        for name, width in self.inputs.items():
            loads.append('if (!(std::cin >> value)) return finish();')
            if width <= 64:
                loads.append(f'dut.{wire[name]} = std::stoull(value, nullptr, 16);')
            else:
                for word in range((width + 31) // 32):
                    loads.append(f'dut.{wire[name]}[{word}] = limb(value, {word});')
        writes = []
        for name, width in self.outputs.items():
            if width <= 64:
                writes.append(f'std::cout << std::hex << uint64_t(dut.{wire[name]}) << " ";')
            else:
                writes.append('std::cout << std::hex << std::setfill(\'0\');')
                for word in reversed(range((width + 31) // 32)):
                    writes.append(f'std::cout << std::setw(8) << dut.{wire[name]}[{word}];')
                writes.append('std::cout << " ";')
        cpp = '''#include "VBpuFunctionDut.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif
#if VM_TRACE
#include "verilated_fst_c.h"
#endif
#include <iostream>
#include <iomanip>
#include <string>
uint32_t limb(const std::string& value, unsigned word) {
    if (value.size() <= word * 8) return 0;
    auto end = value.size() - word * 8;
    auto begin = end > 8 ? end - 8 : 0;
    return std::stoul(value.substr(begin, end - begin), nullptr, 16);
}
int main(int argc, char** argv) {
    VerilatedContext context;
    context.commandArgs(argc, argv);
#if VM_TRACE
    context.traceEverOn(true);
#endif
    VBpuFunctionDut dut(&context);
#if VM_TRACE
    VerilatedFstC trace;
    dut.trace(&trace, 99);
    trace.open(argc > 2 ? argv[2] : "waveform.fst");
    if (!trace.isOpen()) {
        std::cerr << "Cannot open FST waveform file\\n";
        return 1;
    }
#endif
    auto dump = [&]() {
#if VM_TRACE
        trace.dump(context.time());
#endif
    };
    auto finish = [&]() {
        dut.final();
#if VM_TRACE
        trace.close();
#endif
#if VM_COVERAGE
        context.coveragep()->write(argc > 1 ? argv[1] : "coverage.dat");
#endif
        return 0;
    };
    std::string value;
    auto sample = [&]() {
''' + "\n".join(writes) + '''
        std::cout << "\\n" << std::flush;
    };
    while (true) {
''' + "\n".join(loads) + '''
        dut.CLOCK_PIN = 0; dut.eval(); dump(); sample();
        context.timeInc(1); dut.CLOCK_PIN = 1; dut.eval(); dump(); sample();
        context.timeInc(1); dut.CLOCK_PIN = 0; dut.eval(); dump();
        context.timeInc(1);
    }
}
'''
        cpp = cpp.replace('dut.CLOCK_PIN', 'dut.' + wire['clock'])
        (self.directory / "main.cpp").write_text(cpp)
        rtl = self.build_root / "rtl"
        command = [
            "verilator", "--cc", "--exe", "--build", "-j", os.getenv("TB_BPU_BUILD_JOBS", "2"),
            "--top-module", "BpuFunctionDut", "--Mdir", str(self.directory / "obj"),
            "-Wno-fatal", "--assert", "-y", str(rtl), "+libext+.sv",
            str(self.directory / "BpuFunctionDut.sv"), str(rtl / f"{self.module}.sv"),
            str(self.directory / "main.cpp"),
        ]
        if self.coverage_enabled:
            command.append("--coverage")
        if self.waveform_enabled:
            command.append("--trace-fst")
        (self.directory / "build_command.json").write_text(json.dumps(command, indent=2) + "\n")
        # Clang PCH files embed their temporary build path. A shared ccache
        # entry from a deleted pytest directory is not relocatable.
        build_environment = dict(_module_environment(), CCACHE_DISABLE="1")
        from bpu8.model_reuse import reuse
        reused = reuse(self)
        try:
            if reused:
                result = subprocess.CompletedProcess(command, 0, stdout=(
                    "Compilation reused from an identical archived model; simulation is rerun.\n"
                    + json.dumps(reused, indent=2) + "\n"))
            else:
                result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        timeout=int(os.getenv("TB_BPU_BUILD_TIMEOUT_SECS", "1800")), env=build_environment)
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or b""
            if isinstance(output, bytes):
                output = output.decode(errors="replace")
            (self.directory / "build.log").write_text(output)
            raise
        (self.directory / "build.log").write_text(result.stdout)
        if result.returncode:
            raise AssertionError(f"{self.module} compilation failed; {self.directory / 'build.log'}\n{result.stdout[-5000:]}")
        self.binary = self.directory / "obj/VBpuFunctionDut"
        source_root = _manifest_source_root(self.build_root)
        if source_root is None and self.build_root.resolve() == BUILD_ROOT.resolve():
            source_root = SOURCE_ROOT
        (self.directory / "interface.json").write_text(json.dumps({
            "module": self.module, "rtl_root": str(rtl),
            "source_root": str(source_root) if source_root else None,
            "module_sha256": hashlib.sha256((rtl / f"{self.module}.sv").read_bytes()).hexdigest(),
            "observations": observations, "wrapper_ports": self.wrapper_ports, "command": command,
            "coverage_enabled": self.coverage_enabled,
            "coverage_directory_override": str(self.coverage_directory) if self.coverage_directory is not None else None,
            "waveform_enabled": self.waveform_enabled, "waveform_format": "fst",
            "source_provenance": {
                "source_root": str(source_root) if source_root else None,
                "source_head": _git_head(source_root) if source_root else None,
                "build_root": str(self.build_root.resolve()),
                "build_manifest_source": str(_manifest_source_root(self.build_root) or ""),
            },
            "artifact_environment": {key: value for key, value in os.environ.items()
                                     if key.startswith("TB_")},
        }, indent=2))

    def _simulation_command(self, prefix: str):
        command = [str(self.binary)]
        coverage = None
        if self.coverage_enabled:
            directory = self.coverage_directory or Path(os.getenv("TB_COVERAGE_DIR", str(self.directory / "coverage"))).resolve()
            directory.mkdir(parents=True, exist_ok=True)
            coverage = directory / f"{self._coverage_prefix}_{prefix}{'.vdb' if self.simulator == 'vcs' else '.dat'}"
        waveform = None
        if self.waveform_enabled:
            directory = Path(os.getenv("TB_WAVEFORM_DIR", str(self.directory / "waveforms"))).resolve()
            directory.mkdir(parents=True, exist_ok=True)
            waveform = directory / f"{self._coverage_prefix}_{prefix}{'.fsdb' if self.simulator == 'vcs' else '.fst'}"
        command += [str(coverage) if coverage is not None else "",
                    str(waveform) if waveform is not None else ""]
        if self.simulator == 'vcs':
            from .vcs_module_backend import command as vcs_command
            command = vcs_command(self, coverage, waveform)
        (self.directory / f"{prefix}.artifacts.json").write_text(json.dumps({
            "module": self.module, "command": command,
            "coverage": str(coverage) if coverage is not None else None,
            "waveform": str(waveform) if waveform is not None else None,
        }, indent=2) + "\n")
        from .module_run_evidence import start_simulation
        start_simulation(self, self.directory / prefix, coverage, waveform)
        return command, coverage, waveform

    def _check_coverage(self, path):
        if path is not None and self.simulator == 'vcs':
            if not list((path / 'snps/coverage/db/testdata').glob('*/line.verilog.data.xml')):
                raise AssertionError(f'{self.module}: VCS runtime line data missing: {path}')
            return
        if path is not None and (not path.is_file() or path.stat().st_size == 0):
            raise AssertionError(f"{self.module}: simulator did not export coverage: {path}")

    def _check_waveform(self, path):
        if path is not None and (not path.is_file() or path.stat().st_size == 0):
            raise AssertionError(f"{self.module}: simulator did not export waveform: {path}")

    def run(self, cycles: list[dict[str, int]]) -> list[tuple[dict[str, int], dict[str, int]]]:
        self.run_index += 1
        (self.directory / f"stimulus_{self.run_index:04d}.json").write_text(
            json.dumps({"module": self.module, "cycles": cycles}, indent=2) + "\n"
        )
        rows = []
        for inputs in cycles:
            unknown = inputs.keys() - self.inputs.keys()
            if unknown:
                raise AssertionError(f"{self.module}: input ports absent from generated RTL: {sorted(unknown)}")
            for name, value in inputs.items():
                if not 0 <= value < 1 << self.inputs[name]:
                    raise ValueError(f"{name}={value} exceeds {self.inputs[name]} bits")
            rows.append(" ".join(f"{inputs.get(name, 0):x}" for name in self.inputs))
        prefix = self.directory / f"run_{self.run_index:04d}"
        command, coverage, waveform = self._simulation_command(prefix.name)
        started = time.monotonic()
        result = None
        timed_out = False
        try:
            result = subprocess.run(command, input="\n".join(rows) + "\n", text=True,
                                    capture_output=True, env=_module_environment(),
                                    timeout=_finalization_timeout(self.coverage_enabled or self.waveform_enabled))
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            result = exc
            raise
        finally:
            if result is not None:
                for name in ("stdout", "stderr"):
                    data = getattr(result, name) or ""
                    if isinstance(data, bytes):
                        data = data.decode(errors="replace")
                    prefix.with_suffix(f".{name}.log").write_text(data)
            prefix.with_suffix(".exit.json").write_text(json.dumps({
                "module": self.module, "elapsed_seconds": time.monotonic() - started,
                "timed_out": timed_out, "returncode": getattr(result, "returncode", None),
                "coverage_path": str(coverage) if coverage is not None else None,
                "waveform_path": str(waveform) if waveform is not None else None,
            }, indent=2) + "\n")
        if result.returncode:
            raise AssertionError(f"{self.module} simulation failed: {result.stdout}\n{result.stderr}")
        self._check_coverage(coverage)
        self._check_waveform(waveform)
        lines = result.stdout.splitlines()
        if self.simulator == 'vcs':
            lines = [line.removeprefix('XS_SAMPLE ') for line in lines if line.startswith('XS_SAMPLE ')]
        samples = [dict(zip(self.outputs, (int(value, 16) for value in line.split()), strict=True)) for line in lines]
        if len(samples) != 2 * len(cycles):
            raise AssertionError(f"{self.module}: expected {2 * len(cycles)} samples, got {len(samples)}")
        pairs = list(zip(samples[::2], samples[1::2]))
        with (self.directory / f"samples_{self.run_index:04d}.jsonl").open("w") as stream:
            for tick, (before, after) in enumerate(pairs):
                stream.write(json.dumps({"cycle": tick, "before": before, "after": after}) + "\n")
        from .module_run_evidence import finish_simulation
        finish_simulation(self)
        return pairs

    def session(self, *, timeout: float = 30.0):
        """Start one persistent simulation; multiple steps preserve DUT state."""
        return ModuleSession(self, timeout=timeout)


class ModuleSession:
    """Interactive counterpart to run(), with timeout and replayable artifacts.

    TB_BPU_CLOSE_TIMEOUT_SECS controls the separate EOF/finalization deadline:
    300 seconds with coverage/waveforms, otherwise 30. Zero waits indefinitely.
    """

    def __init__(self, dut: ModuleDut, *, timeout: float):
        self.dut, self.timeout = dut, timeout
        self._close_timeout = _finalization_timeout(dut.coverage_enabled or dut.waveform_enabled)
        dut.run_index += 1
        self.prefix = dut.directory / f"session_{dut.run_index:04d}"
        self._stimulus = self.prefix.with_suffix(".stimulus.jsonl").open("w")
        self._samples = gzip.open(self.prefix.with_suffix(".samples.jsonl.gz"), "wt", compresslevel=1)
        # Compact is lossless and avoids repeating thousands of signal names
        # in every cycle.  Set TB_BPU_SAMPLE_FORMAT=full explicitly when the
        # legacy dictionary-shaped artifact is required for debugging.
        self._sample_format = os.getenv('TB_BPU_SAMPLE_FORMAT', 'compact')
        if self._sample_format not in {'full', 'compact'}:
            self._stimulus.close()
            self._samples.close()
            raise ValueError('TB_BPU_SAMPLE_FORMAT must be full or compact')
        if self._sample_format == 'compact':
            self._samples.write(json.dumps({'schema': 'bpu-module-samples/v2',
                                            'outputs': list(dut.outputs)}) + '\n')
        self._input_indices = {name: index for index, name in enumerate(dut.inputs)}
        self._zero_inputs = ['0'] * len(dut.inputs)
        self._input_rows = OrderedDict()
        self._stderr = self.prefix.with_suffix(".stderr.log").open("wb")
        self._stdout = self.prefix.with_suffix(".stdout.log").open("wb")
        command, self.coverage_path, self.waveform_path = dut._simulation_command(self.prefix.name)
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self._stderr, env=_module_environment())
        self._selector = selectors.DefaultSelector()
        self._selector.register(self.process.stdout, selectors.EVENT_READ)
        self._buffer = b""
        self.cycle = 0
        self.last = None
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close(check=exc[0] is None)

    def _line(self):
        deadline = time.monotonic() + self.timeout
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._selector.select(remaining):
                raise TimeoutError(f"{self.dut.module}: no sample at cycle {self.cycle}; {self.prefix}")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise AssertionError(f"{self.dut.module}: simulator exited at cycle {self.cycle}; {self.prefix}")
            self._stdout.write(chunk)
            self._buffer += chunk
        line, self._buffer = self._buffer.split(b"\n", 1)
        if getattr(self.dut, 'simulator', 'verilator') == 'vcs':
            if not line.startswith(b'XS_SAMPLE '):
                return self._line()
            line = line[len(b'XS_SAMPLE '):]
        values = [int(value, 16) for value in line.split()]
        return dict(zip(self.dut.outputs, values, strict=True))

    def step(self, inputs=None):
        if self.closed:
            raise RuntimeError("simulation session is closed")
        inputs = dict(inputs or {})
        unknown = inputs.keys() - self.dut.inputs.keys()
        if unknown:
            raise AssertionError(f"{self.dut.module}: unknown inputs {sorted(unknown)}")
        for name, value in inputs.items():
            if not isinstance(value, int) or not 0 <= value < 1 << self.dut.inputs[name]:
                raise ValueError(f"{name}={value} exceeds {self.dut.inputs[name]} bits")
        self._stimulus.write(json.dumps({"cycle": self.cycle, "inputs": inputs}) + "\n")
        # Inputs absent from a step still mean zero, not a held previous value.
        key = tuple(sorted(inputs.items()))
        row = self._input_rows.get(key)
        if row is None:
            tokens = self._zero_inputs.copy()
            for name, value in inputs.items():
                tokens[self._input_indices[name]] = format(value, 'x')
            row = (' '.join(tokens) + '\n').encode()
            self._input_rows[key] = row
            if len(self._input_rows) > 256:
                self._input_rows.popitem(last=False)
        else:
            self._input_rows.move_to_end(key)
        self.process.stdin.write(row)
        self.process.stdin.flush()
        before, after = self._line(), self._line()
        if self._sample_format == 'compact':
            record = [self.cycle, list(before.values()), list(after.values())]
        else:
            record = {"cycle": self.cycle, "before": before, "after": after}
        self._samples.write(json.dumps(record, separators=(',', ':')) + "\n")
        # Keep all samples, but amortize filesystem/gzip flushes over a block.
        if (self.cycle + 1) % 256 == 0:
            self._stimulus.flush()
            self._samples.flush()
        self.cycle += 1
        self.last = before, after
        return self.last

    def run_until(self, predicate, *, inputs=None, max_cycles: int):
        for tick in range(max_cycles):
            sample = self.step(inputs(tick) if callable(inputs) else inputs)
            if predicate(*sample):
                return sample
        raise AssertionError(f"PRECONDITION_BLOCKED: {self.dut.module}: condition absent after {max_cycles} cycles")

    def close(self, *, check=True):
        if self.closed:
            return
        self.closed = True
        forced = False
        started = time.monotonic()
        termination = None
        try:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            self.process.stdin = None
            # EOF lets the simulator finalize and export coverage. Drain any
            # unread samples so an earlier timeout cannot block its exit.
            # Full BPU coverage can exceed 100 MB; finalization has its own
            # configurable deadline, independent of the per-sample timeout.
            try:
                remaining_stdout, _ = self.process.communicate(timeout=self._close_timeout)
            except subprocess.TimeoutExpired:
                forced = True
                termination = "terminate"
                self.process.terminate()
                try:
                    remaining_stdout, _ = self.process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    termination = "kill"
                    self.process.kill()
                    remaining_stdout, _ = self.process.communicate(timeout=5)
            self._stdout.write(remaining_stdout or b"")
        finally:
            self._selector.close()
            self.process.stdout.close()
            for stream in (self._stimulus, self._samples, self._stderr, self._stdout):
                stream.close()
            coverage_bytes = (self.coverage_path.stat().st_size
                              if self.coverage_path is not None and self.coverage_path.is_file() else 0)
            exit_record = {
                "module": self.dut.module,
                "close_timeout_seconds": self._close_timeout,
                "close_elapsed_seconds": time.monotonic() - started,
                "timed_out": forced, "termination": termination,
                "returncode": self.process.returncode,
                "coverage_path": str(self.coverage_path) if self.coverage_path is not None else None,
                "coverage_bytes": coverage_bytes,
                "waveform_path": str(self.waveform_path) if self.waveform_path is not None else None,
                "waveform_bytes": (self.waveform_path.stat().st_size
                                   if self.waveform_path is not None and self.waveform_path.is_file() else 0),
                "stderr_path": str(self.prefix.with_suffix(".stderr.log")),
                "stdout_path": str(self.prefix.with_suffix(".stdout.log")),
            }
            exit_path = self.prefix.with_suffix(".exit.json")
            exit_path.write_text(json.dumps(exit_record, indent=2) + "\n")
            from .module_run_evidence import finish_simulation
            finish_simulation(self.dut, error=("session exit failed" if forced or self.process.returncode else None))
        if check:
            if forced or self.process.returncode:
                raise AssertionError(
                    f"{self.dut.module}: simulator did not exit cleanly; "
                    f"timed_out={forced}, timeout={self._close_timeout}s, "
                    f"elapsed={exit_record['close_elapsed_seconds']:.2f}s, "
                    f"returncode={self.process.returncode}, coverage_bytes={coverage_bytes}; {exit_path}"
                )
            self.dut._check_coverage(self.coverage_path)
            self.dut._check_waveform(self.waveform_path)


def read_session_samples(path):
    """Decode both named v1 records and the lossless indexed v2 format."""
    with gzip.open(path, 'rt') as stream:
        first = stream.readline()
        if not first:
            return
        record = json.loads(first)
        if record.get('schema') == 'bpu-module-samples/v2':
            outputs = record['outputs']
            for line in stream:
                cycle, before, after = json.loads(line)
                yield {'cycle': cycle, 'before': dict(zip(outputs, before, strict=True)),
                       'after': dict(zip(outputs, after, strict=True))}
        else:
            yield record
            for line in stream:
                yield json.loads(line)
