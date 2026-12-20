"""Install the locked NumPy built with no compiled CPU baseline.

NumPy 2.4+ wheels require x86-64-v2. Building the locked sdist with
``-Dcpu-baseline=none`` keeps older CPUs supported, and NumPy's runtime
dispatch still selects SIMD kernels on CPUs that have them. A wheel already in
the wheel directory for the locked version is reused, otherwise the sdist is
downloaded, checked against ``uv.lock`` and built into it.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast
from urllib.parse import urlsplit

from fleasion.scripts._logger import setup_script_logging

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LockedSdist:
    """The locked NumPy version and its source distribution."""

    version: str
    url: str
    sha256: str


class _Sdist(TypedDict):
    url: str
    hash: str


class _Package(TypedDict):
    name: str
    version: str
    sdist: _Sdist


class _Lock(TypedDict):
    package: list[_Package]


def _repo_root() -> Path:
    return next(
        parent for parent in Path(__file__).resolve().parents if (parent / 'uv.lock').is_file()
    )


def locked_numpy(lock_path: Path) -> LockedSdist:
    """Read the locked NumPy version and sdist from ``uv.lock``."""
    lock = cast('_Lock', tomllib.loads(lock_path.read_text(encoding='utf-8')))
    packages = [package for package in lock['package'] if package['name'] == 'numpy']
    if len(packages) != 1:
        msg = f'Expected one locked NumPy version, found {len(packages)}'
        raise SystemExit(msg)
    package = packages[0]
    sdist = package['sdist']
    algorithm, _, digest = sdist['hash'].partition(':')
    if algorithm != 'sha256' or not digest:
        msg = f'Unsupported NumPy sdist hash: {sdist["hash"]}'
        raise SystemExit(msg)
    return LockedSdist(version=package['version'], url=sdist['url'], sha256=digest)


def _uv() -> str:
    if uv := shutil.which('uv'):
        return uv
    msg = 'uv is not on PATH'
    raise SystemExit(msg)


def _download(url: str, destination: Path) -> None:
    if urlsplit(url).scheme != 'https':
        msg = f'NumPy sdist URL is not HTTPS: {url}'
        raise SystemExit(msg)
    with urllib.request.urlopen(url, timeout=120) as response, destination.open('wb') as file:  # ruff: ignore[suspicious-url-open-usage] - HTTPS URL pinned by uv.lock
        while chunk := response.read(1024 * 1024):
            file.write(chunk)


def ensure_wheel(sdist: LockedSdist, wheel_dir: Path) -> Path:
    """Return a no-baseline wheel for the locked version, building it if needed."""
    wheel_dir.mkdir(parents=True, exist_ok=True)
    pattern = f'numpy-{sdist.version}-*.whl'
    if cached := next(wheel_dir.glob(pattern), None):
        log.info('Using cached NumPy %s wheel: %s', sdist.version, cached.name)
        return cached

    # Drop wheels for older locked versions so the cache doesn't grow
    for stale in wheel_dir.glob('numpy-*.whl'):
        stale.unlink()

    archive = wheel_dir.parent / sdist.url.rsplit('/', 1)[-1]
    log.info('Building NumPy %s without a CPU baseline from %s', sdist.version, archive.name)
    _download(sdist.url, archive)
    with archive.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != sdist.sha256.lower():
        msg = f'NumPy sdist hash mismatch: expected {sdist.sha256}, got {actual}'
        raise SystemExit(msg)

    # Build for this interpreter so the wheel tag matches the project venv
    subprocess.run(
        [
            _uv(),
            'build',
            '--wheel',
            '--python',
            sys.executable,
            '--out-dir',
            str(wheel_dir),
            '--config-setting',
            'setup-args=-Dcpu-baseline=none',
            str(archive),
        ],
        check=True,
    )
    if built := next(wheel_dir.glob(pattern), None):
        return built
    msg = f'Could not find the NumPy {sdist.version} wheel after building it.'
    raise SystemExit(msg)


def main() -> None:
    """Build or reuse the no-baseline NumPy wheel and install it into the venv."""
    setup_script_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheel-dir', type=Path, required=True)
    wheel_dir: Path = parser.parse_args().wheel_dir

    wheel = ensure_wheel(locked_numpy(_repo_root() / 'uv.lock'), wheel_dir)
    subprocess.run([_uv(), 'pip', 'install', '--reinstall', '--no-deps', str(wheel)], check=True)
    subprocess.run(
        [sys.executable, '-c', 'import numpy; numpy.show_runtime()'],
        check=True,
    )
    # Keep later uv run steps from reinstalling the locked wheel
    if github_env := os.environ.get('GITHUB_ENV'):
        with Path(github_env).open('a', encoding='utf-8') as file:
            file.write('UV_NO_SYNC=1\n')


if __name__ == '__main__':
    main()
