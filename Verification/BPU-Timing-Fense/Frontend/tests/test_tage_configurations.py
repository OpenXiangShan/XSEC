"""Separate HasBpuFlush=false build and equivalence acceptance."""
import os
import pytest


def _mark_function_points(request, points, kind):
    request.node.user_properties.extend([('function_points', ','.join(points)), ('coverage_kind', kind)])


@pytest.mark.skipif(
    os.getenv("TB_ENABLE_DUT_TESTS") != "1" or not os.getenv("TB_BPU_DISABLED_BUILD_ROOT"),
    reason=(
        "TAGE-31 needs HasBpuFlush=false build (TB_BPU_DISABLED_BUILD_ROOT); "
        "N/A for HasBpuFlush=true-only campaigns"
    ),
)
@pytest.mark.parametrize("point", ["TAGE-31"])
def test_tage_disabled_structure(point, request):
    from env.bpu_config_contracts import check_disabled_structure

    _mark_function_points(request, [point], "config")
    check_disabled_structure("Tage")


@pytest.mark.skipif(
    os.getenv("TB_ENABLE_DUT_TESTS") != "1"
    or not os.getenv("TB_BPU_DISABLED_BUILD_ROOT")
    or not os.getenv("TB_BPU_BASELINE_BUILD_ROOT")
    or not os.getenv("TB_BPU_EQUIVALENCE_VECTORS"),
    reason=(
        "TAGE-32 needs disabled/baseline builds + TB_BPU_EQUIVALENCE_VECTORS; "
        "N/A for HasBpuFlush=true-only campaigns"
    ),
)
@pytest.mark.parametrize("point", ["TAGE-32"])
def test_tage_disabled_dynamic_equivalence(point, tmp_path, request):
    from env.bpu_config_contracts import check_disabled_replay

    _mark_function_points(request, [point], "config")
    check_disabled_replay("Tage", tmp_path)

