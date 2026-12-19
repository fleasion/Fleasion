"""Choices for one run of the proxy, made on the command line and never saved."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fleasion.config.types import ProxyDebugMode


@dataclass(frozen=True, slots=True)
class RuntimeOptions:
    """How this run of the proxy was started.

    Attributes
    ----------
    proxy_debug : ProxyDebugMode or None
        The diagnostic narrowing of what the proxy intercepts, or ``None`` for
        a normal run.
    """

    proxy_debug: ProxyDebugMode | None = None
