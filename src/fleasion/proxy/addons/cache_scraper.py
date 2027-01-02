"""CacheScraper: intercepts and caches Roblox assets before any replacement.

This is a single instance (created by ProxyMaster) so all state is instance-level.
The GUI calls set_enabled() and clear_tracking() directly - no IPC needed since
everything runs in the same process.
"""

import base64
import contextlib
import gzip
import hashlib
import http.client
import logging
import re
import socket
import ssl
import struct
import zlib
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPMethod, HTTPStatus
from threading import Lock
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    NotRequired,
    TypedDict,
    cast,
    overload,
)
from urllib.parse import urlparse

lazy from libfleasion.asset import AssetKind, classify

from fleasion.cache.asset_content import AssetContent
from fleasion.proxy.assets.delivery import batch_response_locations
from fleasion.proxy.assets.texpack_slots import (
    SLOT_NAMES,
    decode_selected_slot_quality,
    decode_slot,
    request_slot_map,
)
from fleasion.utils import format_count, log_buffer
from fleasion.utils.formats.json_types import (
    ObjectDict,
    is_object_list,
    require_object_dict,
    require_object_list,
)
from fleasion.utils.net.http import shared_ssl_context
from fleasion.utils.roblox.creator_types import CreatorType
from fleasion.utils.roblox.hosts import is_roblox_host
lazy from fleasion.utils.roblox import auth as roblox_auth
lazy from libfleasion import compression, texture

try:
    import orjson

    def _loads(data: str | bytes | bytearray) -> object:
        return orjson.loads(data)
except ImportError:
    import json

    def _loads(data: str | bytes | bytearray) -> object:
        return json.loads(data)


logger = logging.getLogger(__name__)

ASSET_DELIVERY_HOST = 'assetdelivery.roblox.com'
CDN_HOSTS = frozenset({'fts.rbxcdn.com', 'contentdelivery.roblox.com'})
DELIVERY_ENDPOINT = '/v1/assets/batch'
CREATOR_GAME_PAGE_LIMITS = (50, 25, 10)
CREATOR_GAME_MAX_SCAN = 300
_IMAGE_ASSET_TYPES = frozenset({1, 13})
_PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
_KTX1_MAGIC = b'\xabKTX 11\xbb\r\n\x1a\n'
_KTX2_MAGIC = b'\xabKTX 20\xbb\r\n\x1a\n'
_ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'
_IMAGE_HEADER_READ_BYTES = 256


class CacheLogEntry(TypedDict):
    location: str
    assetTypeId: int
    cached: NotRequired[bool]


type AssetId = int | str
type _ResolutionRank = tuple[int, int, int, int]


def _first_cached_sibling(
    asset_ids: list[AssetId], cache_logs: dict[AssetId, CacheLogEntry]
) -> AssetId | None:
    for sibling_id in asset_ids:
        sibling_info = cache_logs.get(sibling_id)
        if sibling_info and 'cached' in sibling_info:
            return sibling_id
    return None


def _best_effort[T](
    action: Callable[[], T],
    *,
    category: str,
    failure_prefix: str,
    fallback: T,
    on_error: Callable[[Exception], None] | None = None,
) -> T:
    try:
        return action()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - This helper exists to isolate failures
        log_buffer.log(category, f'{failure_prefix}: {exc}')
        if on_error is not None:
            on_error(exc)
        return fallback


class _CanonicalWrite(StrEnum):
    """Why a TexturePack slot's canonical KTX2 was written."""

    CREATED = 'created'
    """No canonical file existed yet."""

    UPGRADED = 'upgraded'
    """A higher resolution or quality replaced it."""

    REPLACED = 'replaced'
    """The same resolution with different bytes replaced it."""


@dataclass(frozen=True, slots=True)
class _HttpsResponse:
    status: int | None
    data: bytes | None = None
    location: str = ''


@dataclass(frozen=True, slots=True)
class _FetchUpdateRequest:
    asset_id: str
    asset_type: int
    url: str
    metadata: dict[str, object]
    original_content: bytes | None
    inner_content: bytes | None
    upgrade: bool = False
    expected_rank: _ResolutionRank | None = None


@dataclass(frozen=True, slots=True)
class _StoreAssetRequest:
    asset_id: str
    asset_type: int
    data: bytes
    url: str
    metadata: dict[str, object]
    upgrade: bool = False
    expected_rank: _ResolutionRank | None = None


@dataclass(frozen=True, slots=True)
class _CopyRequest:
    """An asset to save from another one that Roblox serves from the same URL."""

    source_id: AssetId
    dest_id: AssetId
    asset_type: int
    url: str
    upgrade: bool = False


@dataclass(slots=True)
class _CreatorPlaceScanState:
    attempted: set[str]
    place_ids: list[int]
    seen: set[int]
    interrupted: bool = False
    """Whether a page is missing for a reason that may pass, so there may be more places."""


if TYPE_CHECKING:
    from fleasion.cache.cache_manager import (
        CacheManager,
    )
    from fleasion.proxy.transport.upstream import HttpProxyConfig
    from fleasion.utils.formats.json_types import JsonArray


def _int_value(value: object) -> int:
    if not isinstance(value, int | float | str | bytes | bytearray):
        msg = 'Scraped identifier must be numeric'
        raise TypeError(msg)
    return int(value)


def creator_game_base_paths(creator_id: int, creator_type: int, limit: int) -> list[str]:
    """Return games.roblox.com paths for a creator using a Roblox-supported page size."""
    if creator_type == CreatorType.User:
        return [
            f'/v2/users/{creator_id}/games?sortOrder=Asc&limit={limit}',
            f'/v2/users/{creator_id}/games?accessFilter=Public&sortOrder=Asc&limit={limit}',
        ]
    if creator_type == CreatorType.Group:
        return [
            f'/v2/groups/{creator_id}/gamesV2?accessFilter=2&limit={limit}&sortOrder=Asc',
            f'/v2/groups/{creator_id}/gamesV2?accessFilter=1&limit={limit}&sortOrder=Asc',
        ]
    return []


class CacheScraper:
    """Caches Roblox assets as they are intercepted by the proxy."""

    def __init__(self, cache_manager: CacheManager) -> None:
        self.cache_manager = cache_manager
        self.enabled: bool = False

        # Guards the tracking state below. The proxy takes it on its event loop for
        # every download, so nothing slow may happen while it is held
        self._lock = Lock()

        # Held while a file is saved, so a reset can wait for it and no write from
        # before the reset lands afterwards. Taken before _lock, never after it
        self._store_lock = Lock()

        # asset_id -> {'location': str, 'assetTypeId': int, 'cached'?: True}
        self.cache_logs: dict[AssetId, CacheLogEntry] = {}
        # base CDN URL (no query) -> list[asset_id]  (1:many - same replacement ID -> same CDN URL)
        self._url_to_asset: dict[str, list[AssetId]] = {}
        # Assets marked cached whose files are not saved yet, by ID, with the copies
        # that wait for them. A mark is taken back when the save fails
        self._saving: dict[str, list[_CopyRequest]] = {}
        # Highest known image resolution per (asset_id, asset_type) so progressively
        # streamed mip-packs can upgrade a cached low-res texture without downgrading
        self._image_ranks: dict[tuple[str, int], _ResolutionRank] = {}
        # Assets whose /v1/asset/ conversion already failed, to avoid repeating 403 loops
        self._api_failed: set[str] = set()
        # TexturePack sub-asset lookup: sub_asset_id -> every (parent_pack_id, map_index)
        # map_index 0=Color/Albedo, 1=Normal, 2=ORM (Roughness+Metalness combined)
        # Populated when a TexturePack XML is successfully fetched and cached.
        # Lets the replacer resolve a sub-asset ID directly to the correct
        # texture slot without the user needing to know the parent pack ID.
        self._texpack_subasset_lookup: dict[int, tuple[tuple[int, int], ...]] = {}

        # Per-slot raw KTX2 store for research/export.  One CDN URL may be
        # referenced by more than one TexturePack/slot, so keep every logical
        # association instead of letting the last batch entry overwrite earlier
        # ones before the CDN response arrives.
        self._url_to_texpack_slot: dict[str, set[tuple[int, int, int]]] = {}
        # Virtual-slot (XML position index) → ORM channel name for packs where
        # the XML has been fetched.  Virtual slot 0 = first XML sub-asset, etc.
        # Only populated for virtual slots ≥ 2 (ORM sub-channels); slots 0 and 1
        # are full-slot replacements and need no channel mapping.
        # Values: 'metalness' | 'roughness' | 'emissive' | 'height'
        self._texpack_vslot_channel: dict[tuple[int, int], str] = {}
        # Tracks which TexturePack parent IDs have had their XML pre-fetched
        # (or attempted) to avoid redundant API calls from the replacement precheck.
        self._texpack_layout_fetched: set[int] = set()

        # Background thread pool for API conversion (KTX->PNG etc.)
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='cache_api')
        # Incremented whenever the cache database is reset. Background jobs
        # from the previous database are then cancelled or ignored before
        # they can write stale assets back into the new one.
        self._work_generation = 0

        # Real IPs for intercepted hosts - set by ProxyMaster after DNS resolution
        # (before the hosts file is written). Keyed by hostname.
        # Used to bypass our own hosts file when making direct API calls.
        self._real_ips: dict[str, tuple[str, ...]] = {}
        self._http_proxy_fallback: HttpProxyConfig | None = None

        # (session removed - API fetches use _https_get() with raw ssl for SNI control)

    def _submit_background(
        self,
        func: Callable[..., object],
        *args: object,
        generation: int | None = None,
    ) -> Future[object] | None:
        """Submit cache work only if it belongs to the current database generation."""
        with self._lock:
            current_generation = self._work_generation
            if generation is None:
                generation = current_generation
            if generation != current_generation:
                return None
            executor = self._executor

        try:
            return executor.submit(func, *args, generation=generation)
        except RuntimeError as exc:
            log_buffer.log('Cache', f'Failed to submit background cache work: {exc}')
            return None

    def _generation_is_current(self, generation: int | None) -> bool:
        if generation is None:
            return True
        with self._lock:
            return generation == self._work_generation

    def reset_for_cache_clear(self) -> None:
        """Cancel stale cache work and reset scraper state after Delete DB."""
        with self._store_lock, self._lock:
            self._work_generation += 1
            old_executor = self._executor
            self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='cache_api')
            self.cache_logs.clear()
            self._url_to_asset.clear()
            self._saving.clear()
            self._image_ranks.clear()
            self._api_failed.clear()
            self._texpack_subasset_lookup.clear()
            self._url_to_texpack_slot.clear()
            self._texpack_vslot_channel.clear()
            self._texpack_layout_fetched.clear()

        # Do not wait for running tasks: their generation checks prevent stale
        # writes, while cancel_futures releases queued payloads immediately.
        old_executor.shutdown(wait=False, cancel_futures=True)
        self.cache_manager.clear_memory_cache()
        log_buffer.log('Cache', 'Reset in-memory cache state and cancelled stale work')

    # Which assets are cached

    def _mark_cached(self, asset_id: AssetId) -> None:
        """Count a tracked asset as cached from the moment its save is queued, with the lock held."""
        self.cache_logs[asset_id]['cached'] = True
        self._saving.setdefault(str(asset_id), [])

    def _record_image_rank(
        self,
        generation: int | None,
        asset_id: str,
        asset_type: int,
        rank: _ResolutionRank,
    ) -> None:
        """Keep the highest known image resolution rank for an asset."""
        with self._lock:
            if generation is not None and generation != self._work_generation:
                return
            known = self._image_ranks.get((asset_id, asset_type))
            if known is None or rank > known:
                self._image_ranks[asset_id, asset_type] = rank

    def _sibling_upgrade_copy_locked(
        self,
        cached_sibling: AssetId,
        asset_id: AssetId,
        asset_type: int,
        location: str,
    ) -> _CopyRequest | None:
        """Return an upgrade copy request if a cached sibling outranks this image."""
        if asset_type not in _IMAGE_ASSET_TYPES:
            return None
        sibling_info = self.cache_logs.get(cached_sibling)
        sibling_type = asset_type if sibling_info is None else sibling_info['assetTypeId']
        sibling_rank = self._image_ranks.get((str(cached_sibling), sibling_type))
        dest_rank = self._image_ranks.get((str(asset_id), asset_type))
        if sibling_rank is not None and (dest_rank is None or sibling_rank > dest_rank):
            return _CopyRequest(cached_sibling, asset_id, asset_type, location, upgrade=True)
        return None

    def _admit_image_upgrades(
        self,
        generation: int,
        incoming_rank: _ResolutionRank,
        pending: list[tuple[AssetId, int, bool, _ResolutionRank | None]],
        cached_images: list[tuple[AssetId, int]],
    ) -> bool:
        """Record incoming image resolutions and admit higher-res mip-packs for upgrade."""
        with self._lock:
            if generation != self._work_generation:
                return False
            for aid, asset_type, _upgrade, _rank in pending:
                if asset_type in _IMAGE_ASSET_TYPES:
                    rank_key = (str(aid), asset_type)
                    known_rank = self._image_ranks.get(rank_key)
                    if known_rank is None or incoming_rank > known_rank:
                        self._image_ranks[rank_key] = incoming_rank
            for aid, asset_type in cached_images:
                rank_key = (str(aid), asset_type)
                known_rank = self._image_ranks.get(rank_key)
                if known_rank is None or incoming_rank > known_rank:
                    self._image_ranks[rank_key] = incoming_rank
                    pending.append((aid, asset_type, True, incoming_rank))
        return True

    def _clear_image_tracking(self, asset_id: str) -> None:
        """Forget cached resolution and API failure state for an asset, with the lock held."""
        for asset_type in _IMAGE_ASSET_TYPES:
            self._image_ranks.pop((asset_id, asset_type), None)
        self._api_failed.discard(asset_id)

    def _unmark_cached(self, asset_id: str) -> None:
        """Have the next download of an asset captured, with the lock held."""
        # Batches name assets by numbers or by text
        keys: tuple[AssetId, ...] = (asset_id, int(asset_id)) if asset_id.isdigit() else (asset_id,)
        for key in keys:
            if (info := self.cache_logs.get(key)) is not None:
                info.pop('cached', None)
        self._clear_image_tracking(asset_id)

    def _finish_saving(
        self,
        asset_id: str,
        *,
        stored: bool,
        generation: int | None,
        upgrade: bool = False,
        asset_type: int | None = None,
        expected_rank: _ResolutionRank | None = None,
    ) -> None:
        """Start the copies that waited for an asset, or give them all up if it was not saved."""
        with self._lock:
            if generation is not None and generation != self._work_generation:
                return
            if upgrade:
                if (
                    not stored
                    and asset_type is not None
                    and expected_rank is not None
                    and self._image_ranks.get((asset_id, asset_type)) == expected_rank
                ):
                    self._image_ranks.pop((asset_id, asset_type), None)
                return
            waiting = self._saving.pop(asset_id, [])
            if not stored:
                self._unmark_cached(asset_id)
                abandoned, waiting = waiting, []
                while abandoned:
                    dest_id = str(abandoned.pop().dest_id)
                    self._unmark_cached(dest_id)
                    abandoned.extend(self._saving.pop(dest_id, []))

        for copy in waiting:
            self._submit_background(self._copy_cached_asset, copy, generation=generation)

    def forget_assets(self, asset_ids: Iterable[str]) -> None:
        """Capture deleted assets again the next time they are downloaded."""
        with self._lock:
            for asset_id in asset_ids:
                self._unmark_cached(asset_id)

    # Called from server MITM thread for assetdelivery batch responses

    def process_batch_response(self, req_body: bytes, resp_body: bytes) -> None:
        """Stage 1: extract asset IDs and CDN locations from batch response."""
        if not self.enabled or not req_body or not resp_body:
            return
        try:
            req_json = _loads(req_body)
            res_json = _loads(resp_body)
        except ValueError:
            return

        if not is_object_list(req_json) or not is_object_list(res_json):
            return
        req_items = req_json
        res_items = res_json

        tracked = 0
        # Late joiners: newly tracked assets whose CDN URL already has a
        # cached sibling from a previous batch.  The Roblox client won't
        # re-fetch the CDN URL, so we must copy the content ourselves.
        to_copy: list[_CopyRequest] = []
        # Both supported JSON decoders produce dictionaries with string keys
        texpack_request_slots = request_slot_map(
            cast('JsonArray', req_items), infer_repeated_assets=True
        )

        with self._lock:
            generation = self._work_generation
            # Index unusually shared URLs only for this batch
            indexed_ids: dict[str, set[AssetId]] = {}
            indexed_siblings: dict[str, tuple[AssetId | None, int]] = {}
            cache_revision = 0
            for idx, item_value in enumerate(req_items):
                if not isinstance(item_value, dict):
                    continue
                item = cast('ObjectDict', item_value)
                if 'assetId' not in item:
                    continue
                asset_id = item['assetId']
                if not isinstance(asset_id, int | str) or isinstance(asset_id, bool):
                    continue
                if idx >= len(res_items):
                    continue
                res_item_value = res_items[idx]
                if not isinstance(res_item_value, dict):
                    continue
                res_item = cast('ObjectDict', res_item_value)
                locations = batch_response_locations(res_item)
                asset_type_value = res_item.get('assetTypeId')
                asset_type = (
                    asset_type_value
                    if isinstance(asset_type_value, int) and not isinstance(asset_type_value, bool)
                    else None
                )
                if not locations:
                    continue
                # Roblox often omits assetTypeId on the 2nd and 3rd slots of a
                # TexturePack batch (all share the same assetId).  Fall back to
                # whatever type we already recorded for this assetId in a prior
                # iteration of this same batch.
                if asset_type is None:
                    previous = self.cache_logs.get(asset_id)
                    asset_type = previous.get('assetTypeId') if previous is not None else None
                if asset_type is None:
                    continue
                for location in locations:
                    base_url = location.split('?')[0]

                    # TexturePack slot metadata must be refreshed before the
                    # duplicate-URL skip below. Otherwise the first classification
                    # of a reused CDN URL sticks forever and KTX2 slot exports can
                    # be written under the wrong slot name.
                    if asset_type == 63:
                        request_slot = texpack_request_slots.get(idx)
                        selected_quality = decode_selected_slot_quality(res_item)
                        if request_slot is None:
                            request_slot = decode_slot(item)
                        if request_slot is None and selected_quality is not None:
                            request_slot = selected_quality[0]
                        if request_slot is not None:
                            slot_quality = (
                                request_slot,
                                selected_quality[1] if selected_quality else 0,
                            )
                        else:
                            slot_quality = None
                        if slot_quality is not None:
                            slot, qual = slot_quality
                            new_meta = (int(asset_id), int(slot), int(qual))
                            self._url_to_texpack_slot.setdefault(base_url, set()).add(new_meta)
                    # Keep distinct asset IDs sharing one CDN content hash
                    # while avoiding duplicate associations for the same ID
                    url_list = self._url_to_asset.setdefault(base_url, [])
                    indexed = indexed_ids.get(base_url)
                    if indexed is None and len(url_list) >= 8:
                        indexed = set(url_list)
                        indexed_ids[base_url] = indexed
                        indexed_siblings[base_url] = (
                            _first_cached_sibling(url_list, self.cache_logs),
                            cache_revision,
                        )
                    if asset_id in (indexed if indexed is not None else url_list):
                        continue
                    if asset_id not in self.cache_logs:
                        self.cache_logs[asset_id] = {
                            'location': location,
                            'assetTypeId': asset_type,
                        }

                    # Check if a sibling for this CDN URL is already cached
                    # (from a previous batch).  If so, mark this one cached and
                    # schedule a content copy instead of waiting for a CDN
                    # response that will never arrive.
                    if indexed is None:
                        cached_sibling = (
                            _first_cached_sibling(url_list, self.cache_logs) if url_list else None
                        )
                    else:
                        cached_sibling, revision = indexed_siblings[base_url]
                        # Another URL can make an earlier sibling eligible during this batch
                        if revision != cache_revision:
                            cached_sibling = _first_cached_sibling(url_list, self.cache_logs)
                            indexed_siblings[base_url] = (cached_sibling, cache_revision)
                    # An asset cached from another URL needs no copy, unless a sibling
                    # on this URL holds a higher-resolution version of the same image
                    if cached_sibling is not None and 'cached' not in self.cache_logs[asset_id]:
                        cache_revision += 1
                        self._mark_cached(asset_id)
                        to_copy.append(_CopyRequest(cached_sibling, asset_id, asset_type, location))
                    elif cached_sibling is not None:
                        upgrade_copy = self._sibling_upgrade_copy_locked(
                            cached_sibling, asset_id, asset_type, location
                        )
                        if upgrade_copy is not None:
                            to_copy.append(upgrade_copy)

                    url_list.append(asset_id)
                    if indexed is not None:
                        indexed.add(asset_id)
                        if cached_sibling is None and 'cached' in self.cache_logs[asset_id]:
                            indexed_siblings[base_url] = (asset_id, cache_revision)
                    tracked += 1

        # Submit copy tasks outside the lock
        for copy in to_copy:
            self._submit_background(self._copy_cached_asset, copy, generation=generation)

        if tracked > 0:
            log_buffer.log('Cache', f'Tracking {format_count(tracked, "asset")} for caching')

    # Called from server MITM thread for Roblox CDN responses

    def process_cdn_response(
        self, full_url: str, path: str, body: bytes, content_type: str
    ) -> None:
        """Stage 2: cache the actual CDN asset bytes."""
        if not self.enabled or not body:
            return

        base_url = full_url.split('?', maxsplit=1)[0]

        # Warn if a CDN URL arrives that was never registered via a batch
        # response — this was the original TexturePack sub-asset blind spot.
        # Should no longer fire after the dedup fix; kept as a canary.
        with self._lock:
            known = base_url in self._url_to_asset or base_url in self._url_to_texpack_slot
        if not known:
            cdn_id = base_url.rsplit('/', 1)[-1]
            log_buffer.log(
                'DEBUG_CDN',
                f'[CDN UNKNOWN] URL not seen in any batch (cdn_id={cdn_id})',
            )

        with self._lock:
            generation = self._work_generation
            # Grab every TexturePack association BEFORE the asset_ids check so
            # higher-quality CDN responses still get stored after clear_tracking()
            # clears _url_to_asset.  One CDN URL may legitimately be reused by
            # multiple parent packs or slots.
            tp_slot_metas_early = tuple(self._url_to_texpack_slot.get(base_url, ()))
            asset_ids = self._url_to_asset.get(base_url)
            if not asset_ids and not tp_slot_metas_early:
                return
            # Collect all asset IDs that still need caching for this CDN URL, plus
            # already-cached images/decals that may be upgraded by a higher mip-pack
            pending: list[tuple[AssetId, int, bool, _ResolutionRank | None]] = []
            cached_images: list[tuple[AssetId, int]] = []
            if asset_ids:
                for aid in asset_ids:
                    info = self.cache_logs.get(aid)
                    if info is None:
                        continue
                    asset_type = info.get('assetTypeId', 0)
                    if 'cached' not in info:
                        self._mark_cached(aid)
                        pending.append((aid, asset_type, False, None))
                    elif asset_type in _IMAGE_ASSET_TYPES:
                        cached_images.append((aid, asset_type))
        if not pending and not cached_images and not tp_slot_metas_early:
            return

        if not self._generation_is_current(generation):
            return

        cache_hash = path.rsplit('/', 1)[-1]
        metadata: dict[str, object] = {
            # Persist query-stripped URL to avoid storing signed/query params.
            'url': base_url,
            'content_type': content_type,
            'content_length': len(body),
            'hash': cache_hash,
        }

        # Decompress the body to inspect its true magic bytes.
        # The CDN often serves assets gzip-wrapped regardless of type.
        # We must look at the inner bytes to avoid misidentifying a mesh
        # as an Image or TexturePack (which causes preview failures).
        try:
            inner = compression.unwrap(body, max_size=64 * 1024 * 1024)
        except compression.DecompressionError:
            inner = body
        inner_kind = classify(inner)

        # Record image resolutions for first captures and admit higher-resolution
        # streamed mip-packs to upgrade already-cached images and decals
        if inner_kind.is_image and (pending or cached_images):
            incoming_rank = self._image_resolution_rank(inner)
            if incoming_rank is not None and not self._admit_image_upgrades(
                generation, incoming_rank, pending, cached_images
            ):
                return

        if not pending and not tp_slot_metas_early:
            return

        # For TexturePack slots: archive the exact raw response under every
        # logical parent/slot association for this CDN URL.  The persistent
        # archive keeps all Roblox mip packs; a separate canonical slot file is
        # maintained only for callers that need the largest captured level 0.
        if tp_slot_metas_early and inner_kind.is_texture:
            for tp_id, tp_slot, tp_qual in tp_slot_metas_early:
                self._submit_background(
                    self._store_texpack_slot_ktx2_async,
                    tp_id,
                    tp_slot,
                    tp_qual,
                    inner,
                    generation=generation,
                )

        # Store / convert for every original asset ID that shares this CDN URL
        for asset_id, asset_type, is_upgrade, expected_rank in pending:
            needs_conversion = (
                asset_type in _IMAGE_ASSET_TYPES and inner_kind.is_texture
            ) or asset_type == 63

            if needs_conversion:
                self._submit_background(
                    self._fetch_and_update_cache,
                    _FetchUpdateRequest(
                        asset_id=str(asset_id),
                        asset_type=asset_type,
                        url=full_url,
                        metadata=dict(metadata),
                        original_content=body,
                        inner_content=inner,
                        upgrade=is_upgrade,
                        expected_rank=expected_rank,
                    ),
                    generation=generation,
                )
            else:
                self._submit_background(
                    self._store_asset_async,
                    _StoreAssetRequest(
                        asset_id=str(asset_id),
                        asset_type=asset_type,
                        data=inner,
                        url=full_url,
                        metadata=dict(metadata),
                        upgrade=is_upgrade,
                        expected_rank=expected_rank,
                    ),
                    generation=generation,
                )

    # Background workers

    @staticmethod
    def _normalize_real_ips(real_ips: Mapping[str, object]) -> dict[str, tuple[str, ...]]:
        normalized: dict[str, tuple[str, ...]] = {}
        for host, candidates in real_ips.items():
            host_key = str(host).strip().lower().rstrip('.')
            if not host_key:
                continue
            if isinstance(candidates, str):
                values = (candidates,)
            elif isinstance(candidates, Iterable):
                candidate_values = cast('Iterable[object]', candidates)
                values = tuple(str(value) for value in candidate_values)
            else:
                values = (str(candidates),)
            unique_values = tuple(dict.fromkeys(value.strip() for value in values if value.strip()))
            if unique_values:
                normalized[host_key] = unique_values
        return normalized

    def set_real_ips(self, real_ips: Mapping[str, object]) -> None:
        """Called by ProxyMaster after DNS resolution (before hosts file is written).
        Stores real IP candidates so API calls can bypass our hosts file redirect.
        """
        normalized = self._normalize_real_ips(real_ips)
        with self._lock:
            self._real_ips = normalized
        log_buffer.log('Cache', f'API bypass configured for: {list(normalized.keys())}')

    def update_real_ips(self, real_ips: Mapping[str, object]) -> None:
        """Prefer refreshed candidates without dropping routes for other hosts."""
        refreshed = self._normalize_real_ips(real_ips)
        if not refreshed:
            return
        with self._lock:
            for host, candidates in refreshed.items():
                existing = self._real_ips.get(host, ())
                self._real_ips[host] = tuple(dict.fromkeys((*candidates, *existing)))

    def set_http_proxy_fallback(self, proxy: HttpProxyConfig | None) -> None:
        """Set the HTTP CONNECT route used after direct HTTPS endpoints fail."""
        with self._lock:
            self._http_proxy_fallback = proxy

    @staticmethod
    def _detach_http_connection_socket(conn: http.client.HTTPConnection) -> socket.socket:
        raw_sock = conn.sock
        if raw_sock is None:
            msg = 'HTTP CONNECT proxy returned no socket'
            raise OSError(msg)
        conn.sock = None
        return raw_sock

    @staticmethod
    def _connect_https_via_http_proxy(
        ctx: ssl.SSLContext,
        hostname: str,
        proxy: HttpProxyConfig,
        timeout: float,
    ) -> tuple[ssl.SSLSocket, str] | None:
        headers: dict[str, str] = {}
        if proxy.username:
            raw = f'{proxy.username}:{proxy.password or ""}'.encode('utf-8', errors='replace')
            token = base64.b64encode(raw).decode('ascii')
            headers['Proxy-Authorization'] = f'Basic {token}'

        conn = http.client.HTTPConnection(proxy.host, proxy.port, timeout=timeout)
        raw_sock: socket.socket | None = None
        try:
            conn.set_tunnel(hostname, 443, headers=headers)
            conn.connect()
            raw_sock = CacheScraper._detach_http_connection_socket(conn)
            ssl_sock = ctx.wrap_socket(raw_sock, server_hostname=hostname)
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            if raw_sock is not None:
                with suppress(OSError):
                    raw_sock.close()
            log_buffer.log(
                'Cache',
                f'HTTP CONNECT fallback failed {hostname} via {proxy.host}:{proxy.port}: {exc}',
            )
            return None
        finally:
            conn.close()
        return ssl_sock, f'{proxy.host}:{proxy.port}->{hostname}:443'

    @staticmethod
    def _connect_https_socket(
        ctx: ssl.SSLContext,
        hostname: str,
        candidates: tuple[str, ...],
        timeout: float,
    ) -> tuple[ssl.SSLSocket, str] | None:
        for candidate in candidates:
            raw_sock: socket.socket | None = None
            try:
                raw_sock = socket.create_connection((candidate, 443), timeout=timeout)
                return ctx.wrap_socket(raw_sock, server_hostname=hostname), candidate
            except OSError as exc:
                if raw_sock is not None:
                    with contextlib.suppress(OSError):
                        raw_sock.close()
                log_buffer.log('Cache', f'Socket connect failed {hostname} ({candidate}): {exc}')
        return None

    @staticmethod
    def _decode_http_body(data: bytes, content_encoding: str) -> bytes:
        # A gzip body only counts as compressed when the response says so
        wrapped = classify(data, unwrap=False)
        if not (content_encoding == 'gzip' or wrapped == AssetKind.ZSTD):
            return data
        try:
            return compression.unwrap(data, max_size=32 * 1024 * 1024)
        except compression.DecompressionError:
            return data

    @classmethod
    def _request_https_once(
        cls,
        ssl_sock: ssl.SSLSocket,
        real_ip: str,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None,
        timeout: float,
    ) -> _HttpsResponse:
        try:
            conn = http.client.HTTPConnection.__new__(http.client.HTTPSConnection)
            http.client.HTTPConnection.__init__(conn, real_ip, 443, timeout=timeout)
            conn.sock = ssl_sock
            headers = {
                'Host': hostname,
                'User-Agent': 'Roblox/WinInet',
                'Accept-Encoding': 'gzip, deflate',
                'Accept': '*/*',
                'Connection': 'close',
            }
            if extra_headers:
                headers.update(extra_headers)
            conn.request(HTTPMethod.GET, path, headers=headers)
            response = conn.getresponse()
            status = response.status
            location = response.headers.get('Location', '')
            data = response.read()
            if status == 200:
                encoding = response.headers.get('Content-Encoding', '').lower()
                data = cls._decode_http_body(data, encoding)
            return _HttpsResponse(status=status, data=data or None, location=location)
        finally:
            with suppress(OSError):
                ssl_sock.close()

    @overload
    def _https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: Literal[False] = False,
    ) -> bytes | None: ...

    @overload
    def _https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: Literal[True],
    ) -> tuple[bytes | None, int | None]: ...

    def _https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: bool = False,
    ) -> bytes | tuple[bytes | None, int | None] | None:
        """Make an HTTPS GET request, bypassing our hosts file by connecting to the
        real IP while passing the original hostname as SNI and Host header.

        Uses raw ssl + http.client so we have complete control over SNI — unlike
        requests/urllib3 which uses the connection-target URL as the SNI hostname,
        breaking TLS when we swap hostname -> IP.

        Critical: we advertise Accept-Encoding: gzip, deflate but NOT zstd.
        Roblox's assetdelivery reads Accept-Encoding to decide which CDN URL to
        redirect to.  Without zstd support signalled, it redirects to the
        gzip-compressed PNG version of the asset (not the KTX2+zstd game-client
        version).  This is exactly what the original mitmproxy implementation got
        because Python's requests library sends gzip/deflate Accept-Encoding by
        default, never zstd.
        """
        ctx = shared_ssl_context()

        cur_hostname = hostname
        cur_path = path

        for _ in range(max_redirects):
            with self._lock:
                real_ips = self._real_ips.get(cur_hostname, ())
            candidates = real_ips or (cur_hostname,)
            connection = self._connect_https_socket(ctx, cur_hostname, candidates, timeout)
            if connection is None:
                with self._lock:
                    http_proxy = self._http_proxy_fallback
                if http_proxy is not None:
                    connection = self._connect_https_via_http_proxy(
                        ctx, cur_hostname, http_proxy, timeout
                    )
            if connection is None:
                return (None, None) if return_status else None
            ssl_sock, real_ip = connection

            try:
                response = self._request_https_once(
                    ssl_sock,
                    real_ip,
                    cur_hostname,
                    cur_path,
                    extra_headers=extra_headers,
                    timeout=timeout,
                )
            except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
                log_buffer.log('Cache', f'HTTP error {cur_hostname}: {exc}')
                return (None, None) if return_status else None

            status = response.status
            if status in {301, 302, 303, 307, 308}:
                if not response.location:
                    return (None, status) if return_status else None
                parsed = urlparse(response.location)
                cur_hostname = (parsed.hostname or cur_hostname).lower()
                cur_path = parsed.path
                if parsed.query:
                    cur_path += '?' + parsed.query

                # The cookie is for Roblox only, so it never follows a redirect elsewhere
                if extra_headers and not is_roblox_host(cur_hostname):
                    extra_headers = {
                        name: value
                        for name, value in extra_headers.items()
                        if name.lower() != 'cookie'
                    }
                continue

            if status == 200:
                return (response.data, 200) if return_status else response.data
            return (None, status) if return_status else None

        return (None, None) if return_status else None  # too many redirects

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: Literal[False] = False,
    ) -> bytes | None: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: Literal[True],
    ) -> tuple[bytes | None, int | None]: ...

    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: bool = False,
    ) -> bytes | tuple[bytes | None, int | None] | None:
        """Perform a direct HTTPS GET using the scraper's SNI-aware transport."""
        return self._https_get(
            hostname,
            path,
            extra_headers=extra_headers,
            timeout=timeout,
            max_redirects=max_redirects,
            return_status=return_status,
        )

    # Creator place-ID cache (class-level, shared across threads)
    # Users and groups are numbered separately, so the type is part of the key
    _creator_place_cache: ClassVar[dict[tuple[int, int | None], list[int]]] = {}
    # Fast-path: creator -> last place_id that successfully downloaded an asset.
    # Avoids re-iterating the full games list for the same creator.
    _creator_last_success: ClassVar[dict[tuple[int, int | None], int]] = {}

    @staticmethod
    def _creator_info_from_payload(raw: bytes) -> tuple[int | None, int | None]:
        response_obj = require_object_dict(_loads(raw))
        data = require_object_list(response_obj.get('data', []))
        if not data:
            return None, None
        item = require_object_dict(data[0])
        creator_obj = require_object_dict(item.get('creator') or {})
        creator_id = creator_obj.get('targetId') or item.get('creatorTargetId')
        creator_type = creator_obj.get('typeId') or item.get('creatorType')
        return (
            _int_value(creator_id) if creator_id is not None else None,
            _int_value(creator_type) if creator_type is not None else None,
        )

    def _fetch_creator_info(self, asset_id: str) -> tuple[int | None, int | None]:
        """Look up the creator ID and type for an asset via develop.roblox.com.

        Returns (creator_id, creator_type) or (None, None).
        creator_type: 1 = User, 2 = Group.
        """
        cookie = self._get_roblosecurity()
        extra = {'Accept': 'application/json'}
        if cookie:
            extra['Cookie'] = f'.ROBLOSECURITY={cookie};'
        raw = self._https_get(
            'develop.roblox.com',
            f'/v1/assets?assetIds={asset_id}',
            extra_headers=extra,
        )
        if not raw:
            return None, None
        try:
            return self._creator_info_from_payload(raw)
        except (TypeError, ValueError) as exc:
            log_buffer.log('Cache', f'Creator info lookup failed for {asset_id}: {exc}')
            return None, None

    @staticmethod
    def _place_page_from_payload(raw: bytes) -> tuple[list[int], str]:
        response = require_object_dict(_loads(raw))
        games = require_object_list(response.get('data', []))
        place_ids: list[int] = []
        for game_value in games:
            game = require_object_dict(game_value)
            root_value = game.get('rootPlace')
            if not root_value:
                continue
            root_place = require_object_dict(root_value)
            place_id = root_place.get('id')
            if place_id is not None:
                place_ids.append(_int_value(place_id))
        return place_ids, str(response.get('nextPageCursor') or '')

    def _scan_creator_game_path(
        self,
        host: str,
        base_path: str,
        max_pages: int,
        state: _CreatorPlaceScanState,
    ) -> None:
        cursor = ''
        for _page in range(max_pages):
            path = base_path + (f'&cursor={cursor}' if cursor else '')
            raw, status = self._https_get(
                host, path, extra_headers={'Accept': 'application/json'}, return_status=True
            )
            if not raw:
                if status is None or status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500:
                    state.interrupted = True
                return
            page_ids, cursor = self._place_page_from_payload(raw)
            for place_id in page_ids:
                if place_id not in state.seen:
                    state.place_ids.append(place_id)
                    state.seen.add(place_id)
            if not cursor:
                return

    def _scan_creator_game_limit(
        self,
        creator_id: int,
        creator_type: int,
        limit: int,
        state: _CreatorPlaceScanState,
    ) -> None:
        max_pages = max(1, (CREATOR_GAME_MAX_SCAN + limit - 1) // limit)
        for base_path in creator_game_base_paths(creator_id, creator_type, limit):
            if base_path in state.attempted:
                continue
            state.attempted.add(base_path)
            self._scan_creator_game_path(
                'games.roblox.com',
                base_path,
                max_pages,
                state,
            )

    def _fetch_place_ids_for_creator(self, creator_id: int, creator_type: int | None) -> list[int]:
        """Get place IDs owned by the given creator, trying multiple pages.

        Uses games.roblox.com which is public and needs no auth.
        Returns a list of rootPlace.id values (may be empty).
        """
        creator = (creator_id, creator_type)
        cached = self._creator_place_cache.get(creator)
        if cached is not None:
            return cached
        if creator_type not in {1, 2}:
            return []

        state = _CreatorPlaceScanState(attempted=set(), place_ids=[], seen=set())
        try:
            for limit in CREATOR_GAME_PAGE_LIMITS:
                found_before_limit = len(state.place_ids)
                state.interrupted = False
                self._scan_creator_game_limit(creator_id, creator_type, limit, state)
                if len(state.place_ids) > found_before_limit:
                    break
        except (AttributeError, TypeError, ValueError) as exc:
            log_buffer.log('Cache', f'Place ID lookup failed for creator {creator_id}: {exc}')
            return []

        # What a failed request left out is asked for again next time
        if not state.interrupted:
            self._creator_place_cache[creator] = state.place_ids
        if state.place_ids:
            log_buffer.log(
                'Cache',
                f'Found {format_count(state.place_ids, "place")} for creator {creator_id}',
            )
        else:
            log_buffer.log('Cache', f'No games found for creator {creator_id}')
        return state.place_ids

    def _fetch_asset_with_place_id_retry(
        self,
        asset_id: str,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes | None, int | None]:
        """Download an asset, retrying with Roblox-Place-Id on 403.

        Tries ALL place IDs from the creator's games list until one works,
        since only the specific game that uses the asset will grant access.

        Returns (data, status_code). status_code is the final HTTP status
        (200 on success, 403/404/etc on failure).
        """
        hdrs = dict(extra_headers) if extra_headers else {}
        data, status = self._https_get(
            'assetdelivery.roblox.com',
            f'/v1/asset/?id={asset_id}',
            extra_headers=hdrs or None,
            return_status=True,
        )
        if data or status != 403:
            return (data or None), status

        # 403 — attempt place-ID bypass
        log_buffer.log('Cache', f'Asset {asset_id} returned 403, looking up creator...')
        creator_id, creator_type = self._fetch_creator_info(asset_id)
        if creator_id is None:
            log_buffer.log('Cache', f'Could not resolve creator for asset {asset_id}')
            return None, 403

        place_ids = self._fetch_place_ids_for_creator(creator_id, creator_type)
        if not place_ids:
            log_buffer.log('Cache', f'No places found for creator {creator_id} of asset {asset_id}')
            return None, 403

        # Fast-path: if we previously succeeded with a place ID for this creator,
        # try it first before iterating the full list.
        last_success = self._creator_last_success.get((creator_id, creator_type))
        if last_success is not None and last_success in place_ids:
            log_buffer.log('Cache', f'Trying cached place {last_success} for asset {asset_id}')
            retry_hdrs = {**hdrs, 'Roblox-Place-Id': str(last_success)}
            data, status = self._https_get(
                'assetdelivery.roblox.com',
                f'/v1/asset/?id={asset_id}',
                extra_headers=retry_hdrs,
                return_status=True,
            )
            if data:
                log_buffer.log(
                    'Cache',
                    f'Successfully downloaded privated asset {asset_id} (cached place {last_success})',
                )
                return data, status

        # Try each place ID until one works
        for place_id in place_ids:
            if place_id == last_success:
                continue  # Already tried above
            log_buffer.log('Cache', f'Trying asset {asset_id} with Roblox-Place-Id: {place_id}')
            retry_hdrs = {**hdrs, 'Roblox-Place-Id': str(place_id)}
            data, status = self._https_get(
                'assetdelivery.roblox.com',
                f'/v1/asset/?id={asset_id}',
                extra_headers=retry_hdrs,
                return_status=True,
            )
            if data:
                log_buffer.log(
                    'Cache',
                    f'Successfully downloaded privated asset {asset_id} (place {place_id})',
                )
                self._creator_last_success[creator_id, creator_type] = place_id
                return data, status

        log_buffer.log('Cache', f'All {len(place_ids)} place IDs failed for asset {asset_id}')
        return None, 403

    def _fetch_from_api_unchecked(self, asset_id: str) -> bytes | None:
        cookie = self._get_roblosecurity()
        extra: dict[str, str] = {}
        if cookie:
            extra['Cookie'] = f'.ROBLOSECURITY={cookie};'
        data, _status = self._fetch_asset_with_place_id_retry(asset_id, extra_headers=extra or None)
        return data

    def _fetch_from_api(self, asset_id: str) -> bytes | None:
        """Fetch asset from Roblox delivery API for KTX->PNG / TexturePack conversion.

        The /v1/asset/ endpoint performs server-side conversion:
          - KTX textures  -> PNG
          - TexturePacks  -> XML

        Uses _https_get() which connects by real IP with correct SNI so the
        CDN TLS handshake succeeds regardless of our hosts file entries.
        Uses place-ID retry for privated assets.
        """
        return _best_effort(
            lambda: self._fetch_from_api_unchecked(asset_id),
            category='Cache',
            failure_prefix=f'API fetch error for {asset_id}',
            fallback=None,
        )

    def _try_local_texture_conversion(
        self,
        request: _FetchUpdateRequest,
        generation: int | None,
    ) -> bool | None:
        """Save a texture as a PNG and tell whether that worked, or None if it has none to save."""
        if request.asset_type not in {1, 13} or not request.inner_content:
            return None
        try:
            png_bytes = texture.ktx_to_png(request.inner_content)
        except texture.TextureError:
            return None

        request.metadata['content_length'] = len(png_bytes)
        stored, wrote = self._store_asset_with_status(
            generation,
            asset_id=request.asset_id,
            asset_type=request.asset_type,
            data=png_bytes,
            url=request.url,
            metadata=request.metadata,
        )
        if wrote:
            log_buffer.log('Cache', f'KTX→PNG (local): {request.asset_id}')
        return stored

    @staticmethod
    def _api_conversion_description(asset_type: int, content: bytes) -> str | None:
        kind = classify(content)
        if asset_type in {1, 13} and kind == AssetKind.PNG:
            return 'PNG'
        if asset_type == 63 and kind == AssetKind.TEXTURE_PACK:
            return 'XML'
        return None

    def _store_api_conversion(
        self,
        request: _FetchUpdateRequest,
        content: bytes,
        generation: int | None,
    ) -> bool | None:
        """Save what the API converted and tell whether that worked, or None if it is unusable."""
        description = self._api_conversion_description(request.asset_type, content)
        if description is None:
            return None

        request.metadata['content_length'] = len(content)
        success = self._store_asset_if_current(
            generation,
            asset_id=request.asset_id,
            asset_type=request.asset_type,
            data=content,
            url=request.url,
            metadata=request.metadata,
        )
        if success:
            type_name = self.cache_manager.get_asset_type_name(request.asset_type)
            log_buffer.log(
                'Cache',
                f'Converted {type_name} to {description}: {request.asset_id}',
            )
            if request.asset_type == 63:
                if request.inner_content and self._generation_is_current(generation):
                    self._store_raw_asset_if_current(
                        generation,
                        request.asset_id,
                        request.asset_type,
                        request.inner_content,
                    )
                if self._generation_is_current(generation):
                    self._populate_texpack_subasset_lookup(
                        int(request.asset_id),
                        content,
                        generation=generation,
                    )
        return success

    def _store_raw_fallback(
        self,
        request: _FetchUpdateRequest,
        generation: int | None,
    ) -> bool:
        if request.original_content is None:
            return False
        request.metadata['content_length'] = len(request.original_content)
        stored, wrote = self._store_asset_with_status(
            generation,
            asset_id=request.asset_id,
            asset_type=request.asset_type,
            data=request.original_content,
            url=request.url,
            metadata=request.metadata,
        )
        if wrote:
            type_name = self.cache_manager.get_asset_type_name(request.asset_type)
            log_buffer.log('Cache', f'Cached {type_name} (raw fallback): {request.asset_id}')
        return stored

    def _fetch_and_update_cache_unchecked(
        self,
        request: _FetchUpdateRequest,
        generation: int | None,
    ) -> bool:
        if not self._generation_is_current(generation):
            return False
        stored = self._try_local_texture_conversion(request, generation)
        if stored is not None:
            return stored

        with self._lock:
            skip_api = request.upgrade and request.asset_id in self._api_failed
        api_content = None if skip_api else self._fetch_from_api(request.asset_id)
        if api_content:
            stored = self._store_api_conversion(request, api_content, generation)
        elif not skip_api:
            with self._lock:
                if generation is None or generation == self._work_generation:
                    self._api_failed.add(request.asset_id)
        return self._store_raw_fallback(request, generation) if stored is None else stored

    def _fetch_and_update_cache(
        self,
        request: _FetchUpdateRequest,
        generation: int | None = None,
    ) -> None:
        restored = False

        def restore_original(_exc: Exception) -> None:
            nonlocal restored
            if (
                request.upgrade
                or request.original_content is None
                or not self._generation_is_current(generation)
            ):
                return
            with contextlib.suppress(Exception):
                restored = self._store_asset_if_current(
                    generation,
                    asset_id=request.asset_id,
                    asset_type=request.asset_type,
                    data=request.original_content,
                    url=request.url,
                    metadata=request.metadata,
                )

        stored = _best_effort(
            lambda: self._fetch_and_update_cache_unchecked(request, generation),
            category='Cache',
            failure_prefix=f'Background conversion error for {request.asset_id}',
            fallback=False,
            on_error=restore_original,
        )
        self._finish_saving(
            request.asset_id,
            stored=stored or restored,
            generation=generation,
            upgrade=request.upgrade,
            asset_type=request.asset_type,
            expected_rank=request.expected_rank,
        )

    @property
    def texpack_subasset_lookup(self) -> dict[int, tuple[tuple[int, int], ...]]:
        """TexturePack map asset IDs to the packs using them, by pack ID and Fleasion global index."""
        return self._texpack_subasset_lookup

    def _populate_texpack_subasset_lookup(
        self, parent_id: int, xml_content: bytes, generation: int | None = None
    ) -> None:
        """Parse TexturePack XML and record sub-asset → (parent, global_index) mappings.

        Fleasion global indices (fixed, asset-independent):
          0 = Color / Albedo     (fidelity slot 0, full slot)
          1 = Normal             (fidelity slot 1, full slot)
          2 = Metalness          (fidelity slot 2, ORM R channel)
          3 = Roughness          (fidelity slot 2, ORM G channel)
          4 = Emissive           (fidelity slot 2, ORM B channel)
          5 = Height             (fidelity slot 2, ORM A channel)

        The global index is FIXED and does NOT depend on the XML tag ordering.
        This means ``TexturePack:3`` ALWAYS targets Roughness regardless of
        the asset's XML structure.
        """
        try:
            pack = texture.TexturePack.read(xml_content)
        except (OSError, texture.TextureError) as exc:
            log_buffer.log('Cache', f'TexturePack {parent_id} sub-asset parse error: {exc}')
            return

        added = 0
        for entry in pack.entries:
            sub_id, global_index, virtual_slot = entry.asset_id, entry.map.index, entry.slot
            channel = str(entry.map) if entry.is_channel else None
            if sub_id is not None:
                with self._lock:
                    if generation is not None and generation != self._work_generation:
                        return
                    uses = self._texpack_subasset_lookup.get(sub_id, ())
                    use = (parent_id, global_index)
                    if use not in uses:
                        self._texpack_subasset_lookup[sub_id] = (*uses, use)
                added += 1
            if channel is not None:
                with self._lock:
                    if generation is not None and generation != self._work_generation:
                        return
                    self._texpack_vslot_channel[parent_id, virtual_slot] = channel
        if added:
            log_buffer.log(
                'Cache',
                f'TexturePack {parent_id}: mapped {format_count(added, "sub-asset")}',
            )

    @staticmethod
    def _ktx2_resolution_rank(header: bytes) -> _ResolutionRank:
        """Return KTX2 resolution precedence from only its 80-byte header."""
        try:
            info = texture.Ktx2Info.read(header)
        except texture.TextureError:
            return (-1, -1, -1, -1)
        return info.width * info.height, max(info.width, info.height), info.width, info.height

    @staticmethod
    def _resolution_rank(width: int, height: int) -> _ResolutionRank | None:
        if width <= 0 or height <= 0:
            return None
        return width * height, max(width, height), width, height

    @staticmethod
    def _image_resolution_rank(data: bytes) -> _ResolutionRank | None:
        """Return ``(area, long_side, width, height)`` from a PNG, KTX1 or KTX2 header."""
        if len(data) >= 24 and data[:8] == _PNG_MAGIC and data[12:16] == b'IHDR':
            width, height = struct.unpack_from('>II', data, 16)
            return CacheScraper._resolution_rank(width, height)

        stripped = (
            data if data.startswith((_KTX1_MAGIC, _KTX2_MAGIC)) else texture.strip_ktx_prefix(data)
        )
        if stripped is not None:
            if stripped.startswith(_KTX2_MAGIC):
                rank = CacheScraper._ktx2_resolution_rank(stripped[:80])
                return rank if rank[0] > 0 else None
            if len(stripped) >= 44:
                fmt = '<II' if stripped[12:16] == b'\x01\x02\x03\x04' else '>II'
                width, height = struct.unpack_from(fmt, stripped, 36)
                return CacheScraper._resolution_rank(width, height)
            return None

        if data.startswith(_ZSTD_MAGIC):
            rank = CacheScraper._ktx2_resolution_rank(data)
            return rank if rank[0] > 0 else None
        return None

    def _read_cached_asset_head(self, asset_id: str, asset_type: int) -> bytes | None:
        """Read enough of a cached asset on disk to parse its image header."""
        asset_path = self.cache_manager.get_asset_path(asset_id, asset_type)
        if not asset_path.is_file():
            return None
        try:
            with asset_path.open('rb') as handle:
                prefix = handle.read(_IMAGE_HEADER_READ_BYTES)
            if prefix.startswith(b'\x1f\x8b'):
                with gzip.open(asset_path, 'rb') as handle:
                    prefix = handle.read(_IMAGE_HEADER_READ_BYTES)
        except OSError, EOFError, zlib.error:
            return None
        if prefix.startswith(_ZSTD_MAGIC):
            return self.cache_manager.get_asset(asset_id, asset_type)
        return prefix

    def _existing_image_resolution_rank(
        self, asset_id: str, asset_type: int
    ) -> _ResolutionRank | None:
        """Return the resolution rank of an image already cached on disk, if readable."""
        head = self._read_cached_asset_head(asset_id, asset_type)
        return self._image_resolution_rank(head) if head else None

    def _prefer_canonical_texpack_slot0(self, asset_id: str, candidate: bytes) -> bytes:
        """Use the canonical slot 0 KTX2 when it already outranks an earlier TexturePack payload."""
        if not asset_id.isdigit():
            return candidate
        slot_path = self.cache_manager.get_texturepack_slot_path(asset_id, 0)
        if not slot_path.is_file():
            return candidate
        try:
            with slot_path.open('rb') as canonical:
                slot_rank = self._ktx2_resolution_rank(canonical.read(80))
            if slot_rank[0] <= 0:
                return candidate
            candidate_rank = self._image_resolution_rank(candidate)
            if candidate_rank is None or slot_rank > candidate_rank:
                return slot_path.read_bytes()
        except OSError:
            return candidate
        return candidate

    def _sync_texpack_slot0_locked(
        self, parent_id: int, new_rank: _ResolutionRank, ktx2_bytes: bytes
    ) -> tuple[_ResolutionRank | None, bool]:
        """Upgrade a TexturePack's cached fallback or raw sidecar when canonical slot 0 grows."""
        asset_id = str(parent_id)
        entry = self.cache_manager.get_asset_info(asset_id, 63)
        if entry is None:
            return None, False

        # Private packs store a raw KTX2 fallback in .bin (listed as Image); never overwrite XML
        if self.cache_manager.get_content(asset_id, 63) is AssetContent.IMAGE:
            existing_rank = self._existing_image_resolution_rank(asset_id, 63)
            if existing_rank is None or existing_rank < new_rank:
                metadata = dict(entry.get('metadata') or {})
                metadata['content_length'] = len(ktx2_bytes)
                stored = self.cache_manager.store_asset(
                    asset_id,
                    63,
                    ktx2_bytes,
                    url=entry.get('url', ''),
                    metadata=metadata,
                )
                return existing_rank, stored
            return None, False

        # Public packs keep XML in .bin and the KTX2 in .raw
        raw_path = self.cache_manager.get_raw_asset_path(asset_id, 63)
        if raw_path.is_file():
            try:
                with raw_path.open('rb') as raw_file:
                    existing_raw_rank = self._ktx2_resolution_rank(raw_file.read(80))
            except OSError:
                existing_raw_rank = (-1, -1, -1, -1)
            if existing_raw_rank < new_rank:
                self.cache_manager.store_raw_asset(asset_id, 63, ktx2_bytes)
        return None, False

    def _store_texpack_slot_ktx2_unchecked(
        self,
        parent_id: int,
        slot: int,
        quality: int,
        ktx2_bytes: bytes,
        generation: int | None = None,
    ) -> None:
        try:
            info = texture.Ktx2Info.read(ktx2_bytes)
        except texture.TextureError:
            log_buffer.log(
                'TexPackSlot',
                f'Ignoring non-KTX2 slot payload for {parent_id} slot{slot}',
            )
            return

        new_w, new_h, level_count = info.width, info.height, info.level_count
        if new_w <= 0 or new_h <= 0:
            log_buffer.log(
                'TexPackSlot',
                f'Ignoring invalid KTX2 dimensions for {parent_id} slot{slot}: {new_w}x{new_h}',
            )
            return

        pack_index = info.pack_index
        digest = hashlib.sha256(ktx2_bytes).hexdigest()
        pack_path = self.cache_manager.get_texturepack_slot_pack_path(
            parent_id,
            slot,
            pack_index,
            quality,
            new_w,
            new_h,
            level_count,
            digest,
        )
        slot_path = self.cache_manager.get_texturepack_slot_path(parent_id, slot)

        # Archive and canonical selection share one lock.  Without this,
        # simultaneous 1024/512 responses could both observe "no canonical"
        # and let the smaller response win the final write by racing later.
        archived_pack = False
        canonical_action: tuple[_CanonicalWrite, int, int] | None = None
        fallback_upgrade: tuple[_ResolutionRank | None, bool] = (None, False)
        new_rank = (new_w * new_h, max(new_w, new_h), new_w, new_h)
        with self._store_lock:
            if not self._generation_is_current(generation):
                return

            if not pack_path.exists():
                pack_path.write_bytes(ktx2_bytes)
                archived_pack = True

            existing = None
            existing_rank = (-1, -1, -1, -1)
            if slot_path.exists():
                try:
                    with slot_path.open('rb') as canonical:
                        header = canonical.read(80)
                        existing_rank = self._ktx2_resolution_rank(header)
                        # Keep exact byte comparison for same-resolution packs
                        # but avoid reading the entire KTX2 on upgrades/downgrades
                        existing = (
                            header + canonical.read() if existing_rank == new_rank else header
                        )
                except OSError:
                    existing = None

            if (existing is None or existing_rank <= new_rank) and existing != ktx2_bytes:
                if existing is None:
                    canonical_action = (_CanonicalWrite.CREATED, 0, 0)
                elif existing_rank < new_rank:
                    canonical_action = (
                        _CanonicalWrite.UPGRADED,
                        existing_rank[2],
                        existing_rank[3],
                    )
                else:
                    canonical_action = (
                        _CanonicalWrite.REPLACED,
                        existing_rank[2],
                        existing_rank[3],
                    )
                slot_path.write_bytes(ktx2_bytes)

            if slot == 0 and canonical_action is not None:
                fallback_upgrade = self._sync_texpack_slot0_locked(parent_id, new_rank, ktx2_bytes)

        if archived_pack:
            pack_label = f'pack{pack_index}' if pack_index is not None else 'packunknown'
            log_buffer.log(
                'TexPackSlot',
                f'Archived {parent_id} slot{slot} {pack_label} q={quality} '
                f'{new_w}x{new_h} mips={level_count} sha256={digest[:12]}',
            )

        if canonical_action is not None:
            action, old_w, old_h = canonical_action
            if action is _CanonicalWrite.UPGRADED:
                log_buffer.log(
                    'TexPackSlot',
                    f'Upgrading canonical {parent_id} slot{slot}: '
                    f'{old_w}x{old_h} -> {new_w}x{new_h}',
                )
            elif action is _CanonicalWrite.REPLACED:
                log_buffer.log(
                    'TexPackSlot',
                    f'Replacing equal-resolution canonical {parent_id} slot{slot}: '
                    f'{new_w}x{new_h}, bytes changed',
                )

            slot_name = SLOT_NAMES.get(slot, f'slot{slot}')
            log_buffer.log(
                'TexPackSlot',
                f'Canonical {slot_name} {new_w}x{new_h} for pack {parent_id} '
                f'({len(ktx2_bytes)} bytes) -> {slot_path.name}',
            )

        prev_fallback_rank, upgraded_fallback = fallback_upgrade
        if upgraded_fallback:
            if prev_fallback_rank is not None:
                log_buffer.log(
                    'Cache',
                    f'Upgraded TexturePack {parent_id}: '
                    f'{prev_fallback_rank[2]}x{prev_fallback_rank[3]} -> {new_w}x{new_h}',
                )
            else:
                log_buffer.log(
                    'Cache',
                    f'Upgraded TexturePack {parent_id} to {new_w}x{new_h}',
                )

    def _store_texpack_slot_ktx2_async(
        self,
        parent_id: int,
        slot: int,
        quality: int,
        ktx2_bytes: bytes,
        generation: int | None = None,
    ) -> None:
        """Persist an exact Roblox TexturePack KTX2 response and a canonical base."""
        _best_effort(
            lambda: self._store_texpack_slot_ktx2_unchecked(
                parent_id,
                slot,
                quality,
                ktx2_bytes,
                generation,
            ),
            category='TexPackSlot',
            failure_prefix=f'Failed to store slot {slot} for {parent_id}',
            fallback=None,
        )

    def _prefetch_texpack_layout_unchecked(self, parent_id: int) -> None:
        xml_data = self._fetch_from_api(str(parent_id))
        if xml_data and xml_data.lstrip()[:1] == b'<':
            self._populate_texpack_subasset_lookup(parent_id, xml_data)
            log_buffer.log('Cache', f'Pre-fetched TexturePack layout for {parent_id}')
            return
        log_buffer.log('Cache', f'TexturePack {parent_id} did not return XML for pre-fetch')

    def prefetch_texpack_layout(self, parent_id: int) -> None:
        """Fetch and parse TexturePack XML to populate _texpack_vslot_channel.

        Called by ReplacementPrecheck.run at proxy startup for
        packs that have VS≥2 local overrides configured, ensuring the ORM
        channel mapping is ready before the first batch request arrives.
        No-op if the pack has already been fetched or attempted.
        """
        with self._lock:
            if parent_id in self._texpack_layout_fetched:
                return
        # Note: the fetched marker is only set after the request completes
        try:
            _best_effort(
                lambda: self._prefetch_texpack_layout_unchecked(parent_id),
                category='Cache',
                failure_prefix=f'TexturePack pre-fetch failed for {parent_id}',
                fallback=None,
            )
        finally:
            with self._lock:
                self._texpack_layout_fetched.add(parent_id)

    def _store_asset_async(
        self,
        request: _StoreAssetRequest,
        generation: int | None = None,
    ) -> None:
        def store() -> bool:
            stored, wrote = self._store_asset_with_status(
                generation,
                asset_id=request.asset_id,
                asset_type=request.asset_type,
                data=request.data,
                url=request.url,
                metadata=request.metadata,
            )
            if wrote:
                type_name = self.cache_manager.get_asset_type_name(request.asset_type)
                log_buffer.log(
                    'Cache',
                    f'Cached {type_name}: {request.asset_id} ({len(request.data)} bytes)',
                )
            return stored

        stored = _best_effort(
            store,
            category='Cache',
            failure_prefix=f'Cache store error for {request.asset_id}',
            fallback=False,
        )
        self._finish_saving(
            request.asset_id,
            stored=stored,
            generation=generation,
            upgrade=request.upgrade,
            asset_type=request.asset_type,
            expected_rank=request.expected_rank,
        )

    def _copy_cached_asset_unchecked(
        self, copy: _CopyRequest, source_type: int, generation: int | None
    ) -> bool:
        if not self._generation_is_current(generation):
            return False
        source_id, dest_id = str(copy.source_id), str(copy.dest_id)

        # Packs sharing a map each have a manifest of their own, which only the API tells
        if copy.asset_type == 63:
            return self._fetch_and_update_cache_unchecked(
                _FetchUpdateRequest(
                    asset_id=dest_id,
                    asset_type=copy.asset_type,
                    url=copy.url,
                    metadata={'url': copy.url.split('?', maxsplit=1)[0]},
                    original_content=None,
                    inner_content=None,
                ),
                generation,
            )

        # A pack's cached file is its manifest, not what the URL serves
        data = None if source_type == 63 else self.cache_manager.get_asset(source_id, source_type)
        if not data:
            return False
        stored, wrote = self._store_asset_with_status(
            generation,
            asset_id=dest_id,
            asset_type=copy.asset_type,
            data=data,
            url=copy.url,
            metadata={'replicated_from': source_id},
        )
        if wrote:
            type_name = self.cache_manager.get_asset_type_name(copy.asset_type)
            log_buffer.log('Cache', f'Replicated {type_name}: {dest_id} (from {source_id})')
        return stored

    def _copy_cached_asset(self, copy: _CopyRequest, generation: int | None = None) -> None:
        """Copy an already-cached asset to a new asset ID (cross-batch replication)."""
        with self._lock:
            if generation is not None and generation != self._work_generation:
                return

            # The source may still be downloading its conversion, or be a copy itself
            waiting = self._saving.get(str(copy.source_id))
            if waiting is not None:
                waiting.append(copy)
                return
            source = self.cache_logs.get(copy.source_id)
            source_type = copy.asset_type if source is None else source['assetTypeId']

        stored = _best_effort(
            lambda: self._copy_cached_asset_unchecked(copy, source_type, generation),
            category='Cache',
            failure_prefix=f'Replication error {copy.source_id}->{copy.dest_id}',
            fallback=False,
        )
        self._finish_saving(
            str(copy.dest_id),
            stored=stored,
            generation=generation,
            upgrade=copy.upgrade,
        )

    def _store_asset_with_status(
        self,
        generation: int | None,
        *,
        asset_id: str,
        asset_type: int,
        data: bytes,
        url: str = '',
        metadata: dict[str, object] | None = None,
    ) -> tuple[bool, bool]:
        """Store an asset while guarding streamed images against downgrades.

        Returns ``(stored, wrote)`` where ``stored`` is True when the asset is
        safely persisted (including when a higher-resolution copy already won)
        and ``wrote`` is True only when this call actually wrote ``data``.
        """
        new_rank = self._image_resolution_rank(data) if asset_type in _IMAGE_ASSET_TYPES else None
        upgraded_from: _ResolutionRank | None = None
        with self._store_lock:
            if not self._generation_is_current(generation):
                return False, False
            # Keep TexturePack raw fallbacks atomic with canonical slot 0 upgrades
            if asset_type == 63 and classify(data).is_texture:
                data = self._prefer_canonical_texpack_slot0(asset_id, data)
                if metadata is not None:
                    metadata['content_length'] = len(data)
            if new_rank is not None:
                existing_rank = self._existing_image_resolution_rank(asset_id, asset_type)
                if existing_rank is not None and new_rank <= existing_rank:
                    self._record_image_rank(generation, asset_id, asset_type, existing_rank)
                    return True, False
                upgraded_from = existing_rank

            stored = self.cache_manager.store_asset(
                asset_id, asset_type, data, url=url, metadata=metadata
            )
            if stored and new_rank is not None:
                self._record_image_rank(generation, asset_id, asset_type, new_rank)

        if stored and upgraded_from is not None and new_rank is not None:
            type_name = self.cache_manager.get_asset_type_name(asset_type)
            log_buffer.log(
                'Cache',
                f'Upgraded {type_name} {asset_id}: '
                f'{upgraded_from[2]}x{upgraded_from[3]} -> {new_rank[2]}x{new_rank[3]}',
            )
        return stored, stored

    def _store_asset_if_current(
        self,
        generation: int | None,
        *,
        asset_id: str,
        asset_type: int,
        data: bytes,
        url: str = '',
        metadata: dict[str, object] | None = None,
    ) -> bool:
        """Store an asset, unless the cache was reset since this work was queued."""
        stored, _wrote = self._store_asset_with_status(
            generation,
            asset_id=asset_id,
            asset_type=asset_type,
            data=data,
            url=url,
            metadata=metadata,
        )
        return stored

    def _store_raw_asset_if_current(
        self, generation: int | None, asset_id: str, asset_type: int, data: bytes
    ) -> bool:
        """Store a raw sidecar only while the background job is current."""
        with self._store_lock:
            if not self._generation_is_current(generation):
                return False
            if asset_type == 63:
                data = self._prefer_canonical_texpack_slot0(asset_id, data)
            self.cache_manager.store_raw_asset(asset_id, asset_type, data)
            return True

    # DEBUG: Direct /v1/asset/ response hook (non-batch blind spot)

    def process_direct_asset_response(
        self,
        path: str,
        status: int,
        location: str,
        body: bytes,
        content_type: str,
    ) -> None:
        """Called by the proxy for every non-batch assetdelivery.roblox.com response.

        This is the blind spot where TexturePack sub-asset IDs (e.g. the normal
        map referenced inside the TexturePack XML) flow through without being
        tracked by the scraper.

        In DEBUG mode we just log every observation so we can confirm the theory.
        We extract the asset ID from the path query string (``?id=<id>``) and log
        the full context so it's easy to correlate with the batch log.
        """
        if not self.enabled:
            return

        # Parse asset ID out of path like /v1/asset/?id=7547298681
        m = re.search(r'[?&]id=(\d+)', path)
        asset_id = m.group(1) if m else None

        # Identify the body magic so we know what kind of asset this is
        magic = body[:8].hex() if body else 'empty'
        body_snippet = body[:64].hex() if body else 'empty'

        # Is this a 302 redirect to the CDN, or direct bytes?
        is_redirect = (status in {301, 302, 303, 307, 308}) and bool(location)

        log_buffer.log(
            'DEBUG_DIRECT',
            f'[DIRECT ASSET] asset_id={asset_id!r} '
            f'status={status} is_redirect={is_redirect} '
            f'body_len={len(body)} magic={magic} '
            f'content_type={content_type!r}',
        )

        if is_redirect:
            # The CDN URL in Location: will be fetched next as a Roblox CDN
            # request, but it WON'T be in _url_to_asset so process_cdn_response
            # will silently drop it. Log only a non-sensitive CDN id.
            cdn_id = str(location).split('?', 1)[0].rsplit('/', 1)[-1]
            log_buffer.log(
                'DEBUG_DIRECT',
                f'[DIRECT ASSET REDIRECT] asset_id={asset_id!r} cdn_id={cdn_id!r}  '
                f'<-- this CDN URL will NOT be caught by process_cdn_response '
                f'because it was never registered via a batch response',
            )
        else:
            # Direct bytes (rare for images but possible). Log what we got.
            log_buffer.log(
                'DEBUG_DIRECT',
                f'[DIRECT ASSET BYTES] asset_id={asset_id!r} body_head={body_snippet}',
            )

    # GUI-callable interface (same as before - no change needed in GUI code)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        log_buffer.log('Cache', f'Cache scraper {"enabled" if enabled else "disabled"}')

    def clear_tracking(self) -> None:
        with self._lock:
            self.cache_logs.clear()
            self._url_to_asset.clear()
            self._image_ranks.clear()
        log_buffer.log('Cache', 'Cleared asset tracking log')

    # Helpers

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]:
        """Fetch an asset using the existing place-ID retry behavior."""
        return self._fetch_asset_with_place_id_retry(asset_id, extra_headers=extra_headers)

    def get_roblosecurity(self, *, wait: bool = False) -> str | None:
        """Return the Roblox security cookie through the existing auth helper."""
        return self._get_roblosecurity(wait=wait)

    def _get_roblosecurity(self, *, wait: bool = False) -> str | None:
        if wait:
            return roblox_auth.wait_for_roblosecurity()
        return roblox_auth.get_roblosecurity()
