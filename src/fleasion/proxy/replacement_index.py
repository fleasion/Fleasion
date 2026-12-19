"""The replacement maps the proxy serves from, rebuilt only when a config changes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from fleasion.config.profiles import ConfigProfiles
    from fleasion.config.replacements import FilteredReplacements
    from fleasion.config.settings import Settings
    from fleasion.config.types import ReplacementMaps


@dataclass(frozen=True, slots=True)
class ReplacementSnapshot:
    """Replacement maps for one set of enabled configs.

    A new snapshot is made only when the maps are rebuilt, so a reader that
    caches routes derived from them compares snapshots by identity.
    """

    maps: ReplacementMaps
    filtered: FilteredReplacements
    enabled_configs: tuple[str, ...] = ()


class ReplacementSource(Protocol):
    """Where the proxy gets its current replacement maps."""

    def current(self) -> ReplacementSnapshot: ...


class ReplacementIndex:
    """The maps of the enabled configs that exist, rebuilt when a config file changes."""

    def __init__(self, profiles: ConfigProfiles, settings: Settings) -> None:
        self._profiles = profiles
        self._settings = settings
        self._snapshot: ReplacementSnapshot | None = None

    def current(self) -> ReplacementSnapshot:
        names = set(self._profiles.names())
        enabled = tuple(name for name in self._settings.enabled_configs if name in names)
        maps, filtered = self._profiles.compiled(enabled)

        snapshot = self._snapshot
        if snapshot is None or snapshot.maps is not maps or snapshot.enabled_configs != enabled:
            snapshot = self._snapshot = ReplacementSnapshot(maps, filtered, enabled)
        return snapshot
