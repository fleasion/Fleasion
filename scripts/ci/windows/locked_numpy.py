"""Print the locked NumPy version and sdist from ``uv.lock`` as JSON."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _locked_numpy(lock_path: Path) -> dict[str, str]:
    lock = tomllib.loads(lock_path.read_text(encoding='utf-8'))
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
    return {
        'version': package['version'],
        'sdist_url': sdist['url'],
        'sdist_sha256': digest,
    }


def main() -> None:
    """Write the locked NumPy source details to stdout."""
    json.dump(_locked_numpy(ROOT / 'uv.lock'), sys.stdout)
    sys.stdout.write('\n')


if __name__ == '__main__':
    main()
