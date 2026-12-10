"""Custom FastFlags: rewrite ClientSettings documents and answer frame-rate polls locally."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from fleasion.proxy.client_settings_cache import (
    CLIENT_SETTINGS_MAX_SNAPSHOT_BYTES,
    ClientSettingsSnapshot,
    client_settings_cache_key,
    client_settings_validator_matches,
    local_client_settings_reply,
    make_local_client_settings_response,
    may_cache_client_settings_response,
)
from fleasion.proxy.client_settings_long_poll import (
    ClientSettingsHoldOutcome,
    wait_for_client_settings_change,
)
from fleasion.proxy.http.encoding import (
    compress_dcz,
    dcz_dictionary_sha256,
    decompress_body,
    decompress_dcz,
)
from fleasion.proxy.http.message import parse_status_code
from fleasion.proxy.http.reader import read_body, read_head
from fleasion.proxy.roblox_hosts import CLIENT_SETTINGS_HOSTS
from fleasion.proxy.session.exchange import Verdict
from fleasion.utils import log_buffer

from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.addons.custom_fflags import CustomFFlagModifier
    from fleasion.proxy.client_settings_cache import ClientSettingsKey, ClientSettingsLocalCache
    from fleasion.proxy.http.message import Headers, HttpHead
    from fleasion.proxy.session.exchange import Exchange

    type FlagSignature = tuple[tuple[str, str], ...]

# Browser tabs set this to read the document Roblox actually serves
BYPASS_HEADER = b'x-fleasion-bypass-custom-fflags'

_DICTIONARY_HOST = 'clientsettings.roblox.com'
_DICTIONARY_HASH_RE = re.compile(r'[0-9a-f]{64}')
_CONDITIONAL_HEADERS = frozenset({b'if-none-match', b'if-modified-since'})
_DRAIN_ERRORS = (ConnectionResetError, BrokenPipeError, OSError)
_DICTIONARY_FETCH_ERRORS = (
    ConnectionResetError,
    BrokenPipeError,
    asyncio.IncompleteReadError,
    OSError,
)


def without_conditional_headers(headers: Headers) -> Headers:
    """Make a request fetch a complete document instead of an HTTP 304."""
    return {name: value for name, value in headers.items() if name not in _CONDITIONAL_HEADERS}


def without_internal_headers(headers: Headers) -> Headers:
    """Remove Fleasion-only headers before contacting Roblox."""
    return {name: value for name, value in headers.items() if name != BYPASS_HEADER}


@dataclass(frozen=True, slots=True)
class Rewrite:
    """A ClientSettings body after the custom flags were merged in.

    Attributes
    ----------
    body : bytes
        The body to send, which is the original when nothing changed.
    changed : bool
        Whether ``body`` differs from the original.
    encoding : bytes | None
        ``b'dcz'`` when the changed body was recompressed with the shared dictionary.
    signature : FlagSignature | None
        The flag set the body carries, or None when the flags could not be applied.
    """

    body: bytes
    changed: bool
    encoding: bytes | None
    signature: FlagSignature | None


@dataclass(slots=True)
class _ExchangeState:
    """What one ClientSettings exchange tracks between its stages."""

    generation: int | None = None
    cache_key: ClientSettingsKey | None = None
    upstream_body: bytes = b''
    signature: FlagSignature | None = None
    rewritten_body: bytes | None = None
    snapshot_candidate: ClientSettingsSnapshot | None = None
    acknowledgement_deferred: bool = False


class ClientSettings(SessionFeature):
    """Merges the user's custom FastFlags into the documents Roblox polls.

    Roblox requests its settings every frame. After the first fetch, a local
    snapshot answers those polls and holds unchanged ones open briefly, so a
    flag change reaches the client immediately without contacting Roblox.
    """

    _state: _ExchangeState | None = None

    @property
    def _modifier(self) -> CustomFFlagModifier:
        modifier = self.proxy.custom_fflag_modifier
        if modifier is None:
            msg = 'Custom FastFlags are not configured'
            raise RuntimeError(msg)
        return modifier

    def _current_signature(self) -> FlagSignature:
        return tuple(sorted(self._modifier.runtime_flags().items()))

    #
    # Requests
    #

    async def prepare(self, exchange: Exchange) -> Verdict:
        self._state = None
        headers = exchange.headers
        bypass = headers.get(BYPASS_HEADER, b'').strip() == b'1'
        if bypass:
            exchange.upstream_headers = without_internal_headers(headers)

        modifier = self.proxy.custom_fflag_modifier
        path = exchange.path
        if (
            bypass
            or self.host not in CLIENT_SETTINGS_HOSTS
            or modifier is None
            or not modifier.handles_path(path)
        ):
            return Verdict.FORWARD

        state = _ExchangeState(generation=modifier.delivery_generation())
        self._state = state
        if not modifier.is_enabled():
            return Verdict.FORWARD
        if modifier.requires_fresh_response():
            exchange.upstream_headers = without_conditional_headers(headers)

        # Local snapshots are off whenever another feature may change the body
        cache = self.proxy.client_settings.local
        if (
            cache is None
            or exchange.had_trailers
            or self.proxy.intercept.all_hosts
            or self.proxy.auto_replace_rules
        ):
            return Verdict.FORWARD
        cache_key = client_settings_cache_key(
            self.host, path, exchange.method, headers, exchange.body.payload
        )
        state.cache_key = cache_key
        if cache_key is None:
            return Verdict.FORWARD
        return await self._answer_from_snapshot(exchange, cache, cache_key)

    async def _answer_from_snapshot(
        self, exchange: Exchange, cache: ClientSettingsLocalCache, cache_key: ClientSettingsKey
    ) -> Verdict:
        """Answer a poll from the snapshot when it is fresh enough, else prepare the fetch."""
        modifier = self._modifier
        headers = exchange.headers
        generation = modifier.delivery_generation()
        needs_signed_304 = b'if-modified-since' in headers and b'if-none-match' not in headers

        if cache.should_fetch(cache_key, generation, need_upstream_304=needs_signed_304):
            cache.note_fetch_attempt(cache_key)
        else:
            snapshot = cache.snapshot(cache_key, generation)
            if snapshot is not None:
                verdict = await self._replay(exchange, cache, cache_key, snapshot, generation)
                if verdict is not None:
                    return verdict

        # Periodic revalidation keeps native conditional requests, but a new
        # session or a pending flag change needs the complete document
        if (
            not needs_signed_304
            or cache.snapshot(cache_key, generation) is None
            or modifier.requires_fresh_response()
        ):
            exchange.upstream_headers = without_conditional_headers(headers)
        return Verdict.FORWARD

    async def _replay(
        self,
        exchange: Exchange,
        cache: ClientSettingsLocalCache,
        cache_key: ClientSettingsKey,
        snapshot: ClientSettingsSnapshot,
        generation: int,
    ) -> Verdict | None:
        """Send the snapshot, re-rendered for the current flags. None means fetch instead."""
        modifier = self._modifier
        headers = exchange.headers
        previous = snapshot

        # Flags changed since the snapshot was rendered
        changed = False
        if self._current_signature() != snapshot.signature:
            rendered = await self._render(exchange.path, snapshot)
            if rendered is None:
                return None
            snapshot = rendered
            changed = True
        reply, has_body = local_client_settings_reply(snapshot, headers, force_body=changed)

        # Long-poll unchanged documents, even when Roblox asks for an
        # unconditional 200 every frame. A stale validator still gets a full 200
        has_validator = bool(headers.get(b'if-none-match') or headers.get(b'if-modified-since'))
        if not changed and (
            not has_validator or client_settings_validator_matches(snapshot, headers)
        ):
            outcome = await self._hold_until_change(snapshot, generation)
            if outcome in {
                ClientSettingsHoldOutcome.RESTARTED,
                ClientSettingsHoldOutcome.DISCONNECTED,
            }:
                return Verdict.CLOSE
            if outcome == ClientSettingsHoldOutcome.CHANGED:
                if not modifier.is_enabled():
                    return Verdict.CLOSE
                rendered = await self._render(exchange.path, snapshot)
                if rendered is not None and modifier.delivery_generation() == generation:
                    snapshot = rendered
                    reply = rendered.response
                    has_body = True
                    changed = True
            if self.context.client.is_closing():
                return Verdict.CLOSE

        # Send it, then record what the client now has
        client = self.context.client
        client.write(reply)
        try:
            await client.drain()
        except _DRAIN_ERRORS:
            return Verdict.CLOSE
        if modifier.delivery_generation() == generation:
            if has_body:
                modifier.note_response_success(snapshot.signature, generation=generation)
            if changed:
                cache.update_render(cache_key, previous, snapshot)
        return Verdict.ANSWERED

    async def _hold_until_change(
        self, snapshot: ClientSettingsSnapshot, generation: int
    ) -> ClientSettingsHoldOutcome:
        modifier = self._modifier
        outcome = await wait_for_client_settings_change(
            snapshot.signature,
            generation,
            self._current_signature,
            modifier.delivery_generation,
            self.context.client.is_closing,
            change_signal=modifier.change_signal,
            max_hold_seconds=self.proxy.client_settings.max_hold_seconds,
        )

        # The hold only wakes for saves made through Fleasion, so check the file too
        if outcome == ClientSettingsHoldOutcome.EXPIRED:
            modifier.check_external_settings_changes()
            if self._current_signature() != snapshot.signature:
                return ClientSettingsHoldOutcome.CHANGED
        return outcome

    async def _render(
        self, path: str, snapshot: ClientSettingsSnapshot
    ) -> ClientSettingsSnapshot | None:
        """Re-render a snapshot for the current flags, or None when they cannot be applied."""
        desired = self._current_signature()
        rewrite = await self.rewrite_document(path, snapshot.headers, snapshot.upstream_body)
        if rewrite.signature != desired:
            return None
        encoding = (
            rewrite.encoding if rewrite.changed else snapshot.headers.get(b'content-encoding')
        )
        etag, response = make_local_client_settings_response(
            rewrite.body, encoding, snapshot.status_line, snapshot.headers
        )
        return replace(
            snapshot,
            delivered_body=rewrite.body,
            encoding=encoding,
            signature=rewrite.signature,
            etag=etag,
            response=response,
        )

    #
    # Responses
    #

    def on_response_head(self, exchange: Exchange, head: HttpHead) -> None:
        del exchange
        state = self._state
        cache = self.proxy.client_settings.local
        if state is None or state.cache_key is None or cache is None:
            return
        if parse_status_code(head.first_line) != 304:
            return

        # Unsigned 304s cannot prime local replay, or Roblox would keep
        # rewriting its cache without a signature
        signed = bool(head.headers.get(b'x-signature-ed25519'))
        cache.note_not_modified(
            state.cache_key, self._modifier.delivery_generation(), head.wire if signed else None
        )

    async def rewrite_response(self, exchange: Exchange) -> None:
        state = self._state
        if state is None:
            return
        response = exchange.require_response()
        state.upstream_body = response.payload
        if not self._modifier.is_enabled():
            return

        # Leave failed or empty documents alone, and say so
        if response.status >= 400:
            self._modifier.log_response_failure(
                'upstream-http',
                f'ClientSettings upstream returned HTTP {response.status}; response left unchanged',
            )
            return
        if not response.is_success:
            return
        if not response.payload:
            self._modifier.log_response_failure(
                'empty-success',
                f'ClientSettings upstream returned HTTP {response.status} with an empty body; '
                'response left unchanged',
            )
            return

        rewrite = await self.rewrite_document(exchange.path, response.headers, response.payload)
        response.payload = rewrite.body
        response.modified = rewrite.changed
        response.content_encoding = rewrite.encoding
        state.signature = rewrite.signature
        state.rewritten_body = rewrite.body

    def _delivered_signature(self, exchange: Exchange) -> FlagSignature | None:
        """The flag set the outgoing body carries, after any later feature changed it."""
        state = self._state
        if state is None or state.signature is None:
            return None
        response = exchange.require_response()
        if response.payload != state.rewritten_body and not self._modifier.body_carries_signature(
            response.payload, state.signature
        ):
            state.signature = None
        return state.signature

    def outgoing_response(self, exchange: Exchange) -> bytes | None:
        """Send the response as a locally replayable snapshot when it qualifies."""
        state = self._state
        cache = self.proxy.client_settings.local
        signature = self._delivered_signature(exchange)
        if state is None or state.cache_key is None or cache is None or signature is None:
            return None

        response = exchange.require_response()
        if (
            not may_cache_client_settings_response(
                response.status, response.headers, state.upstream_body
            )
            or len(response.payload) > CLIENT_SETTINGS_MAX_SNAPSHOT_BYTES
            or response.body.has_trailers
        ):
            return None

        encoding = (
            response.content_encoding
            if response.modified
            else response.headers.get(b'content-encoding')
        )
        etag, outgoing = make_local_client_settings_response(
            response.payload, encoding, response.first_line, response.headers
        )
        state.snapshot_candidate = ClientSettingsSnapshot(
            status_line=response.first_line,
            headers=dict(response.headers),
            upstream_body=state.upstream_body,
            delivered_body=response.payload,
            encoding=encoding,
            signature=signature,
            generation=state.generation or 0,
            checked_at=time.monotonic(),
            etag=etag,
            response=outgoing,
        )
        return outgoing

    def on_sent(self, exchange: Exchange) -> None:
        """Acknowledge the flags only once a held Proxy tab response is released unedited."""
        state = self._state
        signature = self._delivered_signature(exchange)
        if state is None or signature is None:
            return
        modifier = self._modifier
        generation = state.generation

        def acknowledge() -> None:
            modifier.note_response_success(signature, generation=generation)

        state.acknowledgement_deferred = self.context.client.defer_delivery_acknowledgement(
            acknowledge
        )

    def on_delivered(self, exchange: Exchange) -> None:
        state = self._state
        if state is None or state.acknowledgement_deferred:
            return
        modifier = self._modifier
        signature = self._delivered_signature(exchange)
        if signature is not None:
            modifier.note_response_success(signature, generation=state.generation)

        # A relaunch since the request makes the snapshot stale
        cache = self.proxy.client_settings.local
        if (
            state.snapshot_candidate is not None
            and cache is not None
            and state.cache_key is not None
            and state.generation == modifier.delivery_generation()
        ):
            cache.store(state.cache_key, state.snapshot_candidate)

    #
    # Document rewriting
    #

    async def rewrite_document(self, path: str, headers: Headers, body: bytes) -> Rewrite:
        """Merge the custom flags into a ClientSettings body, keeping its encoding."""
        modifier = self._modifier
        if headers.get(b'content-encoding', b'').lower() != b'dcz':
            plain = decompress_body(body, headers)
            merged, signature = modifier.modify_response_with_delivery(path, plain)
            if signature is None or merged == plain:
                return Rewrite(body, changed=False, encoding=None, signature=signature)
            return Rewrite(merged, changed=True, encoding=None, signature=signature)

        # A dcz body needs the shared dictionary the client advertised
        dictionary_hash = dcz_dictionary_sha256(path)
        dictionary = (
            await self._dictionary(dictionary_hash) if dictionary_hash is not None else None
        )
        plain = decompress_dcz(body, dictionary) if dictionary is not None else None
        if dictionary is None or plain is None:
            modifier.log_response_failure(
                'dcz-decode',
                'Could not decode dictionary-compressed ClientSettings; preserving original response',
            )
            return Rewrite(body, changed=False, encoding=None, signature=None)

        merged, signature = modifier.modify_response_with_delivery(path, plain)
        if signature is None or merged == plain:
            return Rewrite(body, changed=False, encoding=None, signature=signature)
        recompressed = compress_dcz(merged, dictionary)
        if recompressed is None:
            modifier.log_response_failure(
                'dcz-encode',
                'Could not re-encode dictionary-compressed ClientSettings; preserving original response',
            )
            return Rewrite(body, changed=False, encoding=None, signature=None)
        return Rewrite(recompressed, changed=True, encoding=b'dcz', signature=signature)

    async def _dictionary(self, dictionary_hash: str) -> bytes | None:
        """Fetch a public Roblox shared-compression dictionary, cached for the proxy's lifetime."""
        if not _DICTIONARY_HASH_RE.fullmatch(dictionary_hash):
            return None
        cache = self.proxy.client_settings.dictionaries
        cached = cache.get(dictionary_hash)
        if cached is not None:
            return cached

        connection = await self.proxy.upstreams.connect(_DICTIONARY_HOST)
        reader, writer = connection.reader, connection.writer
        if reader is None or writer is None:
            log_buffer.log(
                'CustomFFlags',
                'Could not retrieve the Roblox compression dictionary: '
                f'{connection.error or "upstream connection failed"}',
            )
            return None

        try:
            dictionary = await _download_dictionary(reader, writer, dictionary_hash)
        except _DICTIONARY_FETCH_ERRORS as exc:
            log_buffer.log('CustomFFlags', f'Roblox compression dictionary fetch failed: {exc}')
            dictionary = None
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

        if dictionary is not None:
            cache[dictionary_hash] = dictionary
        return dictionary


async def _download_dictionary(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, dictionary_hash: str
) -> bytes | None:
    """Download one dictionary and verify it against its hash."""
    writer.write(
        (
            f'GET /v2/compression-dictionaries/{dictionary_hash} HTTP/1.1\r\n'
            f'Host: {_DICTIONARY_HOST}\r\n'
            'Accept: application/octet-stream\r\n'
            'Accept-Encoding: identity\r\n'
            'User-Agent: Fleasion/1.0\r\n'
            'Connection: close\r\n\r\n'
        ).encode('ascii')
    )
    await writer.drain()

    head = await read_head(reader)
    if head is None:
        log_buffer.log('CustomFFlags', 'Roblox compression dictionary returned no response')
        return None
    status = parse_status_code(head.first_line)
    if not 200 <= status < 300:
        log_buffer.log('CustomFFlags', f'Roblox compression dictionary returned HTTP {status}')
        return None

    body = await read_body(reader, head.headers)
    dictionary = decompress_body(body.payload, head.headers)
    if hashlib.sha256(dictionary).hexdigest() != dictionary_hash:
        log_buffer.log(
            'CustomFFlags',
            'Roblox compression dictionary integrity check failed; preserving original response',
        )
        return None
    return dictionary
