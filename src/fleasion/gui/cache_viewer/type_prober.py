"""Finding what the payloads of listed images really hold, as Roblox gets some of their types wrong."""

from __future__ import annotations

from functools import partial
from itertools import batched
from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QObject, Signal

from fleasion.utils import log_buffer
from fleasion.utils.qt.jobs import JOB_ERRORS, Jobs
from fleasion.utils.roblox.asset_types import AssetType

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from fleasion.cache.asset_content import AssetContent
    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.records import AssetRecord
    from fleasion.cache.types import AssetEntry

type _Version = tuple[str, int, str]
"""An asset as the cache last stored it: its ID, type and hash."""

_BATCH: Final = 128
"""How many payloads are read between corrections."""

_PROBED_TYPES: Final = frozenset({AssetType.Image, AssetType.Decal})


class TypeProber(QObject):
    """Reads the start of payloads in the background, once each, and stores what they hold."""

    corrected = Signal(object)
    """Emitted with the assets found to hold something else."""

    def __init__(self, cache_manager: CacheManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cache = cache_manager
        self._jobs = Jobs(self, limit=1)
        self._probed: set[_Version] = set()

    def probe(self, assets: Iterable[AssetRecord]) -> None:
        """Check the assets whose payload may differ from their type and that were not checked yet."""
        versions = [
            (asset['id'], asset['type'], asset.get('hash', ''))
            for asset in assets
            if asset['type'] in _PROBED_TYPES and 'content' not in asset
        ]
        new = [version for version in versions if version not in self._probed]
        self._probed.update(new)
        for batch in batched(new, _BATCH, strict=False):
            self._jobs.run(partial(self._read, batch), self._store, lambda _error: None)

    def reset(self) -> None:
        """Stop, and forget what was checked."""
        self._jobs.wait()
        self._probed.clear()

    def _read(self, versions: Sequence[_Version]) -> list[tuple[_Version, AssetContent]]:
        """What each payload holds in place of its type, for those where it does."""
        found: list[tuple[_Version, AssetContent]] = []
        for version in versions:
            asset_id, asset_type, _hash = version
            try:
                content = self._cache.probe_content(asset_id, asset_type)
            except JOB_ERRORS as exc:
                log_buffer.log('Scraper', f'Failed to detect type for {asset_id}: {exc}')
                continue
            if content is not None:
                found.append((version, content))
        return found

    def _store(self, found: list[tuple[_Version, AssetContent]]) -> None:
        corrected: list[AssetEntry] = []
        for (asset_id, asset_type, cache_hash), content in found:
            # The cache may have stored something else since
            entry = self._cache.get_asset_info(asset_id, asset_type)
            if entry is not None and entry['hash'] == cache_hash:
                self._cache.set_content(asset_id, asset_type, content)
                corrected.append(entry)
        if corrected:
            self.corrected.emit(corrected)
