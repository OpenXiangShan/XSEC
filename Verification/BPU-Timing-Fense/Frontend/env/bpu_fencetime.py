"""FENCE.TIME test plumbing; all simulations use HasBpuFlush=true production RTL.

No instruction execution is emulated here. The combinational DecodeUnit adapter
only adds an unused clock pin required by the existing ModuleDut transport.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[5]
WORKSPACE = REPO.parent
FENCETIME = 0x15
FENCEI = 0x12
BASE_ENCODING = 0x0000300F
ACTIVE_POINTS = tuple(f"FTIME-{i:02d}" for i in range(1, 45) if i not in {38, 40, 41, 42})


def encoding(flags: int) -> int:
    if not 0 <= flags <= 15:
        raise ValueError("FENCE.TIME flags must fit VM/SD/AS/Priv[3:0]")
    return BASE_ENCODING | (flags << 20)


def needs_flush(flags: int) -> int:
    return int(bool(flags & 0b1110))


def build_root() -> Path:
    return Path(os.getenv("TB_FENCETIME_RTL_BUILD_ROOT",
                          os.getenv("TB_BPU_RTL_BUILD_ROOT", str(REPO / "build-frontend")))).resolve()


def source_root() -> Path:
    explicit = os.getenv("TB_FENCETIME_SOURCE_ROOT") or os.getenv("TB_BPU_SOURCE_ROOT")
    if explicit:
        return Path(explicit).resolve()
    for root in (build_root(), Path(os.getenv("TB_DUT_BUILD_ROOT", str(REPO / "build-frontend")))):
        manifest = root / "bpu_function_build.json"
        if manifest.is_file():
            data = json.loads(manifest.read_text())
            if data.get("source_root"):
                return Path(data["source_root"]).resolve()
        if (root / "build-info.json").is_file() and (root.parent / "src/main/scala").is_dir():
            return root.parent.resolve()
    return REPO


def read_source(relative: str) -> str:
    path = source_root() / relative
    assert path.is_file(), f"FENCE.TIME source not found: {path}; set TB_FENCETIME_SOURCE_ROOT"
    # Preserve string literals, which include the instruction BitPat itself.
    tokens = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')
    return tokens.sub(lambda match: match[0] if match[0].startswith('"') else ' ', path.read_text())


def compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def scala_block(text: str, anchor: str) -> str:
    start = text.index("{", text.index(anchor))
    depth = 0
    for pos in range(start, len(text)):
        depth += (text[pos] == "{") - (text[pos] == "}")
        if depth == 0:
            return text[start + 1:pos]
    raise AssertionError(f"unterminated Scala block after {anchor}")


def annotate(request, kind: str) -> None:
    request.node.user_properties.append(("coverage_kind", kind))
    request.node.user_properties.append(("fencetime_has_bpu_flush", "true"))


def record_build(directory: Path, module: str, root: Path) -> None:
    manifest = {}
    for name in ("bpu_function_build.json", "build-info.json"):
        path = root / name
        if path.is_file():
            manifest[name] = json.loads(path.read_text())
    rtl = root / "rtl" / f"{module}.sv"
    (directory / "fencetime_build.json").write_text(json.dumps({
        "module": module, "rtl_build_root": str(root),
        "rtl_sha256": hashlib.sha256(rtl.read_bytes()).hexdigest(),
        "source_root": str(source_root()), "manifests": manifest,
        "scope": "enabled component RTL; not a fresh elaboration or XSCore proof",
    }, indent=2) + "\n")


def component(module: str, directory: Path, observations=None):
    from .bpu_rtl_dut import ModuleDut, module_ports
    root = build_root()
    rtl = root / "rtl"
    assert (rtl / f"{module}.sv").is_file(), (
        f"Missing enabled {module} RTL: {rtl}; set TB_FENCETIME_RTL_BUILD_ROOT "
        "to a generated HasBpuFlush=true core build")
    directory.mkdir(parents=True, exist_ok=True)
    record_build(directory, module, root)
    ports = module_ports(module, root)
    selected = module
    if not any(name == "clock" for _, _, name in ports):
        # DecodeUnit's clock is eliminated because it is combinational. Forward
        # the original ports verbatim; no decode or immediate logic is copied.
        shadow = directory / "library"
        (shadow / "rtl").mkdir(parents=True)
        for path in rtl.iterdir():
            if path.is_file():
                (shadow / "rtl" / path.name).symlink_to(path.resolve())
        selected = "FenceTimeClocked" + module
        declarations = ["input clock"] + [
            f"{direction} wire [{width - 1}:0] {name}" for direction, width, name in ports]
        connections = ",\n".join(f".{name}({name})" for _, _, name in ports)
        (shadow / "rtl" / f"{selected}.sv").write_text(
            f"module {selected}(\n" + ",\n".join(declarations)
            + f");\n{module} subject(\n{connections});\nendmodule\n")
        root = shadow
    return ModuleDut(selected, directory, observations or {}, build_root=root)


def require_pins(dut, *, inputs=(), outputs=()) -> None:
    assert not (set(inputs) - dut.inputs.keys()), (dut.module, "missing inputs", set(inputs) - dut.inputs.keys())
    assert not (set(outputs) - dut.outputs.keys()), (dut.module, "missing outputs", set(outputs) - dut.outputs.keys())


def fence_request(flags: int, *, op=FENCETIME, empty=0, tag=37) -> dict:
    return {"io_in_valid": 1, "io_in_bits_ctrl_fuOpType": op,
            "io_in_bits_data_imm": flags, "io_fenceio_sbuffer_sbIsEmpty": empty,
            "io_in_bits_ctrl_flushPipe": 1, "io_in_bits_ctrl_robIdx_value": tag,
            "io_in_bits_ctrl_robIdx_flag": 1, "io_in_bits_ctrl_pdest": 0}


def frontend_signal(dut, *paths):
    # picker can return an unbound XData for a missing path. Bind only names in
    # the real inventory, and cache handles instead of rescanning each cycle.
    assert not vars(dut).get("_is_fake_frontend_dut", False), "real Frontend RTL required"
    cache = vars(dut).setdefault("_fencetime_handles", {})
    if paths in cache:
        return cache[paths]
    for path in paths:
        pin = vars(dut).get(path)
        if pin is not None:
            cache[paths] = pin
            return pin
    inventory = vars(dut).get("_fencetime_inventory")
    if inventory is None:
        inventory = set(dut.GetInternalSignalList("Frontend_top.Frontend"))
        vars(dut)["_fencetime_inventory"] = inventory
    for path in paths:
        full = path if path.startswith("Frontend_top.") else "Frontend_top.Frontend." + path
        owner, leaf = full.rsplit(".", 1)
        for candidate in (full, owner + ".__Vtogcov__" + leaf):
            if candidate in inventory:
                pin = dut.GetInternalSignal(candidate)
                assert pin is not None, candidate
                cache[paths] = pin
                return pin
    raise AssertionError(f"FENCE.TIME required signal unavailable: {paths}; use an enabled observable Frontend build")


def frontend_snapshot(env) -> dict:
    observer = env.bpu_flush_observer
    assert not observer.missing, f"BPU controller observations unavailable: {observer.missing}"
    values = {name: int(signal.value) for name, signal in observer.signals.items()
              if name in {"state", "mask", "context_flush", "bpu_flushing"}}
    values.update(cycle=env.current_cycle,
                  phase1=int(frontend_signal(env.dut, "inner_bpu.io_flush").value),
                  icache_fencei=int(frontend_signal(env.dut, "inner_icache.io_fencei").value),
                  bpu_reg=int(frontend_signal(env.dut, "inner_bpuFlush_reg", "bpuFlush_reg", "bpuFlushReg").value),
                  fencei_reg=int(frontend_signal(env.dut, "inner_fencei_reg", "fencei_reg", "fenceiReg").value))
    return values
