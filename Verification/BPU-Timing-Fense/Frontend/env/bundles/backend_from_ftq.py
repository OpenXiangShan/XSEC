from __future__ import annotations

from toffee import Bundle, Signal


class BackendFromFtqBundle(Bundle):
    SIGNAL_BINDINGS = {
        'io_backend_fromFtq_wen': ('io_backend_fromFtq_wen', 'io_backend_fromFtq_wen_0'),
        'io_backend_fromFtq_ftqIdx': ('io_backend_fromFtq_ftqIdx', 'io_backend_fromFtq_ftqIdx_0'),
        'io_backend_fromFtq_startPc_addr': ('io_backend_fromFtq_startPc_addr', 'io_backend_fromFtq_startPc_0_addr'),
    }
    io_backend_fromFtq_wen = Signal()
    io_backend_fromFtq_ftqIdx = Signal()
    io_backend_fromFtq_startPc_addr = Signal()
