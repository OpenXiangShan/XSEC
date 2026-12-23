"""Identify current-source RTL without importing pytest, toffee or native DUTs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

WORKSPACE = Path(__file__).resolve().parents[6]
CURRENT_SOURCE = WORKSPACE / 'XiangShan-timing-fense-8b59bf5'
DEFAULT_MODULE_BUILD = CURRENT_SOURCE / 'build-bpu-flush-on'
DEFAULT_FULLCORE_BUILD = CURRENT_SOURCE / 'build-bpu-flush-on-fullcore'
DEFAULT_OFF_BUILD = CURRENT_SOURCE / 'build-bpu-flush-off'


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _checked_path(base, name):
    path = (base / name).resolve()
    assert path.is_relative_to(base.resolve()), f'Build record escapes its root: {name}'
    return path


def _check_hashes(base, hashes):
    assert hashes, f'Empty hash record for {base}'
    for name, digest in hashes.items():
        path = _checked_path(base, name)
        assert path.is_file() and sha(path) == digest, f'Stale or changed build input: {path}'


def _git(source, *args):
    return subprocess.check_output(['git', '-C', str(source), *args], text=True,
                                   stderr=subprocess.DEVNULL).strip()


def inspect_build(root, *, source_root=None, enabled=None):
    """Verify module receipts or whole-core receipts and return actual identity.

    The older OFF receipt has artifact hashes and a pinned clean Git tree,
    rather than generation-time per-source hashes. Report that distinction.
    Directory names alone never establish an enabled/disabled configuration.
    """
    root = Path(root).expanduser().resolve()
    module_manifest = root / 'bpu8-build.json'
    if module_manifest.is_file():
        info = json.loads(module_manifest.read_text())
        assert info.get('schema') == 'bpu8-build/v1', f'Unsupported manifest: {module_manifest}'
        assert info.get('returncode', 0) == 0, f'Failed build: {module_manifest}'
        source = Path(info['source_root']).resolve()
        has_flush = info['has_bpu_flush']
        default = info.get('has_bpu_flush_default')
        source_hashes = info.get('source_sha256')
        rtl_hashes = info.get('rtl_sha256')
        assert source_hashes and rtl_hashes, f'Incomplete hash manifest: {module_manifest}'
        source_evidence = 'generation_time_hashes'
        receipt = module_manifest
    else:
        receipt = root / 'build-info.json'
        assert receipt.is_file(), f'Missing current-source build manifest: {root}'
        info = json.loads(receipt.read_text())
        assert info.get('status') == 'success' and info.get('exit_status') == 0, f'Unsuccessful build: {receipt}'
        source = Path(info.get('source_root', root.parent)).resolve()
        has_flush = info.get('has_bpu_flush', info.get('expected_bpu_flush_hardware',
                                                     info.get('bpu_flush_hardware')))
        default = info.get('has_bpu_flush_default')
        if default is None:
            match = re.search(r'^EnableBpuFlushDefault:\s*(true|false)\s*$',
                              info.get('yaml_config_contents', ''), re.M)
            default = match[1] == 'true' if match else None
        assert type(has_flush) is bool, f'Unrecorded HasBpuFlush: {receipt}'
        assert _git(source, 'rev-parse', 'HEAD') == info['commit'], f'Source commit mismatch: {source}'
        hash_file = root / 'source-sha256.json'
        source_hashes = json.loads(hash_file.read_text()) if hash_file.is_file() else None
        if source_hashes:
            source_evidence = 'generation_time_hashes'
        else:
            # The historical whole-core OFF build explicitly recorded clean
            # tracked inputs. Do not manufacture a new generation-time receipt.
            assert 'Tracked sources unchanged' in info.get('checks', []), f'Missing source evidence: {receipt}'
            assert not _git(source, 'status', '--porcelain', '--untracked-files=all', '--',
                            'src/main', 'build.mill', '.mill-version', 'Makefile'), f'Dirty source tree: {source}'
            source_evidence = 'pinned_clean_git; no generation-time per-source hashes'
        sums = root / 'SHA256SUMS'
        assert sums.is_file(), f'Missing artifact hashes: {sums}'
        artifact_hashes = {}
        for line in sums.read_text().splitlines():
            if line.strip():
                digest, name = line.split(maxsplit=1)
                artifact_hashes[name.removeprefix('*')] = digest
        assert artifact_hashes, f'Empty artifact hashes: {sums}'
        _check_hashes(root, artifact_hashes)
        rtl_hashes = {str(Path(n).relative_to('rtl')): h for n, h in artifact_hashes.items()
                      if n.startswith('rtl/') and Path(n).suffix in ('.sv', '.v')}
        assert rtl_hashes, f'No HDL hashes: {sums}'
        for entry in info.get('submodules_checked_against_off', info.get('submodules', [])):
            if entry.get('initialized') is not False:
                assert _git(source / entry['path'], 'rev-parse', 'HEAD') == entry['commit'], (
                    f'Submodule changed: {entry["path"]}')
    assert type(has_flush) is bool, f'Invalid HasBpuFlush in {receipt}'
    if source_root is not None:
        assert source == Path(source_root).resolve(), f'DUT/source worktree mismatch: {source}'
    if enabled is not None:
        assert has_flush is enabled, f'This suite requires HasBpuFlush={enabled}: {root}'
    if source_hashes:
        _check_hashes(source, source_hashes)
    _check_hashes(root / 'rtl', rtl_hashes)
    return {'build_root': str(root), 'source_root': str(source),
            'source_head': info.get('source_head', info.get('commit')),
            'has_bpu_flush': has_flush, 'has_bpu_flush_default': default,
            'top': info.get('top', 'XSTop'), 'manifest': str(receipt),
            'source_evidence': source_evidence, 'source_sha256': source_hashes or {},
            'rtl_sha256': rtl_hashes}


def selected_module_build():
    return Path(os.getenv('TB_BPU8_BUILD_ROOT') or os.getenv('TB_BPU_RTL_BUILD_ROOT')
                or DEFAULT_MODULE_BUILD).expanduser().resolve()
