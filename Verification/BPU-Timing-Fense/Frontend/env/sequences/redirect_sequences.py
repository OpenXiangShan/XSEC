from __future__ import annotations

from dataclasses import dataclass

from ..transactions import PcSequenceExpectation, RedirectTxn


def _recent_pcs(env, limit: int = 16) -> list[int]:
    recent = getattr(env.monitor, "recent_pcs", None)
    if callable(recent):
        return [int(pc) for pc in recent(limit=int(limit))]
    observations = getattr(env.monitor, "observations", [])
    return [int(obs.pc) for obs in observations[-int(limit) :]]


def _monitor_pc_count(env) -> int:
    observations = getattr(env.monitor, "observations", None)
    if observations is not None:
        return len(observations)
    recent = getattr(env.monitor, "recent_pcs", None)
    if callable(recent):
        return len(recent(limit=1 << 30))
    return 0


def _new_monitor_pcs(env, start_count: int) -> list[int]:
    observations = getattr(env.monitor, "observations", None)
    if observations is not None:
        return [int(obs.pc) for obs in observations[int(start_count) :]]
    recent = getattr(env.monitor, "recent_pcs", None)
    if callable(recent):
        pcs = list(recent(limit=1 << 30))
        return [int(pc) for pc in pcs[int(start_count) :]]
    return []


def _advance_pc_matches(env, expected_pcs, max_cycles: int) -> bool:
    observations = getattr(env.monitor, "observations", [])
    idx = 0
    cursor = 0

    def _consume() -> int:
        nonlocal idx, cursor
        while cursor < len(observations) and idx < len(expected_pcs):
            if int(observations[cursor].pc) == int(expected_pcs[idx]):
                idx += 1
            cursor += 1
        return idx

    if _consume() >= len(expected_pcs):
        return True

    for _ in range(max(0, int(max_cycles))):
        env.step(1)
        if _consume() >= len(expected_pcs):
            return True
    return False


@dataclass(frozen=True)
class InjectRedirectSequence:
    txn: RedirectTxn
    delay_cycles: int | None = None
    flush_on_drive: bool = False

    def run(self, env) -> bool:
        start_count = _monitor_pc_count(env)
        kwargs = {} if self.delay_cycles is None else {"delay_cycles": self.delay_cycles}
        if self.flush_on_drive:
            kwargs["flush_on_drive"] = True
        env.backend_model.inject_redirect(self.txn.target_pc, self.txn.reason, **kwargs)
        for _ in range(max(0, int(self.txn.max_cycles))):
            env.step(1)
            if self.txn.target_pc in _new_monitor_pcs(env, start_count):
                return True
        return False


@dataclass(frozen=True)
class CheckPcSequence:
    expectation: PcSequenceExpectation

    def run(self, env) -> bool:
        if not self.expectation.expected_pcs:
            return True
        return _advance_pc_matches(
            env,
            self.expectation.expected_pcs,
            max_cycles=int(self.expectation.max_cycles),
        )
