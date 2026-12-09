"""The proxy's entry point for asset replacement rules.

Sessions call in at three points: when a batch request is forwarded, when
its response arrives, and when Roblox downloads a CDN URL. The stripper
coordinates the route table, the rule preparation and the conversions those
steps need. It runs on several session threads at once.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Literal, cast
from urllib.parse import parse_qsl, urlparse

from fleasion.config.manager import (
    ANIMATION_TYPE_KEYS,
    ASSET_TYPE_KEYS,
    TEXTUREPACK_TYPE_KEY,
    VIRTUAL_ANIMATION_KEYS,
)
from fleasion.config.types import ReplacementMode
from fleasion.proxy.addons.profile_picture_spoofer import lookup_local_image
from fleasion.proxy.asset_delivery import (
    batch_response_locations,
    direct_asset_id,
    is_direct_asset_path,
)
from fleasion.proxy.asset_prewarm import filter_prewarm_stream
from fleasion.proxy.texpack_slots import request_slot_map
from fleasion.utils import fast_json, format_count, log_buffer
from fleasion.utils.asset_types import ASSET_TYPE_IDS_BY_NAME
from fleasion.utils.json_types import as_json_object
from fleasion.utils.replacement_filters import choose_route
lazy from fleasion.utils.rig import Rig

from . import meshes, textures
from .animations import AnimationRigs
from .batch_request import BatchRequest
from .batch_response import BatchResponse
from .boundary import BEST_EFFORT_ERRORS
from .precheck import ReplacementPrecheck
from .removals import RemovalLog, removed_response_items
from .router import EntryRouter
from .routes import RouteAction, RouteTable, as_cdn_match
from .rules import BatchRules
from .synthetic import (
    DEFAULT_CDN_HOST,
    is_synthetic_cdn_request,
    parse_synthetic_cdn_path,
    synthetic_cdn_path,
    trusted_cdn_host,
)

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager
    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.asset_prewarm import PrewarmAsset
    from fleasion.proxy.texpack_slots import AssetKey
    from fleasion.utils.json_types import JsonArray, JsonObject
    from fleasion.utils.replacement_filters import FilteredRoute

    from .routes import CdnMatch, FilteredRoutes, PendingValue
    from .scraper import CacheManagerLike, CacheScraperLike

type DirectAction = tuple[Literal[RouteAction.REMOVE, RouteAction.LOCAL, RouteAction.CDN], str]

_DIRECT_ASSET_FALLBACK_URL = 'https://assetdelivery.roblox.com/v1/asset?id={asset_id}'


def _env_flag(name: str) -> bool | None:
    """Read an explicit on/off environment switch, or None when it is unset."""
    value = os.environ.get(name, '').strip().lower()
    if value in {'1', 'true', 'yes', 'on'}:
        return True
    if value in {'0', 'false', 'no', 'off'}:
        return False
    return None


def _decode_list(body: bytes) -> JsonArray | None:
    try:
        decoded = fast_json.loads(body) if body else None
    except TypeError, ValueError:
        return None
    return decoded if isinstance(decoded, list) else None


class TextureStripper:
    """Applies replacement rules to asset batches and serves their CDN routes."""

    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager
        self._cache_scraper: CacheScraperLike | None = None

        # Routes, and what fills them
        self.routes = RouteTable()
        self.router = EntryRouter(self.routes)
        self.removal_log = RemovalLog()

        # Replacement assets and their conversions
        self.animations = AnimationRigs()
        self.precheck = ReplacementPrecheck(self._replacement_maps, self._scraper)
        self.orm = textures.OrmCompositor(self.precheck.local_copy, self._cache_manager)

        # Routes are dropped once the configuration's generation moves on
        self._seen_generation = self._replacements_generation()

        # An explicit FLEASION_ASSET_SYNTHETIC_CDN always wins over the client default
        self._synthetic_cdn_override = _env_flag('FLEASION_ASSET_SYNTHETIC_CDN')
        self._synthetic_cdn_enabled = bool(self._synthetic_cdn_override)

    #
    # Wiring
    #

    def set_cache_scraper(self, scraper: CacheScraperLike) -> None:
        """Wire in the CacheScraper for place-ID lookups on replacement assets."""
        self._cache_scraper = scraper

    def _scraper(self) -> CacheScraperLike | None:
        return self._cache_scraper

    def _cache_manager(self) -> CacheManagerLike | None:
        scraper = self._cache_scraper
        return scraper.cache_manager if scraper is not None else None

    def set_synthetic_cdn_default(self, enabled: bool) -> None:
        """Choose durable per-asset CDN routes unless the environment decided already.

        Legacy routes are keyed by the original content-hash URL and consumed by
        the first GET. Roblox's redirect cache re-requests that URL without a new
        batch after a server hop, a retry, or a ranged audio read, which then
        receives the original asset.
        """
        if self._synthetic_cdn_override is None:
            self._synthetic_cdn_enabled = enabled

    @property
    def synthetic_cdn_enabled(self) -> bool:
        """Whether replaced batch entries receive durable per-asset CDN locations."""
        return self._synthetic_cdn_enabled

    #
    # Configuration
    #

    def _replacement_maps(self) -> ReplacementMaps:
        return self.config_manager.get_all_replacements()

    def _replacements_generation(self) -> int | None:
        # Test doubles and older configs may not count generations
        generation: object = getattr(self.config_manager, 'replacements_generation', None)
        return generation if isinstance(generation, int) else None

    def _filtered_replacements(self) -> dict[AssetKey, FilteredRoutes]:
        getter: object = getattr(self.config_manager, 'get_filtered_replacements', None)
        if not callable(getter):
            return {}
        return cast('dict[AssetKey, FilteredRoutes]', getter())

    def _sync_replacements_generation(self) -> None:
        """Drop every route once the replacement configuration changed."""
        generation = self._replacements_generation()
        if generation is None or generation == self._seen_generation:
            return
        self.reset_routes('replacement configuration changed')
        self._seen_generation = generation

    def reset_routes(self, reason: str = '') -> dict[str, int]:
        """Discard every request-derived route without deleting reusable assets."""
        self.removal_log.reset()
        return self.routes.reset(reason)

    def has_filtered_replacements(self) -> bool:
        """Return whether enabled configs contain a replacement needing CDN bytes."""
        return bool(self._filtered_replacements())

    #
    # Replacement assets
    #

    def precheck_replacements(self) -> None:
        """Check replacement targets and predownload private ones, on a background thread."""
        self.precheck.run()

    def precheck_anim_rigs(self) -> None:
        """Create rig-converted copies of every animation replacement ahead of use."""
        self.animations.preconvert(self.precheck.animation_paths())

    def detect_repl_rig(self, local_path: str) -> Rig:
        return self.animations.detect_replacement_rig(local_path)

    def get_or_create_converted(
        self, local_path: str, target_rig: Rig, data: bytes | None = None
    ) -> str | None:
        return self.animations.converted(local_path, target_rig, data)

    def get_or_create_converted_curve(
        self, local_path: str, target_rig: Rig, data: bytes | None = None
    ) -> str | None:
        return self.animations.converted_curve(local_path, target_rig, data)

    def request_slot_map(
        self, items: JsonArray, slot_target_ids: set[int] | None = None
    ) -> dict[int, int]:
        """TexturePack slot of each batch request entry, by index."""
        return request_slot_map(items, ASSET_TYPE_IDS_BY_NAME, slot_target_ids)

    def route_slot_replacement(
        self,
        request_key: str,
        asset_id: AssetKey,
        replacement_id: int,
        *,
        source_key: AssetKey,
        map_index: int | None,
        is_solidmodel: bool,
    ) -> bool:
        """Serve a TexturePack slot an image asset, converted from a local copy."""
        if self._cache_scraper is None:
            return False
        local = self.precheck.local_copy(replacement_id)
        if local is None:
            return False
        self.router.route_local(
            request_key,
            asset_id,
            local,
            is_solidmodel=is_solidmodel,
            is_texpack=True,
            source_key=source_key,
            map_index=map_index,
        )
        return True

    #
    # Batch requests
    #

    def process_batch_request(
        self,
        body: bytes,
        req_headers: dict[bytes, bytes],
        replacements_tuple: ReplacementMaps,
        batch_id: str = '',
    ) -> tuple[bytes, bytes]:
        """Modify batch JSON: removals, ID replacements, CDN/local routing.

        Returns ``(modified_body, scraper_body)`` where *scraper_body* has
        the original asset IDs restored (index-aligned with the upstream
        response) so the cache scraper stores content under original IDs.
        """
        del req_headers
        items = _decode_list(body)
        if items is None:
            return body, body
        self._sync_replacements_generation()
        self.routes.register_batch(batch_id)

        # The caller's maps may predate a UI config toggle; read them again
        # now that the generation is synchronized
        if self._replacements_generation() is not None:
            replacements_tuple = self.config_manager.get_all_replacements()
        rules = self._batch_rules(replacements_tuple)
        result = BatchRequest(self, batch_id, items, rules).rewrite()
        if result is None:
            return body, body
        rewritten, scraper_items = result
        encoded = fast_json.dumps(rewritten)
        return encoded, encoded if scraper_items is rewritten else fast_json.dumps(scraper_items)

    def _batch_rules(self, maps: ReplacementMaps) -> BatchRules:
        """Adjust the configured maps for one batch, starting a precheck for new targets."""
        rules = BatchRules.from_maps(maps, self._filtered_replacements())
        if self.precheck.predownloaded:
            rules.use_predownloaded(self.precheck)
        scraper = self._cache_scraper
        if scraper is not None and scraper.texpack_subasset_lookup:
            rules.resolve_subassets(scraper.texpack_subasset_lookup)

        # Newly added targets are checked in the background, so the next batch
        # can serve them locally
        if (
            rules.replacements
            and scraper is not None
            and self.precheck.needs_check(int(value) for value in rules.replacements.values())
        ):
            Thread(target=self.precheck.run, name='ReplacementPrecheck', daemon=True).start()
        rules.blank_removed_slots(textures.blank_ktx2_path)
        return rules

    #
    # Batch responses
    #

    def discard_batch(self, batch_id: str) -> None:
        """Discard unresolved routes when a batch completes or fails.

        A failed or partially populated upstream response cannot provide the
        missing CDN URLs. Keeping its pending IDs would unnecessarily delay
        every unrelated CDN request waiting for mappings that can never arrive.
        """
        if batch_id:
            self.routes.discard_batch(batch_id)

    def mark_v3_batch(self, batch_id: str) -> None:
        """Answer this batch's removed entries in the V3 per-asset schema."""
        self.routes.mark_v3(batch_id)

    def take_removed_response_items(self, batch_id: str) -> list[JsonObject]:
        """Return permanent error entries for the requests a batch's removals dropped."""
        removed, is_v3 = self.routes.take_removed(batch_id)
        return removed_response_items(removed, v3=is_v3)

    def log_removals(self, asset_ids: list[AssetKey], *, unbatched: bool = False) -> None:
        """Log removed assets by ID once, then summarize repeats instead of every batch."""
        self.removal_log.log(asset_ids, unbatched=unbatched)

    def process_batch_response(
        self,
        req_body: bytes,
        resp_body: bytes,
        req_headers: dict[bytes, bytes],
        batch_id: str = '',
    ) -> bytes | None:
        """Commit replacement routes and answer requests dropped by removal rules.

        Returns the rewritten response body, or ``None`` when it is unchanged.
        """
        del req_headers
        removed_items = self.take_removed_response_items(batch_id) if batch_id else []
        rewritten = self._commit_batch_routes(req_body, resp_body, batch_id)
        if not removed_items:
            return rewritten
        items = _decode_list(rewritten if rewritten is not None else resp_body)
        if items is None:
            return rewritten
        answered = {str(item.get('requestId')) for item in items if isinstance(item, dict)}
        items.extend(item for item in removed_items if str(item['requestId']) not in answered)
        return fast_json.dumps(items)

    def _commit_batch_routes(
        self, req_body: bytes, resp_body: bytes, batch_id: str
    ) -> bytes | None:
        """Commit CDN URL routes from a batch response, returning a rewritten body."""
        items = _decode_list(resp_body)
        if items is None:
            return None
        request_items = _decode_list(req_body) or []

        # Rules are read again, since the request was rewritten from a snapshot
        self._sync_replacements_generation()
        replacements, _, cdn, local = self.config_manager.get_all_replacements()
        orm, normal = textures.channel_overrides(replacements, cdn, local)
        slot_targets = {
            int(key.split(':', 1)[0])
            for key in (*cdn, *local)
            if isinstance(key, str) and ':' in key and key.split(':', 1)[0].isdigit()
        }
        slots = self.request_slot_map(request_items, slot_targets)
        response = BatchResponse(
            self, batch_id, items, request_items, slots, local, cdn, orm, normal
        )

        with self.routes.lock:
            locations_before = self._response_locations(items)
            if not self.routes.commit_batch_locked(batch_id):
                return None
            rewritten = response.commit_locked()
            if self._synthetic_cdn_enabled:
                self.routes.trim_sticky_locked()
            if not rewritten and locations_before == self._response_locations(items):
                return None
        encoded = fast_json.dumps(items)
        return encoded if encoded != resp_body else None

    def _response_locations(self, items: JsonArray) -> tuple[tuple[str, ...], ...]:
        if not self._synthetic_cdn_enabled:
            return ()
        return tuple(
            tuple(batch_response_locations(item)) for item in items if isinstance(item, dict)
        )

    #
    # CDN requests
    #

    def has_pending(self) -> bool:
        """Return True if any batch req_ids are awaiting CDN URL mapping.

        Used by the server to decide whether to wait briefly for the batch
        response coroutine to register a CDN URL before giving up.
        """
        self._sync_replacements_generation()
        return self.routes.has_pending()

    def has_cdn_route(self, host: str, path: str) -> bool:
        """Check whether a CDN route requires feature processing without consuming it.

        The HTTP/2 streaming path must not consume one-shot routes just to
        determine whether the request can be forwarded unmodified.
        """
        self._sync_replacements_generation()
        if is_synthetic_cdn_request(host, path):
            return True
        return self.routes.has_route(f'https://{host}{path}'.split('?', 1)[0])

    def check_cdn_request(self, host: str, path: str) -> CdnMatch | None:
        """Return the route action and its value for a CDN request, or ``None``.

        ``RouteAction.ANIM_RIG`` means: let the upstream CDN request proceed normally so the
        session can read the original response bytes, detect the rig, then
        serve the rig-matched local replacement file instead.
        """
        self._sync_replacements_generation()
        base_url = f'https://{host}{path}'.split('?')[0]
        if not is_synthetic_cdn_request(host, path):
            match = self.routes.take(base_url, sticky=self._synthetic_cdn_enabled)
            if match is not None:
                self._log_cdn_match(base_url, match)
            return match

        entry = self.routes.synthetic_route(base_url)
        if entry is not None:
            return as_cdn_match(entry)

        # Profile Picture spoofer images live in their own registry so a
        # replacement-config change (which clears the routes above) can't
        # break a thumbnail Roblox already received
        pfp_file = lookup_local_image(host, path)
        if pfp_file is not None:
            return RouteAction.LOCAL, pfp_file
        resolved = self._resolve_stale_synthetic(host, path)
        return as_cdn_match(resolved) if resolved is not None else None

    @staticmethod
    def _log_cdn_match(base_url: str, match: CdnMatch) -> None:
        match match:
            case (RouteAction.ANIM_RIG, (path, _rig)):
                action, target = 'anim_rig', Path(path)
            case (RouteAction.LOCAL | RouteAction.SOLID | RouteAction.SOLID_V3 as action, path):
                target = Path(path)
            case _:
                return
        try:
            exists = target.exists()
            size = target.stat().st_size if exists else 0
        except OSError as exc:
            log_buffer.log('CDN', f'CDN short-circuit log failed for {base_url[:80]}: {exc}')
            return
        category = 'TexPackTrace' if target.suffix.lower() in {'.ktx', '.ktx2'} else 'CDN'
        log_buffer.log(
            category,
            f'CDN short-circuit match: action={action} url={base_url[:120]} '
            f'target={textures.file_label(str(target))} exists={exists} bytes={size}',
        )

    def _resolve_stale_synthetic(self, host: str, path: str) -> PendingValue | None:
        """Rebuild a synthetic route that outlived its table entry from current rules.

        Roblox keeps batch locations in a persistent redirect cache, so it can
        request a synthetic URL after a config change or proxy restart cleared
        it. A whole asset falls back to the direct endpoint, which applies the
        current rules or serves the original. A TexturePack slot has no such
        endpoint, so it is rebuilt only while a rule still covers it.
        """
        parsed = parse_synthetic_cdn_path(path)
        if parsed is None:
            return None
        asset_id, map_index, type_id = parsed
        maps = self.config_manager.get_all_replacements()
        resolved = (
            self._resolve_stale_asset(asset_id, type_id, maps)
            if map_index is None
            else self._resolve_stale_slot(asset_id, map_index, type_id, maps)
        )
        if resolved is None:
            return None
        self.routes.remember_synthetic(f'https://{host}{path}'.split('?', 1)[0], resolved)
        slot = '' if map_index is None else f' slot {map_index}'
        log_buffer.log(
            'Replacer',
            f'Re-resolved expired replacement route for {asset_id}{slot} ({resolved[0]})',
        )
        return resolved

    def _resolve_stale_asset(
        self, asset_id: int, type_id: int | None, maps: ReplacementMaps
    ) -> PendingValue:
        replacements, _, cdn_replacements, local_replacements = maps
        for key in (asset_id, *(() if type_id is None else (type_id,))):
            if key in local_replacements:
                return RouteAction.LOCAL, local_replacements[key]
            if key in cdn_replacements:
                return RouteAction.CDN, cdn_replacements[key]
            if key in replacements:
                local = self.precheck.local_replacement(replacements[key])
                if local is not None:
                    return RouteAction.LOCAL, local
                break
        return RouteAction.CDN, _DIRECT_ASSET_FALLBACK_URL.format(asset_id=asset_id)

    def _resolve_stale_slot(
        self, asset_id: int, map_index: int, type_id: int | None, maps: ReplacementMaps
    ) -> PendingValue | None:
        """Rebuild a TexturePack slot route the way batch responses choose it."""
        replacements, _, cdn_replacements, local_replacements = maps

        # The ORM slot serves a composite when its channels are overridden
        if map_index == 2:
            orm, normal = textures.channel_overrides(
                replacements, cdn_replacements, local_replacements
            )
            channels, normal_source = textures.channels_for_pack(asset_id, orm, normal)
            composite = (
                self.orm.build(asset_id, channels, normal_source=normal_source)
                if channels
                else None
            )
            if composite:
                return RouteAction.LOCAL, composite

        # Same specificity as batch responses: exact slot, asset, wildcard slot, type
        keys: list[AssetKey] = [
            f'{asset_id}:{map_index}',
            asset_id,
            f'{textures.WILDCARD_PACK}:{map_index}',
            *(() if type_id is None else (type_id,)),
        ]
        local_key = next((k for k in keys if k in local_replacements), None)
        if local_key is not None:
            return RouteAction.LOCAL, textures.convert_texpack_local(
                local_replacements[local_key], map_index=map_index
            )
        cdn_key = next((k for k in keys if k in cdn_replacements), None)
        if cdn_key is not None:
            return RouteAction.CDN, cdn_replacements[cdn_key]
        return None

    @staticmethod
    def choose_filtered_route(
        routes: tuple[FilteredRoute, ...], original: bytes, url: str
    ) -> FilteredRoute | None:
        """Pick the route for a downloaded original; ``None`` keeps the original."""
        route = choose_route(routes, original)
        if route is None:
            outcome = 'no filter matched, kept original'
        elif route.mode is ReplacementMode.LOCAL:
            outcome = f'serving {Path(route.value).name}'
        else:
            outcome = f'redirecting to {route.value[:60]}'
        log_buffer.log(
            'Replacer', f'Filtered replacement for {url[:60]}... ({len(original)} bytes): {outcome}'
        )
        return route

    def process_solidmodel_response(
        self,
        resp_body: bytes,
        obj_path_str: str,
        cdn_url: str = '',
        prefer_v3: bool = False,
    ) -> bytes:
        """Inject a replacement OBJ into a SolidModel CDN response."""
        self.routes.take_solid_injection(cdn_url, obj_path_str)
        try:
            modified = meshes.inject_obj_into_solidmodel(
                resp_body, Path(obj_path_str), prefer_v3=prefer_v3
            )
        except BEST_EFFORT_ERRORS as exc:
            log_buffer.log('SolidModel', f'Injection failed: {exc}')
            return resp_body
        log_buffer.log('SolidModel', f'Injected OBJ ({len(modified)} bytes)')
        return modified

    #
    # Unbatched asset requests
    #

    def direct_asset_action(
        self, path: str, replacements_tuple: ReplacementMaps
    ) -> DirectAction | None:
        """Decide how an unbatched asset request is affected by removal and URL rules.

        ID-to-ID swaps are handled by :meth:`rewrite_direct_asset_id`. Specificity
        matches batches: any replacement for the ID beats its removal, and a local
        file beats a CDN URL.
        """
        raw_id = direct_asset_id(path) if is_direct_asset_path(path) else None
        if raw_id is None:
            return None
        asset_id = int(raw_id)
        replacements, removals, cdn_replacements, local_replacements = replacements_tuple
        if asset_id in local_replacements:
            return RouteAction.LOCAL, local_replacements[asset_id]
        if asset_id in cdn_replacements:
            return RouteAction.CDN, cdn_replacements[asset_id]
        if asset_id in replacements:
            local = self.precheck.local_replacement(replacements[asset_id])
            return (RouteAction.LOCAL, local) if local is not None else None
        if asset_id in removals:
            return RouteAction.REMOVE, ''
        return None

    def rewrite_direct_asset_id(self, path: str, replacements_tuple: ReplacementMaps) -> str:
        """Apply exact ID swaps to unbatched asset-delivery requests."""
        if not is_direct_asset_path(path) or direct_asset_id(path) is None:
            return path
        parsed = urlparse(path)

        # The ID is either a path segment or exactly one ``id`` query value
        id_path = re.fullmatch(r'/v[12]/assetId/([0-9]+)/?', parsed.path)
        if id_path is not None:
            original_id = int(id_path.group(1))
            start, end = id_path.span(1)
        else:
            matches = list(re.finditer(r'([?&])id=([0-9]+)(?=&|$)', path))
            if len(matches) != 1:
                return path
            match = matches[0]
            ids = [
                value
                for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                if key == 'id'
            ]
            if ids != [match.group(2)]:
                return path
            original_id = int(match.group(2))
            start, end = match.span(2)

        replacements, removals, cdn_replacements, local_replacements = replacements_tuple
        if (
            original_id in removals
            or original_id in local_replacements
            or original_id in cdn_replacements
        ):
            return path
        replacement_id = replacements.get(original_id)

        # Private predownloaded targets cannot be resolved through the public direct endpoint
        if (
            replacement_id is None
            or replacement_id in {0, 1, original_id}
            or replacement_id in self.precheck.predownloaded
        ):
            return path
        return f'{path[:start]}{replacement_id}{path[end:]}'

    def issue_direct_route(
        self, asset_id: object, kind: RouteAction, target: str, original_location: str = ''
    ) -> str:
        """Register a durable synthetic CDN URL for an unbatched replacement."""
        host = trusted_cdn_host(original_location) or DEFAULT_CDN_HOST
        path = synthetic_cdn_path(asset_id, route=(kind, target), generation=self.routes.generation)
        url = f'https://{host}{path}'
        self.routes.remember_synthetic(url, (kind, target))
        return url

    def rewrite_direct_asset_response(
        self,
        path: str,
        action: DirectAction,
        location: str,
        body: bytes,
    ) -> tuple[str | None, bytes | None]:
        """Point a direct endpoint's CDN location at the replacement.

        ``/v1/asset`` answers with a ``302`` Location; the ``assetId`` and V2
        endpoints answer with JSON ``location``/``locations``. Only the URL is
        changed so every other field the client relies on is preserved.

        Returns
        -------
        tuple[str | None, bytes | None]
            The new Location header and the new JSON body; ``None`` where unchanged.
        """
        kind, target = action
        asset_id = direct_asset_id(path)
        if location:
            url = self.issue_direct_route(asset_id, kind, target, location)
            log_buffer.log('Replacer', f'Will serve {kind} replacement for {asset_id} (unbatched)')
            return url, None

        try:
            decoded = fast_json.loads(body) if body else None
        except TypeError, ValueError:
            return None, None
        item = as_json_object(decoded)
        locations = batch_response_locations(item) if item is not None else ()
        if item is None or not locations:
            return None, None

        url = self.issue_direct_route(asset_id, kind, target, locations[0])
        plural = item.get('locations')
        if isinstance(plural, list):
            for entry in plural:
                entry_object = as_json_object(entry)
                if entry_object is not None and isinstance(entry_object.get('location'), str):
                    entry_object['location'] = url
        if isinstance(item.get('location'), str):
            item['location'] = url
        log_buffer.log('Replacer', f'Will serve {kind} replacement for {asset_id} (unbatched)')
        return None, fast_json.dumps(item)

    #
    # Asset prewarm
    #

    def filter_prewarm(self, body: bytes, maps: ReplacementMaps) -> bytes | None:
        """Hold back prewarm events for assets that have rules.

        The client downloads prewarmed files without a batch lookup. Without
        their events it looks those assets up in batches, where every rule
        applies. Returns the filtered stream, or ``None`` to keep ``body``.
        """
        asset_ids: set[int] = set()
        type_ids: set[int] = set()
        for key in (*maps[0], *maps[1], *maps[2], *maps[3], *self._filtered_replacements()):
            _add_prewarm_rule_key(key, asset_ids, type_ids)

        def has_rule(asset: PrewarmAsset) -> bool:
            requested_type = (
                ASSET_TYPE_IDS_BY_NAME.get(asset.requested_type.lower())
                if asset.requested_type
                else None
            )
            return (
                asset.asset_id in asset_ids
                or asset.type_id in type_ids
                or requested_type in type_ids
            )

        result = filter_prewarm_stream(body, has_rule)
        if result is None:
            return None
        place = f'place {result.place_id}' if result.place_id is not None else 'an unknown place'
        log_buffer.log(
            'Replacer',
            f'Prewarm for {place}: held back {len(result.held_back)} of '
            f'{format_count(result.asset_count, "asset")} that have rules, '
            'so the client looks them up in batches',
        )
        return result.body if result.held_back else None


def _add_prewarm_rule_key(key: AssetKey, asset_ids: set[int], type_ids: set[int]) -> None:
    """Record which assets or asset types one rule key covers."""
    if isinstance(key, int):
        # Small numbers name asset types, as in the config parser
        (type_ids if key in ASSET_TYPE_KEYS else asset_ids).add(key)
        return
    prefix, separator, suffix = key.partition(':')
    if separator and suffix.isdigit():
        if prefix.isdigit():
            asset_ids.add(int(prefix))
        elif prefix == textures.WILDCARD_PACK:
            type_ids.add(TEXTUREPACK_TYPE_KEY)
    elif key in VIRTUAL_ANIMATION_KEYS:
        type_ids.update(ANIMATION_TYPE_KEYS)
    elif (type_id := ASSET_TYPE_IDS_BY_NAME.get(key.lower())) is not None:
        type_ids.add(type_id)
