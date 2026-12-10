"""CDN downloads: serve replacements before Roblox is asked, or rewrite what it sends."""

from __future__ import annotations

import asyncio
import contextlib
from http import HTTPMethod
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.config.types import ReplacementMode
from fleasion.proxy.addons.profile_picture_spoofer import PFP_MAX_IMAGE_BYTES, is_pfp_route
from fleasion.proxy.addons.texture_stripper import ANY_RIG, RouteAction, is_synthetic_cdn_request
from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.local_file import read_local_bytes, serve_local_file
from fleasion.proxy.http.message import parse_status_code
from fleasion.proxy.http.responses import local_response, redirect_response
from fleasion.proxy.roblox_hosts import CDN_HOSTS
from fleasion.proxy.roblox_metadata import strip_roblox_metadata
from fleasion.proxy.session.exchange import Verdict
from fleasion.utils import log_buffer
from fleasion.utils.rig import Rig
lazy from fleasion.utils import anim_converter

from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.addons.texture_stripper import CdnMatch, RequiredRig
    from fleasion.proxy.session.exchange import Exchange, UpstreamResponse

# A batch still in flight may be about to publish the route for a CDN request
_BATCH_WAIT_SECONDS = 0.6

_TRACED_METHODS = frozenset({b'HEAD', b'POST', b'OPTIONS', b'PUT', b'DELETE', b'PATCH'})


class CdnReplacements(SessionFeature):
    """Answers CDN requests that have a local file or CDN replacement.

    Routes are published by asset batches. Solid models, filtered routes and
    rig-matched animations need the original file first, so those requests
    still go to Roblox and the response is rewritten.
    """

    _route: CdnMatch | None = None

    #
    # Requests
    #

    async def prepare(self, exchange: Exchange) -> Verdict:
        self._route = None
        if self.host not in CDN_HOSTS:
            return Verdict.FORWARD
        self.proxy.traffic_watch.note_asset_traffic()
        self.proxy.asset_trace.request(
            self.host, exchange.method, exchange.path, exchange.replacements, rewritten=False
        )

        # Metadata probes must not consume a replacement intended for a GET
        managed = is_synthetic_cdn_request(self.host, exchange.path)
        is_head = exchange.first_line.startswith(b'HEAD ')
        if not exchange.first_line.startswith(b'GET ') and not (managed and is_head):
            return await self._pass_probe(exchange, managed=managed)

        route = self.proxy.texture_stripper.check_cdn_request(self.host, exchange.path)
        if route is None and not managed:
            route = await self._wait_for_batch_route(exchange.path)
        self._trace(exchange, route[0] if route is not None else None)

        # A stale synthetic URL must never reach Roblox's real CDN
        if route is None:
            return await self.context.answer(local_response(410)) if managed else Verdict.FORWARD
        return await self._apply_request_route(exchange, route, managed=managed)

    def _trace(self, exchange: Exchange, action: str | None, method: str = HTTPMethod.GET) -> None:
        headers = exchange.headers
        self.proxy.asset_trace.cdn(
            self.host,
            exchange.path,
            action,
            method=method,
            has_range=b'range' in headers,
            conditional=b'if-none-match' in headers or b'if-modified-since' in headers,
        )

    async def _pass_probe(self, exchange: Exchange, *, managed: bool) -> Verdict:
        """Refuse probes of synthetic routes, and let the rest through untouched."""
        if managed:
            return await self.context.answer(local_response(405))
        raw_method = exchange.first_line.partition(b' ')[0]
        method = raw_method.decode('ascii') if raw_method in _TRACED_METHODS else 'OTHER'
        self._trace(exchange, None, method)
        return Verdict.FORWARD

    async def _apply_request_route(
        self, exchange: Exchange, route: CdnMatch, *, managed: bool
    ) -> Verdict:
        match route:
            case (RouteAction.LOCAL, path):
                return await self._serve_local(exchange, path, managed=managed)
            case (RouteAction.CDN, url):
                self.proxy.asset_trace.response(self.host, exchange.path, 302, 0)
                return await self.context.answer(redirect_response(url))
            case _:
                # Solid models, filtered routes and animations need the original response
                self._route = route
                return Verdict.FORWARD

    async def _wait_for_batch_route(self, path: str) -> CdnMatch | None:
        """Wait, bounded, for in-flight batches to publish a route for *path*.

        Batches signal completion, so this wakes on each one instead of polling.
        """
        stripper = self.proxy.texture_stripper
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _BATCH_WAIT_SECONDS
        while stripper.has_pending():
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(self.proxy.batch_routes.event.wait(), remaining)
            except TimeoutError:
                return None
            route = stripper.check_cdn_request(self.host, path)
            if route is not None:
                return route
        return None

    async def _serve_local(self, exchange: Exchange, local_path: str, *, managed: bool) -> Verdict:
        host = self.host
        path = exchange.path
        headers = exchange.headers
        is_head = exchange.first_line.startswith(b'HEAD ')
        served = Path(local_path)
        category = 'TexPackTrace' if served.suffix.lower() in {'.ktx', '.ktx2'} else 'Local'
        log_path = path.partition('?')[0].partition('#')[0][:160]
        log_buffer.log(
            category, f'CDN local serve start: host={host} path={log_path} file={served.name}'
        )

        response = await self.context.run_blocking(
            serve_local_file,
            local_path,
            None if is_head else headers.get(b'range'),
            None if is_head else headers.get(b'if-range'),
            is_head,
            PFP_MAX_IMAGE_BYTES if is_pfp_route(host, path) else None,
        )
        status_line = response.split(b'\r\n', 1)[0]
        status_text = status_line.decode('ascii', errors='replace') if response else 'empty'
        log_buffer.log(
            category,
            f'CDN local serve complete: host={host} path={log_path} '
            f'file={served.name} status={status_text} response_bytes={len(response)}',
        )
        self.proxy.asset_trace.response(host, path, parse_status_code(status_line), len(response))
        verdict = await self.context.answer(response)

        if self.proxy.cache_scraper.enabled and not managed and not is_head:
            with contextlib.suppress(Exception):
                await self._cache_served_file(exchange, local_path, response, status_text)
        return verdict

    async def _cache_served_file(
        self, exchange: Exchange, local_path: str, response: bytes, status_text: str
    ) -> None:
        # A whole-file 200 already holds the bytes, without another read and strip
        headers = exchange.headers
        if (
            status_text.startswith('HTTP/1.1 200 ')
            and b'range' not in headers
            and b'if-range' not in headers
        ):
            file_bytes = response.partition(b'\r\n\r\n')[2]
        else:
            file_bytes = await self.context.run_blocking(read_local_bytes, local_path)
        if file_bytes:
            self.proxy.cache_scraper.process_cdn_response(
                f'https://{self.host}{exchange.path}',
                exchange.path,
                file_bytes,
                'application/octet-stream',
            )

    #
    # Responses
    #

    def needs_full_body(self, exchange: Exchange) -> bool:
        del exchange
        return self._route is not None

    async def rewrite_response(self, exchange: Exchange) -> None:
        if self.host not in CDN_HOSTS:
            return
        response = exchange.require_response()

        # A partial, bodyless or trailer-bearing file is not a complete original
        route = self._route
        if (
            route is not None
            and route[0] is RouteAction.FILTERED
            and (response.status != 200 or response.body.has_trailers)
        ):
            route = None

        original_for_cache = await self._apply_route(exchange, response, route)
        scraper = self.proxy.cache_scraper
        if scraper.enabled:
            if original_for_cache is not None:
                body = original_for_cache
            elif response.modified:
                body = response.payload
            else:
                body = decompress_body(response.payload, response.headers)
            content_type = response.headers.get(b'content-type', b'').decode(
                'ascii', errors='replace'
            )
            scraper.process_cdn_response(
                f'https://{self.host}{exchange.path}', exchange.path, body, content_type
            )

    async def _apply_route(
        self, exchange: Exchange, response: UpstreamResponse, route: CdnMatch | None
    ) -> bytes | None:
        """Rewrite the response for its route.

        Returns the original body when the cache should store it instead of
        the replacement, as for filtered routes.
        """
        if route is None:
            return None
        stripper = self.proxy.texture_stripper
        url = f'https://{self.host}{exchange.path}'
        match route:
            case (RouteAction.SOLID | RouteAction.SOLID_V3 as action, obj_path):
                plain = decompress_body(response.payload, response.headers)
                injected = await self.context.run_blocking(
                    stripper.process_solidmodel_response,
                    plain,
                    obj_path,
                    url.partition('?')[0],
                    action is RouteAction.SOLID_V3,
                )
                response.replace_payload(injected)
                return None

            case (RouteAction.FILTERED, routes):
                original = decompress_body(response.payload, response.headers)
                chosen = await self.context.run_blocking(
                    stripper.choose_filtered_route, routes, original, url
                )
                if chosen is not None and chosen.mode is ReplacementMode.CDN:
                    response.redirect = redirect_response(chosen.value)
                elif chosen is not None:
                    # A missing replacement file keeps the original
                    replacement = await self.context.run_blocking(read_local_bytes, chosen.value)
                    if replacement:
                        response.replace_payload(replacement)
                return original

            case (RouteAction.ANIM_RIG, (replacement_path, required_rig)):
                original = decompress_body(response.payload, response.headers)
                matched = await self.context.run_blocking(
                    self._rig_matched_animation, original, replacement_path, required_rig
                )
                response.replace_payload(matched)
                return None

            case _:
                return None

    def _rig_matched_animation(
        self, original: bytes, replacement_path: str, required_rig: RequiredRig = ANY_RIG
    ) -> bytes:
        """Return the replacement animation converted to the rig the original targets.

        Falls back to the original whenever the rule does not apply to this
        rig or the replacement cannot be converted.
        """
        stripper = self.proxy.texture_stripper
        original_rig = anim_converter.detect_rig(original)
        if original_rig not in required_rig:
            log_buffer.log(
                'AnimConv',
                f'Skipping replacement: original rig={original_rig}, '
                f'required={", ".join(sorted(required_rig))}',
            )
            return original

        # Curve animations are converted as a whole for the target rig
        replacement = Path(replacement_path)
        if anim_converter.is_curve_animation(original):
            target_rig = original_rig
            if original_rig is Rig.UNKNOWN:
                target_rig = stripper.animations.detect_replacement_rig(replacement_path)
                if target_rig is Rig.UNKNOWN:
                    target_rig = Rig.R15
            if not replacement.exists():
                log_buffer.log('AnimConv', f'Replacement file not found: {replacement.name}')
                return original
            converted = stripper.animations.converted_curve(replacement_path, target_rig)
            if not converted:
                log_buffer.log(
                    'AnimConv',
                    f'CurveAnimation conversion failed for {replacement.name} → {target_rig}',
                )
                return original
            log_buffer.log(
                'AnimConv',
                f'Serving {target_rig} CurveAnimation replacement ({Path(converted).name})',
            )
            return Path(converted).read_bytes()

        # Keyframe animations are converted only when the rigs differ
        final = replacement
        rig = (
            original_rig
            if original_rig is not Rig.UNKNOWN
            else anim_converter.detect_player_rig(original)
        )
        if rig is not Rig.UNKNOWN:
            replacement_rig = stripper.animations.detect_replacement_rig(replacement_path)
            if replacement_rig is Rig.UNKNOWN:
                log_buffer.log(
                    'AnimConv', f'Rig detection unknown for replacement: {replacement.name}'
                )
            elif replacement_rig != rig:
                converted = stripper.animations.converted(replacement_path, rig)
                if converted:
                    final = Path(converted)
        return strip_roblox_metadata(final, final.read_bytes()) if final.exists() else original
