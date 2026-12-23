#!/usr/bin/env bash
set -euo pipefail

_FRONTEND_XS_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../../../.." && pwd)

if [[ -f "$_FRONTEND_XS_ROOT/.venv-ucagent/bin/activate" ]]; then
  source "$_FRONTEND_XS_ROOT/.venv-ucagent/bin/activate"
else
  echo "missing UCAgent virtualenv: $_FRONTEND_XS_ROOT/.venv-ucagent" >&2
  return 1
fi

export OPENAI_MODEL="${OPENAI_MODEL:-gpt-5.6-sol}"
export OPENAI_API_BASE="${OPENAI_API_BASE:-http://172.28.11.121:3000/openai}"
if [[ -z "${OPENAI_API_KEY:-}" ]]; then
  export OPENAI_API_KEY="$(python -c 'import json, pathlib; print(json.loads(pathlib.Path.home().joinpath(".codex/auth.json").read_text())["OPENAI_API_KEY"])')"
fi

export NO_PROXY="${NO_PROXY:+$NO_PROXY,}127.0.0.1,localhost,172.28.11.121"
export no_proxy="$NO_PROXY"

unset _FRONTEND_XS_ROOT
