from __future__ import annotations

import pytest

from env.env_config import DEFAULT_ENV_CONFIG, SV39_ENV_CONFIG
from env.bpu_flush_observer import BpuFlushInternalObserver
from env.bpu_history_flush_whitebox import BpuHistoryFlushProbe
from env.bpu_predictor_flush_whitebox import PROFILES
from env.dut_factory import FakeDUTFrontend
from env.frontend_env import FrontendEnv


def test_bare_mode_initialize_keeps_fetch_in_machine_mode() -> None:
    dut = FakeDUTFrontend()
    env = FrontendEnv(dut, register_callbacks=False)

    env.initialize(reset_vector=0x80000000, bare_mode=True, reset_cycles=0)

    assert dut.io_tlbCsr_priv_virt.value == 0
    assert dut.io_tlbCsr_priv_imode.value == 3
    assert dut.io_tlbCsr_satp_mode.value == 0


def test_sv39_config_initialize_uses_sv39_csr_defaults() -> None:
    dut = FakeDUTFrontend()
    env = FrontendEnv(dut, register_callbacks=False, config=SV39_ENV_CONFIG)

    env.initialize(reset_vector=0x80000000, reset_cycles=0)

    assert dut.io_tlbCsr_priv_virt.value == 0
    assert dut.io_tlbCsr_priv_imode.value == 1
    assert dut.io_tlbCsr_satp_mode.value == 8


def test_sv39_mode_flag_uses_sv39_defaults_on_bare_config() -> None:
    dut = FakeDUTFrontend()
    env = FrontendEnv(dut, register_callbacks=False, config=DEFAULT_ENV_CONFIG)

    env.initialize(reset_vector=0x80000000, bare_mode=False, reset_cycles=0)

    assert dut.io_tlbCsr_priv_virt.value == 0
    assert dut.io_tlbCsr_priv_imode.value == 1
    assert dut.io_tlbCsr_satp_mode.value == 8


def test_clock_reset_initialization_holds_fence_time_trigger_low() -> None:
    """Existing BPU-refresh tests must not accidentally issue FENCE.TIME."""
    dut = FakeDUTFrontend()
    env = FrontendEnv(dut, register_callbacks=False)

    assert dut.io_bpuFlush.value == 0
    env.initialize(reset_vector=0x80000000, bare_mode=True, reset_cycles=0)
    assert dut.io_bpuFlush.value == 0


def test_context_flush_configuration_drives_all_predictor_enable_ports() -> None:
    """Validate the testbench-to-DUT mapping of all refresh enable ports."""
    dut = FakeDUTFrontend()
    env = FrontendEnv(dut, register_callbacks=False)
    cfg = env.set_bp_context_flush_enable(
        bpu_flush_enable=1,
        ubtb_flush_enable=1,
        abtb_flush_enable=1,
        mbtb_flush_enable=1,
        tage_flush_enable=1,
        sc_flush_enable=1,
        ittage_flush_enable=1,
        ras_flush_enable=1,
    )
    assert all(cfg.values())
    for name in (
        "ubtb", "abtb", "mbtb", "tage", "sc", "ittage", "ras"
    ):
        signal = getattr(dut, f"io_csrCtrl_bp_ctrl_{name}FlushEnable")
        assert signal.value == 1


def test_ittage_and_uras_profiles_distinguish_valid_state_from_payload() -> None:
    ittage = PROFILES["ittage"]
    ras = PROFILES["ras"]

    assert any("regions_\\d+_valid" in pattern for pattern in ittage.core_scalar_patterns)
    assert not any("region|valid" in pattern for pattern in ittage.core_scalar_patterns)
    assert r"^s3_provided$" in ittage.core_scalar_patterns
    assert not any(
        "altProvided" in pattern
        for pattern in ittage.core_scalar_patterns + ittage.pipeline_patterns
    )
    assert not any("ittageTarget" in pattern for pattern in ittage.pipeline_patterns)
    assert "uras.s2_retAddr_addr" in ras.first_window_clear_paths
    assert "uras.s2_retAddr_addr" not in ras.external_pipeline_paths
    assert ras.preflush_required_paths == (
        "uras.isCanUse",
        "uras.topRetAddr_addr",
    )
    assert ras.window_output_paths == (
        "uras.io_specOut_isCanUse",
        "uras.io_specOut_retTarget_addr",
    )


def test_bpu_flush_internal_observer_checks_fsm_and_stable_mask() -> None:
    """Validate observer FSM/latched-mask assertions with a synthetic signal source."""
    class Signal:
        def __init__(self, value=0):
            self.value = value

    class InternalDut:
        def __init__(self):
            self.signals = {
                path: Signal()
                for path in (
                    list(BpuFlushInternalObserver.SIGNALS.values())
                    + list(BpuFlushInternalObserver.UBTB_COUNTER_SIGNALS.values())
                    + list(BpuFlushInternalObserver.PREDICTOR_DONE_SIGNALS.values())
                    + [path for paths in BpuFlushInternalObserver.PARTICIPANT_FLUSH_SIGNALS.values() for path in paths]
                    + list(BpuFlushInternalObserver.UBTB_FORWARDING_SIGNALS.values())
                )
            }

        def GetInternalSignal(self, path):
            return self.signals.get(path)

    dut = InternalDut()
    observer = BpuFlushInternalObserver(dut)
    values = {key: dut.signals[path] for key, path in observer.SIGNALS.items()}
    expected_mask = 0x1B
    for path in observer.UBTB_COUNTER_SIGNALS.values():
        dut.signals[path].value = 2
    for cycle, state in enumerate((0, 1, 2, 3, 0), 1):
        values["state"].value = state
        values["mask"].value = expected_mask if state else 0
        values["flush_mask"].value = expected_mask
        values["context_flush"].value = int(state == 1)
        values["bpu_flushing"].value = int(state in (1, 2))
        for path in observer.PREDICTOR_DONE_SIGNALS.values():
            dut.signals[path].value = int(state not in (1, 2))
        for name, paths in observer.PARTICIPANT_FLUSH_SIGNALS.items():
            selected = name in {"phr", "commonHR"} or bool(expected_mask & {
                "ubtb": 1 << 1, "abtb": 1 << 2, "utage": 1 << 3,
                "uras": 1 << 4, "mbtb": 1 << 5, "tage": 1 << 6,
                "sc": 1 << 7, "ittage": 1 << 8, "ras": 1 << 9,
            }.get(name, 0))
            dut.signals[paths[0]].value = int(state == 1 and selected)
            dut.signals[paths[1]].value = int((state == 1 or state == 2) and selected)
        if values["context_flush"].value:
            for path in observer.UBTB_COUNTER_SIGNALS.values():
                dut.signals[path].value = 0
        observer.on_clock_edge(cycle)
    evidence = observer.assert_transaction(expected_mask)
    assert evidence["transitions"] == {"0->1": 1, "1->2": 1, "2->3": 1, "3->0": 1}
    transaction = observer.assert_latest_transaction(expected_mask)
    assert observer.assert_ubtb_cleared(transaction) == {
        "before_nonzero": 32,
        "after_nonzero": 0,
    }
    assert observer.assert_predictor_completed("utage", transaction)[
        "high_after_low"
    ] is True


def test_bpu_flush_internal_observer_binds_retained_predictor_aliases() -> None:
    """Use retained PHR ports when Verilator prunes BpuFlushCtrl outputs."""
    class Signal:
        def __init__(self, value=0):
            self.value = value

    retained = {
        BpuFlushInternalObserver.SIGNALS["state"],
        BpuFlushInternalObserver.SIGNALS["mask"],
        BpuFlushInternalObserver.SIGNALS["flush_mask"],
        BpuFlushInternalObserver.SIGNAL_ALIASES["context_flush"][0],
        BpuFlushInternalObserver.SIGNAL_ALIASES["bpu_flushing"][0],
    }

    class InternalDut:
        def __init__(self):
            self.signals = {path: Signal() for path in retained}

        def GetInternalSignal(self, path):
            return self.signals.get(path)

    dut = InternalDut()
    observer = BpuFlushInternalObserver(dut)
    assert observer.available
    assert observer.bound_paths["context_flush"] == BpuFlushInternalObserver.SIGNAL_ALIASES[
        "context_flush"
    ][0]
    assert observer.bound_paths["bpu_flushing"] == BpuFlushInternalObserver.SIGNAL_ALIASES[
        "bpu_flushing"
    ][0]


def test_bpu_history_flush_probe_uses_context_pulse_not_waiting_state() -> None:
    class Signal:
        def __init__(self, value=0):
            self.value = value

    paths = {
        *(f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.{name}' for name in BpuHistoryFlushProbe._COMMONHR_CONTROLS.values()),
        BpuHistoryFlushProbe.FC_STATE,
        BpuHistoryFlushProbe.CONTEXT_FLUSH,
        "Frontend_top.Frontend.inner_bpu.phr.phr_0",
        "Frontend_top.Frontend.inner_bpu.phr.phrPtr_value",
        "Frontend_top.Frontend.inner_bpu.commonHR.commonHR_ghr",
        "Frontend_top.Frontend.inner_bpu.commonHR.enqPtr_value",
    }

    class InternalDut:
        def __init__(self):
            self.signals = {path: Signal() for path in paths}
            done = f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'
            if done in self.signals:
                self.signals[done].value = 1

        def GetInternalSignal(self, path):
            return self.signals.get(path)

        def GetInternalSignalList(self, prefix):
            return [path for path in self.signals if path.startswith(prefix)]

    dut = InternalDut()
    probe = BpuHistoryFlushProbe(dut)
    assert probe.available
    dut.signals["Frontend_top.Frontend.inner_bpu.phr.phr_0"].value = 1
    dut.signals["Frontend_top.Frontend.inner_bpu.commonHR.commonHR_ghr"].value = 3
    probe.capture_training()
    state = dut.signals[BpuHistoryFlushProbe.FC_STATE]
    context = dut.signals[BpuHistoryFlushProbe.CONTEXT_FLUSH]
    state.value = 1
    context.value = 0
    probe.on_clock_edge(1)
    context.value = 1
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_contextFlush'].value = 1
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'].value = 0
    probe.on_clock_edge(2)
    context.value = 0
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_contextFlush'].value = 0
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'].value = 1
    dut.signals["Frontend_top.Frontend.inner_bpu.phr.phr_0"].value = 0
    dut.signals["Frontend_top.Frontend.inner_bpu.commonHR.commonHR_ghr"].value = 0
    state.value = 2
    probe.on_clock_edge(3)
    assert probe.assert_cleared()["histories"]["phr"]["trained_signals"] == ["phr_0"]


def test_history_flush_probe_uses_architectural_zero_not_random_baseline() -> None:
    class Signal:
        def __init__(self, value=0):
            self.value = value

    paths = {
        *(f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.{name}' for name in BpuHistoryFlushProbe._COMMONHR_CONTROLS.values()),
        BpuHistoryFlushProbe.FC_STATE,
        BpuHistoryFlushProbe.CONTEXT_FLUSH,
        "Frontend_top.Frontend.inner_bpu.phr.phr_0",
        "Frontend_top.Frontend.inner_bpu.phr.phrPtr_value",
        "Frontend_top.Frontend.inner_bpu.commonHR.commonHR_ghr",
        "Frontend_top.Frontend.inner_bpu.commonHR.s1_imli",
    }

    class InternalDut:
        def __init__(self):
            self.signals = {path: Signal(0x55) for path in paths}
            self.signals[BpuHistoryFlushProbe.FC_STATE].value = 0
            self.signals[BpuHistoryFlushProbe.CONTEXT_FLUSH].value = 0
            for name in BpuHistoryFlushProbe._COMMONHR_CONTROLS.values():
                self.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.{name}'].value = 0
            self.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'].value = 1

        def GetInternalSignal(self, path):
            return self.signals.get(path)

        def GetInternalSignalList(self, prefix):
            return [path for path in self.signals if path.startswith(prefix)]

    dut = InternalDut()
    probe = BpuHistoryFlushProbe(dut)
    probe.capture_training()
    dut.signals[BpuHistoryFlushProbe.FC_STATE].value = 1
    dut.signals[BpuHistoryFlushProbe.CONTEXT_FLUSH].value = 1
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_contextFlush'].value = 1
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'].value = 0
    probe.on_clock_edge(1)
    for path, signal in dut.signals.items():
        if path not in {
            BpuHistoryFlushProbe.FC_STATE,
            BpuHistoryFlushProbe.CONTEXT_FLUSH,
        }:
            signal.value = 0
    dut.signals[BpuHistoryFlushProbe.FC_STATE].value = 2
    dut.signals[BpuHistoryFlushProbe.CONTEXT_FLUSH].value = 0
    dut.signals[f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'].value = 1
    probe.on_clock_edge(2)
    assert probe.assert_cleared()["histories"]["commonhr"]["expected_reset_value"] == 0


@pytest.mark.parametrize("export_ports", [False, True], ids=["native", "readonly_exports"])
@pytest.mark.parametrize("rebuild_identical", [False, True], ids=["different_history", "same_history"])
def test_history_flush_probe_separates_direct_downstream_evidence(export_ports, rebuild_identical) -> None:
    class Signal:
        def __init__(self, value=0):
            self.value = value

    root = BpuHistoryFlushProbe.BPU_PREFIX
    paths = {
        *(f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.{name}' for name in BpuHistoryFlushProbe._COMMONHR_CONTROLS.values()),
        BpuHistoryFlushProbe.FC_STATE,
        BpuHistoryFlushProbe.CONTEXT_FLUSH,
        f"{root}.phr.phr_0",
        f"{root}.commonHR.commonHR_ghr",
        f"{root}.phr.io_s0_foldedPhr_hist_3_foldedHist",
        f"{root}.phr.io_trainFoldedPhr_hist_3_foldedHist",
        f"{root}.tage.io_fromPhr_foldedPathHist_hist_3_foldedHist",
        f"{root}.tage.io_fromPhr_foldedPathHistForTrain_hist_3_foldedHist",
        f"{root}.tage.s0_fire",
        f"{root}.tage.t0_fire",
        f"{root}.commonHR.io_s0_commonHR_valid",
        f"{root}.commonHR.io_s0_commonHR_ghr",
        f"{root}.commonHR.io_s0_commonHR_bw",
        f"{root}.commonHR.io_s0_imli",
        f"{root}.sc.io_commonHR_valid",
        f"{root}.sc.io_commonHR_ghr",
        f"{root}.sc.io_commonHR_bw",
        f"{root}.sc.io_imli",
        f"{root}.sc.s0_fire",
        f"{root}.sc.t0_fire",
    }

    class InternalDut:
        def __init__(self):
            self.signals = {path: Signal() for path in paths}
            done = f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'
            if done in self.signals:
                self.signals[done].value = 1
            if export_ports:
                for path, signal in self.signals.items():
                    if ".io_" in path:
                        setattr(self, path.replace(".", "_"), signal)

        def GetInternalSignal(self, path):
            return None if export_ports and ".io_" in path else self.signals.get(path)

        def GetInternalSignalList(self, prefix):
            return [path for path in self.signals if path.startswith(prefix) and not (export_ports and ".io_" in path)]

    dut = InternalDut()
    probe = BpuHistoryFlushProbe(dut)
    assert probe.external_available
    dut.signals[f"{root}.phr.phr_0"].value = 1
    dut.signals[f"{root}.commonHR.commonHR_ghr"].value = 3
    for path in (
        f"{root}.phr.io_s0_foldedPhr_hist_3_foldedHist",
        f"{root}.phr.io_trainFoldedPhr_hist_3_foldedHist",
        f"{root}.tage.io_fromPhr_foldedPathHist_hist_3_foldedHist",
        f"{root}.tage.io_fromPhr_foldedPathHistForTrain_hist_3_foldedHist",
    ):
        dut.signals[path].value = 5
    for source, sink, value in (
        ("io_s0_commonHR_valid", "io_commonHR_valid", 1),
        ("io_s0_commonHR_ghr", "io_commonHR_ghr", 3),
        ("io_s0_commonHR_bw", "io_commonHR_bw", 2),
        ("io_s0_imli", "io_imli", 4),
    ):
        dut.signals[f"{root}.commonHR.{source}"].value = value
        dut.signals[f"{root}.sc.{sink}"].value = value
    probe.on_clock_edge(1)
    probe.capture_training()
    dut.signals[BpuHistoryFlushProbe.FC_STATE].value = 1
    dut.signals[BpuHistoryFlushProbe.CONTEXT_FLUSH].value = 1
    dut.signals[f'{root}.commonHR.io_contextFlush'].value = 1
    dut.signals[f'{root}.commonHR.io_resetDone'].value = 0
    for source, sink in BpuHistoryFlushProbe._COMMONHR_SINKS.items():
        dut.signals[f'{root}.commonHR.{source}'].value = 0
        dut.signals[f'{root}.{sink}'].value = 0
    probe.on_clock_edge(2)
    for path, signal in dut.signals.items():
        if path not in {
            BpuHistoryFlushProbe.FC_STATE,
            BpuHistoryFlushProbe.CONTEXT_FLUSH,
        }:
            signal.value = 0
    dut.signals[BpuHistoryFlushProbe.FC_STATE].value = 2
    dut.signals[BpuHistoryFlushProbe.CONTEXT_FLUSH].value = 0
    dut.signals[f'{root}.commonHR.io_resetDone'].value = 1
    probe.on_clock_edge(3)
    dut.signals[BpuHistoryFlushProbe.FC_STATE].value = 0
    for path in (
        f"{root}.phr.phr_0",
        f"{root}.commonHR.commonHR_ghr",
        f"{root}.phr.io_s0_foldedPhr_hist_3_foldedHist",
        f"{root}.phr.io_trainFoldedPhr_hist_3_foldedHist",
        f"{root}.tage.io_fromPhr_foldedPathHist_hist_3_foldedHist",
        f"{root}.tage.io_fromPhr_foldedPathHistForTrain_hist_3_foldedHist",
    ):
        dut.signals[path].value = 1
    for source, sink in (
        ("io_s0_commonHR_valid", "io_commonHR_valid"),
        ("io_s0_commonHR_ghr", "io_commonHR_ghr"),
        ("io_s0_commonHR_bw", "io_commonHR_bw"),
        ("io_s0_imli", "io_imli"),
    ):
        dut.signals[f"{root}.commonHR.{source}"].value = 1
        dut.signals[f"{root}.sc.{sink}"].value = 1
    for path in (
        f"{root}.tage.s0_fire", f"{root}.tage.t0_fire",
        f"{root}.sc.s0_fire", f"{root}.sc.t0_fire",
    ):
        dut.signals[path].value = 1
    if rebuild_identical:
        for path in (
            f"{root}.phr.io_s0_foldedPhr_hist_3_foldedHist",
            f"{root}.phr.io_trainFoldedPhr_hist_3_foldedHist",
            f"{root}.tage.io_fromPhr_foldedPathHist_hist_3_foldedHist",
            f"{root}.tage.io_fromPhr_foldedPathHistForTrain_hist_3_foldedHist",
        ):
            dut.signals[path].value = 5
        for source, sink, value in (
            ("io_s0_commonHR_valid", "io_commonHR_valid", 1),
            ("io_s0_commonHR_ghr", "io_commonHR_ghr", 3),
            ("io_s0_commonHR_bw", "io_commonHR_bw", 2),
            ("io_s0_imli", "io_imli", 4),
        ):
            dut.signals[f"{root}.commonHR.{source}"].value = value
            dut.signals[f"{root}.sc.{sink}"].value = value
    probe.on_clock_edge(4)

    assert probe.assert_cleared()["histories"]["phr"]["status"] == "PASS"
    assert all(item["status"] == "PASS" for item in probe.assert_external_isolation().values())

    dut.signals[f"{root}.sc.io_commonHR_ghr"].value = 7
    probe.on_clock_edge(5)
    with pytest.raises(AssertionError, match="old history reached"):
        probe.assert_external_isolation()


def test_bpu_flush_observer_classifies_ubtb_forwarding_conditions() -> None:
    """Validate uBTB forwarding evidence classification used by line-closure tooling."""
    class Signal:
        def __init__(self, value=0):
            self.value = value

    paths = (
        list(BpuFlushInternalObserver.SIGNALS.values())
        + list(BpuFlushInternalObserver.UBTB_FORWARDING_SIGNALS.values())
    )

    class InternalDut:
        def __init__(self):
            self.signals = {path: Signal() for path in paths}
            done = f'{BpuHistoryFlushProbe.BPU_PREFIX}.commonHR.io_resetDone'
            if done in self.signals:
                self.signals[done].value = 1

        def GetInternalSignal(self, path):
            return self.signals.get(path)

    dut = InternalDut()
    observer = BpuFlushInternalObserver(dut)
    forwarding = {
        key: dut.signals[path]
        for key, path in observer.UBTB_FORWARDING_SIGNALS.items()
    }

    def sample(cycle: int, **values: int) -> None:
        for signal in forwarding.values():
            signal.value = 0
        for name, value in values.items():
            forwarding[name].value = value
        observer.on_clock_edge(cycle)

    sample(
        1,
        t0_fire=1,
        t0_hit_t1_update=1,
        t1_fire=1,
        t1_hit=1,
        mismatch=1,
        t1_useful=2,
    )
    sample(
        2,
        t0_fire=1,
        t0_hit_t1_update=1,
        t1_fire=1,
        t1_hit=1,
        mismatch=1,
        t1_hit_not_useful=1,
        replace_entry=1,
    )
    sample(
        3,
        t0_fire=1,
        t0_hit_t1_update=1,
        t1_fire=1,
        t1_hit=1,
        t1_useful=2,
    )

    assert observer.assert_ubtb_forwarding_bins() == {
        "forward_update": 3,
        "forward_mismatch": 2,
        "forward_mismatch_nonzero": 1,
        "forward_not_useful": 1,
        "forward_match_nonsaturated": 1,
        "forward_allocate_or_reinit": 1,
    }


@pytest.mark.parametrize('fault', [None, 'stale_core', 'lost_S0', 'redirect_replay',
                                   'S0_trigger_leak', 'S3_window_leak', 'sink_mismatch', 'done'])
def test_commonhr_v3_probe_allows_progress_but_detects_boundary_and_output_faults(fault):
    """v3 permits nonzero window history; actual boundary/isolation faults fail."""
    class Signal:
        def __init__(self):
            self.value = 0

    root = BpuHistoryFlushProbe.BPU_PREFIX
    paths = {BpuHistoryFlushProbe.FC_STATE, BpuHistoryFlushProbe.CONTEXT_FLUSH}
    paths.update(f'{root}.commonHR.{name}' for name in BpuHistoryFlushProbe._COMMONHR_CONTROLS.values())
    paths.update(f'{root}.commonHR.{name}' for name in [
        'commonHR_ghr', 'commonHR_valid', 'debugCommonHR_ghr', 's1_imli', 'imli',
        'enqPtr_value', 'predPtr_value', 'writePtr_value', 'recoverPtr_value',
        'io_s3ResolveMeta_ghr', *BpuHistoryFlushProbe._COMMONHR_SINKS,
    ])
    paths.update(f'{root}.{name}' for name in [*BpuHistoryFlushProbe._COMMONHR_SINKS.values(), 'sc.s0_fire'])

    class Dut:
        def __init__(self):
            self.signals = {p: Signal() for p in paths}

        def GetInternalSignal(self, path):
            return self.signals.get(path)

        def GetInternalSignalList(self, prefix):
            return [p for p in self.signals if p.startswith(prefix)]

    dut = Dut()
    def put(name, value):
        dut.signals[f'{root}.{name}'].value = value

    probe = BpuHistoryFlushProbe(dut, histories=('commonhr',))
    assert probe.available and probe.external_available
    put('commonHR.io_resetDone', 1)
    put('commonHR.commonHR_ghr', 7)
    put('commonHR.io_s0_commonHR_ghr', 7)
    put('sc.io_commonHR_ghr', 7)
    probe.on_clock_edge(0)
    probe.capture_training()
    put('fc.flushState', 1)
    put('commonHR.io_contextFlush', 1)
    put('commonHR.io_bpuFlushing', 1)
    put('commonHR.io_resetDone', 0)
    put('commonHR.io_stageCtrl_s0_fire', 1)
    put('commonHR.io_s0_commonHR_ghr', 7 if fault == 'S0_trigger_leak' else 0)
    put('sc.io_commonHR_ghr', 7 if fault == 'S0_trigger_leak' else 0)
    probe.on_clock_edge(1)  # before the clear edge: old core is still legal
    put('fc.flushState', 2)
    put('commonHR.io_contextFlush', 0)
    put('commonHR.io_resetDone', 0 if fault == 'done' else 1)
    put('commonHR.commonHR_ghr', 7 if fault == 'stale_core' else 0)
    put('commonHR.enqPtr_value', 0 if fault == 'lost_S0' else 1)
    put('commonHR.r1_valid', int(fault == 'redirect_replay'))
    probe.on_clock_edge(2)  # first settled sample after clear
    put('commonHR.r1_valid', 0)
    put('commonHR.commonHR_ghr', 9)
    put('commonHR.imli', 3)
    put('commonHR.enqPtr_value', 2)
    put('commonHR.io_s0_commonHR_ghr', 9)
    put('sc.io_commonHR_ghr', 8 if fault == 'sink_mismatch' else 9)
    put('commonHR.io_s3ResolveMeta_ghr', 9 if fault == 'S3_window_leak' else 0)
    probe.on_clock_edge(3)  # still flushing, legitimate new state and S0 data
    put('fc.flushState', 0)
    put('commonHR.io_bpuFlushing', 0)
    put('commonHR.io_s3ResolveMeta_ghr', 9)
    put('sc.s0_fire', 1)
    probe.on_clock_edge(4)
    local = probe.evaluate()['histories']['commonhr']
    external = probe.evaluate_external()['commonhr']
    assert local['status'] == ('FAIL' if fault in {'stale_core', 'lost_S0', 'redirect_replay', 'done'} else 'PASS')
    assert external['status'] == ('PASS' if fault is None else 'FAIL')
    assert local['allowed_window_updates'] >= 1
    assert 'postflush_training_consumes_new_history' not in external['requirements']
