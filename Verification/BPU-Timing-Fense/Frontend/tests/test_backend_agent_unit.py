from env.agents.backend_agent import BackendAgent
from env.bundles.backend_ctrl import BackendCtrlBundle


class _Signal:
    def __init__(self) -> None:
        self.value = 0


class _BackendCtrlFake(BackendCtrlBundle):
    def __init__(self) -> None:
        singles = (
            "can_accept",
            "backend_empty",
            "commit_valid",
            "commit_bits_flag",
            "commit_bits_value",
            "redirect_valid",
            "redirect_bits_pc",
            "redirect_bits_target",
            "redirect_bits_taken",
            "redirect_bits_ftq_idx_flag",
            "redirect_bits_ftq_idx_value",
            "redirect_bits_ftq_offset",
            "redirect_bits_is_rvc",
            "redirect_bits_attribute_branch_type",
            "redirect_bits_attribute_ras_action",
            "redirect_bits_level",
            "redirect_bits_backend_igpf",
            "redirect_bits_backend_ipf",
            "redirect_bits_backend_iaf",
            "redirect_bits_debug_is_ctrl",
            "redirect_bits_debug_is_mem_vio",
            "wfi_req",
            "ftq_idx_ahead_0_valid",
            "ftq_idx_ahead_0_bits_flag",
            "ftq_idx_ahead_0_bits_value",
        )
        for name in singles:
            object.__setattr__(self, name, _Signal())
        for name, size in (
            ("resolve_valid", 3),
            ("call_ret_commit_valid", 8),
            ("call_ret_commit_bits_ras_action", 8),
            ("call_ret_commit_bits_ftq_ptr_value", 8),
        ):
            object.__setattr__(self, name, [_Signal() for _ in range(size)])


def _value(signal) -> int:
    return int(signal.value)


def test_redirect_drives_ftq_index_one_cycle_before_payload() -> None:
    interface = _BackendCtrlFake()
    agent = BackendAgent()
    agent.bind(interface)

    agent.start_cycle(can_accept=1)
    agent.drive_redirect(
        {
            "pc": 0x80000100,
            "target_pc": 0x80000200,
            "ftq_flag": 1,
            "ftq_value": 17,
            "ftq_offset": 2,
        }
    )

    assert _value(interface.ftq_idx_ahead_0_valid) == 1
    assert _value(interface.ftq_idx_ahead_0_bits_flag) == 1
    assert _value(interface.ftq_idx_ahead_0_bits_value) == 17
    assert _value(interface.redirect_valid) == 0

    agent.start_cycle(can_accept=1)

    assert _value(interface.ftq_idx_ahead_0_valid) == 0
    assert _value(interface.redirect_valid) == 1
    assert _value(interface.redirect_bits_ftq_idx_flag) == 1
    assert _value(interface.redirect_bits_ftq_idx_value) == 17
    assert _value(interface.redirect_bits_target) == 0x80000200
