from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .bpu_signal_access import BpuObservationAccess


class HistoryFlushStimulusBlocked(AssertionError):
    pass


class BpuHistoryFlushProbe:
    """Observe PHR and CommonHR state retained by the compiled full DUT."""

    BPU_PREFIX = "Frontend_top.Frontend.inner_bpu"
    FC_STATE = f"{BPU_PREFIX}.fc.flushState"
    CONTEXT_FLUSH = f"{BPU_PREFIX}.phr.io_contextFlush"
    _PATTERNS = {
        "phr": (
            r"^phr_\d+$",
            r"^phrPtr_(?:flag|value)$",
            r"^pending(?:Valid|Taken|LowBits|ShiftBits)$",
            r"^s[0-3]_foldedPhrReg_.*$",
            r"^s[23]_phrMeta_.*$",
            r"^s1_phrPtr_.*$",
            r"^s3_oldestBits_.*$",
        ),
        "commonhr": (
            r"^(?:commonHR|debugCommonHR|s[1-3]_commonHR|histQueue_\d+)_(?:ghr|bw|valid)$",
            r"^(?:imli|s[1-3]_imli)$",
            r"^(?:enqPtr|predPtr|writePtr|recoverPtr)_(?:flag|value)$",
            r"^s3_(?:hitMask|numLessCandidate|numHit|bwTakenCandidate)(?:_.*)?$",
        ),
    }
    _OUTPUT_PATTERNS = {
        "phr": (r"^io_(?:s[0-3]_foldedPhr|oldFoldedPhr|trainFoldedPhr)_.*$",),
        "commonhr": (
            r"^io_s0_(?:commonHR_(?:valid|ghr|bw)|imli)$",
            r"^io_s3(?:ResolveMeta|DedupHitMask)_.*$",
        ),
    }
    _COMMONHR_CONTROLS = {
        'context': 'io_contextFlush', 'flushing': 'io_bpuFlushing',
        's0_fire': 'io_stageCtrl_s0_fire', 'done': 'io_resetDone',
        'r0_valid': 'r0_valid', 'r1_valid': 'r1_valid', 'override': 's3_override',
    }
    _COMMONHR_SINKS = {
        "io_s0_commonHR_valid": "sc.io_commonHR_valid",
        "io_s0_commonHR_ghr": "sc.io_commonHR_ghr",
        "io_s0_commonHR_bw": "sc.io_commonHR_bw",
        "io_s0_imli": "sc.io_imli",
    }
    _ACTIVITY_PATHS = {
        "phr": {"prediction": "tage.s0_fire", "training": "tage.t0_fire"},
        "commonhr": {"prediction": "sc.s0_fire", "training": "sc.t0_fire"},
    }

    def __init__(self, dut: Any, *, histories: tuple[str, ...] = ("phr", "commonhr")) -> None:
        if not histories or len(set(histories)) != len(histories) or set(histories) - self._PATTERNS.keys():
            raise ValueError(f"invalid history selection: {histories!r}")
        self.histories = histories
        self.dut = BpuObservationAccess(dut)
        self.missing: list[str] = []
        self.external_missing: list[str] = []
        self.signals: dict[str, dict[str, Any]] = {"phr": {}, "commonhr": {}}
        self.outputs: dict[str, dict[str, Any]] = {"phr": {}, "commonhr": {}}
        self.consumers: dict[str, dict[str, tuple[str, Any]]] = {"phr": {}, "commonhr": {}}
        self.activities: dict[str, dict[str, Any]] = {"phr": {}, "commonhr": {}}
        self.trained: dict[str, list[str]] = {"phr": [], "commonhr": []}
        self.window_nonzero: dict[str, Counter[str]] = {
            "phr": Counter(),
            "commonhr": Counter(),
        }
        self.external_window_nonzero: dict[str, Counter[str]] = {
            "phr": Counter(), "commonhr": Counter(),
        }
        self.consumer_mismatches: dict[str, Counter[str]] = {
            "phr": Counter(), "commonhr": Counter(),
        }
        self.external_events: dict[str, Counter[str]] = {
            "phr": Counter(), "commonhr": Counter(),
        }
        self.preflush_signature: dict[str, tuple[tuple[str, int], ...] | None] = {
            "phr": None, "commonhr": None,
        }
        self._latest_nonzero_signature: dict[str, tuple[tuple[str, int], ...] | None] = {
            "phr": None, "commonhr": None,
        }
        # Each document's test binds and judges only its own history module.
        # The default preserves the combined observer API for existing users.
        for name in (
            "signals", "outputs", "consumers", "activities", "trained",
            "window_nonzero", "external_window_nonzero", "consumer_mismatches",
            "external_events", "preflush_signature", "_latest_nonzero_signature",
        ):
            values = getattr(self, name)
            setattr(self, name, {history: values[history] for history in histories})
        self.commonhr_controls: dict[str, Any] = {}
        self.commonhr_boundary_failures: Counter[str] = Counter()
        self.commonhr_boundaries = 0
        self.commonhr_window_updates = 0
        self.commonhr_samples: list[dict[str, Any]] = []
        self._pending_commonhr_clear: int | None = None
        self.context_cycles = 0
        self._state: Any = None
        self._context_flush: Any = None
        self._flush_seen = False
        self._post_flush = False
        self._bind()

    @staticmethod
    def _read(signal: Any) -> int:
        return int(getattr(signal, "value", 0))

    def _bind(self) -> None:
        list_signals = getattr(self.dut, "GetInternalSignalList", None)
        get_signal = getattr(self.dut, "GetInternalSignal", None)
        if not callable(list_signals) or not callable(get_signal):
            self.missing.append("GetInternalSignal/List")
            return
        inventory = set(list_signals(self.BPU_PREFIX))
        if self.FC_STATE not in inventory:
            self.missing.append(self.FC_STATE)
        else:
            self._state = get_signal(self.FC_STATE)
            if self._state is None:
                self.missing.append(self.FC_STATE)
        context_path = (f'{self.BPU_PREFIX}.commonHR.io_contextFlush'
                        if self.histories == ('commonhr',) else self.CONTEXT_FLUSH)
        if context_path not in inventory:
            self.missing.append(context_path)
        else:
            self._context_flush = get_signal(context_path)
            if self._context_flush is None:
                self.missing.append(context_path)
        for history in self.histories:
            patterns = self._PATTERNS[history]
            unit = "commonHR" if history == "commonhr" else history
            prefix = f"{self.BPU_PREFIX}.{unit}"
            regexes = tuple(re.compile(pattern) for pattern in patterns)
            output_regexes = tuple(
                re.compile(pattern) for pattern in self._OUTPUT_PATTERNS[history]
            )
            for path in sorted(inventory):
                if not path.startswith(prefix + "."):
                    continue
                relative = path[len(prefix) + 1 :]
                if "__V" in relative:
                    continue
                signal = get_signal(path)
                if signal is not None and any(regex.search(relative) for regex in regexes):
                    self.signals[history][relative] = signal
                if signal is not None and any(
                    regex.search(relative) for regex in output_regexes
                ):
                    self.outputs[history][relative] = signal
            if not self.signals[history]:
                self.missing.append(f"{prefix}:retained-state")
        if 'commonhr' in self.histories:
            for name, relative in self._COMMONHR_CONTROLS.items():
                path = f'{self.BPU_PREFIX}.commonHR.{relative}'
                signal = get_signal(path)
                if signal is None:
                    self.missing.append(path)
                else:
                    self.commonhr_controls[name] = signal
        self._bind_downstream(inventory, get_signal)

    def _bind_downstream(self, inventory: set[str], get_signal: Any) -> None:
        for history, outputs in self.outputs.items():
            for source_name in outputs:
                sink_relatives: list[str] = []
                if history == "commonhr":
                    sink = self._COMMONHR_SINKS.get(source_name)
                    if sink is not None:
                        sink_relatives.append(sink)
                else:
                    sink_relatives.extend(self._phr_sink_relatives(source_name))
                for relative in sink_relatives:
                    path = f"{self.BPU_PREFIX}.{relative}"
                    if path not in inventory:
                        continue
                    signal = get_signal(path)
                    if signal is not None:
                        self.consumers[history][relative] = (source_name, signal)
            if not outputs:
                self.external_missing.append(f"{history}:history-output")
            if not self.consumers[history]:
                self.external_missing.append(f"{history}:downstream-consumer")
            if history == 'commonhr':
                for source, sink in self._COMMONHR_SINKS.items():
                    if source not in outputs or sink not in self.consumers[history]:
                        self.external_missing.append(f'commonhr:source/sink:{source}:{sink}')
            for name, relative in self._ACTIVITY_PATHS[history].items():
                path = f"{self.BPU_PREFIX}.{relative}"
                if path in inventory:
                    signal = get_signal(path)
                    if signal is not None:
                        self.activities[history][name] = signal
            required_activity = {'prediction'} if history == 'commonhr' else set(self._ACTIVITY_PATHS[history])
            for name in sorted(required_activity - set(self.activities[history])):
                self.external_missing.append(f"{history}:downstream-{name}")

    @staticmethod
    def _phr_sink_relatives(source_name: str) -> tuple[str, ...]:
        """Map PhrIO names to the consumer IO names kept in generated RTL."""
        if source_name.startswith("io_s0_foldedPhr_"):
            suffix = source_name.removeprefix("io_s0_foldedPhr_")
            sinks = [f"tage.io_fromPhr_foldedPathHist_{suffix}"]
            if suffix in {"hist_10_foldedHist", "hist_3_foldedHist"}:
                sinks.append(f"sc.io_foldedPathHist_{suffix}")
            return tuple(sinks)
        if source_name.startswith("io_s1_foldedPhr_"):
            suffix = source_name.removeprefix("io_s1_foldedPhr_")
            return (
                f"ittage.io_s1_foldedPhr_{suffix}",
                f"utage.io_s1PathHist_{suffix}",
            )
        if source_name.startswith("io_oldFoldedPhr_"):
            suffix = source_name.removeprefix("io_oldFoldedPhr_")
            return (f"utage.io_normalPathHist_{suffix}",)
        if source_name.startswith("io_trainFoldedPhr_"):
            suffix = source_name.removeprefix("io_trainFoldedPhr_")
            sinks = [
                f"tage.io_fromPhr_foldedPathHistForTrain_{suffix}",
                f"ittage.io_trainFoldedPhr_{suffix}",
            ]
            if suffix in {"hist_10_foldedHist", "hist_3_foldedHist"}:
                sinks.append(f"sc.io_trainFoldedPathHist_{suffix}")
            return tuple(sinks)
        return ()

    @property
    def available(self) -> bool:
        return not self.missing

    @property
    def external_available(self) -> bool:
        return self.available and not self.external_missing

    def _signature(self, history: str) -> tuple[tuple[str, int], ...]:
        return tuple(
            (name, self._read(signal))
            for name, signal in sorted(self.outputs[history].items())
        )

    def capture_training(self) -> None:
        if not self.available:
            raise AssertionError(f"history flush signals unavailable: {self.missing}")
        for history, signals in self.signals.items():
            self.trained[history] = [
                name
                for name, signal in signals.items()
                # The generated RTL resets every selected retained history
                # field to zero.  A pre-reset Verilator random value is not a
                # valid reference for context-flush clearing.
                if self._read(signal) != 0
            ]
            if not self.trained[history]:
                raise HistoryFlushStimulusBlocked(
                    f"{history} training did not create retained non-reset state"
                )
            if self.external_available:
                signature = self._signature(history)
                self.preflush_signature[history] = (
                    signature
                    if any(value != 0 for _, value in signature)
                    else self._latest_nonzero_signature[history]
                )
                if self.preflush_signature[history] is None:
                    raise HistoryFlushStimulusBlocked(
                        f"{history} training did not expose a nonzero downstream history"
                    )

    def on_clock_edge(self, _cycle: int) -> None:
        if not self.available:
            return
        state = self._read(self._state)
        context = (self._read(self.commonhr_controls['context'])
                   if self.histories == ('commonhr',) else self._read(self._context_flush))
        if context:
            self.context_cycles += 1
        if 'commonhr' in self.histories:
            self._sample_commonhr_boundary(_cycle)
        if state == 2:
            self._flush_seen = True
            for history, signals in self.signals.items():
                for name, signal in signals.items():
                    if self._read(signal) != 0:
                        self.window_nonzero[history][name] += 1
        elif self._flush_seen:
            self._post_flush = True
        self._sample_external(state)

    def _sample_commonhr_boundary(self, cycle: int) -> None:
        controls = {k: self._read(v) for k, v in self.commonhr_controls.items()}
        values = {k: self._read(v) for k, v in self.signals['commonhr'].items()}
        # StepRis callbacks observe the settled state entering an edge. The
        # callback after a contextFlush pulse observes that pulse's clear edge.
        if self._pending_commonhr_clear is not None:
            self.commonhr_boundaries += 1
            for name, value in values.items():
                expected = self._pending_commonhr_clear if name == 'enqPtr_value' else 0
                if value != expected:
                    self.commonhr_boundary_failures['clear:' + name] += 1
            if controls['r1_valid']:
                self.commonhr_boundary_failures['trigger_redirect_replayed'] += 1
            self._pending_commonhr_clear = None
        if controls['done'] != int(not controls['context']):
            self.commonhr_boundary_failures['resetDone'] += 1
        if controls['context']:
            if controls['r0_valid'] or controls['override']:
                self.commonhr_boundary_failures['trigger_controls_not_filtered'] += 1
            self._pending_commonhr_clear = int(bool(controls['s0_fire']))
        elif controls['flushing'] and any(values.values()):
            # v3 explicitly permits new history and queue progress here.
            self.commonhr_window_updates += 1
        if controls['context'] or controls['flushing'] or self._pending_commonhr_clear is not None:
            if len(self.commonhr_samples) < 256:
                self.commonhr_samples.append({'cycle': cycle, **controls, 'state': values})

    def _sample_external(self, state: int) -> None:
        for history, outputs in self.outputs.items():
            if not outputs:
                continue
            signature = self._signature(history)
            if not self._flush_seen and any(value != 0 for _, value in signature):
                self._latest_nonzero_signature[history] = signature
            for sink_name, (source_name, sink) in self.consumers[history].items():
                if self._read(outputs[source_name]) != self._read(sink):
                    self.consumer_mismatches[history][sink_name] += 1
            for name, value in signature:
                if history == 'commonhr':
                    context = self._read(self.commonhr_controls['context'])
                    flushing = self._read(self.commonhr_controls['flushing'])
                    isolated = context if name.startswith('io_s0_') else flushing
                else:
                    isolated = state == 2
                if isolated and value != 0:
                    self.external_window_nonzero[history][name] += 1
            if not self._post_flush:
                continue
            for event_name, signal in self.activities[history].items():
                if self._read(signal) == 0:
                    continue
                self.external_events[history][event_name] += 1
                if signature != self.preflush_signature[history]:
                    self.external_events[history][f"new_{event_name}"] += 1

    def evaluate(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "context_flush_cycles": self.context_cycles,
            "histories": {},
        }
        for history, signals in self.signals.items():
            window = dict(self.window_nonzero[history])
            result["histories"][history] = {
                "status": (
                    "PASS"
                    if self.context_cycles == 1 and (
                        (self.commonhr_boundaries == 1 and not self.commonhr_boundary_failures
                         and self._pending_commonhr_clear is None)
                        if history == 'commonhr' else not window)
                    else "FAIL"
                ),
                "trained_signals": list(self.trained[history]),
                "observed_signal_count": len(signals),
                "expected_reset_value": 0,
                "window_nonzero": window,
            }
            if history == 'commonhr':
                result['histories'][history].update({
                    'contract': 'CommonHR-v3-boundary-clear-and-window-progress',
                    'boundary_checks': self.commonhr_boundaries,
                    'boundary_failures': dict(self.commonhr_boundary_failures),
                    'allowed_window_updates': self.commonhr_window_updates,
                    'window_nonzero_is_failure': False,
                    'samples': self.commonhr_samples,
                })
        return result

    def evaluate_external(self) -> dict[str, Any]:
        if not self.external_available:
            raise HistoryFlushStimulusBlocked(
                "history downstream signals unavailable: "
                + "; ".join(self.external_missing)
            )
        result: dict[str, Any] = {}
        for history in self.outputs:
            window = dict(self.external_window_nonzero[history])
            mismatches = dict(self.consumer_mismatches[history])
            events = dict(self.external_events[history])
            cleared = (self.commonhr_boundaries == 1 and not self.commonhr_boundary_failures
                       and self._pending_commonhr_clear is None) if history == 'commonhr' else not self.window_nonzero[history]
            requirements = {
                "preflush_history_exposed": self.preflush_signature[history] is not None,
                "window_output_isolated": not window,
                "consumer_wiring_matches_source": not mismatches,
                # A repeated new-context branch sequence can legitimately
                # rebuild the same bit pattern. Establish the epoch through
                # the observed clear/window, not numerical inequality.
                "postflush_prediction_consumes_new_history": (
                    self.context_cycles == 1 and self._flush_seen
                    and cleared and events.get("prediction", 0) > 0
                ),
                "postflush_training_consumes_new_history": (
                    self.context_cycles == 1 and self._flush_seen
                    and cleared and events.get("training", 0) > 0
                ),
            }
            if history == 'commonhr':
                # Current S0 source/sink equality proves direct SC prediction
                # wiring only. SC training uses saved FTQ metadata and needs a
                # separate transaction-aware integration checker.
                requirements.pop('postflush_training_consumes_new_history')
            result[history] = {
                "status": "PASS" if all(requirements.values()) else "FAIL",
                "requirements": requirements,
                "output_signal_count": len(self.outputs[history]),
                "consumer_signal_count": len(self.consumers[history]),
                "window_nonzero": window,
                "consumer_mismatches": mismatches,
                "events": events,
            }
        return result

    def assert_cleared(self) -> dict[str, Any]:
        result = self.evaluate()
        failures = {
            history: payload
            for history, payload in result["histories"].items()
            if payload["status"] != "PASS"
        }
        if self.context_cycles != 1:
            raise AssertionError(
                "history flush did not observe exactly one contextFlush pulse: "
                f"{self.context_cycles}"
            )
        if failures:
            raise AssertionError(
                "history refresh boundary/window contract failed: "
                + repr(failures)
            )
        return result

    def assert_external_isolation(self) -> dict[str, Any]:
        result = self.evaluate_external()
        failures = {
            history: payload
            for history, payload in result.items()
            if payload["status"] != "PASS"
        }
        if failures:
            raise AssertionError(
                "old history reached a downstream predictor or did not recover: "
                + repr(failures)
            )
        return result
