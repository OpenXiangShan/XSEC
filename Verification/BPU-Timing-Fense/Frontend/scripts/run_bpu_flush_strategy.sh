#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FRONTEND_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
SNAPSHOT="$FRONTEND_DIR/data/delta/candidate_ff4720_0b245078_20260901"
SOURCE_ROOT=/nfs/home/liuquanchen/xs-env/XiangShan
SPEC_DIR="$SOURCE_ROOT/XiangShan-BPU/SPEC/RTL-SPEC"
FEATURE_BASELINE_REF=ff4720da42bf8a3a6eef996b0a712cf029523578
MODIFIED_REF=HEAD
RUN_ID="$(date +%Y%m%d_%H%M%S)"
PYTEST_ARGS=()
ENABLED_RTL=""
DISABLED_RTL=""

usage() {
  echo "usage: $0 [--snapshot PATH] [--source-root PATH] [--spec-dir PATH] [--run-id ID] [--feature-baseline-ref REF] [--modified-ref REF] --disabled-rtl-dir PATH [--enabled-rtl-dir PATH] [--] [pytest arguments...]"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --snapshot) SNAPSHOT=$2; shift 2 ;;
    --source-root) SOURCE_ROOT=$2; shift 2 ;;
    --spec-dir) SPEC_DIR=$2; shift 2 ;;
    --run-id) RUN_ID=$2; shift 2 ;;
    --feature-baseline-ref) FEATURE_BASELINE_REF=$2; shift 2 ;;
    --modified-ref) MODIFIED_REF=$2; shift 2 ;;
    --enabled-rtl-dir) ENABLED_RTL=$2; shift 2 ;;
    --disabled-rtl-dir) DISABLED_RTL=$2; shift 2 ;;
    --) shift; PYTEST_ARGS=("$@"); break ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SNAPSHOT=$(cd -- "$SNAPSHOT" && pwd)
DELTA_CLI="$FRONTEND_DIR/scripts/ucagent_delta.py"
SCOPE="$SNAPSHOT/bpu_flush_strategy_scope.json"
SPEC="$SNAPSHOT/bpu_flush_strategy_delta_spec.json"

# FENCE.TIME integration uses the team rocket-chip fork, but UT must keep the
# dependency at the stable a2df1a revision rather than following that branch.
# Check the exact source tree before collecting any DUT evidence.
PYTHONPATH="$FRONTEND_DIR${PYTHONPATH:+:$PYTHONPATH}" \
  python - "$SOURCE_ROOT" <<'PY'
import json
import sys

from env.build_provenance import validate_rocket_chip_provenance

print(json.dumps(validate_rocket_chip_provenance(sys.argv[1]), sort_keys=True))
PY

BASELINE_RTL=$(python - "$SNAPSHOT/build_identity.json" <<'PY'
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8"))["baseline"]["rtl_root"])
PY
)

MODIFIED_RTL=$(python - "$SNAPSHOT/build_identity.json" <<'PY'
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8"))["modified"]["rtl_root"])
PY
)

if [[ -z "$ENABLED_RTL" ]]; then
  ENABLED_RTL=$MODIFIED_RTL
fi
if [[ -z "$DISABLED_RTL" ]]; then
  echo "[bpu-flush-strategy] --disabled-rtl-dir must name an independently elaborated HasBpuFlush=false RTL directory" >&2
  exit 2
fi
ENABLED_RTL=$(cd -- "$ENABLED_RTL" && pwd)
DISABLED_RTL=$(cd -- "$DISABLED_RTL" && pwd)

python "$SCRIPT_DIR/audit_bpu_flush_disabled_rtl.py" \
  --enabled-rtl-dir "$ENABLED_RTL" \
  --disabled-rtl-dir "$DISABLED_RTL" \
  --baseline-rtl-dir "$BASELINE_RTL" \
  --output "$SNAPSHOT/bpu_flush_disabled_rtl_audit.json"

python "$DELTA_CLI" check --snapshot "$SNAPSHOT"
python - "$SCOPE" "$SPEC" <<'PY'
import json
import sys

scope_path, spec_path = sys.argv[1:]
scope = json.load(open(scope_path, encoding="utf-8"))
json.load(open(spec_path, encoding="utf-8"))
if (scope.get("feature_review") or {}).get("status") != "APPROVED":
    raise SystemExit("BPU flush strategy scope is not explicitly approved")
PY

set +e
"$SCRIPT_DIR/run_ucagent_delta_regression.sh" \
  --snapshot "$SNAPSHOT" \
  --run-id "$RUN_ID" \
  -- "${PYTEST_ARGS[@]}"
PYTEST_RC=$?
set -e

if [[ "$PYTEST_RC" -ne 0 ]]; then
  echo "[bpu-flush-strategy] modified-DUT regression failed: rc=$PYTEST_RC" >&2
  exit "$PYTEST_RC"
fi

RUN_ROOT="$SNAPSHOT/runs/$RUN_ID"
FULL_REPORT="$RUN_ROOT/delta_coverage.json"
STRATEGY_EVIDENCE="$RUN_ROOT/bpu_flush_strategy_evidence.json"
SUPPLEMENTAL_DIR="$SNAPSHOT/ubtb_line_closure"
python "$DELTA_CLI" build-bpu-flush-strategy-evidence \
  --snapshot "$SNAPSHOT" \
  --scope "$SCOPE" \
  --spec "$SPEC" \
  --functional-dir "$RUN_ROOT/funcov" \
  --run-manifest "$RUN_ROOT/run_manifest.json" \
  --output "$STRATEGY_EVIDENCE"

"$SCRIPT_DIR/run_ubtb_line_closure.sh" --snapshot "$SNAPSHOT"

set +e
python "$DELTA_CLI" extract-delta-coverage \
  --snapshot "$SNAPSHOT" \
  --coverage-dir "$RUN_ROOT/coverage" \
  --supplemental-coverage "$SUPPLEMENTAL_DIR/microbtb_line_closure.dat" \
  --supplemental-evidence "$SUPPLEMENTAL_DIR/microbtb_line_closure_evidence.json" \
  --functional-dir "$RUN_ROOT/funcov" \
  --spec "$SPEC" \
  --evidence "$STRATEGY_EVIDENCE" \
  --run-manifest "$RUN_ROOT/run_manifest.json" \
  --output "$FULL_REPORT" \
  --html "$RUN_ROOT/delta_coverage.html"
EXTRACT_RC=$?
set -e
if [[ "$EXTRACT_RC" -ne 0 && "$EXTRACT_RC" -ne 2 ]]; then
  exit "$EXTRACT_RC"
fi

set +e
python "$DELTA_CLI" rescope-delta-coverage \
  --snapshot "$SNAPSHOT" \
  --input-report "$FULL_REPORT" \
  --scope "$SCOPE" \
  --spec "$SPEC" \
  --evidence "$STRATEGY_EVIDENCE" \
  --output "$SNAPSHOT/bpu_flush_strategy_coverage.json" \
  --html "$SNAPSHOT/bpu_flush_strategy_coverage.html"
RESCOPE_RC=$?
set -e
if [[ "$RESCOPE_RC" -ne 0 && "$RESCOPE_RC" -ne 2 ]]; then
  exit "$RESCOPE_RC"
fi

echo "[bpu-flush-strategy] report=$SNAPSHOT/bpu_flush_strategy_coverage.html"
echo "[bpu-flush-strategy] test_catalog=$FRONTEND_DIR/data/test_baselines/current_test_catalog.json"
echo "[bpu-flush-strategy] signoff_rc=$RESCOPE_RC (2 means report generated with explicit blockers)"
exit "$PYTEST_RC"
