"""Optional Frontend integration; excluded from the Tage module gate."""
import os
import pytest
from env.bpu_tage_fixtures import tage_proof

DUT_ENABLED = (os.getenv('TB_ENABLE_DUT_TESTS') == '1'
               and os.getenv('TB_ENABLE_TAGE_FRONTEND_INTEGRATION') == '1')


def _mark_function_points(request, points, kind):
    request.node.user_properties.extend([('function_points', ','.join(points)), ('coverage_kind', kind)])


@pytest.mark.skipif(not DUT_ENABLED, reason="enable DUT tests and TB_ENABLE_TAGE_FRONTEND_INTEGRATION=1")
@pytest.mark.parametrize("points", [["TAGE-01", "TAGE-24", "TAGE-26", "TAGE-27", "TAGE-28"]])
def test_tage_train_flush_retrain(env, tmp_path, request, points, tage_proof):
    from env.bpu_tage_frontend_scenarios import run_frontend_proof
    _mark_function_points(request, points, "frontend_proof")
    run_frontend_proof(env, tmp_path, request, tage_proof)

