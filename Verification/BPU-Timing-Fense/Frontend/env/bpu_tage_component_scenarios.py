"""Compatibility entry points using the shared generated-Tage RTL driver.

No separate TageCoverage picker package or independent stale RTL is required.
The TAGE-01..28 plus TAGE-30 module campaign lives in tests/test_tage_functions.py.
"""
from __future__ import annotations
from dataclasses import dataclass
import pytest
from .bpu_tage_observations import TageTopology, normal_observations
from .bpu_tage_proof import ProofRecorder, proof_directory
from .bpu_tage_directed_scenarios import run_normal_case


@dataclass
class ComponentBundle:
    dut: object
    topology: TageTopology
    testcase: str
    run_id: str


@pytest.fixture
def dut(request, tmp_path):
    from .bpu_rtl_dut import ModuleDut
    topology = TageTopology()
    instance = ModuleDut('Tage', tmp_path, normal_observations(topology), probe_inputs={'probe_memory_row': 32})
    return ComponentBundle(instance, topology, request.node.nodeid, request.config._tage_run_id)


def _recorder(bundle, suffix):
    return ProofRecorder(bundle.testcase + suffix, proof_directory(), run_id=bundle.run_id)


def run_tage_provider_alt_allocation_counter_and_history_stress(dut, seed):
    proof = _recorder(dut, f'/normal-{seed}')
    for subcase in ('provider', 'alternate', 'allocation', 'replacement', 'periodic'):
        run_normal_case(dut, subcase, proof, seed=seed)


def run_tage_exhaustive_single_branch_provider_metadata(dut):
    proof = _recorder(dut, '/exhaustive')
    for subcase in ('counter', 'useful'):
        run_normal_case(dut, subcase, proof)
