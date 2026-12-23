"""Optional full Frontend uBTB integration, separate from module flush tests.

Enable TB_ENABLE_DUT_TESTS=1 and TB_ENABLE_UBTB_INTEGRATION=1 with a compatible
Frontend DUT build. Module parameter-path tests live in test_ubtb_functions.py.
"""
from __future__ import annotations

import os

import pytest


@pytest.mark.skipif(os.getenv("TB_ENABLE_DUT_TESTS") != "1", reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
@pytest.mark.skipif(os.getenv("TB_ENABLE_UBTB_INTEGRATION") != "1",
                    reason="set TB_ENABLE_UBTB_INTEGRATION=1 for Frontend integration")
@pytest.mark.parametrize("predictor", ["ubtb"])
def test_ubtb_train_flush_retrain(env, tmp_path, request, predictor):
    from env.bpu_flush_scenarios import run_predictor_flush
    run_predictor_flush(env, tmp_path, request, predictor)

