"""Shared fixtures; each proof record retains its owning campaign."""
from dataclasses import dataclass
import pytest
from .bpu_tage_observations import TageTopology, table_instances
from .bpu_tage_proof import ProofRecorder, proof_directory, campaign_for_testcase

@dataclass
class TageBundle:
    dut: object
    topology: TageTopology
    instance: str | None = None


@pytest.fixture
def tage_proof(request):
    return ProofRecorder(request.node.nodeid, proof_directory(), run_id=request.config._tage_run_id,
                         campaign=campaign_for_testcase(request.node.nodeid) or 'module')


@pytest.fixture(scope="module", params=table_instances(), ids=lambda p: p[1] + "-" + p[0])
def tage_table_dut(request, tmp_path_factory):
    from env.bpu_rtl_dut import ModuleDut
    module, instance = request.param
    topology = TageTopology(module)
    directory = tmp_path_factory.mktemp("tage_" + instance)
    topology.save(directory)
    dut = ModuleDut(module, directory, topology.observations, probe_inputs={"probe_memory_row": 32})
    return TageBundle(dut, topology, instance)


@pytest.fixture(scope="module")
def tage_top_dut(tmp_path_factory):
    from env.bpu_rtl_dut import ModuleDut
    topology = TageTopology()
    directory = tmp_path_factory.mktemp("tage_top")
    topology.save(directory)
    dut = ModuleDut("Tage", directory, topology.observations, probe_inputs={"probe_memory_row": 32})
    return TageBundle(dut, topology)


@pytest.fixture(scope="module")
def tage_normal_dut(tmp_path_factory):
    from env.bpu_rtl_dut import ModuleDut
    from env.bpu_tage_observations import normal_observations
    topology = TageTopology()
    directory = tmp_path_factory.mktemp("tage_normal")
    dut = ModuleDut("Tage", directory, normal_observations(topology), probe_inputs={"probe_memory_row": 32})
    return TageBundle(dut, topology)

