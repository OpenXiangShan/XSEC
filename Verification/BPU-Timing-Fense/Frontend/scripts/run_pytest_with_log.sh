#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_DIR="$(cd "${FRONTEND_DIR}/../../../.." && pwd)"
TB_FRONTEND_SIM=${TB_FRONTEND_SIM:-verilator}
export TB_FRONTEND_SIM=${TB_FRONTEND_SIM,,}
case "$TB_FRONTEND_SIM" in
  vcs|verilator) ;;
  *) echo "Invalid TB_FRONTEND_SIM: $TB_FRONTEND_SIM (vcs verilator)" >&2; exit 2 ;;
esac

LOG_DIR="${TB_REG_LOG_DIR:-${FRONTEND_DIR}/logs}"
mkdir -p "${LOG_DIR}"

if [[ -n "${TB_REG_LOG_FILE:-}" ]]; then
  LOG_FILE="${TB_REG_LOG_FILE}"
else
  TS="$(date +%Y%m%d_%H%M%S)"
  LOG_FILE="${LOG_DIR}/pytest_${TS}.log"
fi

mkdir -p "$(dirname "${LOG_FILE}")"

if [[ $# -eq 0 ]]; then
  set -- "${FRONTEND_DIR}/tests"
fi

CLI_LEVEL="${TB_LOG_CLI_LEVEL:-${TB_ENV_LOG_LEVEL:-INFO}}"
PYTEST_DISABLE_RERUNFAILURES="${TB_PYTEST_DISABLE_RERUNFAILURES:-1}"

echo "[frontend] saving regression log to: ${LOG_FILE}"
echo "[frontend] TB_ENV_LOG_LEVEL=${TB_ENV_LOG_LEVEL:-INFO}"
if [[ "${PYTEST_DISABLE_RERUNFAILURES}" != "0" ]]; then
  echo "[frontend] running: pytest -p no:rerunfailures -s -o log_cli=true --log-cli-level=${CLI_LEVEL} $*"
else
  echo "[frontend] running: pytest -s -o log_cli=true --log-cli-level=${CLI_LEVEL} $*"
fi

cd "${REPO_DIR}"
export PYTHONPATH="${FRONTEND_DIR}:${PYTHONPATH:-}"
if [[ -n "${TB_PYTEST_PYTHON:-}" ]]; then
  PYTEST_CMD=("$TB_PYTEST_PYTHON" -m pytest)
else
  PYTEST_CMD=(pytest)
fi
PYTEST_CMD+=(-s -o log_cli=true --log-cli-level="${CLI_LEVEL}")
if [[ "${PYTEST_DISABLE_RERUNFAILURES}" != "0" ]]; then
  PYTEST_CMD+=(-p no:rerunfailures)
fi
PYTEST_CMD+=("$@")
if [[ ${TB_FRONTEND_SIM:-verilator} == vcs ]]; then
  # The Python parent launches pytest with the selected native library preloaded,
  # then checks the saved pytest status even if VCS $finish exits with code zero.
  "${TB_PYTEST_PYTHON:-python3}" "${SCRIPT_DIR}/run_vcs_pytest.py" "${PYTEST_CMD[@]}" 2>&1 | tee "${LOG_FILE}"
else
  "${PYTEST_CMD[@]}" 2>&1 | tee "${LOG_FILE}"
fi
