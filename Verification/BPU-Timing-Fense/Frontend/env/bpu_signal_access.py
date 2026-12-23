"""Bind read-only picker exports when Verilator folds a module port away."""
from __future__ import annotations


class BpuObservationAccess:
    PREFIX = "Frontend_top.Frontend.inner_bpu"
    MODULES = ("phr", "commonHR", "tage", "sc", "ittage", "utage", "uras")

    def __init__(self, dut):
        self._dut = dut
        self._exports = {}
        for module in self.MODULES:
            flat = self.PREFIX.replace(".", "_") + "_" + module + "_"
            for name, signal in vars(dut).items():
                if name.startswith(flat) and hasattr(signal, "value"):
                    path = self.PREFIX + "." + module + "." + name[len(flat):]
                    self._exports[path] = signal

    def GetInternalSignalList(self, prefix):
        getter = getattr(self._dut, "GetInternalSignalList", None)
        native = getter(prefix) if callable(getter) else []
        return sorted(set(native) | {name for name in self._exports if name.startswith(prefix)})

    def GetInternalSignal(self, path, *, is_array=False):
        if not is_array and path in self._exports:
            return self._exports[path]
        getter = getattr(self._dut, "GetInternalSignal", None)
        if not callable(getter):
            return None
        return getter(path, is_array=True) if is_array else getter(path)
