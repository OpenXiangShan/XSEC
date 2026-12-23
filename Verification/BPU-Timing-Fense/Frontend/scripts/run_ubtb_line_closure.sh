#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
FRONTEND_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
XS_ROOT=$(cd -- "$FRONTEND_DIR/../../../.." && pwd)
SNAPSHOT="$FRONTEND_DIR/data/delta/candidate_ff4720_9055517_reviewed_v5_20260825"

if [[ ${1:-} == "--snapshot" ]]; then
  SNAPSHOT=$2
  shift 2
fi
if [[ $# -ne 0 ]]; then
  echo "usage: $0 [--snapshot PATH]" >&2
  exit 2
fi

SNAPSHOT=$(cd -- "$SNAPSHOT" && pwd)
python "$FRONTEND_DIR/scripts/ucagent_delta.py" check --snapshot "$SNAPSHOT"

MODIFIED_BUILD_ID=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["modified"]["build_id"])' "$SNAPSHOT/build_identity.json")
MODIFIED_RTL_ROOT=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["modified"]["rtl_root"])' "$SNAPSHOT/build_identity.json")
BUILD_DIR="$XS_ROOT/build-ubtb-line-closure/$MODIFIED_BUILD_ID/pylib/MicroBtbClosure"
OUTPUT_DIR="$SNAPSHOT/ubtb_line_closure"

if [[ ! -f "$BUILD_DIR/__init__.py" ]]; then
  mkdir -p "$(dirname "$BUILD_DIR")"
  PATH="/nfs/share/unitychip/bin:$PATH" picker export \
    --fs "$MODIFIED_RTL_ROOT/MicroBtb.sv,$MODIFIED_RTL_ROOT/MicroBtbReplacer.sv" \
    --sname MicroBtb \
    --tname MicroBtbClosure \
    --tdir "$BUILD_DIR" \
    --coverage \
    -e
fi

python "$FRONTEND_DIR/tools/run_ubtb_line_closure.py" \
  --snapshot "$SNAPSHOT" \
  --module-dir "$BUILD_DIR" \
  --coverage "$OUTPUT_DIR/microbtb_line_closure.dat" \
  --evidence "$OUTPUT_DIR/microbtb_line_closure_evidence.json"

echo "[ubtb-line-closure] coverage=$OUTPUT_DIR/microbtb_line_closure.dat"
echo "[ubtb-line-closure] evidence=$OUTPUT_DIR/microbtb_line_closure_evidence.json"
