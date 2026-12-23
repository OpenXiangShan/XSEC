"""Shared RTL fingerprints for TAGE Frontend build provenance."""
from __future__ import annotations

import hashlib

from .bpu_config_contracts import reachable_rtl


def rtl_hashes(root, module='Tage'):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p, _ in reachable_rtl(module, root)}

