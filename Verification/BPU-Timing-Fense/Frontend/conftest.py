# coding=utf-8
"""
Frontend verification environment pytest global config.

This file intentionally stays thin:
  1. add the compiled Frontend pylib to `sys.path`
  2. add the Frontend package root to `sys.path`
  3. ensure `data/` exists for waveform and coverage artifacts
"""

import os
import sys

_TEST_ROOT = os.path.dirname(os.path.abspath(__file__))
if _TEST_ROOT not in sys.path:
    sys.path.insert(0, _TEST_ROOT)
from frontend_sim import install_path
install_path()
os.makedirs(os.path.join(_TEST_ROOT, 'data'), exist_ok=True)
pytest_plugins = ['frontend_sim_pytest']
