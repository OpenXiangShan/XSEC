"""Create a Frontend receipt only after a successful explicit build command.

This module is an opt-in build helper; importing it never builds or simulates.
Use --build-argv as a JSON argv list for the project's Frontend build command.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time

from .bpu_tage_observations import TageTopology
from .bpu_tage_config_scenarios import rtl_hashes


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_receipt(build_root, argv, *, cwd):
    root = Path(build_root).resolve()
    started = time.time()
    result = subprocess.run(argv, cwd=cwd, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=3600)
    log = root / 'tage_frontend_build.log'
    root.mkdir(parents=True, exist_ok=True)
    log.write_text(result.stdout)
    if result.returncode:
        raise AssertionError(f'Frontend build failed: {log}')
    library = root / 'pylib/Frontend/libUTFrontend.so'
    signals = root / 'pylib/Frontend/signals.json'
    if library.stat().st_mtime < started:
        raise AssertionError('Frontend library was not rebuilt by the command; remove the stale build output or force recompilation')
    topology = TageTopology(build_root=root)
    receipt = {'schema': 'tage-frontend-build/v1', 'build_id': topology.build_id,
               'command': argv, 'returncode': result.returncode,
               'rtl_hashes': rtl_hashes(root, 'FrontendTop'),
               'library_sha256': sha256(library), 'signals_sha256': sha256(signals),
               'log': str(log), 'started': started}
    target = root / 'tage_frontend_build_receipt.json'
    target.write_text(json.dumps(receipt, indent=2) + '\n')
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-root', required=True)
    parser.add_argument('--build-argv', required=True)
    parser.add_argument('--cwd', required=True)
    args = parser.parse_args()
    command = json.loads(args.build_argv)
    if not isinstance(command, list) or not command or not all(isinstance(a, str) for a in command):
        parser.error('--build-argv must be a nonempty JSON array of strings')
    print(build_receipt(args.build_root, command, cwd=args.cwd))
