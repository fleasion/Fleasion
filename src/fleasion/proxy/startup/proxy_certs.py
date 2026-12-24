"""Where the proxy's CA lives, and the leaf certificate it serves."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.utils import PROXY_CA_DIR, log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable

_ACTIVE_PROXY_CA_DIR = PROXY_CA_DIR


def _directory_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix='.fleasion-write-test-', dir=str(path))
        os.close(fd)
        Path(tmp_path).unlink()
    except OSError:
        return False
    else:
        return True


def _set_active_proxy_ca_dir(path: Path) -> Path:
    globals()['_ACTIVE_PROXY_CA_DIR'] = path
    return path


def select_proxy_ca_dir() -> Path:
    """Return the CA directory to use for this run, falling back if legacy ownership blocks writes."""
    if _directory_is_writable(PROXY_CA_DIR):
        return _set_active_proxy_ca_dir(PROXY_CA_DIR)

    fallback = PROXY_CA_DIR.with_name(f'{PROXY_CA_DIR.name}_user')
    if _directory_is_writable(fallback):
        log_buffer.log(
            'Certificate',
            f'Configured CA directory is not writable ({PROXY_CA_DIR}); using {fallback}',
        )
        return _set_active_proxy_ca_dir(fallback)

    return _set_active_proxy_ca_dir(PROXY_CA_DIR)


def current_proxy_ca_dir() -> Path:
    return _ACTIVE_PROXY_CA_DIR


def generate_proxy_certificate(
    failure_label: str,
    operation: Callable[[], tuple[Path, Path]],
) -> tuple[Path, Path] | None:
    try:
        return operation()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - Startup reports and stops cleanly instead
        log_buffer.log('Certificate', f'{failure_label}: {exc}')
        return None
