"""Cycle-level BPU-16..21 protocol checks, including checker fault injection."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FlushProtocolMonitor:
    min_window: int = 256
    previous_context: bool = False
    seen_pulse: bool = False
    mask: int | None = None
    completed: set[str] = field(default_factory=set)
    cycle: int = -1
    trigger_cycle: int | None = None

    def observe(self, *, state: int, context: bool, flushing: bool, mask: int,
                participants: dict[str, tuple[bool, bool, bool, bool]],
                accept: bool = False, accepted_mask: int | None = None,
                reset: bool = False) -> None:
        """participants[name] = (selected, local_context, local_window, done).

        Mask is observed before the edge; accepted_mask is the new input
        snapshot at an accepted idle request. Actual cleanliness is checked
        separately by check_completion, not inferred from completion alone.
        """
        assert self.min_window >= 2
        self.cycle += 1
        if reset:
            self.previous_context = self.seen_pulse = False
            self.mask = self.trigger_cycle = None
            self.completed.clear()
            return
        if self.mask is not None:
            assert mask == self.mask, 'BPU-21: active mask changed without acceptance'
        if accept:
            assert state == 0, 'BPU-21: accept outside idle'
            self.mask = mask if accepted_mask is None else accepted_mask
            self.seen_pulse = False
            self.trigger_cycle = None
            self.completed.clear()
        if context:
            assert not self.previous_context and not self.seen_pulse, 'BPU-16: repeated context pulse'
            assert flushing, 'BPU-17: context pulse outside window'
            self.seen_pulse = True
            self.trigger_cycle = self.cycle
            if self.mask is None:
                self.mask = mask
        assert state != 2 or flushing, 'BPU-18: window released before done state'
        for name, (selected, local_context, local_window, done) in participants.items():
            assert local_context == (context and selected), f'BPU-21: {name} context dispatch'
            assert local_window == (flushing and selected), f'BPU-21: {name} window dispatch'
            if selected and self.seen_pulse:
                if name in self.completed:
                    assert done, f'BPU-20: {name} completion deasserted'
                if not context and done:
                    self.completed.add(name)
        if state == 3:
            assert self.trigger_cycle is not None, 'BPU-18: release without trigger'
            assert self.cycle - self.trigger_cycle >= self.min_window + 1, 'BPU-18: release before minimum window'
            assert all(done for selected, _, _, done in participants.values() if selected), 'BPU-18: incomplete participant on release'
        self.previous_context = context

    @staticmethod
    def check_completion(name: str, *, done: bool, actual_clean: bool, context: bool,
                         stateful: bool = True) -> None:
        assert not done or (actual_clean and (not context or not stateful)), f'BPU-19: {name} falsely reports completion'
