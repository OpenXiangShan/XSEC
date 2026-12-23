from __future__ import annotations

from types import SimpleNamespace

from env import api as env_api


class _ApiTargetCursorEnv:
    def __init__(self) -> None:
        self.backend_model = SimpleNamespace()


class _BpuContextFlushEnv:
    def __init__(self) -> None:
        self.calls = []

    def set_bp_context_flush_enable(self, **kwargs):
        self.calls.append(("enable", kwargs))
        return dict(kwargs)

    def step(self, cycles):
        self.calls.append(("step", int(cycles)))

    def pulse_bpu_flush(self, **kwargs):
        self.calls.append(("bpu_flush", kwargs))


def test_arm_bpu_context_flush_obeys_control_and_request_timing() -> None:
    """Validate the API sequence and timing parameters passed to FrontendEnv."""
    env = _BpuContextFlushEnv()
    cfg = env_api.api_Frontend_arm_bpu_context_flush(
        env,
        ctrl_settle_cycles=3,
        fencei_high_cycles=2,
        post_fencei_cycles=4,
    )

    expected = {
        "bpu_flush_enable": 1,
        "ubtb_flush_enable": 1,
        "abtb_flush_enable": 0,
        "mbtb_flush_enable": 0,
        "tage_flush_enable": 0,
        "sc_flush_enable": 0,
        "ittage_flush_enable": 0,
        "ras_flush_enable": 0,
    }
    assert cfg == expected
    assert env.calls == [
        ("enable", expected),
        ("step", 3),
        ("bpu_flush", {"high_cycles": 2, "settle_cycles": 4}),
    ]


def test_run_until_golden_complete_passes_target_cursor_env_var(monkeypatch) -> None:
    captured = {}

    def fake_run_until_golden_trace_complete(env, **kwargs):
        captured["env"] = env
        captured.update(kwargs)
        return SimpleNamespace(
            ok=True,
            completed=True,
            status="cursor_target",
            cycles_run=5,
            cursor=12,
            total_entries=99,
            pending_work=0,
            monitor_error_count=0,
        )

    monkeypatch.setenv("TB_TRACE_TARGET_CURSOR", "12")
    monkeypatch.setattr(env_api, "run_until_golden_trace_complete", fake_run_until_golden_trace_complete)

    env = _ApiTargetCursorEnv()
    result = env_api.api_Frontend_run_until_golden_complete(env, max_cycles=100)

    assert result is True
    assert captured["env"] is env
    assert captured["target_cursor"] == 12
