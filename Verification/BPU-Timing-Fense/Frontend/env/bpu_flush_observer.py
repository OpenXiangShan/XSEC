from __future__ import annotations

import os

from collections import Counter, deque
from typing import Any, Callable, Optional


class BpuFlushInternalObserver:
    """Sample retained Verilator hierarchy signals for semantic checkers."""

    PREFIX = "Frontend_top.Frontend.inner_bpu.fc"
    SIGNALS = {
        "state": f"{PREFIX}.flushState",
        "mask": f"{PREFIX}.activeFlushMask",
        "flush_mask": f"{PREFIX}.io_flushMask",
        "context_flush": f"{PREFIX}.io_contextFlush",
        "bpu_flushing": f"{PREFIX}.io_bpuFlushing",
    }
    # Verilator may remove the BpuFlushCtrl output ports when they are only
    # consumed by predictor inputs.  PHR/uRAS consume these signals without a
    # predictor mask, so their retained ports are equivalent global evidence.
    SIGNAL_ALIASES = {
        "context_flush": (
            "Frontend_top.Frontend.inner_bpu.phr.io_contextFlush",
            "Frontend_top.Frontend.inner_bpu.uras.io_contextFlush",
        ),
        "bpu_flushing": (
            "Frontend_top.Frontend.inner_bpu.phr.io_bpuFlushing",
            "Frontend_top.Frontend.inner_bpu.uras.io_bpuFlushing",
        ),
    }
    UBTB_COUNTER_SIGNALS = {
        f"ubtb_useful_{index}": (
            f"Frontend_top.Frontend.inner_bpu.ubtb.entries_{index}_usefulCnt_value"
        )
        for index in range(32)
    }
    # These are the actual participant completion signals used by Bpu.scala's
    # aggregate resetDone expression.  Keeping them in the full-DUT observer
    # prevents a controller-only test from being mistaken for participant
    # completion evidence.
    PREDICTOR_DONE_SIGNALS = {
        name: f"Frontend_top.Frontend.inner_bpu.{name}.io_resetDone"
        for name in (
            "ubtb", "abtb", "utage", "uras", "mbtb", "tage", "sc",
            "ittage", "ras", "phr", "commonHR",
        )
    }
    PREDICTOR_SRAM_DONE_SIGNALS = {
        name: f"Frontend_top.Frontend.inner_bpu.{name}.io_sramResetDone"
        for name in ("abtb", "mbtb", "utage", "tage", "sc", "ittage")
    }
    PARTICIPANT_FLUSH_SIGNALS = {
        name: (
            f"Frontend_top.Frontend.inner_bpu.{name}.io_contextFlush",
            f"Frontend_top.Frontend.inner_bpu.{name}.io_bpuFlushing",
        )
        for name in ("ubtb", "abtb", "utage", "uras", "mbtb", "tage", "sc", "ittage", "ras", "phr", "commonHR")
    }
    PARTICIPANT_FLUSH_ALIASES = {
        # CommonHR is always driven by the same global window as PHR.  Some
        # Verilator builds retain PHR's consumed port but optimize CommonHR's
        # equivalent port; use the retained global consumer as evidence and
        # record the missing direct path separately in semantic_evidence().
        "commonHR": (
            "Frontend_top.Frontend.inner_bpu.phr.io_contextFlush",
            "Frontend_top.Frontend.inner_bpu.phr.io_bpuFlushing",
        ),
    }
    UBTB_FORWARDING_SIGNALS = {
        name: f"Frontend_top.Frontend.inner_bpu.ubtb.{rtl_name}"
        for name, rtl_name in {
            "t0_fire": "t0_fire",
            "t0_hit_t1_update": "t0_hitT1Update",
            "t1_fire": "t1_fire_REG",
            "t1_hit": "t1_hit",
            "t1_actual_taken": "t1_actualTaken",
            "t1_hit_not_useful": "t1_hitNotUseful",
            "t1_hit_position_same": "t1_hitPositionSame",
            "t1_hit_attribute_same": "t1_hitAttributeSame",
            "t1_hit_target_same": "t1_hitTargetSame",
            "t1_useful": "t1_hitEntry_usefulCnt_value",
            "mismatch": "_GEN",
            "replace_entry": "_GEN_0",
        }.items()
    }
    UBTB_FORWARDING_BINS = (
        "forward_update",
        "forward_mismatch",
        "forward_mismatch_nonzero",
        "forward_not_useful",
        "forward_match_nonsaturated",
        "forward_allocate_or_reinit",
    )
    # Read-only evidence for the independent v3 FTQ training-drain obligation.
    TRAINING_SIGNALS = {
        **{name: "Frontend_top.Frontend.inner_ftq." + path for name, path in {
            "train_valid": "io_toBpu_train_valid", "train_ready": "io_toBpu_train_ready",
            "meta_write": "io_toBackend_wen", "prediction_override": "io_fromBpu_prediction_bits_s3Override",
            "prediction_flag": "io_toBpu_bpuPtr_flag", "prediction_value": "io_toBpu_bpuPtr_value",
            "override_flag": "io_fromBpu_s3FtqPtr_flag", "override_value": "io_fromBpu_s3FtqPtr_value",
            "cache_valid": "trainCache_valid", "stall_count": "bpTrainStallCnt",
            "cache_ftq_flag": "trainIndexCache_flag", "cache_ftq_value": "trainIndexCache_value",
            "rq_valid": "resolveQueue.io_bpuTrain_valid", "rq_ready": "resolveQueue.io_bpuTrain_ready",
            "rq_enq_flag": "resolveQueue.enqPtr_flag", "rq_enq_value": "resolveQueue.enqPtr_value",
            "rq_deq_flag": "resolveQueue.deqPtr_flag", "rq_deq_value": "resolveQueue.deqPtr_value",
            "rq_ftq_flag": "resolveQueue.io_bpuTrain_bits_ftqIdx_flag",
            "rq_ftq_value": "resolveQueue.io_bpuTrain_bits_ftqIdx_value",
        }.items()},
        **{name: "Frontend_top.Frontend.inner_bpu." + path for name, path in {
            "tage_ready": "tage.io_trainReady", "sc_ready": "sc.io_trainReady",
            "tage_t0": "tage.t0_fire", "tage_t1": "tage.t1_fire", "tage_t2": "tage.t2_fire", "tage_t3": "tage.t3_fire",
            "sc_t0": "sc.t0_fire", "sc_t1": "sc.t1_fire", "sc_write": "sc.t1_writeValid",
            "ubtb_t0": "ubtb.t0_fire",
        }.items()},
        **{
            f"rq_mem_{i}_{field}": f"Frontend_top.Frontend.inner_ftq.resolveQueue.mem_{i}_{path}"
            for i in range(16)
            for field, path in (("valid", "valid"), ("flag", "bits_ftqIdx_flag"),
                                ("value", "bits_ftqIdx_value"), ("flushed", "bits_flushed"))
        },
    }
    ALLOWED_TRANSITIONS = {(0, 1), (1, 2), (2, 3), (3, 0)}

    def __init__(self, dut, event_sink: Optional[Callable[[dict], None]] = None) -> None:
        self.dut = dut
        self.event_sink = event_sink
        self.signals: dict[str, Any] = {}
        self.missing: list[str] = []
        self.bound_paths: dict[str, str] = {}
        self.samples: deque[dict[str, int]] = deque(maxlen=256)
        self.transitions: Counter[tuple[int, int]] = Counter()
        self.failures: list[dict[str, Any]] = []
        self.control_events: deque[dict[str, Any]] = deque(maxlen=64)
        self.transactions: list[dict[str, Any]] = []
        self._active_transaction: Optional[dict[str, Any]] = None
        self._last_ubtb_counters: list[int] = []
        self._capture_ubtb_after_flush = False
        self._last_state: Optional[int] = None
        self._transaction_mask: Optional[int] = None
        self.context_flush_cycles = 0
        self.bpu_flushing_cycles = 0
        self.ubtb_forwarding_bins: Counter[str] = Counter()
        self.ubtb_forwarding_evidence: dict[str, dict[str, int]] = {}
        self.ubtb_illegal_flush_train_overlap = 0
        self.ubtb_dead_zero_guard_attempts = 0
        self.participant_flush_missing: list[str] = []
        self.training_signals = {}
        self.training_missing = []
        self.training_trace = []
        self._bind()
        if os.getenv("TB_MODULE_NAME") == "bpu":
            self._bind_training()


    def _bind_training(self) -> None:
        getter = getattr(self.dut, "GetInternalSignal", None)
        inventory_getter = getattr(self.dut, "GetInternalSignalList", None)
        inventory = set()
        if callable(inventory_getter):
            for prefix in ("Frontend_top.Frontend.inner_ftq", "Frontend_top.Frontend.inner_bpu"):
                inventory.update(inventory_getter(prefix))
        for key, path in self.TRAINING_SIGNALS.items():
            signal = getter(path) if callable(getter) and path in inventory else None
            if signal is None:
                self.training_missing.append(path)
            else:
                self.training_signals[key] = signal

        for lane in range(3):
            for field, leaf in (("valid", "valid"), ("flag", "bits_ftqIdx_flag"), ("value", "bits_ftqIdx_value")):
                pin = f"io_backend_toFtq_resolve_{lane}_{leaf}"
                signal = getattr(self.dut, pin, None)
                if signal is None:
                    self.training_missing.append(pin)
                else:
                    self.training_signals[f"backend_{lane}_{field}"] = signal

    def _bind(self) -> None:
        getter = getattr(self.dut, "GetInternalSignal", None)
        if not callable(getter):
            self.missing = list(self.SIGNALS.values())
            return
        inventory = None
        inventory_getter = getattr(self.dut, "GetInternalSignalList", None)
        if callable(inventory_getter):
            try:
                inventory = set(inventory_getter("Frontend_top.Frontend.inner_bpu"))
            except Exception:
                inventory = None

        def get_signal(path: str, aliases: tuple[str, ...] = ()):
            candidates = (path, *aliases)
            if "." in path:
                owner, leaf = path.rsplit(".", 1)
                candidates += (f"{owner}.__Vtogcov__{leaf}",)
            for candidate in candidates:
                if inventory is not None and candidate not in inventory:
                    continue
                try:
                    signal = getter(candidate)
                except Exception:
                    signal = None
                if signal is not None:
                    return candidate, signal
            return None, None

        for key, path in self.SIGNALS.items():
            bound_path, signal = get_signal(path, self.SIGNAL_ALIASES.get(key, ()))
            if signal is None:
                self.missing.append(path)
            else:
                self.signals[key] = signal
                self.bound_paths[key] = bound_path
        for key, path in self.UBTB_COUNTER_SIGNALS.items():
            try:
                signal = getter(path)
            except Exception:
                signal = None
            if signal is not None:
                self.signals[key] = signal
        for name, path in self.PREDICTOR_DONE_SIGNALS.items():
            _, signal = get_signal(path)
            if signal is not None:
                self.signals[f"predictor_done_{name}"] = signal
        for name, path in self.PREDICTOR_SRAM_DONE_SIGNALS.items():
            _, signal = get_signal(path)
            if signal is not None:
                self.signals[f"predictor_sram_done_{name}"] = signal
        for name, paths in self.PARTICIPANT_FLUSH_SIGNALS.items():
            bound = True
            for kind, path in zip(("context", "flushing"), paths, strict=True):
                aliases = ()
                if name == "commonHR":
                    aliases = (self.PARTICIPANT_FLUSH_ALIASES[name][0 if kind == "context" else 1],)
                _, signal = get_signal(path, aliases)
                if signal is None:
                    bound = False
                    self.participant_flush_missing.append(path)
                else:
                    self.signals[f"participant_{kind}_{name}"] = signal
            if not bound:
                self.signals.pop(f"participant_context_{name}", None)
                self.signals.pop(f"participant_flushing_{name}", None)
        for name, path in self.UBTB_FORWARDING_SIGNALS.items():
            _, signal = get_signal(path)
            if signal is not None:
                self.signals[f"ubtb_forward_{name}"] = signal

    @property
    def available(self) -> bool:
        return not self.missing and all(key in self.signals for key in self.SIGNALS)

    @property
    def ubtb_counters_available(self) -> bool:
        return all(key in self.signals for key in self.UBTB_COUNTER_SIGNALS)

    @property
    def ubtb_forwarding_available(self) -> bool:
        return all(
            f"ubtb_forward_{key}" in self.signals
            for key in self.UBTB_FORWARDING_SIGNALS
        )

    @property
    def participant_flush_available(self) -> bool:
        return not self.participant_flush_missing and all(
            f"participant_{kind}_{name}" in self.signals
            for name in self.PARTICIPANT_FLUSH_SIGNALS
            for kind in ("context", "flushing")
        )

    def _record_ubtb_forwarding(self, sample: dict[str, Any], cycle: int) -> None:
        if not self.ubtb_forwarding_available:
            return
        values = {
            key: int(sample.pop(f"ubtb_forward_{key}"))
            for key in self.UBTB_FORWARDING_SIGNALS
        }
        forwarding = bool(values["t0_fire"] and values["t0_hit_t1_update"])
        t1_hit_path = bool(forwarding and values["t1_fire"] and values["t1_hit"])
        conditions = {
            "forward_update": forwarding,
            "forward_mismatch": t1_hit_path and bool(values["mismatch"]),
            "forward_mismatch_nonzero": (
                t1_hit_path
                and bool(values["mismatch"])
                and not bool(values["t1_hit_not_useful"])
                and int(values["t1_useful"]) != 0
            ),
            "forward_not_useful": (
                t1_hit_path
                and bool(values["mismatch"])
                and bool(values["t1_hit_not_useful"])
            ),
            "forward_match_nonsaturated": (
                t1_hit_path
                and not bool(values["mismatch"])
                and int(values["t1_useful"]) != 3
            ),
            "forward_allocate_or_reinit": (
                forwarding and bool(values["replace_entry"])
            ),
        }
        for name, hit in conditions.items():
            if not hit:
                continue
            self.ubtb_forwarding_bins[name] += 1
            self.ubtb_forwarding_evidence.setdefault(
                name, {"cycle": int(cycle), **values}
            )
        illegal_overlap = bool(sample.get("context_flush", 0) and values["t0_fire"])
        self.ubtb_illegal_flush_train_overlap += int(illegal_overlap)
        self.ubtb_dead_zero_guard_attempts += int(
            t1_hit_path
            and bool(values["mismatch"])
            and not bool(values["t1_hit_not_useful"])
            and int(values["t1_useful"]) == 0
        )
        sample["ubtb_forwarding"] = values

    def record_config(self, cycle: int, config: dict[str, int]) -> None:
        self.control_events.append(
            {"type": "config", "cycle": int(cycle), "config": dict(config)}
        )

    def record_fencei(self, cycle: int, config: dict[str, int]) -> None:
        self.control_events.append(
            {"type": "fencei", "cycle": int(cycle), "config": dict(config)}
        )

    def record_bpu_flush(self, cycle: int, config: dict[str, int]) -> None:
        self.control_events.append(
            {'type': 'bpu_flush', 'cycle': int(cycle), 'config': dict(config)}
        )

    @staticmethod
    def _read(signal) -> int:
        return int(getattr(signal, "value", 0))

    def on_clock_edge(self, cycle: int) -> None:
        if not self.available:
            return
        sample = {key: self._read(signal) for key, signal in self.signals.items()}
        ubtb_counters = [
            sample[key] for key in self.UBTB_COUNTER_SIGNALS if key in sample
        ]
        for key in self.UBTB_COUNTER_SIGNALS:
            sample.pop(key, None)
        predictor_done = {
            name: int(sample.pop(f"predictor_done_{name}"))
            for name in self.PREDICTOR_DONE_SIGNALS
            if f"predictor_done_{name}" in sample
        }
        predictor_sram_done = {
            name: int(sample.pop(f"predictor_sram_done_{name}"))
            for name in self.PREDICTOR_SRAM_DONE_SIGNALS
            if f"predictor_sram_done_{name}" in sample
        }
        participant_flush = {
            name: {
                "context": int(sample.pop(f"participant_context_{name}")),
                "flushing": int(sample.pop(f"participant_flushing_{name}")),
            }
            for name in self.PARTICIPANT_FLUSH_SIGNALS
            if f"participant_context_{name}" in sample
            and f"participant_flushing_{name}" in sample
        }
        if ubtb_counters:
            sample["ubtb_useful_counters"] = ubtb_counters
        if predictor_done:
            sample["predictor_done"] = predictor_done
        if predictor_sram_done:
            sample["predictor_sram_done"] = predictor_sram_done
        if participant_flush:
            sample["participant_flush"] = participant_flush
        self._record_ubtb_forwarding(sample, cycle)
        sample["cycle"] = int(cycle)
        if self.training_signals:
            self.training_trace.append({
                "cycle": int(cycle), "state": sample["state"],
                "context_flush": sample["context_flush"], "flushing": sample["bpu_flushing"],
                **{key: self._read(signal) for key, signal in self.training_signals.items()},
            })
        state = sample["state"]
        previous = self._last_state
        if previous is not None and previous != state:
            transition = (previous, state)
            self.transitions[transition] += 1
            if transition not in self.ALLOWED_TRANSITIONS:
                self.failures.append(
                    {"checker": "fsm_transition", "cycle": int(cycle), "from": previous, "to": state}
                )
            if transition == (0, 1):
                self._transaction_mask = sample["mask"]
                self._active_transaction = {
                    "start_cycle": int(cycle),
                    "expected_mask": int(sample["mask"]),
                    "context_flush_cycles": 0,
                    "bpu_flushing_cycles": 0,
                    "states": [1],
                    "pre_ubtb_useful_counters": list(
                        self._last_ubtb_counters or ubtb_counters
                    ),
                    "post_ubtb_useful_counters": [],
                    "predictor_completion": {
                        name: {
                            "low_seen": False,
                            "high_after_low": False,
                            "completion_cycle": None,
                        }
                        for name in predictor_done
                    },
                    "predictor_sram_completion": {
                        name: {
                            "low_seen": False,
                            "high_after_low": False,
                            "completion_cycle": None,
                        }
                        for name in predictor_sram_done
                    },
                    "completion_level_falls": [],
                    "sram_completion_level_falls": [],
                    "failures": [],
                }
            elif transition == (3, 0):
                if self._active_transaction is not None:
                    if state not in self._active_transaction["states"]:
                        self._active_transaction["states"].append(state)
                    self._active_transaction["end_cycle"] = int(cycle)
                    self._active_transaction["complete"] = True
                    self.transactions.append(self._active_transaction)
                    self._active_transaction = None
                self._transaction_mask = None
            if self._active_transaction is not None and state not in self._active_transaction["states"]:
                self._active_transaction["states"].append(state)
        if state != 0 and self._transaction_mask is not None and sample["mask"] != self._transaction_mask:
            self.failures.append(
                {"checker": "active_mask_stable", "cycle": int(cycle), "expected": self._transaction_mask, "actual": sample["mask"]}
            )
        if state == 2 and sample["bpu_flushing"] != 1:
            self.failures.append(
                {"checker": "flushing_window", "cycle": int(cycle), "state": state, "bpu_flushing": sample["bpu_flushing"]}
            )
        if participant_flush:
            active_mask = int(sample["mask"])
            for name, signals in participant_flush.items():
                selected = bool(name in {"phr", "commonHR"} or active_mask & {
                    "ubtb": 1 << 1, "abtb": 1 << 2, "utage": 1 << 3,
                    "uras": 1 << 4, "mbtb": 1 << 5, "tage": 1 << 6,
                    "sc": 1 << 7, "ittage": 1 << 8, "ras": 1 << 9,
                }.get(name, 0))
                expected_context = int(sample["context_flush"] and selected)
                expected_flushing = int(sample["bpu_flushing"] and selected)
                if signals["context"] != expected_context or signals["flushing"] != expected_flushing:
                    self.failures.append({
                        "checker": "participant_flush_distribution",
                        "cycle": int(cycle), "participant": name,
                        "expected_context": expected_context,
                        "actual_context": signals["context"],
                        "expected_flushing": expected_flushing,
                        "actual_flushing": signals["flushing"],
                    })
        self.context_flush_cycles += int(sample["context_flush"] == 1)
        self.bpu_flushing_cycles += int(sample["bpu_flushing"] == 1)
        if self._active_transaction is not None:
            for name, value in predictor_done.items():
                completion = self._active_transaction["predictor_completion"].setdefault(
                    name,
                    {
                        "low_seen": False,
                        "high_after_low": False,
                        "completion_cycle": None,
                    },
                )
                if value == 0:
                    completion["low_seen"] = True
                elif completion["low_seen"] and not completion["high_after_low"]:
                    completion["high_after_low"] = True
                    completion["completion_cycle"] = int(cycle)
            for name, value in predictor_sram_done.items():
                completion = self._active_transaction["predictor_sram_completion"].setdefault(
                    name,
                    {"low_seen": False, "high_after_low": False, "completion_cycle": None},
                )
                if value == 0:
                    completion["low_seen"] = True
                elif completion["low_seen"] and not completion["high_after_low"]:
                    completion["high_after_low"] = True
                    completion["completion_cycle"] = int(cycle)
            # A completed participant must hold done high until a new refresh
            # starts.  Record any unqualified falling edge for BPU-10/BPU-12.
            for name, value in predictor_done.items():
                completion = self._active_transaction["predictor_completion"].get(name)
                if completion and completion.get("high_after_low") and value == 0 and not sample["context_flush"]:
                    self._active_transaction["completion_level_falls"].append({
                        "participant": name, "cycle": int(cycle),
                    })
            for name, value in predictor_sram_done.items():
                completion = self._active_transaction["predictor_sram_completion"].get(name)
                if completion and completion.get("high_after_low") and value == 0 and not sample["context_flush"]:
                    self._active_transaction["sram_completion_level_falls"].append({
                        "participant": name, "cycle": int(cycle),
                    })
            if self._capture_ubtb_after_flush and ubtb_counters:
                self._active_transaction["post_ubtb_useful_counters"] = list(
                    ubtb_counters
                )
                self._capture_ubtb_after_flush = False
            self._active_transaction["context_flush_cycles"] += int(
                sample["context_flush"] == 1
            )
            self._active_transaction["bpu_flushing_cycles"] += int(
                sample["bpu_flushing"] == 1
            )
            if sample["context_flush"] == 1 and ubtb_counters:
                self._capture_ubtb_after_flush = True
        self.samples.append(sample)
        if ubtb_counters:
            self._last_ubtb_counters = list(ubtb_counters)
        self._last_state = state
        if self.event_sink is not None and (previous != state or sample["context_flush"]):
            self.event_sink(
                {
                    "type": "bpu_flush.internal",
                    "source": "bpu_flush_observer",
                    "cycle": int(cycle),
                    "level": "INFO",
                    "payload": dict(sample),
                }
            )

    def assert_transaction(self, expected_mask: int) -> dict[str, Any]:
        required = {(0, 1), (1, 2), (2, 3), (3, 0)}
        observed = set(self.transitions)
        masks = [sample["mask"] for sample in self.samples if sample["state"] != 0]
        result = {
            "available": self.available,
            "missing": list(self.missing),
            "transitions": {f"{a}->{b}": count for (a, b), count in sorted(self.transitions.items())},
            "expected_mask": int(expected_mask),
            "observed_masks": sorted(set(masks)),
            "context_flush_cycles": self.context_flush_cycles,
            "bpu_flushing_cycles": self.bpu_flushing_cycles,
            "failures": list(self.failures),
            "participant_flush_available": self.participant_flush_available,
            "participant_flush_missing": list(self.participant_flush_missing),
        }
        if not self.available:
            raise AssertionError(f"BPU flush internal signals unavailable: {self.missing}")
        if not required.issubset(observed):
            raise AssertionError(f"incomplete BPU flush FSM transaction: {result}")
        if int(expected_mask) not in masks:
            raise AssertionError(f"activeFlushMask did not latch expected value: {result}")
        if self.failures:
            raise AssertionError(f"BPU flush semantic checker failed: {result}")
        return result

    def assert_latest_transaction(self, expected_mask: int) -> dict[str, Any]:
        if not self.transactions:
            raise AssertionError("no completed BPU flush transaction was observed")
        transaction = dict(self.transactions[-1])
        if int(transaction.get("expected_mask", -1)) != int(expected_mask):
            raise AssertionError(
                f"latest BPU flush mask mismatch: expected={expected_mask:#x}; "
                f"transaction={transaction}"
            )
        if int(transaction.get("context_flush_cycles", 0)) != 1:
            raise AssertionError(f"contextFlush was not exactly one cycle: {transaction}")
        if transaction.get("states") != [1, 2, 3, 0]:
            raise AssertionError(f"incomplete BPU flush state sequence: {transaction}")
        return transaction

    def assert_no_transaction_since(self, transaction_count: int) -> None:
        if len(self.transactions) != int(transaction_count) or self._active_transaction is not None:
            raise AssertionError(
                "unexpected BPU flush transaction: "
                f"before={transaction_count} completed={len(self.transactions)} "
                f"active={self._active_transaction is not None}"
            )
        if self.samples and int(self.samples[-1]["state"]) != 0:
            raise AssertionError(f"BPU flush FSM did not remain idle: {self.samples[-1]}")

    def assert_ubtb_cleared(self, transaction: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if not self.ubtb_counters_available:
            raise AssertionError("uBTB useful counters are not observable in this DUT")
        selected = dict(transaction or (self.transactions[-1] if self.transactions else {}))
        before = list(selected.get("pre_ubtb_useful_counters", []))
        after = list(selected.get("post_ubtb_useful_counters", []))
        if len(before) != 32 or not any(value > 0 for value in before):
            raise AssertionError(f"uBTB was not demonstrably trained before flush: {selected}")
        if len(after) != 32 or any(value != 0 for value in after):
            raise AssertionError(f"uBTB entries were not cleared by flush: {selected}")
        return {"before_nonzero": sum(value > 0 for value in before), "after_nonzero": 0}

    def assert_predictor_completed(
        self,
        predictor: str,
        transaction: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        selected = dict(transaction or (self.transactions[-1] if self.transactions else {}))
        completion = dict(
            (selected.get("predictor_completion") or {}).get(str(predictor), {})
        )
        if not completion:
            raise AssertionError(f"{predictor} resetDone is not observable: {selected}")
        if not completion.get("low_seen") or not completion.get("high_after_low"):
            raise AssertionError(
                f"{predictor} resetDone did not complete a low-to-high handshake: {selected}"
            )
        return completion

    def assert_selected_participants_completed(
        self,
        expected_mask: int,
        transaction: Optional[dict[str, Any]] = None,
    ) -> dict[str, dict[str, Any]]:
        """Require real resetDone handshakes for every selected participant.

        Bits 1..9 correspond to the generated BPU participant order.  Bit 0
        is the stateless fall-through predictor and has no resetDone handshake.
        PHR and CommonHR are always selected outside the mask.
        """
        selected = dict(transaction or (self.transactions[-1] if self.transactions else {}))
        completion = selected.get("predictor_completion") or {}
        required = {
            name for bit, name in (
                (1, "ubtb"), (2, "abtb"), (3, "utage"), (4, "uras"),
                (5, "mbtb"), (6, "tage"), (7, "sc"), (8, "ittage"),
                (9, "ras"),
            ) if int(expected_mask) & (1 << bit)
        }
        required.update(("phr", "commonHR"))
        missing = {
            name: completion.get(name, {})
            for name in sorted(required)
            if name in completion
            if not completion.get(name, {}).get("low_seen")
            or not completion.get(name, {}).get("high_after_low")
        }
        if missing:
            raise AssertionError(
                f"selected BPU participants did not complete resetDone handshakes: {missing}; "
                f"mask={int(expected_mask):#x}; transaction={selected}"
            )
        return {
            "observed": {name: completion[name] for name in sorted(required) if name in completion},
            "observability_missing": sorted(name for name in required if name not in completion),
        }

    def assert_selected_sram_completed(
        self,
        expected_mask: int,
        transaction: Optional[dict[str, Any]] = None,
    ) -> dict[str, dict[str, Any]]:
        """Require low-to-high SRAM scan completion for selected SRAM predictors."""
        selected = dict(transaction or (self.transactions[-1] if self.transactions else {}))
        completion = selected.get("predictor_sram_completion") or {}
        required = {
            name for bit, name in (
                (2, "abtb"), (3, "utage"), (5, "mbtb"),
                (6, "tage"), (7, "sc"), (8, "ittage"),
            ) if int(expected_mask) & (1 << bit)
        }
        missing = {
            name: completion.get(name, {})
            for name in sorted(required)
            if name in completion
            if not completion.get(name, {}).get("low_seen")
            or not completion.get(name, {}).get("high_after_low")
        }
        if missing:
            raise AssertionError(
                f"selected BPU SRAM participants did not complete scans: {missing}; "
                f"mask={int(expected_mask):#x}; transaction={selected}"
            )
        return {
            "observed": {name: completion[name] for name in sorted(required) if name in completion},
            "observability_missing": sorted(name for name in required if name not in completion),
        }

    def assert_completion_levels_held(
        self,
        transaction: Optional[dict[str, Any]] = None,
    ) -> dict[str, list[dict[str, Any]]]:
        selected = dict(transaction or (self.transactions[-1] if self.transactions else {}))
        falls = list(selected.get("completion_level_falls") or [])
        sram_falls = list(selected.get("sram_completion_level_falls") or [])
        if falls or sram_falls:
            raise AssertionError(
                "participant completion level fell without a new contextFlush: "
                f"resetDone={falls}; sramResetDone={sram_falls}; transaction={selected}"
            )
        return {"resetDone": falls, "sramResetDone": sram_falls}

    def assert_ubtb_forwarding_bins(
        self, required: Optional[tuple[str, ...]] = None
    ) -> dict[str, int]:
        if not self.ubtb_forwarding_available:
            raise AssertionError("uBTB forwarding signals are not observable in this DUT")
        required_bins = tuple(required or self.UBTB_FORWARDING_BINS)
        missing = [name for name in required_bins if self.ubtb_forwarding_bins[name] <= 0]
        if missing:
            raise AssertionError(
                "uBTB forwarding coverage bins not reached: "
                f"missing={missing} counts={dict(self.ubtb_forwarding_bins)} "
                f"evidence={self.ubtb_forwarding_evidence}"
            )
        if self.ubtb_illegal_flush_train_overlap:
            raise AssertionError(
                "uBTB accepted fastTrain during contextFlush: "
                f"attempts={self.ubtb_illegal_flush_train_overlap}"
            )
        if self.ubtb_dead_zero_guard_attempts:
            raise AssertionError(
                "uBTB reached the protocol-unreachable zero guard: "
                f"attempts={self.ubtb_dead_zero_guard_attempts}"
            )
        return {name: int(self.ubtb_forwarding_bins[name]) for name in required_bins}

    def semantic_evidence(self) -> dict[str, Any]:
        complete = all(self.transitions[item] > 0 for item in self.ALLOWED_TRANSITIONS)
        return {
            "available": self.available,
            "training_drain": {"missing": self.training_missing, "trace": self.training_trace},
            "transitions": {f"{a}->{b}": count for (a, b), count in sorted(self.transitions.items())},
            "bound_paths": dict(self.bound_paths),
            "transaction_complete": complete,
            "context_flush_cycles": self.context_flush_cycles,
            "bpu_flushing_cycles": self.bpu_flushing_cycles,
            "failures": list(self.failures),
            "samples": list(self.samples),
            "control_events": list(self.control_events),
            "transactions": list(self.transactions),
            "active_transaction": self._active_transaction,
            "ubtb_counters_available": self.ubtb_counters_available,
            "ubtb_forwarding_available": self.ubtb_forwarding_available,
            "participant_flush_available": self.participant_flush_available,
            "participant_flush_missing": list(self.participant_flush_missing),
            "ubtb_forwarding_bins": dict(self.ubtb_forwarding_bins),
            "ubtb_forwarding_evidence": dict(self.ubtb_forwarding_evidence),
            "ubtb_illegal_flush_train_overlap": int(
                self.ubtb_illegal_flush_train_overlap
            ),
            "ubtb_dead_zero_guard_attempts": int(
                self.ubtb_dead_zero_guard_attempts
            ),
        }
