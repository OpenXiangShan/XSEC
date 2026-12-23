#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FRONTEND_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
REPO_DIR=$(cd -- "$FRONTEND_DIR/../../../.." && pwd)
WORKSPACE_DIR=$(cd -- "$REPO_DIR/.." && pwd)
export TB_BPU_RTL_BUILD_ROOT="${TB_BPU_RTL_BUILD_ROOT:-$WORKSPACE_DIR/out/bpu-function-observe-20261015}"
export TB_DUT_BUILD_ROOT="${TB_DUT_BUILD_ROOT:-$TB_BPU_RTL_BUILD_ROOT}"
export PYTHONPATH="$FRONTEND_DIR:$TB_DUT_BUILD_ROOT/pylib:${PYTHONPATH:-}"
RUN_TAG=$(TZ=Asia/Shanghai date +%Y%m%d_%H%M%S)
RUN_DIR="${TB_UTAGE_RUN_DIR:-$WORKSPACE_DIR/frontend_runs/utage_proof_$RUN_TAG}"
mkdir -p "$RUN_DIR"
if [[ -e "$RUN_DIR/command.json" || -e "$RUN_DIR/junit/utage.xml" ]]; then
  printf 'Existing results: %s; choose a new TB_UTAGE_RUN_DIR.\n' "$RUN_DIR" >&2
  exit 2
fi
mkdir -p "$RUN_DIR/logs" "$RUN_DIR/junit" "$RUN_DIR/funcov" "$RUN_DIR/coverage" "$RUN_DIR/waveforms" "$RUN_DIR/proof/modules"
export TB_ENABLE_DUT_TESTS=1
export TB_ENABLE_FST_DUMP="${TB_ENABLE_FST_DUMP:-1}"
export TB_ENABLE_DUT_COVERAGE="${TB_ENABLE_DUT_COVERAGE:-1}"
export TB_FUNCOV_DIR="$RUN_DIR/funcov"
export TB_COVERAGE_DIR="$RUN_DIR/coverage"
export TB_WAVEFORM_DIR="$RUN_DIR/waveforms"
export TB_UTAGE_MODULE_DIR="$RUN_DIR/proof/modules"
export TB_UTAGE_PROOF_DIR="$RUN_DIR/proof/checks"
export TB_BPU_SAMPLE_FORMAT="${TB_BPU_SAMPLE_FORMAT:-compact}"
cd "$REPO_DIR"
python "$SCRIPT_DIR/report_utage_function_proof.py" "$RUN_DIR" --record-command "$@"
printf 'uTAGE results: %s\n' "$RUN_DIR"
test_status=0
python -m pytest -p no:rerunfailures -q "$FRONTEND_DIR/tests/test_utage_functions.py" \
  --junitxml="$RUN_DIR/junit/utage.xml" "$@" 2>&1 | tee "$RUN_DIR/logs/pytest.log" || test_status=$?
report_status=0
python "$SCRIPT_DIR/report_utage_function_proof.py" "$RUN_DIR" || report_status=$?
if (( test_status != 0 )); then exit "$test_status"; fi
exit "$report_status"
