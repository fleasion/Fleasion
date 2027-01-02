"""Unbatched asset delivery: direct asset requests and the per-place prewarm stream."""

from __future__ import annotations

import json
from http import HTTPMethod
from typing import TYPE_CHECKING

from fleasion.proxy.addons.texture_stripper import REMOVED_ASSET_ERROR, RouteAction
from fleasion.proxy.assets.delivery import (
    direct_asset_id,
    is_asset_prewarm_path,
    is_direct_asset_path,
)
from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.message import with_target
from fleasion.proxy.http.responses import local_response
from fleasion.proxy.roblox_hosts import ASSET_DELIVERY_HOST
from fleasion.proxy.session.exchange import Verdict
from fleasion.utils import log_buffer

from .asset_batch import is_batch_request
from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.addons.texture_stripper import DirectAction
    from fleasion.proxy.session.exchange import Exchange, UpstreamResponse

_REMOVED_ASSET_BODY = json.dumps({'errors': [REMOVED_ASSET_ERROR]}, separators=(',', ':')).encode()


class DirectAssets(SessionFeature):
    """Applies replacement rules to asset requests that bypass the batch endpoints.

    Unbatched requests skip batch removal and URL routing, so both happen
    here. The prewarm stream hands out CDN links the client uses without any
    lookup, so links for assets with rules are held back from it and the cache
    scraper reads the rest.
    """

    # What the current exchange needs once its response arrives
    _route: DirectAction | None = None
    _route_generation = 0
    _id_rewritten = False
    _filters_prewarm = False
    _scrapes_prewarm = False

    async def prepare(self, exchange: Exchange) -> Verdict:
        self._route = None
        self._id_rewritten = False
        self._filters_prewarm = False
        self._scrapes_prewarm = False
        if self.host != ASSET_DELIVERY_HOST:
            return Verdict.FORWARD

        stripper = self.proxy.texture_stripper
        method = exchange.method.upper()
        path = exchange.path
        unbatched = not is_batch_request(exchange)
        if (
            unbatched
            and method in {HTTPMethod.GET, HTTPMethod.HEAD}
            and is_direct_asset_path(path)
            and not exchange.had_trailers
        ):
            action = stripper.direct_asset_action(path, exchange.replacements)

            # A removed asset is answered locally, as if Roblox had none
            if action is not None and action[0] is RouteAction.REMOVE:
                self.proxy.traffic_watch.note_asset_traffic()
                stripper.removal_log.log([direct_asset_id(path) or '?'], unbatched=True)
                body = b'' if method == HTTPMethod.HEAD else _REMOVED_ASSET_BODY
                return await self.context.answer(local_response(404, body))

            self._route = action
            if action is not None:
                # Remembered so a route reset while the response is in flight sticks
                self._route_generation = stripper.route_generation()
            self._rewrite_asset_id(exchange)

        is_prewarm = unbatched and method == HTTPMethod.POST and is_asset_prewarm_path(path)
        self._filters_prewarm = is_prewarm and (
            any(exchange.replacements) or stripper.has_filtered_replacements()
        )
        self._scrapes_prewarm = is_prewarm and self.proxy.cache_scraper.enabled

        # Batches are traced here too, before they are rewritten
        self.proxy.traffic_watch.note_asset_traffic()
        self.proxy.asset_trace.request(
            self.host, exchange.method, path, exchange.replacements, rewritten=self._id_rewritten
        )
        return Verdict.FORWARD

    def _rewrite_asset_id(self, exchange: Exchange) -> None:
        """Ask Roblox for the replacement asset when an ID-to-ID rule matches."""
        path = exchange.path
        updated = self.proxy.texture_stripper.rewrite_direct_asset_id(path, exchange.replacements)
        if updated == path or len(exchange.first_line.split(b' ', 2)) != 3:
            return
        exchange.upstream_first_line = with_target(exchange.first_line, updated)
        self._id_rewritten = True
        log_buffer.log(
            'Replacer',
            f'Replaced {direct_asset_id(path) or ""} -> {direct_asset_id(updated) or ""} (unbatched)',
        )

    def needs_full_body(self, exchange: Exchange) -> bool:
        del exchange
        return (
            self._id_rewritten
            or self._route is not None
            or self._filters_prewarm
            or self._scrapes_prewarm
        )

    async def rewrite_response(self, exchange: Exchange) -> None:
        if self.host != ASSET_DELIVERY_HOST or is_batch_request(exchange):
            return
        response = exchange.require_response()
        complete = not response.body.has_trailers

        if (self._filters_prewarm or self._scrapes_prewarm) and response.is_success and complete:
            self._handle_prewarm(exchange, response)
            return

        self._feed_cache_scraper(exchange, response)

        # Point the endpoint's CDN location at the replacement
        if self._route is not None and 200 <= response.status < 400 and complete:
            self._reroute(exchange, response, self._route)

    def _handle_prewarm(self, exchange: Exchange, response: UpstreamResponse) -> None:
        """Hold back assets with rules, then let the scraper read what the client gets."""
        body = decompress_body(response.payload, response.headers)
        if self._filters_prewarm:
            filtered = self.proxy.texture_stripper.filter_prewarm(body, exchange.replacements)
            if filtered is not None:
                response.replace_payload(filtered)
                body = filtered
        if self._scrapes_prewarm:
            self.proxy.cache_scraper.process_prewarm_response(body)

    def _feed_cache_scraper(self, exchange: Exchange, response: UpstreamResponse) -> None:
        """Hand unbatched responses to the scraper as a fallback; batches carry nearly all."""
        scraper = self.proxy.cache_scraper
        if not scraper.enabled:
            return
        body = decompress_body(response.payload, response.headers)
        if not body:
            return
        scraper.process_direct_asset_response(
            exchange.path,
            response.status,
            response.headers.get(b'location', b'').decode('ascii', errors='replace'),
            body,
            response.headers.get(b'content-type', b'').decode('ascii', errors='replace'),
        )

    def _reroute(self, exchange: Exchange, response: UpstreamResponse, route: DirectAction) -> None:
        location = (
            response.headers.get(b'location', b'').decode('ascii', errors='replace')
            if 300 <= response.status < 400
            else ''
        )
        body = decompress_body(response.payload, response.headers)
        new_location, new_body = self.proxy.texture_stripper.rewrite_direct_asset_response(
            exchange.path, route, location, body, self._route_generation
        )
        if new_location is not None:
            response.headers = {**response.headers, b'location': new_location.encode()}
            response.replace_payload(body)
        elif new_body is not None:
            response.replace_payload(new_body)
