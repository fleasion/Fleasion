"""Error reporting helpers shared across the proxy."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)


def describe_exception(exc: BaseException) -> str:
    """Return ``Type: message``, or just the type when the message is empty."""
    text = str(exc)
    return f'{type(exc).__name__}: {text}' if text else type(exc).__name__


def run_isolated(action: Callable[[], object], on_error: Callable[[Exception], None]) -> None:
    """Run an extension or callback without letting its failure break the proxy."""
    try:
        action()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - Callbacks are isolated by design
        on_error(exc)


def best_effort_log(category: str, message: str) -> None:
    """Log from callbacks, such as TLS handshakes, where a failing log must not propagate."""
    try:
        log_buffer.log(category, message)
    except AttributeError, ImportError, OSError, RuntimeError:
        log.debug('%s', message)
