#!/usr/bin/env python3
"""Supervise VCS $finish and finalize native evidence after pytest has exited."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frontend_sim


def main():
    command = sys.argv[1:]
    if not command:
        raise SystemExit('Usage: run_vcs_pytest.py <python -m pytest ...>')
    environment = frontend_sim.runtime_environment()
    # Reusing a single VCS simulation context needs serial, in-process pytest.
    # Reject xdist rather than allowing workers to race on the same VDB.
    for argument in [*command, *os.getenv('PYTEST_ADDOPTS', '').split()]:
        if argument == '-n' or argument.startswith(('-n=', '--numprocesses', '--dist')) or (argument.startswith('-n') and len(argument) > 2):
            raise SystemExit('VCS Frontend currently requires serial pytest; remove xdist -n/--dist options')
    directory = Path(os.getenv('TB_REG_LOG_DIR', str(frontend_sim.build_root() / 'artifacts/logs')))
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, path = tempfile.mkstemp(prefix='vcs_session_', suffix='.json', dir=directory)
    os.close(descriptor)
    status_path = Path(path).resolve()
    status_path.unlink()
    environment['TB_VCS_SESSION_STATUS_FILE'] = str(status_path)
    result = subprocess.run(command, env=environment)
    rc = frontend_sim.finalize_vcs_evidence(result.returncode, status_path)
    if not status_path.exists():
        print(f'[frontend] VCS exited before pytest completed its reports: {status_path}', file=sys.stderr)
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
