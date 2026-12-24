"""The cache viewer's background work on the cache: searching, probing payload types and deleting."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QThread, Signal

from fleasion.cache.records import DEFAULT_SEARCH_COL_KEYS, format_table_timestamp
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Collection

    from fleasion.cache.asset_content import AssetContent
    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.records import AssetRecord, ResolvedAssetInfo

type TypeProbeKey = tuple[str, int, str]
"""An asset to probe: its ID, type and cache hash."""

type TypeProbeResult = tuple[str, int, str, AssetContent | None]
"""A probed asset, and the content its payload holds, if it could be read."""


class SearchWorkerThread(QThread):
    """Worker thread for filtering assets without blocking UI."""

    results_ready = Signal(object)
    """The matching records, as an object since a list signal would copy each one."""

    def __init__(
        self,
        assets: list[AssetRecord],
        search_text: str,
        asset_info: dict[str, ResolvedAssetInfo],
        search_columns: Collection[str] | None = None,
    ) -> None:
        super().__init__()
        self.assets = assets
        self.search_text = search_text.strip().lower()
        self.asset_info = asset_info
        self.search_columns = (
            search_columns if search_columns is not None else DEFAULT_SEARCH_COL_KEYS
        )
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        """Filter assets in background thread."""
        if not self.search_text or self._stop_requested:
            self.results_ready.emit(self.assets)
            return

        filtered: list[AssetRecord] = []
        batch_size = 100  # Process in batches to allow interruption

        for i in range(0, len(self.assets), batch_size):
            if self._stop_requested:
                return

            batch = self.assets[i : i + batch_size]

            for a in batch:
                if self._stop_requested:
                    return

                asset_id = a['id']
                cols = self.search_columns
                matched = False

                if not matched and 'id' in cols and self.search_text in asset_id.lower():
                    matched = True

                if not matched and 'type' in cols and self.search_text in a['type_name'].lower():
                    matched = True

                if (
                    not matched
                    and ('name' in cols or 'creator' in cols)
                    and asset_id in self.asset_info
                ):
                    info = self.asset_info[asset_id]
                    if 'name' in cols:
                        name = info.get('resolved_name')
                        if name and self.search_text in name.lower():
                            matched = True
                    if not matched and 'creator' in cols:
                        creator_name = info.get('creator_name')
                        if creator_name and self.search_text in creator_name.lower():
                            matched = True

                if not matched and 'url' in cols and self.search_text in a.get('url', '').lower():
                    matched = True

                if not matched and 'hash' in cols and self.search_text in a.get('hash', '').lower():
                    matched = True

                if (
                    not matched
                    and 'cached_at' in cols
                    and (
                        self.search_text in a.get('cached_at', '').lower()
                        or self.search_text in format_table_timestamp(a.get('cached_at')).lower()
                    )
                ):
                    matched = True

                if not matched and ('updated_at' in cols or 'created_at' in cols):
                    info = self.asset_info.get(asset_id, {})
                    updated_at = info.get('updated_at') or a.get('resolved_updated_at') or ''
                    created_at = info.get('created_at') or a.get('resolved_created_at') or ''
                    updated_display = format_table_timestamp(updated_at).lower()
                    created_display = format_table_timestamp(created_at).lower()
                    if 'updated_at' in cols and (
                        self.search_text in updated_at.lower()
                        or self.search_text in updated_display
                    ):
                        matched = True
                    if (
                        not matched
                        and 'created_at' in cols
                        and (
                            self.search_text in created_at.lower()
                            or self.search_text in created_display
                        )
                    ):
                        matched = True

                if matched:
                    filtered.append(a)

        if not self._stop_requested:
            self.results_ready.emit(filtered)


class TypeProbeWorker(QThread):
    """Resolve corrected asset types from small payload headers off the UI thread."""

    results_ready = Signal(list)

    def __init__(self, cache_manager: CacheManager, requests: list[TypeProbeKey]) -> None:
        super().__init__()
        self.cache_manager = cache_manager
        self.requests = requests
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        results: list[TypeProbeResult] = []
        for asset_id, asset_type, cache_hash in self.requests:
            if self._stop_requested:
                return

            try:
                content = self.cache_manager.probe_content(asset_id, asset_type)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                log_buffer.log('Scraper', f'Failed to detect type for {asset_id}: {exc}')
                content = None

            results.append((asset_id, asset_type, cache_hash, content))

        if not self._stop_requested:
            self.results_ready.emit(results)


class DeleteWorkerThread(QThread):
    """Worker thread for deleting multiple assets without blocking UI."""

    progress = Signal(int, int)  # (current, total)
    deletion_complete = Signal(int, int)  # (deleted_count, failed_count)

    def __init__(self, assets: list[AssetRecord], cache_manager: CacheManager) -> None:
        super().__init__()
        self.assets = assets
        self.cache_manager = cache_manager
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        """Delete assets in background thread using batch delete for efficiency."""
        if self._stop_requested or not self.assets:
            self.deletion_complete.emit(0, 0)
            return

        # Convert assets list to (asset_id, asset_type) tuples
        assets_to_delete = [(a['id'], a['type']) for a in self.assets]

        # Use batch delete which only writes index once (much faster than N writes)
        deleted_count, failed_count = self.cache_manager.delete_assets_batch(assets_to_delete)

        if not self._stop_requested:
            self.deletion_complete.emit(deleted_count, failed_count)
