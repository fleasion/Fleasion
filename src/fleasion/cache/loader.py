"""Downloading assets into the cache: the Load Assets dialog's loader, and texture pack maps for previews."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast, override

from PySide6.QtCore import QThread, Signal
lazy import requests

from fleasion.cache.preview.texture_pack import FetchedTexture, recent_downloads
from fleasion.localization import tr
from fleasion.utils import format_count, log_buffer
from fleasion.utils.roblox import web
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.utils.roblox.auth import get_roblosecurity

if TYPE_CHECKING:
    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.records import AssetRecord, CacheScraperSource

# Parallel downloads: enough for throughput, few enough not to be rate limited
_DOWNLOAD_WORKERS = 6


def cached_texture(
    cache_manager: CacheManager, cache_scraper: CacheScraperSource | None, map_id: str
) -> FetchedTexture:
    """A texture pack's map, from the cache or else from Roblox. Raises OSError without one."""
    data = cache_manager.get_asset(map_id, AssetType.Image)
    if data:
        info = cast('AssetRecord | None', cache_manager.get_asset_info(map_id, AssetType.Image))
        log_buffer.log('Preview', f'Loaded texture map {map_id} from cache')
        return FetchedTexture(data, info.get('hash', '') if info else '')

    return FetchedTexture(
        recent_downloads.get(map_id, lambda: _download_texture(cache_scraper, map_id))
    )


def _download_texture(cache_scraper: CacheScraperSource | None, map_id: str) -> bytes:
    """A texture pack's map, from Roblox. Raises OSError without one."""
    log_buffer.log('Preview', f'Fetching texture map {map_id} from API')
    data, status = web.download_asset(map_id, cookie=get_roblosecurity(), scraper=cache_scraper)
    if data:
        return data
    if status is None or status == 200:
        raise OSError(tr('cache.texturepack.api_no_data'))
    raise OSError(tr('cache.texturepack.api_error', status_code=status))


class AssetLoaderThread(QThread):
    """Download assets from Roblox and store them in the cache, with their names and creators."""

    progress = Signal(int, int)
    """The assets done so far, and the total."""

    asset_loaded = Signal(str, str, int)
    """An asset stored: its ID, name and type."""

    finished_loading = Signal(int, int)
    """The assets loaded and the assets that failed."""

    status_message = Signal(str)
    """What the loader is doing, for the dialog."""

    def __init__(
        self,
        asset_ids: list[int],
        cache_manager: CacheManager,
        cache_scraper: CacheScraperSource | None = None,
    ) -> None:
        super().__init__()
        self.asset_ids = asset_ids
        self.cache_manager = cache_manager
        self._cache_scraper = cache_scraper
        self._stop_requested = False
        self.metadata: dict[str, web.AssetMetadata] = {}
        """What Roblox said of each asset, with creator names, once the loader finishes."""

    def stop(self) -> None:
        self._stop_requested = True

    @override
    def run(self) -> None:
        if not self.asset_ids or self._stop_requested:
            self.finished_loading.emit(0, 0)
            return
        cookie = get_roblosecurity()
        sess = web.session(cookie)
        ids = [str(asset_id) for asset_id in self.asset_ids]

        # Names, types, creators and timestamps, a batch at a time
        self.status_message.emit(tr('cache.load_assets.fetching_asset_info'))
        log_buffer.log('Scraper', f'[Load Asset] Fetching info for {format_count(ids, "asset")}')
        for start in range(0, len(ids), web.METADATA_BATCH):
            if self._stop_requested:
                self.finished_loading.emit(0, 0)
                return
            try:
                self.metadata.update(
                    web.fetch_asset_metadata(sess, ids[start : start + web.METADATA_BATCH])
                )
            except (ValueError, requests.RequestException) as exc:
                log_buffer.log('Scraper', f'[Load Asset] Failed to fetch metadata batch: {exc}')

        creators = web.creators_of(self.metadata)
        if creators:
            self.status_message.emit(tr('cache.load_assets.resolving_creator_names'))
            names = web.fetch_creator_names(sess, creators, stopped=lambda: self._stop_requested)
            for meta in self.metadata.values():
                if meta.creator_id is not None:
                    meta.creator_name = names.get(meta.creator_id)

        loaded, failed = self._download_all(ids, cookie)
        self._restamp(ids)
        log_buffer.log('Scraper', f'[Load Asset] Complete: {loaded} loaded, {failed} failed')
        self.finished_loading.emit(loaded, failed)

    def _download_all(self, ids: list[str], cookie: str | None) -> tuple[int, int]:
        """Download and store every asset in parallel, and count the loaded and failed."""
        self.status_message.emit(tr('cache.load_assets.downloading_assets'))
        log_buffer.log(
            'Scraper', f'[Load Asset] Starting parallel download of {format_count(ids, "asset")}'
        )
        loaded = failed = done = 0
        with ThreadPoolExecutor(max_workers=_DOWNLOAD_WORKERS) as pool:
            futures = {
                pool.submit(self._download_one, asset_id, cookie): asset_id for asset_id in ids
            }
            for future in as_completed(futures):
                if self._stop_requested:
                    pool.shutdown(wait=False, cancel_futures=True)
                    break
                asset_id = futures[future]
                meta = self.metadata.get(asset_id)
                if future.result():
                    loaded += 1
                    self.asset_loaded.emit(
                        asset_id, meta.name if meta else 'Unknown', meta.type if meta else 1
                    )
                else:
                    failed += 1
                done += 1
                self.progress.emit(done, len(ids))
                self.status_message.emit(
                    tr('cache.load_assets.downloaded_progress', done=done, total=len(ids))
                )
        return loaded, failed

    def _download_one(self, asset_id: str, cookie: str | None) -> bool:
        """Download one asset into the cache, and tell whether it was stored."""
        if self._stop_requested:
            return False
        meta = self.metadata.get(asset_id)
        try:
            data, _status = web.download_asset(
                asset_id, cookie=cookie, scraper=self._cache_scraper, metadata=meta
            )
            if not data:
                log_buffer.log('Scraper', f'[Load Asset] No data returned for asset {asset_id}')
                return False
            # The cache logs why it could not save an asset
            if not self.cache_manager.store_asset(
                asset_id,
                meta.type if meta else 1,
                data,
                url=web.ASSET_DELIVERY.format(asset_id=asset_id),
            ):
                return False
        except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            log_buffer.log('Scraper', f'[Load Asset] Failed to download asset {asset_id}: {exc}')
            return False
        log_buffer.log('Scraper', f'[Load Asset] Stored asset {asset_id}')
        return True

    def _restamp(self, ids: list[str]) -> None:
        """Stamp the assets 1 ms apart in the order given, as parallel downloads finish in any order.

        The first ID is then the oldest, at the bottom of the newest-first table.
        """
        base = datetime.now(UTC).astimezone().replace(tzinfo=None)
        timestamps: dict[str, str] = {}
        for order, asset_id in enumerate(ids):
            meta = self.metadata.get(asset_id)
            key = f'{meta.type if meta else 1}_{asset_id}'
            timestamps[key] = (base + timedelta(milliseconds=order)).isoformat()
        self.cache_manager.update_asset_timestamps(timestamps)
