"""Regressions for RAS recovery diagnostics and cold-lookup preconditions."""
from collections import Counter
from types import SimpleNamespace

import pytest

from env import bpu_flush_scenarios
from env.bpu_predictor_flush_whitebox import (
    FullFrontendPredictorFlushProbe,
    PredictorFlushStimulusBlocked,
)


def test_training_resync_timeout_preserves_target_and_snapshot(monkeypatch):
    env = SimpleNamespace(bpu_flush_observer=SimpleNamespace(transactions=[]))
    monkeypatch.setattr(bpu_flush_scenarios, "InjectRedirectSequence",
                        lambda *args, **kwargs: SimpleNamespace(run=lambda target_env: False))
    monkeypatch.setattr(bpu_flush_scenarios, "api_Frontend_capture_frontend_stall_snapshot",
                        lambda target_env: {"backend_state": {"commit_ptr": {"flag": 1, "value": 17}}})
    with pytest.raises(AssertionError) as failure:
        bpu_flush_scenarios._resync_to_training_entry(
            env, "ras_training_2_resync", context_rebase=False, target_pc=0x80000000)
    message = str(failure.value)
    assert "ras_training_2_resync" in message and "4096 cycles" in message
    assert "0x80000000" in message and '"value": 17' in message


def test_ras_cold_lookup_rejects_training_overlap():
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = SimpleNamespace(name="ras")
    probe._post_flush = {"lookup": 0, "prediction": 0, "training": 0}
    probe.totals = Counter()

    def step(cycles):
        probe.totals.update(lookup=1, training=1)

    with pytest.raises(PredictorFlushStimulusBlocked, match="ras training resumed"):
        probe.assert_clean_post_flush_lookup(SimpleNamespace(step=step), max_cycles=1)


def test_ras_cold_lookup_rejects_no_lookup_even_when_state_is_clean():
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = SimpleNamespace(name="ras")
    probe._post_flush = {"lookup": 0, "prediction": 0, "training": 0}
    probe.totals = Counter()
    with pytest.raises(PredictorFlushStimulusBlocked, match="no clean post-flush lookup"):
        probe.assert_clean_post_flush_lookup(SimpleNamespace(step=lambda cycles: None), max_cycles=2)
