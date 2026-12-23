#!/usr/bin/env bash
# Reuse ucagent_delta: baseline is static; execute only the selected modified DUT.
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FE=$(cd -- "$SCRIPT_DIR/.." && pwd)
XS=$(cd -- "$FE/../../../.." && pwd)
WORKSPACE=$(cd -- "$XS/.." && pwd)
# Select the Frontend and independent module simulator together.
# Override here, via TB_FRONTEND_SIM, or with --sim vcs|verilator.
TB_FRONTEND_SIM=${TB_FRONTEND_SIM:-verilator}
PREPARE_ONLY=0
PYTEST_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --sim)
      [[ $# -ge 2 ]] || { echo "--sim requires vcs or verilator" >&2; exit 2; }
      TB_FRONTEND_SIM=$2; shift 2 ;;
    --sim=*) TB_FRONTEND_SIM=${1#--sim=}; shift ;;
    --prepare-only) PREPARE_ONLY=1; shift ;;
    --help|-h)
      cat <<'HELP'
Usage: [ONLY_MODULE=phr BUILD=... FRONTEND_BUILD=... BPU_SOURCE_ROOT=... RUN=...]
       bash run_function_delta_coverage.sh [--sim verilator|vcs] [--prepare-only] [pytest arguments...]

--sim selects both Frontend and standalone ModuleDut simulators.
TB_MODULE_SIM can explicitly override the standalone simulator; both are recorded.
FRONTEND_BUILD selects the compiled Frontend; BUILD selects your generated RTL.
VCS requires a matching manifest/library, FSDB runtime hooks and a fresh RUN.
Build from your RTL using scripts/build_bpu_function_observe.py --sim vcs.
ONLY_MODULE: bpu abtb ubtb mbtb ras uras tage utage ittage phr commonhr sc fencetime
--prepare-only creates/checks the static delta without running DUT tests.
No production RTL is generated or downloaded by this runner.
HELP
      exit 0 ;;
    --) shift; PYTEST_ARGS+=("$@"); break ;;
    *) PYTEST_ARGS+=("$1"); shift ;;
  esac
done
TB_FRONTEND_SIM=${TB_FRONTEND_SIM,,}
case "$TB_FRONTEND_SIM" in
  vcs|verilator) ;;
  *) echo "Invalid TB_FRONTEND_SIM: $TB_FRONTEND_SIM (vcs verilator)" >&2; exit 2 ;;
esac
export TB_FRONTEND_SIM
export TB_MODULE_SIM=${TB_MODULE_SIM:-$TB_FRONTEND_SIM}
# VCS uses native line shape/data and exact source diffs below. The older
# static snapshot/signoff pipeline consumes Verilator .dat exclusively.
if [[ $TB_FRONTEND_SIM == vcs ]]; then SKIP_STATIC_DELTA=1; fi
set -- "${PYTEST_ARGS[@]}"
ONLY_MODULE=${ONLY_MODULE:-phr}
# Module functionality and exact-build native coverage are the primary gate.
# The full generated-core delta remains an opt-in diagnostic (already archived
# separately); do not repeatedly parse it before every BPU simulation round.
if [[ $ONLY_MODULE == bpu || $ONLY_MODULE == utage || $ONLY_MODULE == fencetime ]]; then
  SKIP_STATIC_DELTA=${SKIP_STATIC_DELTA:-1}
fi
BASELINE_BUILD=${BASELINE_BUILD:-$WORKSPACE/XiangShan-bpu-flush-baseline-ff4720/build-frontend}
BPU_SOURCE_ROOT=${BPU_SOURCE_ROOT:-$WORKSPACE/XiangShan-rtl-refresh}
BUILD=${BUILD:-$BPU_SOURCE_ROOT/build-bpu-flush}
CALLER_FRONTEND_BUILD=${FRONTEND_BUILD:-${TB_DUT_BUILD_ROOT:-}}
if [[ $ONLY_MODULE == bpu || $ONLY_MODULE == utage || $ONLY_MODULE == sc || $ONLY_MODULE == fencetime ]]; then
  FRONTEND_BUILD=${FRONTEND_BUILD:-$BPU_SOURCE_ROOT/build-bpu-flush-observe}
else
  FRONTEND_BUILD=${FRONTEND_BUILD:-$XS/build-frontend}
fi
if [[ $TB_FRONTEND_SIM == vcs ]]; then
  # A distinct default prevents a VCS run from loading the existing Verilator DUT.
  FRONTEND_BUILD=${VCS_FRONTEND_BUILD:-${FRONTEND_BUILD}-vcs}
  FRONTEND_BUILD=${CALLER_FRONTEND_BUILD:-$FRONTEND_BUILD}
fi
FRONTEND_BUILD=${CALLER_FRONTEND_BUILD:-$FRONTEND_BUILD}
DELTA_TOP=Frontend
if [[ $ONLY_MODULE == bpu || $ONLY_MODULE == uras ]]; then
  DELTA_TOP=Bpu
fi
RUN=${RUN:-$WORKSPACE/frontend_runs/${ONLY_MODULE}_$(TZ=Asia/Shanghai date +%Y%m%d_%H%M%S)}
PYTHON=${PYTHON:-$XS/.venv-ucagent/bin/python3}
case "$ONLY_MODULE" in
  bpu|abtb|ubtb|mbtb|ras|uras|tage|utage|ittage|phr|commonhr|sc|fencetime) ;;
  *) echo "Invalid ONLY_MODULE: $ONLY_MODULE (bpu abtb ubtb mbtb ras uras tage utage ittage phr commonhr sc fencetime)" >&2; exit 2 ;;
esac
[[ -x $PYTHON && -f $FE/tests/test_${ONLY_MODULE}_functions.py ]] || {
  echo "Missing Python environment or module test file" >&2; exit 2;
}
"$PYTHON" - "$RUN" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
if path.exists() and any(path.iterdir()):
    raise SystemExit(f'Result directory is not empty; choose a new RUN: {path}')
path.mkdir(parents=True, exist_ok=True)
PY
RUN=$(cd -- "$RUN" && pwd)
mkdir -p "$RUN"/{junit,logs,coverage,funcov,waveforms,proof,delta}
export PATH="$XS/.venv-ucagent/bin:$PATH"
[[ -d $BUILD/rtl && -d $BASELINE_BUILD/rtl && -d $FRONTEND_BUILD && -d $BPU_SOURCE_ROOT ]] || {
  echo "Missing modified RTL, baseline RTL, frontend DUT build or selected source tree" >&2; exit 2;
}
BUILD=$(cd -- "$BUILD" && pwd)
BASELINE_BUILD=$(cd -- "$BASELINE_BUILD" && pwd)
FRONTEND_BUILD=$(cd -- "$FRONTEND_BUILD" && pwd)
BPU_SOURCE_ROOT=$(cd -- "$BPU_SOURCE_ROOT" && pwd)
export TB_DUT_BUILD_ROOT="$FRONTEND_BUILD"
export PYTHONPATH="$FE:${PYTHONPATH:-}"
FRONTEND_PYLIB=$("$PYTHON" -c 'import frontend_sim; frontend_sim.validate_build(required=True); print(frontend_sim.pylib_path())')
export TB_FRONTEND_PYLIB="$FRONTEND_PYLIB"
printf '[frontend] full_frontend_sim=%s module_sim=%s build=%s pylib=%s\n' \
  "$TB_FRONTEND_SIM" "$TB_MODULE_SIM" "$FRONTEND_BUILD" "$FRONTEND_PYLIB"
# BPU, uTAGE and SC integration must execute the selected current RTL.
if [[ $ONLY_MODULE == bpu || $ONLY_MODULE == utage || $ONLY_MODULE == sc || $ONLY_MODULE == fencetime ]]; then
"$PYTHON" - "$BUILD" "$FRONTEND_BUILD" "$BPU_SOURCE_ROOT" <<'PYBPU'
import hashlib, json
from pathlib import Path
import sys
rtl_build, frontend_build, source = (Path(p).resolve() for p in sys.argv[1:])
manifest = frontend_build / 'bpu_function_build.json'
if not manifest.is_file():
    raise SystemExit(f'Frontend integration requires an observation-build manifest: {manifest}')
binding = json.loads(manifest.read_text())
if Path(binding.get('source_root', '')).resolve() != source:
    raise SystemExit('Frontend integration source differs from selected RTL source')
if Path(binding.get('rtl_root', '')).resolve() != (rtl_build / 'rtl').resolve():
    raise SystemExit('Frontend integration was compiled from a different RTL tree')
if binding.get('parameters', {}).get('HasBpuFlush') is not True:
    raise SystemExit('Frontend integration requires HasBpuFlush=true')
import frontend_sim
library = frontend_sim.library_path()
if hashlib.sha256(library.read_bytes()).hexdigest() != binding.get('dut_library_sha256'):
    raise SystemExit('Frontend integration dynamic library hash differs from manifest')
PYBPU
fi
# Keep the manifest/source-contract pairing coherent with the selected DUT.
"$PYTHON" - "$BUILD" "$BPU_SOURCE_ROOT" "$ONLY_MODULE" <<'PY'
import json
from pathlib import Path
import sys
build, source = (Path(value).resolve() for value in sys.argv[1:3])
manifest = build / 'bpu_function_build.json'
build_info = build / 'build-info.json'
if manifest.is_file():
    metadata = json.loads(manifest.read_text())
    if sys.argv[3] in ('uras', 'fencetime') and metadata.get('parameters', {}).get('HasBpuFlush') is not True:
        raise SystemExit(f'{sys.argv[3]} requires a build generated with HasBpuFlush=true')
    bound = Path(metadata['source_root']).resolve()
    if source != bound:
        raise SystemExit(f'Source mismatch: selected={source}, DUT manifest={bound}')
elif build_info.is_file():
    metadata = json.loads(build_info.read_text())
    if metadata.get('status') != 'success':
        raise SystemExit(f'RTL generation did not succeed: {build_info}')
    if build.parent != source:
        raise SystemExit(f'Source mismatch: selected={source}, RTL build parent={build.parent}')
    if sys.argv[3] in ('uras', 'fencetime') and metadata.get('config') not in ('BPUFlushConfig', 'BPUFlushDefaultOnConfig'):
        raise SystemExit(f'{sys.argv[3]} requires a HasBpuFlush=true RTL configuration')
elif sys.argv[3] in ('uras', 'fencetime'):
    raise SystemExit(f'{sys.argv[3]} requires a build manifest or successful build-info.json')
if sys.argv[3] == 'uras' and not (build / 'rtl/Bpu.sv').is_file():
    raise SystemExit('uRAS requires Bpu.sv in the selected RTL build')
if sys.argv[3] == 'fencetime' and not all((build / f'rtl/{name}.sv').is_file()
                                          for name in ('Frontend', 'Bpu', 'BpuFlushCtrl', 'Fence', 'DecodeUnit', 'Rename')):
    raise SystemExit('FENCE.TIME requires enabled Frontend, BPU, DecodeUnit, Rename and Fence RTL in the selected build')
PY

export TB_BPU_SAMPLE_FORMAT=compact
export TB_ENABLE_DUT_TESTS=1 TB_ENABLE_FUNCTIONAL_COVERAGE=1
export TB_ENABLE_DUT_COVERAGE=1 TB_FUNCOV_MERGE=1
export TB_ENABLE_BPU_COMPONENT_TESTS=1
export TB_DUT_BUILD_ROOT="$FRONTEND_BUILD" TB_BPU_RTL_BUILD_ROOT="$BUILD"
export TB_BPU_SOURCE_ROOT="$BPU_SOURCE_ROOT"
export TB_UBTB_SOURCE_ROOT="$BPU_SOURCE_ROOT"
unset TB_MODULE_PLAN_ONLY
export TB_MODULE_RUN_ROOT="$RUN" TB_MODULE_NAME="$ONLY_MODULE"
export TB_PYTEST_PYTHON="$PYTHON"
export TB_ENABLE_FST_DUMP=1
export TB_RUN_ID="$(basename -- "$RUN")"
export TB_PROOF_DIR="$RUN/proof" TB_BPU_ARTIFACT_DIR="$RUN/proof"
if [[ $ONLY_MODULE == uras ]]; then
  export TB_URAS_PROOF_DIR="$RUN/proof"
fi
if [[ $ONLY_MODULE == fencetime ]]; then
  export TB_FENCETIME_SOURCE_ROOT="$BPU_SOURCE_ROOT"
fi
if [[ $ONLY_MODULE == utage ]]; then
  export TB_UTAGE_MODULE_DIR="$RUN/proof/modules"
  export TB_UTAGE_PROOF_DIR="$RUN/proof/checks"
fi
export TB_COVERAGE_DIR="$RUN/coverage" TB_FUNCOV_DIR="$RUN/funcov"
export TB_WAVEFORM_DIR="$RUN/waveforms" TB_REG_LOG_DIR="$RUN/logs"
export TB_REG_LOG_FILE="$RUN/logs/pytest.log"
export TB_CASE_LOG_PATH="$RUN/logs/cases/{tc}.log"
export TB_PYTEST_DISABLE_RERUNFAILURES=1
export TB_LOG_CLI_LEVEL="${TB_LOG_CLI_LEVEL:-INFO}"

DELTA_CLI="$SCRIPT_DIR/ucagent_delta.py"
SNAPSHOT="$RUN/delta"
# Resolve the RTL directory itself: observation builds use an rtl symlink,
# which the existing identity collector cannot traverse as a build-root child.
# The exact build pair is explicitly selected by this invocation. Record an
# automated scope binding; this is not a claim of manual review or signoff.
if [[ ${SKIP_STATIC_DELTA:-0} != 1 ]]; then
"$PYTHON" "$DELTA_CLI" snapshot --baseline-build "$BASELINE_BUILD/rtl" \
  --modified-build "$BUILD/rtl" --top-module "$DELTA_TOP" --output "$SNAPSHOT" > "$RUN/logs/delta_snapshot.log" 2>&1
"$PYTHON" "$DELTA_CLI" approve --snapshot "$SNAPSHOT" \
  --approver run_function_delta_coverage.sh \
  --note 'Automated binding of the caller-selected baseline/modified builds; no manual review or functional signoff claimed.' \
  > "$RUN/logs/delta_binding.log" 2>&1
"$PYTHON" "$DELTA_CLI" check --snapshot "$SNAPSHOT" > "$RUN/logs/delta_check.log" 2>&1
fi
"$PYTHON" - "$BUILD" "$BPU_SOURCE_ROOT" "$RUN" <<'PY'
import hashlib
import json
from pathlib import Path
import os
import sys
build, source, run = (Path(value).resolve() for value in sys.argv[1:])
files = [build / 'bpu_function_build.json', build / 'build-info.json',
         Path(os.environ['TB_FRONTEND_PYLIB']) / 'Frontend/libUTFrontend.so']
payload = {'dut_build': str(build), 'source_root': str(source),
           'frontend_simulator': os.environ['TB_FRONTEND_SIM'], 'module_simulator': os.environ['TB_MODULE_SIM'],
           'frontend_build': os.environ['TB_DUT_BUILD_ROOT'], 'frontend_pylib': os.environ['TB_FRONTEND_PYLIB'],
           'static_rtl_root': str((build / 'rtl').resolve()),
           'baseline_dynamic_run': False,
           'dut_artifact_sha256': {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in files if p.is_file()}}
(run / 'dut_binding.json').write_text(json.dumps(payload, indent=2) + '\n')
PY
if [[ $PREPARE_ONLY == 1 ]]; then
  echo "静态差分快照: $SNAPSHOT"
  echo "尚未运行测试或生成动态覆盖率。"
  exit 0
fi
if [[ ${SKIP_STATIC_DELTA:-0} != 1 ]]; then
export TB_DELTA_PAIR_ID
export TB_MODIFIED_BUILD_ID
TB_DELTA_PAIR_ID=$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["pair_id"])' "$SNAPSHOT/rtl_delta.json")
TB_MODIFIED_BUILD_ID=$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["modified"]["build_id"])' "$SNAPSHOT/build_identity.json")
export TB_DELTA_RUN_ID="$(basename -- "$RUN")"
MANIFEST="$RUN/run_manifest.json"
"$PYTHON" "$DELTA_CLI" record-run-manifest --snapshot "$SNAPSHOT" --output "$MANIFEST" \
  --run-id "$TB_DELTA_RUN_ID" --coverage-dir "$RUN/coverage" --functional-dir "$RUN/funcov" \
  --state RUNNING > "$RUN/logs/manifest_start.log" 2>&1

else
  export TB_DELTA_RUN_ID="$(basename -- "$RUN")"
  unset TB_DELTA_PAIR_ID TB_MODIFIED_BUILD_ID
  MANIFEST="$RUN/run_manifest.json"
  "$PYTHON" - "$MANIFEST" "$TB_DELTA_RUN_ID" <<'PYMANIFEST'
import json,sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({'schema':'module-coverage-run/v1','run_id':sys.argv[2],
    'state':'RUNNING','baseline_dynamic_run':False,'static_delta':'EXCLUDED_OPTIONAL_DIAGNOSTIC'},indent=2)+'\n')
PYMANIFEST
fi

"$PYTHON" - "$MANIFEST" <<'PYSIM'
import json, os, sys
from pathlib import Path
path = Path(sys.argv[1]); data = json.loads(path.read_text())
data.update(frontend_simulator=os.environ['TB_FRONTEND_SIM'], module_simulator=os.environ['TB_MODULE_SIM'],
            frontend_build=os.environ['TB_DUT_BUILD_ROOT'])
path.write_text(json.dumps(data, indent=2) + '\n')
PYSIM

# Freeze sources and collect the complete plan before applying caller filters.
MODULE_REPORT="$SCRIPT_DIR/report_module_function_coverage.py"
"$PYTHON" "$MODULE_REPORT" --run "$RUN" --module "$ONLY_MODULE" --snapshot-sources
TEST_FILES=("$FE/tests/test_${ONLY_MODULE}_functions.py")
if [[ $ONLY_MODULE == fencetime ]]; then
  TEST_FILES+=("$FE/tests/test_fencetime_source_contracts.py" "$FE/tests/test_fencetime_system.py")
fi
env -u PYTEST_ADDOPTS TB_MODULE_PLAN_ONLY=1 "$PYTHON" -m pytest -p no:rerunfailures --collect-only -q -o addopts= \
  "${TEST_FILES[@]}" > "$RUN/logs/collection.log" 2>&1

set +e
"$SCRIPT_DIR/run_pytest_with_log.sh" -ra --junitxml="$RUN/junit/$ONLY_MODULE.xml" \
  --basetemp="$RUN/proof/pytest" "${TEST_FILES[@]}" "$@"
PYTEST_RC=$?
set -e
if [[ ${SKIP_STATIC_DELTA:-0} != 1 ]]; then
"$PYTHON" "$DELTA_CLI" record-run-manifest --snapshot "$SNAPSHOT" --output "$MANIFEST" \
  --run-id "$TB_DELTA_RUN_ID" --coverage-dir "$RUN/coverage" --functional-dir "$RUN/funcov" \
  --state FINISHED --pytest-rc "$PYTEST_RC" > "$RUN/logs/manifest_finish.log" 2>&1

else
  "$PYTHON" - "$MANIFEST" "$PYTEST_RC" <<'PYMANIFEST'
import json,sys
from pathlib import Path
path=Path(sys.argv[1]); data=json.loads(path.read_text())
data.update(state='FINISHED',pytest_rc=int(sys.argv[2])); path.write_text(json.dumps(data,indent=2)+'\n')
PYMANIFEST
fi

"$PYTHON" - "$MANIFEST" <<'PYSIM'
import json, os, sys
from pathlib import Path
path = Path(sys.argv[1]); data = json.loads(path.read_text())
data.update(frontend_simulator=os.environ['TB_FRONTEND_SIM'], module_simulator=os.environ['TB_MODULE_SIM'],
            frontend_build=os.environ['TB_DUT_BUILD_ROOT'])
path.write_text(json.dumps(data, indent=2) + '\n')
PYSIM

# Report every supported module from the full plan, outcomes and retained samples.
# Dedicated ABTB proof checks remain available as a stricter supplement.
STRICT_RC=0
if [[ $ONLY_MODULE == bpu ]]; then
  set +e
  "$PYTHON" "$SCRIPT_DIR/audit_bpu_training_drain.py" "$RUN" \
    > "$RUN/logs/bpu_training_audit.log" 2>&1
  STRICT_RC=$?
  "$PYTHON" "$SCRIPT_DIR/audit_bpu_completion.py" "$RUN" \
    > "$RUN/logs/bpu_completion_audit.log" 2>&1
  COMPLETION_RC=$?
  set -e
  if [[ $STRICT_RC == 0 ]]; then STRICT_RC=$COMPLETION_RC; fi
fi
if [[ $ONLY_MODULE == abtb ]]; then
  set +e
  env -u TB_MODULE_RUN_ROOT -u TB_MODULE_NAME "$PYTHON" "$SCRIPT_DIR/report_function_points.py" --run "$RUN" \
    --plan "$RUN/abtb_strict_plan.json" --output "$RUN/funcov/abtb_strict_function_points.json" > "$RUN/logs/abtb_strict_points.log" 2>&1
  STRICT_RC=$?
  set -e
  if [[ $STRICT_RC == 0 ]]; then
    set +e
    "$PYTHON" -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))["status"] == "PASS" else 2)' "$RUN/funcov/abtb_strict_function_points.json"
    STRICT_RC=$?
    set -e
  fi
fi
set +e
"$PYTHON" "$MODULE_REPORT" --run "$RUN" --module "$ONLY_MODULE" --split-delta-inputs \
  > "$RUN/logs/module_report.log" 2>&1
MODULE_RC=$?
set -e

# The legacy delta collector accepts only the exact static build. Independent
# functional variants are hash-bound and reported separately, never whitelisted.
DELTA_RC=0
if [[ $TB_FRONTEND_SIM == vcs ]]; then
  set +e
  "$PYTHON" "$SCRIPT_DIR/report_vcs_delta_coverage.py" --run "$RUN" \
    --baseline-rtl "$BASELINE_BUILD/rtl" --modified-rtl "$BUILD/rtl" \
    > "$RUN/logs/delta_coverage.log" 2>&1
  DELTA_RC=$?
  set -e
elif [[ ${SKIP_STATIC_DELTA:-0} == 1 ]]; then
  printf '%s\n' '{"status":"EXCLUDED_OPTIONAL_DIAGNOSTIC","note":"This campaign collects module functionality and native code coverage only."}' > "$RUN/delta_coverage.json"
elif compgen -G "$RUN/coverage-delta-inputs/*.dat" > /dev/null; then
  set +e
  "$PYTHON" "$DELTA_CLI" extract-delta-coverage --snapshot "$SNAPSHOT" \
    --coverage-dir "$RUN/coverage-delta-inputs" --functional-dir "$RUN/funcov" --run-manifest "$MANIFEST" \
    --output "$RUN/delta_coverage.json" --html "$RUN/delta_coverage.html" \
    > "$RUN/logs/delta_coverage.log" 2>&1
  DELTA_RC=$?
  set -e
else
  printf '%s\n' '{"status":"NOT_APPLICABLE_NO_EXACT_BUILD_INPUTS","note":"Independent module variants are reported in module_report.json; no delta points inferred."}' > "$RUN/delta_coverage.json"
fi
printf '结果目录: %s\n模块功能报告: %s\n精确构建增量报告: %s\npytest_rc=%s module_rc=%s delta_rc=%s\n' \
  "$RUN" "$RUN/module_report.html" "$RUN/delta_coverage.json" "$PYTEST_RC" "$MODULE_RC" "$DELTA_RC"
if [[ $PYTEST_RC != 0 ]]; then exit "$PYTEST_RC"; fi
if [[ $STRICT_RC != 0 ]]; then
  echo "$ONLY_MODULE 专用语义证据未通过；见 $RUN/logs/${ONLY_MODULE}_training_audit.log、bpu_completion_audit.log 或 abtb_strict_points.log" >&2
  exit "$STRICT_RC"
fi
# The default gate is module functionality. Retain the delta's honest status,
# and allow existing callers to opt into its separate acceptance gate.
if [[ $MODULE_RC != 0 ]]; then exit "$MODULE_RC"; fi
if [[ ${REQUIRE_DELTA_SIGNOFF:-0} == 1 ]]; then exit "$DELTA_RC"; fi
exit 0
