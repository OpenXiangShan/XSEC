#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FRONTEND_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
REPO_DIR=$(cd -- "$FRONTEND_DIR/../../../.." && pwd)
WORKSPACE_DIR=$(cd -- "$REPO_DIR/.." && pwd)
export TB_BPU_RTL_BUILD_ROOT="${TB_BPU_RTL_BUILD_ROOT:-$WORKSPACE_DIR/out/bpu-function-observe-20260917}"
export TB_DUT_BUILD_ROOT="${TB_DUT_BUILD_ROOT:-$TB_BPU_RTL_BUILD_ROOT}"
export PYTHONPATH="$FRONTEND_DIR:$TB_DUT_BUILD_ROOT/pylib:${PYTHONPATH:-}"
RUN_TAG=$(TZ=Asia/Shanghai date +%Y%m%d_%H%M%S)
RUN_DIR="${TB_RAS_RUN_DIR:-$WORKSPACE_DIR/frontend_runs/ras_proof_$RUN_TAG}"
mkdir -p "$RUN_DIR"
RUN_DIR=$(cd -- "$RUN_DIR" && pwd)
if [[ -e "$RUN_DIR/junit/ras.xml" || -e "$RUN_DIR/funcov/pytest_outcomes.json" ]]; then
  printf '%s\n' "Existing results in $RUN_DIR; choose a new TB_RAS_RUN_DIR." >&2
  exit 2
fi
mkdir -p "$RUN_DIR/logs" "$RUN_DIR/junit" "$RUN_DIR/funcov" "$RUN_DIR/coverage" "$RUN_DIR/waveforms"
export TB_ENABLE_DUT_TESTS=1
export TB_RAS_PROOF_DIR="$RUN_DIR/proof"
export TB_FUNCOV_DIR="$RUN_DIR/funcov"
export TB_COVERAGE_DIR="$RUN_DIR/coverage"
export TB_WAVEFORM_DIR="$RUN_DIR/waveforms"
export TB_REG_LOG_FILE="$RUN_DIR/logs/pytest_$RUN_TAG.log"
export TB_RAS_RUN_DIR="$RUN_DIR"

# A persisted argv/environment record makes the actual tested build reviewable.
python "$SCRIPT_DIR/report_ras_function_proof.py" "$RUN_DIR" --record-command "$@"
set +e
bash "$SCRIPT_DIR/run_pytest_with_log.sh" \
  "$FRONTEND_DIR/tests/test_ras_functions.py" \
  "$FRONTEND_DIR/tests/test_bpu_functions.py" \
  --junitxml="$RUN_DIR/junit/ras.xml" "$@"
TEST_STATUS=$?
set -e
python "$SCRIPT_DIR/report_ras_function_proof.py" "$RUN_DIR"
exit "$TEST_STATUS"
