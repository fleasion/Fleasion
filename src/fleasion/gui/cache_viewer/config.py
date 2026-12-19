"""What the app gives the cache viewer: its settings, and the tray's scraper toggle."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.utils.formats.json_types import JsonValue


class CacheViewerConfig(Protocol):
    """The settings the cache viewer reads and remembers."""

    # The preview widgets keep their scene options through the raw settings
    @property
    def settings(self) -> dict[str, JsonValue]: ...

    def save(self) -> None: ...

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

    @property
    def scraper_search_columns(self) -> list[str]: ...
    @scraper_search_columns.setter
    def scraper_search_columns(self, value: list[str]) -> None: ...

    @property
    def scraper_column_visibility(self) -> dict[str, bool]: ...
    @scraper_column_visibility.setter
    def scraper_column_visibility(self, value: dict[str, bool]) -> None: ...

    def column_widths(self, table: Literal['scraper']) -> dict[str, int]: ...

    def set_column_widths(self, table: Literal['scraper'], widths: dict[str, int]) -> None: ...


def set_tray_cache_scraper_enabled(tray: object, enabled: bool) -> bool:
    """Use the tray's compatibility hook without exposing private-member access at call sites."""
    setter = getattr(tray, '_set_cache_scraper_enabled', None)
    if not callable(setter):
        return False
    cast('Callable[[bool], None]', setter)(enabled)
    return True
