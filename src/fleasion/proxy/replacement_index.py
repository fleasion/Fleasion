"""The replacement maps the proxy serves from, rebuilt only when a config changes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from fleasion.config.profiles import ConfigProfiles
    from fleasion.config.replacements import FilteredReplacements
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

    @property
    def generation(self) -> int:
        """Bumped whenever the maps may have been rebuilt; cheap to read on every request."""
        ...

    def current(self) -> ReplacementSnapshot:
        """The maps of the enabled configs, rebuilt if a config file changed."""
        ...


class ReplacementIndex:
    """The maps of the enabled configs, rebuilt when a config file changes.

    An enabled config whose file is gone adds nothing until the profiles
    reconcile it away, so serving a request never scans the configs folder.
    """

    def __init__(self, profiles: ConfigProfiles) -> None:
        self._profiles = profiles
        self._snapshot: ReplacementSnapshot | None = None

    @property
    def generation(self) -> int:
        return self._profiles.generation

    def current(self) -> ReplacementSnapshot:
        enabled = tuple(self._profiles.enabled)
        maps, filtered = self._profiles.compiled(enabled)

        snapshot = self._snapshot
        if snapshot is None or snapshot.maps is not maps or snapshot.enabled_configs != enabled:
            snapshot = self._snapshot = ReplacementSnapshot(maps, filtered, enabled)
        return snapshot
