"""Keep public Python pin names usable across the current RTL spelling change."""


def install_frontend_aliases(dut):
    aliases = {}
    for name in dir(dut):
        old = name.replace('io_csrCtrl_bpCtrl_', 'io_csrCtrl_bp_ctrl_')
        old = old.replace('io_csrCtrl_pfCtrl_', 'io_csrCtrl_pf_ctrl_')
        old = old.replace('io_csrCtrl_distributeCsr_', 'io_csrCtrl_distribute_csr_')
        if old != name:
            aliases[old] = name
    aliases.update({
        'io_backend_canAccept': 'io_backend_toIBuf_decodeCanAccept',
        'io_backend_fromFtq_wen': 'io_backend_fromFtq_wen_0',
        'io_backend_fromFtq_ftqIdx': 'io_backend_fromFtq_ftqIdx_0',
        'io_backend_fromFtq_startPc_addr': 'io_backend_fromFtq_startPc_0_addr',
    })
    installed = {}
    for alias, actual in aliases.items():
        if getattr(dut, alias, None) is not None:
            continue
        pin = getattr(dut, actual, None)
        if pin is not None:
            setattr(dut, alias, pin)
            installed[alias] = actual
    return installed


def require_frontend_traffic_ports(dut):
    # Whole-core release optimization drops these fields. Treating them as
    # zero would change FTQ grouping and weaken the frontend oracle.
    required = [f'io_backend_cfVec_{i}_bits_isLastInFtqEntry' for i in range(8)]
    required += ['io_backend_fromFtq_wen', 'io_backend_fromFtq_ftqIdx',
                 'io_backend_fromFtq_startPc_addr', 'io_backend_canAccept']
    missing = [name for name in required if getattr(dut, name, None) is None]
    if missing:
        raise RuntimeError('Frontend traffic DUT lacks required monitor/control ports: '
                           + ', '.join(missing) + '. Generate a dedicated Frontend verification '
                           'binding preserving these ports; whole-core release RTL alone is insufficient.')
