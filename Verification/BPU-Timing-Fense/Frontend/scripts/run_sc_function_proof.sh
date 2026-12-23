#!/usr/bin/env bash
# Run one coherent SC campaign; partial/skipped evidence fails the 28-point gate.
set -euo pipefail
SC_SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SC_FRONTEND_DIR=$(cd -- "$SC_SCRIPT_DIR/.." && pwd)
SC_WORKSPACE_DIR=$(cd -- "$SC_FRONTEND_DIR/../../../../.." && pwd)
export TB_BPU_RTL_BUILD_ROOT="${TB_BPU_RTL_BUILD_ROOT:-$SC_WORKSPACE_DIR/out/bpu-function-observe-20261015}"
export TB_DUT_BUILD_ROOT="${TB_DUT_BUILD_ROOT:-$TB_BPU_RTL_BUILD_ROOT}"
export PYTHONPATH="$SC_FRONTEND_DIR:$TB_DUT_BUILD_ROOT/pylib:${PYTHONPATH:-}"
SC_RUN_DIR="${TB_SC_RUN_DIR:-$SC_WORKSPACE_DIR/frontend_runs/sc_proof_$(date +%Y%m%d_%H%M%S)}"
mkdir -p "$SC_RUN_DIR"
SC_RUN_DIR=$(cd -- "$SC_RUN_DIR" && pwd)
if [[ -e "$SC_RUN_DIR/pytest.log" || -e "$SC_RUN_DIR/funcov/pytest_outcomes.json" ]]; then
  printf 'Existing SC results: %s; select a new TB_SC_RUN_DIR.\n' "$SC_RUN_DIR" >&2
  exit 2
fi
export TB_ENABLE_DUT_TESTS=1
export TB_BACKEND_RANDOM_SEED="${TB_BACKEND_RANDOM_SEED:-1}"
export TB_SC_REQUIRE_FULL_PROOF=1
export TB_FUNCOV_DIR="$SC_RUN_DIR/funcov"
export TB_SC_PROOF_DIR="$TB_FUNCOV_DIR/sc_proof"
export TB_SC_MODULE_DIR="$SC_RUN_DIR/modules"
export TB_WAVEFORM_DIR="$SC_RUN_DIR/waveforms"
export TB_COVERAGE_DIR="$SC_RUN_DIR/coverage"
export TB_CASE_LOG_PATH="$SC_RUN_DIR/case.log"
export TB_BPU_SAMPLE_FORMAT=compact
python - "$SC_RUN_DIR" <<'PY'
import hashlib, json, os, sys
from pathlib import Path
from env.bpu_sc_observations import ScTopology
from env.bpu_sc_proof import SPEC
topology = ScTopology()
metadata = {'build_id': topology.build_id, 'spec': str(SPEC),
            'spec_sha256': hashlib.sha256(SPEC.read_bytes()).hexdigest(),
            'environment': {k: v for k, v in os.environ.items() if k.startswith('TB_')}}
Path(sys.argv[1], 'campaign.json').write_text(json.dumps(metadata, indent=2) + '\n')
topology.save(Path(sys.argv[1]))
PY
set +e
python -m pytest "$SC_FRONTEND_DIR/tests/test_sc_functions.py" \
  "$SC_FRONTEND_DIR/tests/test_sc_source_contracts.py" \
  "$SC_FRONTEND_DIR/tests/test_sc_proof_unit.py" \
  "$SC_FRONTEND_DIR/tests/test_sc_scenarios_unit.py" \
  --basetemp="$SC_RUN_DIR/work" --junitxml="$SC_RUN_DIR/junit.xml" "$@" \
  2>&1 | tee "$SC_RUN_DIR/pytest.log"
SC_STATUS=${PIPESTATUS[0]}
set -e
printf 'SC artifacts: %s\n' "$SC_RUN_DIR"
exit "$SC_STATUS"
