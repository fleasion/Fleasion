"""The tray's scraper toggle, as the cache viewer reaches it."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable


def set_tray_cache_scraper_enabled(tray: object, enabled: bool) -> bool:
    """Use the tray's compatibility hook without exposing private-member access at call sites."""
    setter = getattr(tray, '_set_cache_scraper_enabled', None)
    if not callable(setter):
        return False
    cast('Callable[[bool], None]', setter)(enabled)
    return True
