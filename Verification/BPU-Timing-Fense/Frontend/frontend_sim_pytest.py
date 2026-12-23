"""Finalize a reused VCS DUT after pytest has written all reports."""
import json
import os
from pathlib import Path

import pytest

import frontend_sim


def pytest_configure(config):
    if frontend_sim.simulator() == 'vcs' and config.getoption('numprocesses', default=None):
        raise pytest.UsageError('VCS Frontend currently requires serial pytest; remove xdist -n options')


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    yield
    session.config._frontend_final_exitstatus = int(session.exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    if frontend_sim.simulator() != 'vcs':
        return
    path = os.getenv('TB_VCS_SESSION_STATUS_FILE')
    if path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        status = getattr(config, '_frontend_final_exitstatus', None)
        target.write_text(json.dumps({'reports_complete': status is not None,
                                     'pytest_exitstatus': status if status is not None else 2}) + '\n')
    frontend_sim.finish_vcs_session()
