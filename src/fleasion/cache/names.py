"""Resolving cached assets' names, creators and dates from Roblox in the background."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QObject, Signal
lazy import requests

from fleasion.cache.records import needs_resolution
from fleasion.utils import format_count, log_buffer
from fleasion.utils.roblox import web
from fleasion.utils.roblox.auth import get_roblosecurity

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.records import AssetRecord, ResolvedAssetInfo

RETRY_SECONDS = 600.0
"""How long an asset whose metadata or creator did not resolve waits before another try.

Deleted assets and creators never resolve, so retrying every pass would
spam the log and the Roblox APIs.
"""

# Pauses between passes, in seconds
_IDLE_WAIT = 2.0
_NO_COOKIE_WAIT = 5.0
_DISABLED_WAIT = 1.0
_BACKLOG_DELAY = 0.2
_DELAY = 0.5


def _blank_info(cache_hash: str = '') -> ResolvedAssetInfo:
    """What is known of an asset before anything resolves."""
    return {
        'hash': cache_hash,
        'resolved_name': None,
        'creator_id': None,
        'creator_name': None,
        'creator_type': None,
        'created_at': None,
        'updated_at': None,
    }


class NameResolver(QObject):
    """Resolves the metadata of the assets in `asset_info`, on a thread of its own.

    Results are kept in `asset_info` and in the cache index, so they survive
    a restart. Assets the table lists go first.
    """

    resolved = Signal(object)
    """Emitted from the resolver's thread after a batch resolves, with the asset IDs in it."""

    def __init__(
        self,
        cache_manager: CacheManager,
        *,
        enabled: Callable[[], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.cache_manager = cache_manager
        self.asset_info: dict[str, ResolvedAssetInfo] = {}
        """What is known of each asset, by asset ID."""

        self.listed: frozenset[str] = frozenset()
        """The IDs of the assets the table lists, which resolve first."""

        self._enabled = enabled
        self._stop = threading.Event()
        self.request_stop = self._stop.set
        """Ask the thread to end without waiting, even while the resolver is being destroyed."""
        self._retry_after: dict[str, float] = {}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start resolving in the background."""
        self._thread = threading.Thread(
            target=self._run, daemon=True, name='fleasion-cache-name-resolver'
        )
        self._thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        """Ask the thread to end, and wait a little for it."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        if thread is None or not thread.is_alive():
            self._thread = None

    def load_persisted(self) -> None:
        """Read the metadata the cache index remembers from earlier runs."""
        loaded = 0
        assets = cast('dict[str, AssetRecord]', self.cache_manager.index['assets'])
        for record in assets.values():
            persisted: ResolvedAssetInfo = {
                'resolved_name': record.get('resolved_name'),
                'creator_id': record.get('resolved_creator_id'),
                'creator_name': record.get('resolved_creator_name'),
                'creator_type': record.get('resolved_creator_type'),
                'created_at': record.get('resolved_created_at'),
                'updated_at': record.get('resolved_updated_at'),
            }
            if all(
                persisted.get(key) is None
                for key in ('resolved_name', 'creator_id', 'created_at', 'updated_at')
            ):
                continue
            info = self.asset_info.get(record['id'])
            if info is None:
                self.asset_info[record['id']] = {**_blank_info(record.get('hash', '')), **persisted}
                loaded += 1
                continue

            # A creator's ID, name and type are kept together
            for key in ('resolved_name', 'created_at', 'updated_at'):
                if persisted.get(key) is not None:
                    info[key] = persisted.get(key)
            if persisted.get('creator_id') is not None:
                info['creator_id'] = persisted.get('creator_id')
                info['creator_name'] = persisted.get('creator_name')
                info['creator_type'] = persisted.get('creator_type')
        log_buffer.log(
            'Scraper', f'[Cache Viewer] Loaded {loaded} persisted asset names from index'
        )

    def info_of(self, asset: AssetRecord) -> ResolvedAssetInfo:
        """What is known of an asset, with the hash and any dates from its record.

        The resolver hears of an asset the first time this is asked.
        """
        info = self.asset_info.get(asset['id'])
        if info is None:
            info = self.asset_info[asset['id']] = _blank_info()
        info['hash'] = asset.get('hash', '')
        created_at = asset.get('resolved_created_at')
        if created_at is not None and info.get('created_at') is None:
            info['created_at'] = created_at
        updated_at = asset.get('resolved_updated_at')
        if updated_at is not None and info.get('updated_at') is None:
            info['updated_at'] = updated_at
        return info

    def remember(self, metadata: Mapping[str, web.AssetMetadata]) -> None:
        """Keep resolved metadata, in `asset_info` and in the cache index."""
        assets = cast('dict[str, AssetRecord]', self.cache_manager.index['assets'])
        records = {record['id']: record for record in list(assets.values())}
        for asset_id, meta in metadata.items():
            info = self.asset_info.setdefault(asset_id, _blank_info())

            # A failed name lookup keeps the name already known for the same creator
            creator_name = meta.creator_name
            if creator_name is None and meta.creator_id == info.get('creator_id'):
                creator_name = info.get('creator_name')
            info['resolved_name'] = meta.name
            info['creator_id'] = meta.creator_id
            info['creator_type'] = meta.creator_type
            info['creator_name'] = creator_name
            info['created_at'] = meta.created_at
            info['updated_at'] = meta.updated_at
            record = records.get(asset_id)
            if record is not None:
                record['resolved_name'] = meta.name
                record['resolved_creator_id'] = meta.creator_id
                record['resolved_creator_name'] = creator_name
                record['resolved_creator_type'] = meta.creator_type
                record['resolved_created_at'] = meta.created_at
                record['resolved_updated_at'] = meta.updated_at
        try:
            self.cache_manager.save_index()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            log_buffer.log('Scraper', f'[Name Resolver] Failed to save index: {exc}')

    def _pending(self) -> list[str]:
        """The assets left to resolve, those the table lists first."""
        listed: list[str] = []
        unlisted: list[str] = []
        now = time.monotonic()
        for asset_id, info in list(self.asset_info.items()):
            if not needs_resolution(info) or self._retry_after.get(asset_id, 0.0) > now:
                continue
            (listed if asset_id in self.listed else unlisted).append(asset_id)
        return listed + unlisted

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._enabled():
                self._stop.wait(_DISABLED_WAIT)
                continue
            pending = self._pending()
            if not pending:
                self._stop.wait(_IDLE_WAIT)
                continue

            # Cookie discovery can scan several browser or client stores, so
            # it waits until there is metadata to resolve
            cookie = get_roblosecurity()
            if not cookie:
                self._stop.wait(_NO_COOKIE_WAIT)
                continue
            batch = pending[: web.METADATA_BATCH]
            delay = _BACKLOG_DELAY if len(pending) > web.METADATA_BATCH else _DELAY
            self._resolve(batch, cookie)
            if self._stop.is_set():
                return
            self._defer(batch)
            self._stop.wait(delay)

    def _resolve(self, batch: list[str], cookie: str) -> None:
        """Resolve one batch of assets and their creators."""
        sess = web.session(cookie)
        try:
            metadata = web.fetch_asset_metadata(sess, batch)
        except (RuntimeError, TypeError, ValueError, requests.RequestException) as exc:
            log_buffer.log('Scraper', f'[Name Resolver] Fetch failed: {exc}')
            return
        if not metadata or self._stop.is_set():
            return

        creators = web.creators_of(metadata)
        log_buffer.log(
            'Scraper',
            f'[Name Resolver] Collected {format_count(creators, "unique creator ID")} to resolve',
        )
        names = (
            web.fetch_creator_names(sess, creators, stopped=self._stop.is_set) if creators else {}
        )
        log_buffer.log('Scraper', f'[Name Resolver] Resolved {format_count(names, "creator name")}')
        for meta in metadata.values():
            if meta.creator_id is not None:
                meta.creator_name = names.get(meta.creator_id)
        if self._stop.is_set():
            return
        known = {
            asset_id: meta for asset_id, meta in metadata.items() if asset_id in self.asset_info
        }
        self.remember(known)
        self.resolved.emit(list(known))

    def _defer(self, batch: Sequence[str]) -> None:
        """Back off the assets in a batch that still need metadata."""
        retry_at = time.monotonic() + RETRY_SECONDS
        for asset_id in batch:
            info = self.asset_info.get(asset_id)
            if info is not None and needs_resolution(info):
                self._retry_after[asset_id] = retry_at
            else:
                self._retry_after.pop(asset_id, None)
