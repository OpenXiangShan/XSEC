#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FRONTEND_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
XS_ROOT=$(cd -- "$FRONTEND_DIR/../../../.." && pwd)
DEFAULT_SNAPSHOT=candidate_ff4720_0b245078_20260901
SNAPSHOT="$FRONTEND_DIR/data/delta/$DEFAULT_SNAPSHOT"
RUN_ID="$(date +%Y%m%d_%H%M%S)"
PYTEST_ARGS=()

usage() {
  echo "usage: $0 [--snapshot PATH] [--run-id ID] [--] [pytest arguments...]"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --snapshot)
      SNAPSHOT=$2
      shift 2
      ;;
    --run-id)
      RUN_ID=$2
      shift 2
      ;;
    --)
      shift
      PYTEST_ARGS=("$@")
      break
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "pytest arguments must follow --" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ${#PYTEST_ARGS[@]} -eq 0 || "${PYTEST_ARGS[0]}" == -* ]]; then
  PYTEST_ARGS=("$FRONTEND_DIR/tests" "${PYTEST_ARGS[@]}")
fi

SNAPSHOT=$(cd -- "$SNAPSHOT" && pwd)
DELTA_CLI="$FRONTEND_DIR/scripts/ucagent_delta.py"
python "$DELTA_CLI" check --snapshot "$SNAPSHOT"

TEST_BASELINE="$FRONTEND_DIR/data/test_baselines/ucagent_preexisting"
TEST_CATALOG="$FRONTEND_DIR/data/test_baselines/current_test_catalog.json"
if [[ -f "$TEST_BASELINE/manifest.json" ]]; then
  python "$DELTA_CLI" classify-tests \
    --baseline "$TEST_BASELINE" \
    --current "$FRONTEND_DIR" \
    --output "$TEST_CATALOG"
fi

PAIR_ID=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["pair_id"])' "$SNAPSHOT/rtl_delta.json")
MODIFIED_BUILD_ID=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["modified"]["build_id"])' "$SNAPSHOT/build_identity.json")
MODIFIED_BUILD_ROOT=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["modified"]["build_root"])' "$SNAPSHOT/build_identity.json")
RUN_ROOT="$SNAPSHOT/runs/$RUN_ID"
COVERAGE_DIR="$RUN_ROOT/coverage"
FUNCTIONAL_DIR="$RUN_ROOT/funcov"
MANIFEST="$RUN_ROOT/run_manifest.json"
mkdir -p "$COVERAGE_DIR" "$FUNCTIONAL_DIR"

python "$DELTA_CLI" record-run-manifest \
  --snapshot "$SNAPSHOT" \
  --output "$MANIFEST" \
  --run-id "$RUN_ID" \
  --coverage-dir "$COVERAGE_DIR" \
  --functional-dir "$FUNCTIONAL_DIR" \
  --state RUNNING

echo "[frontend-delta] modified-only regression"
echo "[frontend-delta] pair_id=$PAIR_ID"
echo "[frontend-delta] modified_build_id=$MODIFIED_BUILD_ID"
echo "[frontend-delta] run_id=$RUN_ID"
echo "[frontend-delta] artifacts=$RUN_ROOT"

set +e
TB_ENABLE_DUT_TESTS=1 \
TB_BACKEND_RANDOM_SEED="${TB_BACKEND_RANDOM_SEED:-1}" \
TB_DELTA_PAIR_ID="$PAIR_ID" \
TB_MODIFIED_BUILD_ID="$MODIFIED_BUILD_ID" \
TB_DELTA_RUN_ID="$RUN_ID" \
TB_DUT_BUILD_ROOT="$MODIFIED_BUILD_ROOT" \
TB_COVERAGE_DIR="$COVERAGE_DIR" \
TB_FUNCOV_DIR="$FUNCTIONAL_DIR" \
TB_REG_LOG_FILE="$RUN_ROOT/pytest.log" \
  "$SCRIPT_DIR/run_pytest_with_log.sh" "${PYTEST_ARGS[@]}"
PYTEST_RC=$?
set -e

python "$DELTA_CLI" record-run-manifest \
  --snapshot "$SNAPSHOT" \
  --output "$MANIFEST" \
  --run-id "$RUN_ID" \
  --coverage-dir "$COVERAGE_DIR" \
  --functional-dir "$FUNCTIONAL_DIR" \
  --state FINISHED \
  --pytest-rc "$PYTEST_RC"

echo "[frontend-delta] pytest_rc=$PYTEST_RC"
echo "[frontend-delta] run_manifest=$MANIFEST"
echo "[frontend-delta] coverage_dir=$COVERAGE_DIR"
echo "[frontend-delta] functional_dir=$FUNCTIONAL_DIR"
echo "[frontend-delta] test_catalog=$TEST_CATALOG"
exit "$PYTEST_RC"
