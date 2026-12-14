"""What the app gives the cache viewer: its settings, and the tray's scraper toggle."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.utils.formats.json_types import JsonValue


class CacheViewerConfig(Protocol):
    """The settings the cache viewer reads and remembers."""

    @property
    def settings(self) -> dict[str, JsonValue]: ...

    @property
    def audio_volume(self) -> int: ...

    @audio_volume.setter
    def audio_volume(self, value: int) -> None: ...
    @property
    def show_names(self) -> bool: ...

    @show_names.setter
    def show_names(self, value: bool) -> None: ...
    @property
    def show_creator_id(self) -> bool: ...

    @show_creator_id.setter
    def show_creator_id(self, value: bool) -> None: ...
    @property
    def scraper_blacklist(self) -> list[str]: ...

    @scraper_blacklist.setter
    def scraper_blacklist(self, value: list[str]) -> None: ...

    def save(self) -> None: ...


def set_tray_cache_scraper_enabled(tray: object, enabled: bool) -> bool:
    """Use the tray's compatibility hook without exposing private-member access at call sites."""
    setter = getattr(tray, '_set_cache_scraper_enabled', None)
    if not callable(setter):
        return False
    cast('Callable[[bool], None]', setter)(enabled)
    return True
