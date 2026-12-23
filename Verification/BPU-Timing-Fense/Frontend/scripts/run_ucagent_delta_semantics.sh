#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
XS_ROOT=$(cd -- "$SCRIPT_DIR/../../../../.." && pwd)
DEFAULT_PAIR_ID=c64b5119f4eb7e759371e465fa30ac0418722906274eb93a1243d7cbccc382c9
SNAPSHOT="$XS_ROOT/src/test/python/Frontend/data/delta/$DEFAULT_PAIR_ID"
CHUNKS_ROOT="agent_chunks"
OUTPUT_ROOT_REL="semantic_partials"
CHUNK_ID=""
AFTER_CHUNK_ID=""
LIMIT=0
NO_MERGE=0
KEEP_GOING=0
NO_RECOMPUTE_CHECK=0

usage() {
  echo "usage: $0 [--snapshot PATH] [--chunks-root PATH] [--output-root PATH] [--chunk-id ID] [--after-chunk-id ID] [--limit N] [--no-merge] [--keep-going] [--no-recompute-check]"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --snapshot)
      SNAPSHOT=$2
      shift 2
      ;;
    --chunks-root)
      CHUNKS_ROOT=$2
      shift 2
      ;;
    --output-root)
      OUTPUT_ROOT_REL=$2
      shift 2
      ;;
    --chunk-id)
      CHUNK_ID=$2
      shift 2
      ;;
    --after-chunk-id)
      AFTER_CHUNK_ID=$2
      shift 2
      ;;
    --limit)
      LIMIT=$2
      shift 2
      ;;
    --no-merge)
      NO_MERGE=1
      shift
      ;;
    --keep-going)
      KEEP_GOING=1
      shift
      ;;
    --no-recompute-check)
      NO_RECOMPUTE_CHECK=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SNAPSHOT=$(cd -- "$SNAPSHOT" && pwd)
CHUNKS_DIR="$SNAPSHOT/agent_chunks/chunks"
if [[ "$CHUNKS_ROOT" = /* ]]; then
  CHUNK_ROOT="$CHUNKS_ROOT"
else
  CHUNK_ROOT="$SNAPSHOT/$CHUNKS_ROOT"
fi
CHUNKS_DIR="$CHUNK_ROOT/chunks"
if [[ "$OUTPUT_ROOT_REL" = /* ]]; then
  OUTPUT_ROOT="$OUTPUT_ROOT_REL"
  OUTPUT_ROOT_REL_FOR_OVERRIDE="$(python -c 'import os,sys; print(os.path.relpath(sys.argv[1], sys.argv[2]))' "$OUTPUT_ROOT" "$SNAPSHOT")"
else
  OUTPUT_ROOT="$SNAPSHOT/$OUTPUT_ROOT_REL"
  OUTPUT_ROOT_REL_FOR_OVERRIDE="$OUTPUT_ROOT_REL"
fi
CONFIG="$XS_ROOT/src/test/python/Frontend/ucagent_delta/config/semantic_chunk.yaml"
DELTA_CLI="$XS_ROOT/src/test/python/Frontend/scripts/ucagent_delta.py"

source "$SCRIPT_DIR/setup_ucagent_delta_env.sh"
mkdir -p "$OUTPUT_ROOT"

CHECK_ARGS=()
if [[ "$NO_RECOMPUTE_CHECK" -eq 1 ]]; then
  CHECK_ARGS+=(--no-recompute)
fi
python "$DELTA_CLI" check --snapshot "$SNAPSHOT" "${CHECK_ARGS[@]}"

mapfile -t CHUNKS < <(find "$CHUNKS_DIR" -maxdepth 1 -type f -name '*.json' -print | sort)
if [[ -n "$CHUNK_ID" ]]; then
  mapfile -t CHUNKS < <(printf '%s\n' "${CHUNKS[@]}" | awk -v id="$CHUNK_ID" '$0 ~ ("/" id ".json$")')
fi
if [[ -n "$AFTER_CHUNK_ID" ]]; then
  mapfile -t CHUNKS < <(printf '%s\n' "${CHUNKS[@]}" | awk -v id="$AFTER_CHUNK_ID" 'BEGIN { found=0 } { name=$0; sub(/^.*\//, "", name); sub(/\.json$/, "", name); if (found) print; if (name == id) found=1 }')
fi
if [[ ${#CHUNKS[@]} -eq 0 ]]; then
  echo "no matching chunks under $CHUNKS_DIR" >&2
  exit 2
fi

selected=0
failures=0
for chunk in "${CHUNKS[@]}"; do
  if [[ "$LIMIT" -gt 0 && "$selected" -ge "$LIMIT" ]]; then
    break
  fi
  selected=$((selected + 1))
  chunk_name=$(basename -- "$chunk" .json)
  out_rel="$OUTPUT_ROOT_REL_FOR_OVERRIDE/$chunk_name"
  out_dir="$SNAPSHOT/$out_rel"
  partial="$out_dir/partial_spec.json"
  mkdir -p "$out_dir"

  if [[ -f "$partial" ]] && python "$DELTA_CLI" validate-partial-spec \
      --snapshot "$SNAPSHOT" --chunk "$chunk" --spec "$partial" --no-recompute >/dev/null; then
    echo "[frontend-delta] SKIP valid $chunk_name"
    continue
  fi

  echo "[frontend-delta] RUN $chunk_name"
  set +e
  chunk_rel="${chunk#$SNAPSHOT/}"
  ucagent "$SNAPSHOT" FrontendDelta \
    --config "$CONFIG" \
    --output "$out_rel" \
    --override "template_overwrite.OUT=$out_rel,template_overwrite.CHUNK_FILE=$chunk_rel" \
    --backend langchain \
    --stream-output --loop --exit-on-completion \
    --force-stage-index 0 --no-history \
    --log --log-file "$out_dir/ucagent.log" --msg-file "$out_dir/ucagent.msg" \
    >"$out_dir/stdout.log" 2>&1
  ucagent_rc=$?
  set -e

  if python "$DELTA_CLI" validate-partial-spec \
      --snapshot "$SNAPSHOT" --chunk "$chunk" --spec "$partial" --no-recompute \
      >"$out_dir/validation.json" 2>"$out_dir/validation.err"; then
    echo "[frontend-delta] PASS $chunk_name (ucagent_rc=$ucagent_rc)"
  else
    failures=$((failures + 1))
    echo "[frontend-delta] FAIL $chunk_name (ucagent_rc=$ucagent_rc)" >&2
    if [[ "$KEEP_GOING" -eq 0 ]]; then
      exit 2
    fi
  fi
done

if [[ "$failures" -ne 0 ]]; then
  echo "[frontend-delta] semantic batch has $failures failed chunks" >&2
  exit 2
fi
if [[ "$NO_MERGE" -eq 1 || "$LIMIT" -gt 0 || -n "$CHUNK_ID" ]]; then
  echo "[frontend-delta] selected run completed; full merge skipped"
  exit 0
fi

python "$DELTA_CLI" check --snapshot "$SNAPSHOT" "${CHECK_ARGS[@]}"
python "$DELTA_CLI" merge-partial-specs \
  --snapshot "$SNAPSHOT" \
  --partial-dir "$OUTPUT_ROOT" \
  --chunk-index "$CHUNK_ROOT/chunk_index.json" \
  --output "$SNAPSHOT/delta_spec.json"
