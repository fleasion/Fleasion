"""Tie the routes a batch request queued to the CDN URLs its response names.

With durable routes on, a replaced entry's location is rewritten to a
synthetic URL that names the asset. Otherwise the route is keyed by the
original content-hash URL, which the next CDN request for it consumes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.proxy.assets.delivery import batch_response_locations
from fleasion.proxy.assets.texpack_slots import normalize_asset_id
from fleasion.utils import log_buffer
from fleasion.utils.formats.json_types import as_json_object

from . import entries, textures
from .routes import RouteAction
from .synthetic import DEFAULT_CDN_HOST, synthetic_cdn_path, trusted_cdn_host

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fleasion.proxy.assets.texpack_slots import AssetKey
    from fleasion.utils.formats.json_types import JsonArray, JsonObject

    from .routes import RouteTable
    from .stripper import TextureStripper
    from .textures import NormalOverrides, OrmOverrides


@dataclass(slots=True)
class BatchResponse:
    """One batch response whose routes are being committed.

    Every method runs with the route table's lock held.

    Parameters
    ----------
    stripper
        Supplies the route table and replacement collaborators.
    batch_id
        Prefix of the route keys the batch request queued.
    items
        The decoded response, modified in place.
    request_items
        The decoded outbound request, index-aligned with the response.
    slots
        TexturePack slot of each request entry, by index.
    """

    stripper: TextureStripper
    batch_id: str
    items: JsonArray
    request_items: JsonArray
    slots: Mapping[int, int]
    local: Mapping[AssetKey, str]
    cdn: Mapping[AssetKey, str]
    orm: OrmOverrides
    normal: NormalOverrides

    @property
    def _routes(self) -> RouteTable:
        return self.stripper.routes

    @property
    def _synthetic(self) -> bool:
        return self.stripper.synthetic_cdn_enabled

    def commit_locked(self) -> bool:
        """Commit every entry's route, returning whether the response must be re-sent."""
        rewritten = False
        for index, item in enumerate(self.items):
            if isinstance(item, dict):
                rewritten |= self._commit_entry(index, item)
        return rewritten

    #
    # Entries
    #

    def _request_ids(self, index: int, item: JsonObject) -> list[str]:
        """Route keys to try: the response's request ID, then the request at its index.

        Roblox may renumber request IDs after the request was rewritten, so
        the index-aligned outbound ID is the fallback.
        """
        keys: list[str] = []
        response_id = str(item.get('requestId', ''))
        if response_id:
            keys.append(f'{self.batch_id}_{response_id}')
        request = (
            as_json_object(self.request_items[index]) if index < len(self.request_items) else None
        )
        request_id = str(request.get('requestId', '')) if request is not None else ''
        if request_id:
            keys.append(f'{self.batch_id}_{request_id}')
        return keys

    def _commit_entry(self, index: int, item: JsonObject) -> bool:
        """Commit one entry's route, returning whether its error was replaced."""
        # V1 has one location; V2 supplies per-format locations
        base_urls = tuple(
            dict.fromkeys(url.split('?', 1)[0] for url in batch_response_locations(item))
        )
        pending_key = self._routes.pending_key_locked(self._request_ids(index, item))
        request = (
            as_json_object(self.request_items[index]) if index < len(self.request_items) else None
        ) or {}
        asset_id = normalize_asset_id(request.get('assetId'))
        map_index = self.slots.get(index)

        # A TexturePack slot rule can apply even when the request queued nothing
        if base_urls and not pending_key and asset_id is not None and map_index is not None:
            self._recover_slot_route(item, request, base_urls, asset_id, map_index)
            return False

        if not base_urls and pending_key and item.get('errors'):
            return self._route_unavailable(item, request, asset_id, pending_key)
        if not base_urls or not pending_key:
            return False

        # Filtered routes always need the original's bytes
        filtered = self._routes.filtered_pending.pop(pending_key, None)
        if filtered is not None:
            self._routes.filtered_cdn_routes.update(dict.fromkeys(base_urls, filtered))
            log_buffer.log('Replacer', f'Will filter replacement for {base_urls[0][:60]}...')
            return False

        # So does rig matching, which keeps the original URL
        kind, value = self._routes.pending.pop(pending_key)
        anim_pending = self._routes.anim_pending.pop(pending_key, None)
        if anim_pending is None and self._issue_synthetic(item, kind, value, request, map_index):
            return False
        for base_url in base_urls:
            self._routes.commit_locked(base_url, kind, value, anim_pending)
        return False

    def _recover_slot_route(
        self,
        item: JsonObject,
        request: JsonObject,
        base_urls: tuple[str, ...],
        asset_id: AssetKey,
        map_index: int,
    ) -> None:
        """Route a TexturePack slot from the rules, with request-side specificity."""
        # ORM channel rules composite into the ORM slot
        if map_index == 2 and self.orm:
            channels, normal_source = textures.channels_for_pack(asset_id, self.orm, self.normal)
            composite = (
                self.stripper.orm.build(asset_id, channels, normal_source=normal_source)
                if channels
                else None
            )
            if composite:
                self._serve_local(item, request, base_urls, composite, map_index)
                log_buffer.log(
                    'Local',
                    f'Will serve local for {base_urls[0][:60]}... '
                    f'(key=ORM[{", ".join(sorted(map(str, channels)))}], slot={map_index}, '
                    f'file={Path(composite).name})',
                )
                return

        # An exact asset rule beats a wildcard or type rule here too
        keys = [
            f'{asset_id}:{map_index}',
            asset_id,
            f'{textures.WILDCARD_PACK}:{map_index}',
            *entries.type_keys(request),
        ]
        local_key = next((k for k in keys if k in self.local), None)
        cdn_key = next((k for k in keys if k in self.cdn), None)
        if local_key is not None:
            local_path = textures.convert_texpack_local(self.local[local_key], map_index=map_index)
            self._serve_local(item, request, base_urls, local_path, map_index)
            log_buffer.log(
                'Local',
                f'Will serve local for {base_urls[0][:60]}... '
                f'(key={local_key}, slot={map_index}, file={Path(local_path).name})',
            )
        elif cdn_key is not None:
            target = self.cdn[cdn_key]
            if not self._issue_synthetic(item, RouteAction.CDN, target, request, map_index):
                self._routes.cdn_redirects.update(dict.fromkeys(base_urls, target))
            log_buffer.log(
                'CDN', f'Will redirect {base_urls[0][:60]}... (key={cdn_key}, slot={map_index})'
            )

    def _serve_local(
        self,
        item: JsonObject,
        request: JsonObject,
        base_urls: tuple[str, ...],
        local_path: str,
        map_index: int,
    ) -> None:
        if not self._issue_synthetic(item, RouteAction.LOCAL, local_path, request, map_index):
            self._routes.local_redirects.update(dict.fromkeys(base_urls, local_path))

    #
    # Synthetic locations
    #

    def _issue_synthetic(
        self,
        item: JsonObject,
        kind: RouteAction,
        target: str,
        request: JsonObject,
        map_index: int | None,
    ) -> bool:
        """Give one replacement representation its own CDN URL, if durable routes are on."""
        if not self._synthetic:
            return False
        locations = batch_response_locations(item)
        if len(locations) != 1 or kind not in {RouteAction.LOCAL, RouteAction.CDN}:
            return False
        host = trusted_cdn_host(locations[0])
        if host is None:
            return False

        # Exactly one location, as a singular field or a one-element list
        plural = item.get('locations')
        if isinstance(item.get('location'), str) and isinstance(plural, list):
            return False
        if isinstance(plural, list) and (len(plural) != 1 or not isinstance(plural[0], dict)):
            return False

        path = synthetic_cdn_path(
            normalize_asset_id(request.get('assetId')),
            map_index,
            entries.type_id(request),
            route=(kind, target),
            generation=self._routes.generation,
        )
        url = f'https://{host}{path}'
        if isinstance(plural, list) and isinstance(plural[0], dict):
            plural[0]['location'] = url
        else:
            item['location'] = url
        self._routes.remember_synthetic_locked(url, (kind, target))
        return True

    def _route_unavailable(
        self,
        item: JsonObject,
        request: JsonObject,
        asset_id: AssetKey | None,
        pending_key: str,
    ) -> bool:
        """Serve an explicit local/CDN replacement even if the original is unavailable.

        A moderated or private asset has no CDN location in its batch result.
        Generate a proxy-owned CDN URL, retaining the existing route's target,
        and never forward the source error.
        """
        pending = self._routes.pending.get(pending_key)
        if pending is None or pending[0] not in {RouteAction.LOCAL, RouteAction.CDN}:
            return False
        errors = item.get('errors')
        if not isinstance(errors, list) or not any(isinstance(error, dict) for error in errors):
            return False

        # Only a genuinely absent location, not malformed or partial representations
        if 'locations' in item and item['locations'] != []:
            return False
        if item.get('location') or batch_response_locations(item):
            return False

        type_id = entries.type_id(request)
        path = synthetic_cdn_path(
            asset_id, None, type_id, route=pending, generation=self._routes.generation
        )
        url = f'https://{DEFAULT_CDN_HOST}{path}'
        item.pop('errors', None)
        if 'locations' in item:
            item['locations'] = [{'location': url}]
        else:
            item['location'] = url
        if 'assetTypeId' not in item and type_id is not None:
            item['assetTypeId'] = type_id

        # Without the original, animation rig detection cannot run
        self._routes.pending.pop(pending_key)
        self._routes.anim_pending.pop(pending_key, None)
        self._routes.remember_synthetic_locked(url, pending)

        first_error = as_json_object(errors[0]) if errors else None
        reason = (
            f' ({first_error.get("code")}: {first_error.get("message")})'
            if first_error is not None
            else ''
        )
        log_buffer.log(
            'Replacer', f'Asset {asset_id} unavailable upstream{reason}; serving its replacement'
        )
        return True
