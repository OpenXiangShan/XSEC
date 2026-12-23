#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FRONTEND_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
REPO_DIR=$(cd -- "$FRONTEND_DIR/../../../.." && pwd)
WORKSPACE_DIR=$(cd -- "$REPO_DIR/.." && pwd)
export TB_BPU_RTL_BUILD_ROOT="${TB_BPU_RTL_BUILD_ROOT:-$WORKSPACE_DIR/out/bpu-function-observe-20260917}"
export TB_DUT_BUILD_ROOT="${TB_DUT_BUILD_ROOT:-$TB_BPU_RTL_BUILD_ROOT}"
export PYTHONPATH="$FRONTEND_DIR:$TB_DUT_BUILD_ROOT/pylib:${PYTHONPATH:-}"

PROOF_SUITE="${TB_TAGE_PROOF_SUITE:-module}"
if [[ "${1:-}" == "--suite" ]]; then
  PROOF_SUITE="${2:?--suite requires module, bpu, frontend, document, static or config}"
  shift 2
fi
case "$PROOF_SUITE" in
  module) TEST_FILES=("$FRONTEND_DIR/tests/test_tage_functions.py") ;;
  bpu) TEST_FILES=("$FRONTEND_DIR/tests/test_bpu_tage_functions.py") ;;
  frontend) TEST_FILES=("$FRONTEND_DIR/tests/test_frontend_tage_integration.py") ;;
  # The document is tage.md (TAGE-01..28 plus TAGE-30).  BPU TAGE-29 remains available
  # through the explicit --suite bpu entry and is not part of this gate.
  document) TEST_FILES=("$FRONTEND_DIR/tests/test_tage_functions.py") ;;
  static) TEST_FILES=("$FRONTEND_DIR/tests/test_tage_source_contracts.py") ;;
  config) TEST_FILES=("$FRONTEND_DIR/tests/test_tage_configurations.py") ;;
  *) printf 'Unknown TAGE suite: %s\n' "$PROOF_SUITE" >&2; exit 2 ;;
esac

if [[ "${1:-}" == "--check-config" ]]; then
  python - <<'PY'
import json
from env.bpu_tage_observations import TageTopology
topology = TageTopology()
print(json.dumps({'build_id': topology.build_id, 'table_instances': [table.path for table in topology.tables],
                  'completion_offset': topology.completion_offset}, indent=2))
PY
  exit 0
fi

RUN_TAG=$(TZ=Asia/Shanghai date +%Y%m%d_%H%M%S)
RUN_DIR="${TB_TAGE_RUN_DIR:-$WORKSPACE_DIR/frontend_runs/tage_$RUN_TAG}"
mkdir -p "$RUN_DIR/logs" "$RUN_DIR/junit" "$RUN_DIR/funcov" "$RUN_DIR/coverage" "$RUN_DIR/waveforms"
if [[ -e "$RUN_DIR/junit/tage.xml" || -e "$RUN_DIR/funcov/pytest_outcomes.json" ]]; then
  printf '%s\n' "Existing campaign results in $RUN_DIR; choose a new TB_TAGE_RUN_DIR." >&2
  exit 2
fi
export TB_ENABLE_DUT_TESTS=1
export TB_TAGE_PROOF_SUITE="$PROOF_SUITE"
export TB_TAGE_REQUIRE_FULL_PROOF=0
export TB_TAGE_REQUIRE_DOCUMENT_PROOF=0
case "$PROOF_SUITE" in
  module|bpu|frontend|document) export TB_TAGE_REQUIRE_FULL_PROOF=1 ;;
esac
if [[ "$PROOF_SUITE" == document ]]; then
  export TB_TAGE_REQUIRE_DOCUMENT_PROOF=1
fi
if [[ "$PROOF_SUITE" == frontend ]]; then
  export TB_ENABLE_TAGE_FRONTEND_INTEGRATION=1
  export TB_TAGE_TRAIN_TIMEOUT_SECS="${TB_TAGE_TRAIN_TIMEOUT_SECS:-900}"
fi
export TB_FUNCOV_DIR="$RUN_DIR/funcov"
export TB_TAGE_PROOF_DIR="$RUN_DIR/funcov/tage_proof"
export TB_COVERAGE_DIR="$RUN_DIR/coverage"
export TB_WAVEFORM_DIR="$RUN_DIR/waveforms"
# Lossless indexed samples avoid repeating thousands of signal names per cycle.
export TB_BPU_SAMPLE_FORMAT="${TB_BPU_SAMPLE_FORMAT:-compact}"
export TB_REG_LOG_FILE="$RUN_DIR/logs/pytest_$RUN_TAG.log"
printf 'TAGE proof suite: %s\n' "$PROOF_SUITE"
bash "$SCRIPT_DIR/run_pytest_with_log.sh" "${TEST_FILES[@]}" \
  --junitxml="$RUN_DIR/junit/tage.xml" "$@"
