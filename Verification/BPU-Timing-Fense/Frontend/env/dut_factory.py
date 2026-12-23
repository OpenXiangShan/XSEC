from __future__ import annotations

import os
from pathlib import Path
from logging import Logger, getLogger

import frontend_sim
from .interface_aliases import install_frontend_aliases, require_frontend_traffic_ports


logger = getLogger("env.dut_factory")


class FakeSignal:
    def __init__(self, value: int = 0) -> None:
        self.value = int(value)


class FakeDUTFrontend:
    """Fallback DUT used when the compiled Frontend pylib is unavailable."""

    _is_fake_frontend_dut = True

    def __init__(self) -> None:
        self._signals = {}
        self._step_ris_callbacks = []
        self._cycle = 0
        self._waveform_paused = 0
        self._frontend_is_fake_dut = True

        self.reset = FakeSignal(1)
        self.clock = FakeSignal(0)

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        signal = self._signals.get(name)
        if signal is None:
            signal = FakeSignal(0)
            self._signals[name] = signal
        return signal

    def SetWaveform(self, _path: str) -> None:
        return None

    def GetWaveFormat(self) -> str:
        return "fst"

    def SetCoverage(self, _path: str) -> None:
        return None

    def InitClock(self, _name: str) -> None:
        return None

    def StepRis(self, callback) -> None:
        self._step_ris_callbacks.append(callback)

    def Step(self, cycles: int) -> int:
        for _ in range(int(cycles)):
            self._cycle += 1
            for step_callback in list(self._step_ris_callbacks):
                step_callback(self._cycle)
        return self._cycle

    def Finish(self) -> None:
        return None

    def ResumeWaveformDump(self) -> None:
        self._waveform_paused = 0

    def PauseWaveformDump(self) -> None:
        self._waveform_paused = 1

    def FlushWaveform(self) -> None:
        return None

    def WaveformPaused(self) -> int:
        return int(self._waveform_paused)


def create_frontend_dut(tc_name: str = "frontend", dut_logger: Logger | None = None):
    active_logger = dut_logger or logger
    if frontend_sim.simulator() == "vcs" or os.getenv('TB_ENABLE_DUT_TESTS') == '1':
        frontend_sim.validate_build(required=True)
    if frontend_sim.simulator() == "vcs":
        cached = frontend_sim.cached_vcs_dut()
        if cached is not None:
            return cached
    frontend_sim.install_path()
    build_root = Path(
        os.getenv(
            "TB_DUT_BUILD_ROOT",
            str(Path(__file__).resolve().parents[5] / "build-frontend"),
        )
    ).expanduser().resolve()
    previous_cwd = Path.cwd()
    try:
        os.chdir(frontend_sim.library_path().parent if frontend_sim.simulator() == 'vcs' else build_root.parent)
        try:
            from Frontend import DUTFrontend
            import Frontend
        except ModuleNotFoundError as exc:
            if exc.name != "Frontend":
                raise
            if os.getenv("TB_ENABLE_DUT_TESTS") == "1":
                raise RuntimeError(
                    "compiled Frontend DUT not found while TB_ENABLE_DUT_TESTS=1; "
                    "run `make frontend` before DUT integration tests"
                ) from exc
            active_logger.warning(
                "compiled Frontend DUT not found; using fallback fake DUT for tc=%s",
                tc_name,
            )
            return FakeDUTFrontend()
        loaded = Path(Frontend.__file__).resolve()
        if not loaded.is_relative_to(frontend_sim.pylib_path()):
            raise RuntimeError(f'Wrong Frontend package already imported: {loaded}')
        if frontend_sim.simulator() == 'vcs':
            coverage = frontend_sim.prepare_vcs_coverage()
            dut = DUTFrontend(['Frontend', '-cm_dir', str(coverage), '-cm_name',
                              os.getenv('TB_RUN_ID', 'frontend_session')])
            frontend_sim.register_vcs_dut(dut)
            frontend_sim.install_vpi_adapter(dut)
            frontend_sim.install_fsdb_adapter(dut)
        else:
            dut = DUTFrontend()
        install_frontend_aliases(dut)
        if os.getenv('TB_ENABLE_DUT_TESTS') == '1':
            try:
                require_frontend_traffic_ports(dut)
            except RuntimeError:
                # VCS Finish may exit Python; its session supervisor must see
                # the pytest failure before it finalizes the shared context.
                if frontend_sim.simulator() != 'vcs':
                    dut.Finish()
                raise
        if hasattr(dut, "GetInternalSignalList"):
            dut.GetInternalSignalList("Frontend_top.Frontend.inner_bpu.fc")
    finally:
        os.chdir(previous_cwd)
    setattr(dut, "_frontend_module_path", str(getattr(Frontend, "__file__", "")))
    setattr(dut, "_is_fake_frontend_dut", False)
    setattr(dut, "_frontend_is_fake_dut", False)
    return dut


def is_fake_frontend_dut(dut) -> bool:
    return bool(
        getattr(
            dut,
            "_is_fake_frontend_dut",
            getattr(dut, "_frontend_is_fake_dut", False),
        )
    )
