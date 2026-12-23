"""TAGE-29 selection/dispatch at the real BPU boundary."""
import os
import pytest
from env.bpu_tage_fixtures import tage_proof


@pytest.fixture(scope='module')
def bpu_tage_dut(tmp_path_factory):
    from env.bpu_tage_bpu_scenarios import make_bpu_tage_dut
    return make_bpu_tage_dut(tmp_path_factory.mktemp('bpu_tage_mask'))


@pytest.mark.skipif(os.getenv('TB_ENABLE_DUT_TESTS') != '1', reason='enable DUT tests')
@pytest.mark.parametrize('point,subcase', [('TAGE-29', s) for s in ('quiet', 'active', 'selected_dispatch')])
def test_bpu_tage_mask(bpu_tage_dut, point, subcase, tage_proof, request):
    from env.bpu_tage_bpu_scenarios import run_bpu_mask_case
    request.node.user_properties.extend([('function_points', point), ('coverage_kind', 'bpu_top_proof')])
    run_bpu_mask_case(bpu_tage_dut, subcase, tage_proof)
