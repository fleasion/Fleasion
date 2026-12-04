from __future__ import annotations

import asyncio
import json
import threading
import time
from compression.zstd import compress as zstd_compress
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from fleasion.proxy import master as proxy_master, server as proxy_server
from fleasion.proxy.asset_trace import AssetTrace
from fleasion.proxy.client_settings_cache import (
    ClientSettingsLocalCache,
    client_settings_cache_key,
)
from fleasion.proxy.addons import custom_fflags as custom_fflags_module
from fleasion.proxy.addons.custom_fflags import (
    DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG,
    CustomFFlagModifier,
    normalize_custom_fflags,
)
from fleasion.proxy.server import (
    BASE_INTERCEPT_HOSTS,
    CUSTOM_FFLAGS_INTERCEPT_HOSTS,
    FleasionProxy,
    RawHeaders,
)
from fleasion.proxy.upstream import UpstreamConnectResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest


EMBEDDED_CA_FLAG = 'DFFlagHttpUseEmbeddedCaCerts'


type _Headers = dict[bytes, bytes]
type _FlagSignature = tuple[tuple[str, str], ...]
type _AutoReplaceRule = dict[str, str | bool]


def _private_attr(target: object, name: str) -> object:
    return getattr(target, name)


def _build_modified_response(
    status_line: bytes,
    headers: _Headers,
    body: bytes,
    content_encoding: bytes | None = None,
) -> bytes:
    function = cast(
        'Callable[[bytes, _Headers, bytes, bytes | None], bytes]',
        _private_attr(proxy_server, '_build_modified_response'),
    )
    return function(status_line, headers, body, content_encoding)


def _compress_dcz(body: bytes, dictionary: bytes) -> bytes | None:
    function = cast(
        'Callable[[bytes, bytes], bytes | None]',
        _private_attr(proxy_server, '_compress_dcz'),
    )
    return function(body, dictionary)


def _dcz_dictionary_sha256(path: str) -> str | None:
    function = cast(
        'Callable[[str], str | None]',
        _private_attr(proxy_server, '_dcz_dictionary_sha256'),
    )
    return function(path)


def _decompress_body(body: bytes, headers: _Headers) -> bytes:
    function = cast(
        'Callable[[bytes, _Headers], bytes]',
        _private_attr(proxy_server, '_decompress_body'),
    )
    return function(body, headers)


def _decompress_dcz(body: bytes, dictionary: bytes) -> bytes | None:
    function = cast(
        'Callable[[bytes, bytes], bytes | None]',
        _private_attr(proxy_server, '_decompress_dcz'),
    )
    return function(body, dictionary)


def _without_conditional_client_settings_headers(headers: _Headers) -> _Headers:
    function = cast(
        'Callable[[_Headers], _Headers]',
        _private_attr(proxy_server, '_without_conditional_client_settings_headers'),
    )
    return function(headers)


def _without_internal_client_settings_headers(headers: _Headers) -> _Headers:
    function = cast(
        'Callable[[_Headers], _Headers]',
        _private_attr(proxy_server, '_without_internal_client_settings_headers'),
    )
    return function(headers)


def _modifier_flag_signature(
    modifier: CustomFFlagModifier,
    flags: dict[str, str],
) -> _FlagSignature:
    function = cast(
        'Callable[[dict[str, str]], _FlagSignature]',
        _private_attr(modifier, '_flag_signature'),
    )
    return function(flags)


def _set_test_attr(target: object, name: str, value: object) -> None:
    setattr(target, name, value)


class _BufferWriter(asyncio.StreamWriter):
    def __init__(self, *, fail_drain: bool = False) -> None:
        self.buffer = bytearray()
        self.closed = False
        self.fail_drain = fail_drain

    def __del__(self, _warnings: object = None) -> None:
        pass

    def write(self, data: bytes | bytearray | memoryview) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        if self.fail_drain:
            message = 'test client disconnected before drain'
            raise ConnectionResetError(message)

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class _TestFleasionProxy(FleasionProxy):
    async def run_http_session(
        self,
        first_request: RawHeaders,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
    ) -> None:
        await self._http_session(first_request, reader, writer, host)


class _TestProxyMaster(proxy_master.ProxyMaster):
    def desired_intercept_hosts(self) -> set[str]:
        return self._desired_intercept_hosts()


def _run_client_settings_session(
    modifier: CustomFFlagModifier,
    upstream_response: bytes,
    *,
    conditional: bool = False,
    if_none_match: bytes | None = None,
    extra_headers: dict[bytes, bytes] | None = None,
    cache: ClientSettingsLocalCache | None = None,
    path_override: str | None = None,
    dictionary: bytes | None = None,
    on_connect: Callable[[], None] | None = None,
    auto_replace_rules: list[_AutoReplaceRule] | None = None,
    intercept_response_action: str | None = None,
    client_drain_failure: bool = False,
    local_hold_seconds: float = 0.0,
    on_hold: Callable[[], None] | None = None,
    hold_change_after: float = 0.02,
) -> tuple[bytes, bytes]:
    async def _run() -> tuple[bytes, bytes]:
        host = 'clientsettings.roblox.com'
        path = path_override or '/v2/settings/application/PCDesktopClient'
        headers = {
            b'host': host.encode('ascii'),
            b'connection': b'close',
        }
        if conditional or if_none_match is not None:
            headers[b'if-none-match'] = if_none_match or b'"cached"'
        if extra_headers:
            headers.update(extra_headers)

        request_lines = [
            f'GET {path} HTTP/1.1'.encode('ascii'),
            f'Host: {host}'.encode('ascii'),
            b'Connection: close',
        ]
        if conditional or if_none_match is not None:
            request_lines.append(b'If-None-Match: ' + (if_none_match or b'"cached"'))
        if extra_headers:
            request_lines.extend(name + b': ' + value for name, value in extra_headers.items())
        request_block = b'\r\n'.join(request_lines) + b'\r\n\r\n'
        first_request = RawHeaders(
            first_line=request_lines[0],
            headers=headers,
            raw_header_block=request_block,
        )

        client_reader = asyncio.StreamReader()
        client_reader.feed_eof()
        client_writer = _BufferWriter(fail_drain=client_drain_failure)
        upstream_reader = asyncio.StreamReader()
        upstream_reader.feed_data(upstream_response)
        upstream_reader.feed_eof()
        upstream_writer = _BufferWriter()

        proxy = _TestFleasionProxy.__new__(_TestFleasionProxy)

        def _empty_replacements() -> list[object]:
            return []

        texture_stripper = SimpleNamespace(
            config_manager=SimpleNamespace(get_all_replacements=_empty_replacements)
        )
        _set_test_attr(proxy, 'texture_stripper', texture_stripper)
        _set_test_attr(proxy, 'cache_scraper', SimpleNamespace(enabled=False))
        _set_test_attr(proxy, 'custom_fflag_modifier', modifier)
        _set_test_attr(proxy, '_auto_replace_rules', list(auto_replace_rules or []))
        _set_test_attr(proxy, '_module_interceptors', [])
        _set_test_attr(proxy, '_asset_trace', AssetTrace(enabled=False))
        _set_test_attr(proxy, '_wire_preserving_passthrough', value=False)
        _set_test_attr(proxy, '_intercept_all_hosts', intercept_response_action is not None)
        _set_test_attr(proxy, '_fallback_diagnostics_seen', set[tuple[str, str]]())
        dictionary_hash = _dcz_dictionary_sha256(path)
        _set_test_attr(
            proxy, '_client_settings_dictionary_cache',
            {dictionary_hash: dictionary} if dictionary_hash and dictionary is not None else {},
        )
        _set_test_attr(proxy, '_client_settings_local_cache', cache)
        _set_test_attr(proxy, '_client_settings_max_hold_seconds', local_hold_seconds)
        _set_test_attr(proxy, '_executor', None)

        if intercept_response_action is not None:
            entry: dict[str, int | bool | None] = {
                'id': 1,
                'status': None,
                'size': 0,
                'ms': None,
                'request_raw': None,
                'response_raw': None,
                'pending_stage': None,
                'was_intercepted': False,
            }

            def _record_request(
                _host: str,
                _port: int,
                _method: str,
                _path: str,
                *,
                intercepted: bool,
            ) -> dict[str, int | bool | None]:
                del intercepted
                return entry

            _set_test_attr(proxy, '_intercept_match_text', 'clientsettings')
            _set_test_attr(proxy, '_pending', {})
            _set_test_attr(proxy, '_pending_lock', threading.Lock())
            _set_test_attr(proxy, '_record_request', _record_request)

        async def _connect_upstream(_host: str) -> UpstreamConnectResult:
            if on_connect is not None:
                on_connect()
            return UpstreamConnectResult(
                reader=upstream_reader,
                writer=upstream_writer,
                method='direct_ip',
                endpoint='192.0.2.1',
            )

        _set_test_attr(proxy, '_connect_upstream', _connect_upstream)

        async def _resolve_intercepts(action: str) -> None:
            while (1, 'request') not in proxy.get_pending_intercepts():
                await asyncio.sleep(0)
            assert proxy.submit_pending(1, 'request', 'forward')
            while (1, 'response') not in proxy.get_pending_intercepts():
                await asyncio.sleep(0)
            assert proxy.submit_pending(1, 'response', action)

        if intercept_response_action is None:
            if on_hold is None:
                await proxy.run_http_session(first_request, client_reader, client_writer, host)
            else:
                async def change_held_flags() -> None:
                    await asyncio.sleep(hold_change_after)
                    on_hold()

                await asyncio.gather(
                    proxy.run_http_session(first_request, client_reader, client_writer, host),
                    change_held_flags(),
                )
        else:
            await asyncio.gather(
                proxy.run_http_session(first_request, client_reader, client_writer, host),
                _resolve_intercepts(intercept_response_action),
            )
        return bytes(client_writer.buffer), bytes(upstream_writer.buffer)

    return asyncio.run(_run())


def test_local_dynamic_fastflag_cache_rewrites_dictionary_compressed_android_settings() -> None:
    dictionary = b'shared dcz dictionary for custom flags ' * 100
    path = '/v2/settings-compressed/application/GoogleAndroidApp/' + 'a' * 64 + '.dcz'
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    original = b'{"applicationSettings":{"FFlagExample":"Original"}}'
    compressed = _compress_dcz(original, dictionary)
    assert compressed is not None
    upstream = (
        b'HTTP/1.1 200 OK\r\nContent-Encoding: dcz\r\n'
        + f'Content-Length: {len(compressed)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n' + compressed
    )
    first, forwarded = _run_client_settings_session(
        modifier, upstream, cache=cache, path_override=path, dictionary=dictionary
    )
    assert b'GET ' + path.encode('ascii') in forwarded
    first_header, _, first_body = first.partition(b'\r\n\r\n')
    assert b'content-encoding: dcz' in first_header.lower()
    decoded = _decompress_dcz(first_body, dictionary)
    assert decoded is not None
    assert json.loads(decoded)['applicationSettings']['FFlagExample'] == 'True'
    etag = next(
        line.split(b': ', 1)[1]
        for line in first_header.split(b'\r\n') if line.startswith(b'etag:')
    )

    config.custom_fflags['FFlagExample'] = 'False'
    toggled, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, path_override=path,
        dictionary=dictionary, if_none_match=etag,
    )
    assert forwarded == b''
    toggled_header, _, toggled_body = toggled.partition(b'\r\n\r\n')
    assert b'HTTP/1.1 200 OK' in toggled_header
    assert b'content-encoding: dcz' in toggled_header.lower()
    decoded = _decompress_dcz(toggled_body, dictionary)
    assert decoded is not None
    assert json.loads(decoded)['applicationSettings']['FFlagExample'] == 'False'


def test_local_dynamic_fastflag_cache_uses_304_and_updates_on_toggle() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    body = b'{"applicationSettings":{"Base":"Old","FFlagExample":"Off"}}'
    upstream = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'ETag: "roblox"\r\nCache-Control: public, max-age=0\r\n'
        + b'Connection: close\r\n\r\n'
        + body
    )
    first, forwarded = _run_client_settings_session(modifier, upstream, cache=cache)
    assert b'GET /v2/settings/application/PCDesktopClient' in forwarded
    assert b'HTTP/1.1 200 OK' in first
    first_header, _, first_body = first.partition(b'\r\n\r\n')
    etag = next(line.split(b': ', 1)[1] for line in first_header.split(b'\r\n') if line.startswith(b'etag:'))
    assert etag.startswith(b'"fleasion-')
    assert b'"roblox"' not in first_header
    assert json.loads(first_body)['applicationSettings']['FFlagExample'] == 'True'

    unchanged, forwarded = _run_client_settings_session(
        modifier, b'', if_none_match=etag, cache=cache
    )
    assert b'304 Not Modified' in unchanged
    assert unchanged.endswith(b'\r\n\r\n')
    assert forwarded == b''

    config.custom_fflags['FFlagExample'] = 'False'
    toggled, forwarded = _run_client_settings_session(
        modifier, b'', if_none_match=etag, cache=cache
    )
    assert b'HTTP/1.1 200 OK' in toggled
    assert forwarded == b''
    second_header, _, second_body = toggled.partition(b'\r\n\r\n')
    assert json.loads(second_body)['applicationSettings']['FFlagExample'] == 'False'
    next_etag = next(line.split(b': ', 1)[1] for line in second_header.split(b'\r\n') if line.startswith(b'etag:'))
    assert next_etag != etag
    assert not modifier.requires_fresh_response()

    unchanged_again, forwarded = _run_client_settings_session(
        modifier, b'', if_none_match=next_etag, cache=cache
    )
    assert b'304 Not Modified' in unchanged_again
    assert forwarded == b''

    # Disabling the feature must stop synthetic configuration delivery
    config.custom_fflags_enabled = False
    disabled, forwarded = _run_client_settings_session(
        modifier, b'', if_none_match=next_etag, cache=cache
    )
    assert disabled == b''
    assert forwarded != b''




def test_clientsettings_cache_cookie_isolation_and_response_vary() -> None:
    from fleasion.proxy.client_settings_cache import may_cache_client_settings_response

    key_args = ('clientsettingscdn.roblox.com', '/v2/settings/application/PCDesktopClient', 'GET')
    base = {b'cookie': b'secret-session-one', b'origin': b'https://www.roblox.com'}
    key = client_settings_cache_key(*key_args, base, b'')
    assert key is not None and b'secret-session-one' not in key
    assert key != client_settings_cache_key(*key_args, {**base, b'cookie': b'other'}, b'')
    assert key != client_settings_cache_key(
        *key_args, {**base, b'origin': b'https://other.example'}, b''
    )
    assert key == client_settings_cache_key(
        *key_args, {**base, b'user-agent': b'different', b'accept-encoding': b'gzip'}, b''
    )
    assert client_settings_cache_key(
        *key_args, {**base, b'authorization': b'Bearer not-cacheable'}, b''
    ) is None
    assert may_cache_client_settings_response(
        200, {b'cache-control': b'public', b'vary': b'Origin'}, b'x' * (1024 * 1024)
    )
    assert not may_cache_client_settings_response(
        200, {b'cache-control': b'public', b'vary': b'Origin'}, b'x' * (8 * 1024 * 1024 + 1)
    )
    assert not may_cache_client_settings_response(
        200, {b'cache-control': b'no-store', b'vary': b'Origin'}, b'body'
    )
    assert not may_cache_client_settings_response(
        200, {b'cache-control': b'public', b'vary': b'User-Agent'}, b'body'
    )


def test_live_shaped_signed_200_avoids_unsigned_304_and_updates_flags() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'A'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    last_modified = b'Wed, 03 Dec 2025 10:00:00 GMT'
    signature = b'original-server-ed25519-signature'
    scope = {b'cookie': b'diagnostic-client-session', b'origin': b'https://www.roblox.com'}
    request = {**scope, b'if-modified-since': last_modified}
    body = b'{"applicationSettings":{"FFlagExample":"Off","Other":"yes"}}'
    response_200 = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode()
        + b'Cache-Control: public\r\nVary: Origin\r\n'
        + b'Last-Modified: ' + last_modified + b'\r\n'
        + b'X-Signature-Ed25519: ' + signature + b'\r\n'
        + b'Connection: close\r\n\r\n' + body
    )
    first, forwarded = _run_client_settings_session(
        modifier, response_200, cache=cache, extra_headers=request
    )
    assert b'200 OK' in first
    assert b'if-modified-since' not in forwarded.lower()
    assert json.loads(first.partition(b'\r\n\r\n')[2])['applicationSettings']['FFlagExample'] == 'A'
    assert signature not in first.partition(b'\r\n\r\n')[0]

    # Roblox's first conditional request can now be answered locally using
    # authentic metadata previously supplied by the upstream 200
    hit, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, extra_headers=request
    )
    assert b'304 Not Modified' in hit
    assert b'x-signature-ed25519: ' + signature in hit
    assert forwarded == b''

    # The normal upstream 304 does not always include signature metadata
    key = client_settings_cache_key(
        'clientsettings.roblox.com', '/v2/settings/application/PCDesktopClient',
        'GET', scope, b''
    )
    assert key is not None
    snapshot = cache.snapshot(key, modifier.delivery_generation())
    assert snapshot is not None
    snapshot.checked_at -= 121
    unsigned_304 = (
        b'HTTP/1.1 304 Not Modified\r\n'
        + b'Last-Modified: ' + last_modified + b'\r\n'
        + b'Content-Length: 0\r\nConnection: close\r\n\r\n'
    )
    revalidated, forwarded = _run_client_settings_session(
        modifier, unsigned_304, cache=cache, extra_headers=request
    )
    assert b'304 Not Modified' in revalidated
    assert b'if-modified-since: ' + last_modified.lower() in forwarded.lower()
    hit, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, extra_headers=request
    )
    assert b'x-signature-ed25519: ' + signature in hit
    assert forwarded == b''

    config.custom_fflags['FFlagExample'] = 'B'
    changed, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, extra_headers=request
    )
    assert b'200 OK' in changed
    assert json.loads(changed.partition(b'\r\n\r\n')[2])['applicationSettings']['FFlagExample'] == 'B'
    assert forwarded == b''
    again, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, extra_headers=request
    )
    assert b'304 Not Modified' in again
    assert b'x-signature-ed25519: ' + signature in again
    assert forwarded == b''

    # A new client session must bootstrap from a real upstream representation
    new_session = {**request, b'cookie': b'another-session'}
    new_body, forwarded = _run_client_settings_session(
        modifier, response_200, cache=cache, extra_headers=new_session
    )
    assert b'200 OK' in new_body
    assert b'if-modified-since' not in forwarded.lower()
    assert b'304 Not Modified' in _run_client_settings_session(
        modifier, b'', cache=cache, extra_headers=new_session
    )[0]



def test_long_poll_completes_with_changed_full_response_before_timeout() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'A'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    body = b'{"applicationSettings":{"FFlagExample":"Off"}}'
    upstream = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Cache-Control: public\r\nConnection: close\r\n\r\n'
        + body
    )
    first, forwarded = _run_client_settings_session(modifier, upstream, cache=cache)
    assert b'200 OK' in first and forwarded
    etag = next(
        line.split(b': ', 1)[1]
        for line in first.partition(b'\r\n\r\n')[0].split(b'\r\n')
        if line.startswith(b'etag:')
    )
    original = config.custom_fflags.copy()
    before = time.monotonic()
    changed, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, if_none_match=etag, local_hold_seconds=0.25,
        on_hold=lambda: (
            config.custom_fflags.update({'FFlagExample': 'B'}),
            modifier.change_signal.notify(),
        ),
        hold_change_after=0.025,
    )
    duration = time.monotonic() - before
    assert original['FFlagExample'] == 'A'
    assert b'200 OK' in changed
    assert json.loads(changed.partition(b'\r\n\r\n')[2])['applicationSettings']['FFlagExample'] == 'B'
    assert forwarded == b''
    assert duration < 0.2
    assert not modifier.requires_fresh_response()
    new_etag = next(
        line.split(b': ', 1)[1]
        for line in changed.partition(b'\r\n\r\n')[0].split(b'\r\n')
        if line.startswith(b'etag:')
    )
    unchanged, forwarded = _run_client_settings_session(
        modifier, b'', if_none_match=new_etag, cache=cache
    )
    assert b'304 Not Modified' in unchanged
    assert forwarded == b''


def test_local_dynamic_fastflag_cache_revalidates_and_isolates_new_players() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()

    def upstream(base: str) -> bytes:
        body = json.dumps({'applicationSettings': {'Base': base}}).encode('utf-8')
        return (
            b'HTTP/1.1 200 OK\r\n'
            + f'Content-Length: {len(body)}\r\n'.encode('ascii')
            + b'Connection: close\r\n\r\n' + body
        )

    first, _ = _run_client_settings_session(modifier, upstream('first'), cache=cache)
    first_header = first.partition(b'\r\n\r\n')[0]
    etag = next(line.split(b': ', 1)[1] for line in first_header.split(b'\r\n') if line.startswith(b'etag:'))
    key = client_settings_cache_key(
        'clientsettings.roblox.com', '/v2/settings/application/PCDesktopClient', 'GET', {}, b''
    )
    assert key is not None
    snapshot = cache.snapshot(key, modifier.delivery_generation())
    assert snapshot is not None
    snapshot.checked_at -= 121.0
    new_version, forwarded = _run_client_settings_session(
        modifier, upstream('second'), if_none_match=etag, cache=cache
    )
    assert b'if-none-match' not in forwarded.lower()
    assert json.loads(new_version.partition(b'\r\n\r\n')[2])['applicationSettings']['Base'] == 'second'
    unchanged, forwarded = _run_client_settings_session(modifier, b'', cache=cache)
    assert json.loads(unchanged.partition(b'\r\n\r\n')[2])['applicationSettings']['Base'] == 'second'
    assert forwarded == b''

    modifier.prepare_for_player_launch()
    relaunched, forwarded = _run_client_settings_session(
        modifier, upstream('third'), cache=cache
    )
    assert b'GET /v2/settings/application/PCDesktopClient' in forwarded
    assert json.loads(relaunched.partition(b'\r\n\r\n')[2])['applicationSettings']['Base'] == 'third'


def test_local_dynamic_fastflag_cache_does_not_commit_on_failed_delivery() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    body = b'{"applicationSettings":{"Base":"original"}}'
    upstream = (
        b'HTTP/1.1 200 OK\r\n' + f'Content-Length: {len(body)}\r\n'.encode()
        + b'Connection: close\r\n\r\n' + body
    )
    _run_client_settings_session(modifier, upstream, cache=cache)
    key = client_settings_cache_key(
        'clientsettings.roblox.com', '/v2/settings/application/PCDesktopClient', 'GET', {}, b''
    )
    assert key is not None
    original = cache.snapshot(key, modifier.delivery_generation())
    assert original is not None
    config.custom_fflags['FFlagExample'] = 'False'
    _run_client_settings_session(modifier, b'', cache=cache, client_drain_failure=True)
    assert modifier.requires_fresh_response()
    assert cache.snapshot(key, modifier.delivery_generation()) is original
    delivered, forwarded = _run_client_settings_session(modifier, b'', cache=cache)
    assert forwarded == b''
    assert json.loads(delivered.partition(b'\r\n\r\n')[2])['applicationSettings']['FFlagExample'] == 'False'
    assert not modifier.requires_fresh_response()




def test_parsed_clientsettings_cache_reuses_pristine_document_across_toggles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.proxy.addons.custom_fflags import CLIENT_SETTINGS_PARSED_CACHE_MAX_ENTRIES

    assert CLIENT_SETTINGS_PARSED_CACHE_MAX_ENTRIES == 2
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagToggle': 'One'})
    modifier = CustomFFlagModifier(config)
    path = '/settings/application/PCDesktopClient'
    upstream = json.dumps(
        {
            'applicationSettings': {'FFlagToggle': 'Upstream', 'Unrelated': {'nested': [1, 2]}},
            'metadata': {'leave': ['value']},
        }
    ).encode()
    decode_calls: list[bytes] = []
    original_loads = custom_fflags_module.json.loads

    def tracked_loads(body: bytes, **kwargs: object) -> object:
        decode_calls.append(body)
        return original_loads(body, **kwargs)

    monkeypatch.setattr(custom_fflags_module.json, 'loads', tracked_loads)
    one, _ = modifier.modify_response_with_delivery(path, upstream)
    config.custom_fflags = {'FFlagToggle': 'Two'}
    two, _ = modifier.modify_response_with_delivery(path, upstream)
    config.custom_fflags = {}
    none, _ = modifier.modify_response_with_delivery(path, upstream)
    assert len(decode_calls) == 1
    assert one != two != none
    assert original_loads(one)['applicationSettings']['FFlagToggle'] == 'One'
    assert original_loads(two)['applicationSettings']['FFlagToggle'] == 'Two'
    assert original_loads(none)['applicationSettings']['FFlagToggle'] == 'Upstream'
    assert original_loads(none)['metadata'] == {'leave': ['value']}
    assert upstream == json.dumps(
        {
            'applicationSettings': {'FFlagToggle': 'Upstream', 'Unrelated': {'nested': [1, 2]}},
            'metadata': {'leave': ['value']},
        }
    ).encode()


def test_parsed_clientsettings_cache_invalidates_on_upstream_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagToggle': 'One'})
    modifier = CustomFFlagModifier(config)
    path = '/settings/application/PCDesktopClient'
    upstream_a = b'{"applicationSettings":{"FFlagToggle":"OriginalA","Other":"A"}}'
    upstream_b = b'{"applicationSettings":{"FFlagToggle":"OriginalB","Other":"B"}}'
    upstream_c = b'{"applicationSettings":{"FFlagToggle":"OriginalC","Other":"C"}}'
    original_loads = custom_fflags_module.json.loads
    calls: list[bytes] = []

    def tracked_loads(body: bytes, **kwargs: object) -> object:
        calls.append(body)
        return original_loads(body, **kwargs)

    monkeypatch.setattr(custom_fflags_module.json, 'loads', tracked_loads)
    for body in (upstream_a, upstream_a, upstream_b, upstream_b, upstream_c, upstream_a):
        result, _ = modifier.modify_response_with_delivery(path, body)
        assert original_loads(result)['applicationSettings']['Other'] == chr(
            ord('A') + (upstream_a, upstream_b, upstream_c).index(body)
        )
    # A is evicted when the third source representation is cached
    assert calls == [upstream_a, upstream_b, upstream_c, upstream_a]


def test_fast_json_serializer_preserves_unrelated_nested_values() -> None:
    modifier = CustomFFlagModifier(
        SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'New'})
    )
    payload = {
        'applicationSettings': {'FFlagExample': 'Old', 'Other': ['你好', {'nested': True}]},
        'metadata': {'number': 7, 'fraction': 0.25, 'empty': None},
    }
    original = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    modified, signature = modifier.modify_response_with_delivery(
        '/settings/application/PCDesktopClient', original
    )
    assert signature is not None
    payload['applicationSettings']['FFlagExample'] = 'New'
    payload['applicationSettings'][DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] = '0'
    assert json.loads(modified) == payload
    assert modified != original


def test_fast_json_serializer_falls_back_without_losing_large_integers() -> None:
    modifier = CustomFFlagModifier(
        SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'New'})
    )
    giant = 2**100 + 12345
    original = (
        b'{"applicationSettings":{"FFlagExample":"Old","Giant":'
        + str(giant).encode('ascii')
        + b'},"other":{"number":3}}'
    )
    modified, _signature = modifier.modify_response_with_delivery(
        '/settings/application/PCDesktopClient', original
    )
    value = json.loads(modified)
    assert value['applicationSettings']['Giant'] == giant
    assert value['other'] == {'number': 3}
    assert value['applicationSettings']['FFlagExample'] == 'New'


def test_fast_json_serializer_preserves_legacy_nonstandard_constants() -> None:
    modifier = CustomFFlagModifier(
        SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'New'})
    )
    original = (
        b'{"applicationSettings":{"FFlagExample":"Old","Legacy":NaN},'
        b'"other":{"positive":Infinity,"negative":-Infinity}}'
    )
    modified, _signature = modifier.modify_response_with_delivery(
        '/settings/application/PCDesktopClient', original
    )
    assert b'NaN' in modified
    assert b'Infinity' in modified
    value = json.loads(modified)
    assert value['applicationSettings']['FFlagExample'] == 'New'
    assert str(value['applicationSettings']['Legacy']) == 'nan'
    assert value['other']['positive'] == float('inf')
    assert value['other']['negative'] == float('-inf')


def test_fast_json_serializer_rejects_invalid_root_shapes_unchanged() -> None:
    modifier = CustomFFlagModifier(
        SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'New'})
    )
    for malformed in (b'[]', b'null', b'{"applicationSettings":[]}', b'{"different":{}}'):
        result, signature = modifier.modify_response_with_delivery(
            '/settings/application/PCDesktopClient', malformed
        )
        assert result == malformed
        assert signature is None


def test_normalize_custom_fflags_matches_roblox_string_values() -> None:
    assert normalize_custom_fflags(
        {
            'DFIntTaskSchedulerTargetFps': 20,
            'FFlagExample': True,
            'DFFlagOther': False,
            'FStringValue': 'unchanged',
            'bad': ['nested'],
            '': 'empty name',
        }
    ) == {
        'DFIntTaskSchedulerTargetFps': '20',
        'FFlagExample': 'True',
        'DFFlagOther': 'False',
        'FStringValue': 'unchanged',
    }


def test_runtime_flags_skip_individually_disabled_custom_fflags() -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'FFlagEnabled': 'True', 'FFlagDisabled': 'False'},
        custom_fflag_disabled=['FFlagDisabled'],
    )

    flags = CustomFFlagModifier(config).runtime_flags()

    assert flags['FFlagEnabled'] == 'True'
    assert 'FFlagDisabled' not in flags


def test_modifier_merges_all_platform_application_settings() -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'DFIntTaskSchedulerTargetFps': '20'},
    )
    modifier = CustomFFlagModifier(config)
    original = json.dumps(
        {'applicationSettings': {'DFIntTaskSchedulerTargetFps': '60', 'Existing': 'True'}}
    ).encode()

    modified = json.loads(
        modifier.modify_response(
            '/v2/settings-compressed/application/PCDesktopClient.zst', original
        )
    )

    assert modified['applicationSettings']['DFIntTaskSchedulerTargetFps'] == '20'
    assert modified['applicationSettings'][DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] == '0'
    assert modified['applicationSettings']['Existing'] == 'True'
    android = json.loads(
        modifier.modify_response('/v2/settings/application/GoogleAndroidApp', original)
    )
    assert android['applicationSettings']['DFIntTaskSchedulerTargetFps'] == '20'
    assert modifier.modify_response('/v2/client-version/WindowsPlayer', original) == original


def test_modifier_always_enforces_fast_dynamic_reload_without_saving_it() -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG: '120'},
    )
    modifier = CustomFFlagModifier(config)
    original = b'{"applicationSettings":{"Existing":"True"}}'

    modified = json.loads(
        modifier.modify_response('/v2/settings/application/PCDesktopClient', original)
    )

    assert modified['applicationSettings'][DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] == '0'
    assert config.custom_fflags[DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] == '120'


def test_modifier_primes_the_uncompressed_windows_flag_cache(tmp_path: Path) -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'DFIntTaskSchedulerTargetFps': '37'},
    )
    cache_path = tmp_path / 'flag_cache.dat'
    cache_path.write_bytes(
        b'\x00\x00\x00\x00\x00' + json.dumps({'applicationSettings': {'Existing': 'True'}}).encode()
    )
    modifier = CustomFFlagModifier(config, flag_cache_path=cache_path)

    assert modifier.prime_windows_flag_cache()

    assert cache_path.read_bytes()[:5] == b'\x00\x00\x00\x00\x00'
    payload = json.loads(cache_path.read_bytes()[5:])
    assert payload['applicationSettings']['Existing'] == 'True'
    assert payload['applicationSettings']['DFIntTaskSchedulerTargetFps'] == '37'
    assert payload['applicationSettings'][DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] == '0'
    assert DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG not in config.custom_fflags


def test_modifier_removes_disabled_override_from_windows_flag_cache(tmp_path: Path) -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'FFlagFleasionGateMarker': 'True'},
        custom_fflag_disabled=[],
    )
    cache_path = tmp_path / 'flag_cache.dat'
    cache_path.write_bytes(
        b'\x00\x00\x00\x00\x00' + json.dumps({'applicationSettings': {'Existing': 'True'}}).encode()
    )
    modifier = CustomFFlagModifier(config, flag_cache_path=cache_path)

    assert modifier.prime_windows_flag_cache()
    config.custom_fflag_disabled = ['FFlagFleasionGateMarker']
    assert modifier.prime_windows_flag_cache()

    payload = json.loads(cache_path.read_bytes()[5:])['applicationSettings']
    assert 'FFlagFleasionGateMarker' not in payload
    assert payload[DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] == '0'


def test_modifier_removes_all_saved_overrides_when_windows_feature_is_disabled(
    tmp_path: Path,
) -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'FFlagFleasionGateMarker': 'True'},
        custom_fflag_disabled=[],
    )
    cache_path = tmp_path / 'flag_cache.dat'
    cache_path.write_bytes(
        b'\x00\x00\x00\x00\x00' + json.dumps({'applicationSettings': {'Existing': 'True'}}).encode()
    )
    modifier = CustomFFlagModifier(config, flag_cache_path=cache_path)

    assert modifier.prime_windows_flag_cache()
    config.custom_fflags_enabled = False
    assert modifier.prime_windows_flag_cache()

    payload = json.loads(cache_path.read_bytes()[5:])['applicationSettings']
    assert payload == {
        'Existing': 'True',
    }


def test_macos_custom_flags_are_only_delivered_through_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(custom_fflags_module, 'IS_WINDOWS', False)
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'DFFlagDebugDrawBroadPhaseAABBs': 'True', 'FFlagExample': 'False'},
    )
    settings = tmp_path / 'Roblox.app' / 'Contents' / 'Resources' / 'ClientSettings' / 'ClientAppSettings.json'
    settings.parent.mkdir(parents=True)
    settings.write_text('{"Existing": "True"}', encoding='utf-8')
    before = settings.read_bytes()
    modifier = CustomFFlagModifier(config)

    assert not modifier.prime_startup_flag_cache()
    assert settings.read_bytes() == before

    original = b'{"applicationSettings":{"Existing":"True"}}'
    rewritten = json.loads(modifier.modify_response('/v2/settings/application/PCDesktopClient', original))
    assert rewritten['applicationSettings'] == {
        'Existing': 'True',
        'DFFlagDebugDrawBroadPhaseAABBs': 'True',
        'FFlagExample': 'False',
        DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG: '0',
    }
    assert settings.read_bytes() == before


def test_macos_custom_flag_changes_and_disabling_never_edit_local_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(custom_fflags_module, 'IS_WINDOWS', False)
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'FFlagExample': 'True'},
    )
    settings = tmp_path / 'Roblox.app' / 'Contents' / 'Resources' / 'ClientSettings' / 'ClientAppSettings.json'
    settings.parent.mkdir(parents=True)
    settings.write_text('{"FFlagAllowlistedPreset": "True"}', encoding='utf-8')
    before = settings.read_bytes()
    modifier = CustomFFlagModifier(config)

    assert not modifier.prime_startup_flag_cache()
    config.custom_fflags = {'FFlagExample': 'False'}
    assert not modifier.prime_startup_flag_cache()
    config.custom_fflags_enabled = False
    assert not modifier.prime_startup_flag_cache()
    assert settings.read_bytes() == before
    assert not (tmp_path / 'flag_cache.dat').exists()


def test_modifier_does_not_replace_an_unknown_compressed_flag_cache(tmp_path: Path) -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={})
    cache_path = tmp_path / 'flag_cache.dat'
    original = b'\x00\x00\x00\x00\x01compressed'
    cache_path.write_bytes(original)

    assert not CustomFFlagModifier(config, flag_cache_path=cache_path).prime_windows_flag_cache()
    assert cache_path.read_bytes() == original


def test_modifier_requests_fresh_responses_until_each_flag_set_is_delivered() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)

    assert modifier.requires_fresh_response()
    assert modifier.requires_fresh_response()

    modifier.note_response_success()
    assert not modifier.requires_fresh_response()

    config.custom_fflags['FFlagExample'] = 'False'
    assert modifier.requires_fresh_response()


def test_modifier_requests_a_fresh_response_again_after_player_relaunch() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)

    assert modifier.requires_fresh_response()
    modifier.note_response_success()
    assert not modifier.requires_fresh_response()

    modifier.prepare_for_player_launch()

    assert modifier.requires_fresh_response()


def test_late_response_from_previous_player_cannot_satisfy_new_launch() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    old_generation = modifier.delivery_generation()

    assert modifier.note_response_success(generation=old_generation)
    assert not modifier.requires_fresh_response()

    modifier.prepare_for_player_launch()
    assert modifier.requires_fresh_response()

    assert not modifier.note_response_success(generation=old_generation)
    assert modifier.requires_fresh_response()


def test_delivery_generation_check_and_commit_are_atomic(monkeypatch: pytest.MonkeyPatch) -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    generation = modifier.delivery_generation()
    signature = _modifier_flag_signature(modifier, modifier.runtime_flags())
    entered_commit = threading.Event()
    release_commit = threading.Event()
    prepare_done = threading.Event()
    results: list[bool] = []
    real_monotonic = custom_fflags_module.time.monotonic

    def blocking_monotonic() -> float:
        entered_commit.set()
        assert release_commit.wait(1.0)
        return real_monotonic()

    monkeypatch.setattr(custom_fflags_module.time, 'monotonic', blocking_monotonic)

    note_thread = threading.Thread(
        target=lambda: results.append(
            modifier.note_response_success(signature, generation=generation)
        )
    )
    note_thread.start()
    assert entered_commit.wait(1.0)

    def prepare_launch() -> None:
        modifier.prepare_for_player_launch()
        prepare_done.set()

    prepare_thread = threading.Thread(target=prepare_launch)
    prepare_thread.start()
    assert not prepare_done.wait(0.05)

    release_commit.set()
    note_thread.join(1.0)
    prepare_thread.join(1.0)

    assert not note_thread.is_alive()
    assert not prepare_thread.is_alive()
    assert results == [True]
    assert prepare_done.is_set()
    assert modifier.requires_fresh_response()


def test_modifier_reloads_saved_flags_without_restarting_the_proxy(tmp_path: Path) -> None:
    settings_path = tmp_path / 'settings.json'
    settings_path.write_text(
        json.dumps(
            {
                'custom_fflags_enabled': True,
                'custom_fflags': {'DFFlagDebugDrawBroadPhaseAABBs': 'True'},
            }
        ),
        encoding='utf-8',
    )
    config = SimpleNamespace(custom_fflags_enabled=False, custom_fflags={})
    modifier = CustomFFlagModifier(config, settings_path=settings_path)

    assert modifier.is_enabled()
    assert modifier.runtime_flags()['DFFlagDebugDrawBroadPhaseAABBs'] == 'True'
    assert modifier.requires_fresh_response()
    modifier.note_response_success()
    assert not modifier.requires_fresh_response()

    settings_path.write_text(
        json.dumps(
            {
                'custom_fflags_enabled': True,
                'custom_fflags': {'DFFlagDebugDrawBroadPhaseAABBs': 'False'},
            }
        ),
        encoding='utf-8',
    )

    assert modifier.runtime_flags()['DFFlagDebugDrawBroadPhaseAABBs'] == 'False'
    assert modifier.requires_fresh_response()


def test_proxy_applies_custom_fflags_when_enabled_while_request_is_in_flight() -> None:
    config = SimpleNamespace(custom_fflags_enabled=False, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )

    client_response, _upstream_request = _run_client_settings_session(
        modifier,
        response,
        on_connect=lambda: setattr(config, 'custom_fflags_enabled', True),
    )

    delivered = json.loads(client_response.split(b'\r\n\r\n', 1)[1])['applicationSettings']
    assert delivered['FFlagExample'] == 'True'
    assert delivered[DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG] == '0'
    assert not modifier.requires_fresh_response()


def test_proxy_logs_empty_2xx_client_settings_responses_as_delivery_failures() -> None:
    for status_line, status_code in ((b'200 OK', 200), (b'204 No Content', 204)):
        config = SimpleNamespace(
            custom_fflags_enabled=True,
            custom_fflags={'FFlagExample': 'True'},
        )
        modifier = CustomFFlagModifier(config)
        failures: list[tuple[str, str]] = []

        def _capture_failure(key: str, message: str) -> None:
            failures.append((key, message))

        modifier.log_response_failure = _capture_failure

        _run_client_settings_session(
            modifier,
            b'HTTP/1.1 ' + status_line + b'\r\nContent-Length: 0\r\nConnection: close\r\n\r\n',
        )

        assert failures == [
            (
                'empty-success',
                (
                    f'ClientSettings upstream returned HTTP {status_code} with an empty body; '
                    'response left unchanged'
                ),
            )
        ]
        assert modifier.requires_fresh_response()


def test_proxy_counts_already_correct_client_settings_response_as_success() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = json.dumps(
        {
            'applicationSettings': {
                'FFlagExample': 'True',
                DYNAMIC_VARIABLE_RELOAD_INTERVAL_FLAG: '0',
            }
        },
        separators=(',', ':'),
    ).encode('utf-8')
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )

    client_response, _upstream_request = _run_client_settings_session(modifier, response)

    assert client_response.endswith(body)
    assert not modifier.requires_fresh_response()


def test_failed_fresh_response_keeps_next_conditional_request_armed() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)

    _client_response, first_request = _run_client_settings_session(
        modifier,
        b'HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n',
        conditional=True,
    )
    assert b'if-none-match' not in first_request.lower()
    assert modifier.requires_fresh_response()

    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )
    _client_response, second_request = _run_client_settings_session(
        modifier,
        response,
        conditional=True,
    )

    assert b'if-none-match' not in second_request.lower()
    assert not modifier.requires_fresh_response()


def test_dropped_intercepted_client_settings_response_keeps_freshness_armed() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )

    client_response, _upstream_request = _run_client_settings_session(
        modifier,
        response,
        intercept_response_action='drop',
    )

    assert client_response == b''
    assert modifier.requires_fresh_response()


def test_forwarded_intercepted_client_settings_response_acknowledges_delivery() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )

    client_response, _upstream_request = _run_client_settings_session(
        modifier,
        response,
        intercept_response_action='forward',
    )

    delivered = json.loads(client_response.split(b'\r\n\r\n', 1)[1])['applicationSettings']
    assert delivered['FFlagExample'] == 'True'
    assert not modifier.requires_fresh_response()


def test_auto_replace_that_changes_injected_flag_keeps_freshness_armed() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )
    rules = [
        {
            'enabled': True,
            'direction': 'response',
            'type': 'plain',
            'host_filter': 'clientsettings',
            'match': '"FFlagExample":"True"',
            'replacement': '"FFlagExample":"False"',
        }
    ]

    client_response, _upstream_request = _run_client_settings_session(
        modifier,
        response,
        auto_replace_rules=rules,
    )

    delivered = json.loads(client_response.split(b'\r\n\r\n', 1)[1])['applicationSettings']
    assert delivered['FFlagExample'] == 'False'
    assert modifier.requires_fresh_response()


def test_client_disconnect_before_drain_keeps_freshness_armed() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )

    _run_client_settings_session(
        modifier,
        response,
        client_drain_failure=True,
    )

    assert modifier.requires_fresh_response()


def test_request_started_before_launch_generation_bump_cannot_satisfy_new_player() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: close\r\n\r\n'
        + body
    )

    client_response, _upstream_request = _run_client_settings_session(
        modifier,
        response,
        on_connect=modifier.prepare_for_player_launch,
    )

    delivered = json.loads(client_response.split(b'\r\n\r\n', 1)[1])['applicationSettings']
    assert delivered['FFlagExample'] == 'True'
    assert modifier.requires_fresh_response()


def test_fresh_client_settings_request_strips_only_conditional_headers() -> None:
    original = {
        b'accept-encoding': b'dcz',
        b'if-none-match': b'"old-etag"',
        b'if-modified-since': b'last week',
    }

    assert _without_conditional_client_settings_headers(original) == {
        b'accept-encoding': b'dcz',
    }
    assert b'if-none-match' in original


def test_browser_bypass_header_is_never_sent_upstream() -> None:
    original = {
        b'accept-encoding': b'dcz',
        b'x-fleasion-bypass-custom-fflags': b'1',
    }

    assert _without_internal_client_settings_headers(original) == {b'accept-encoding': b'dcz'}
    assert b'x-fleasion-bypass-custom-fflags' in original


def test_modifier_passes_the_windows_bootstrapper_through_unchanged() -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={'DFIntTaskSchedulerTargetFps': '20'},
    )
    modifier = CustomFFlagModifier(config)
    original = b'{"applicationSettings":{"Existing":"True"}}'

    assert not modifier.handles_path('/v2/settings/application/PCClientBootstrapper')
    assert (
        modifier.modify_response('/v2/settings/application/PCClientBootstrapper', original)
        is original
    )


def test_modifier_leaves_configuration_unchanged_when_disabled() -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=False,
        custom_fflags={'DFIntTaskSchedulerTargetFps': '20'},
    )
    modifier = CustomFFlagModifier(config)
    original = b'{"applicationSettings":{"Existing":"True"}}'

    modified = modifier.modify_response('/v2/settings/application/PCDesktopClient', original)
    assert not modifier.is_enabled()
    assert modified == original


def test_proxy_preserves_upstream_certificate_flag_with_custom_flags_off() -> None:
    config = SimpleNamespace(custom_fflags_enabled=False, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    body = b'{"applicationSettings":{"DFFlagHttpUseEmbeddedCaCerts":"True","Existing":"True"}}'
    response = (
        b'HTTP/1.1 200 OK\r\n'
        b'Content-Type: application/json\r\n'
        + f'Content-Length: {len(body)}\r\n\r\n'.encode()
        + body
    )

    delivered, forwarded = _run_client_settings_session(modifier, response, conditional=True)

    payload = json.loads(delivered.split(b'\r\n\r\n', 1)[1])['applicationSettings']
    assert payload == {
        EMBEDDED_CA_FLAG: 'True',
        'Existing': 'True',
    }
    assert b'if-none-match' in forwarded.lower()
    assert delivered.split(b'\r\n\r\n', 1)[1] == body
    assert not modifier.requires_fresh_response()
    assert not config.custom_fflags_enabled
    assert config.custom_fflags == {'FFlagExample': 'True'}


def test_modified_response_removes_body_integrity_headers() -> None:
    response = _build_modified_response(
        b'HTTP/1.1 200 OK',
        {
            b'content-type': b'application/json',
            b'content-encoding': b'zstd',
            b'x-signature-ed25519': b'original-signature',
            b'etag': b'original-etag',
            b'content-md5': b'original-md5',
        },
        b'{}',
    )
    head = response.split(b'\r\n\r\n', 1)[0].lower()

    assert b'content-encoding' not in head
    assert b'x-signature-ed25519' not in head
    assert b'etag' not in head
    assert b'content-md5' not in head
    assert b'content-length: 2' in head


def test_modified_dcz_response_retains_only_the_required_content_encoding() -> None:
    response = _build_modified_response(
        b'HTTP/1.1 200 OK',
        {
            b'content-type': b'application/json',
            b'content-encoding': b'dcz',
            b'x-signature-ed25519': b'original-signature',
            b'etag': b'original-etag',
        },
        b'compressed-with-a-shared-dictionary',
        content_encoding=b'dcz',
    )
    head = response.split(b'\r\n\r\n', 1)[0].lower()

    assert head.count(b'content-encoding: dcz') == 1
    assert b'x-signature-ed25519' not in head
    assert b'etag' not in head


def test_current_zstd_response_shape_can_be_decompressed_and_modified() -> None:
    plain = b'{"applicationSettings":{"Existing":"True"}}'
    compressed = zstd_compress(plain)
    decoded = _decompress_body(compressed, {b'content-encoding': b'zstd'})

    assert decoded == plain


def test_dcz_round_trip_uses_the_client_dictionary_and_extracts_its_hash() -> None:
    dictionary = b'custom fast flag dictionary ' * 100
    plain = b'{"applicationSettings":{"FFlagDebugSkyGray":"True"}}'

    compressed = _compress_dcz(plain, dictionary)

    assert compressed is not None
    assert _decompress_dcz(compressed, dictionary) == plain
    assert (
        _dcz_dictionary_sha256(
            '/v2/settings-compressed/application/GoogleAndroidApp/'
            '69341cc9f35ea6437489227f58455ee226e77c469204ec273eb3e4a05e2f947b.dcz?x=1'
        )
        == '69341cc9f35ea6437489227f58455ee226e77c469204ec273eb3e4a05e2f947b'
    )
    assert _dcz_dictionary_sha256('/v2/client-version/WindowsPlayer') is None


def test_windows_custom_fflags_intercept_clientsettings_before_player_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(proxy_master, 'IS_WINDOWS', True)

    proxy = _TestProxyMaster.__new__(_TestProxyMaster)
    settings: dict[str, object] = {}
    _set_test_attr(proxy, 'config_manager', SimpleNamespace(settings=settings))
    _set_test_attr(proxy, 'username_spoofer', SimpleNamespace(is_enabled=lambda: False))
    _set_test_attr(proxy, 'custom_fflag_modifier', SimpleNamespace(is_enabled=lambda: True))
    _set_test_attr(proxy, '_roblox_player_running', value=False)

    assert proxy.desired_intercept_hosts() == (
        set(BASE_INTERCEPT_HOSTS) | set(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
    )


def test_master_primes_custom_flag_cache_only_while_player_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    proxy = _TestProxyMaster.__new__(_TestProxyMaster)
    modifier = SimpleNamespace(
        is_enabled=lambda: True,
        prime_windows_flag_cache=lambda: calls.append('primed') or True,
    )
    _set_test_attr(proxy, 'custom_fflag_modifier', modifier)

    monkeypatch.setattr(proxy_master, 'is_roblox_running', lambda: False)
    assert proxy.prime_custom_fflag_cache()
    assert calls == ['primed']

    monkeypatch.setattr(proxy_master, 'is_roblox_running', lambda: True)
    assert not proxy.prime_custom_fflag_cache()
    assert calls == ['primed']


def test_master_launch_preparation_seeds_startup_flags_before_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    proxy = _TestProxyMaster.__new__(_TestProxyMaster)
    modifier = SimpleNamespace(
        is_enabled=lambda: True,
        prepare_for_player_launch=lambda: calls.append('armed'),
        prime_startup_flag_cache=lambda: calls.append('seeded') or True,
    )
    _set_test_attr(proxy, 'custom_fflag_modifier', modifier)

    def _discard_log(_category: str, _message: str) -> None:
        pass

    monkeypatch.setattr(proxy_master, 'log_buffer', SimpleNamespace(log=_discard_log))

    proxy.prepare_custom_fflags_for_player_launch()

    assert calls == ['armed', 'seeded']


def test_master_launch_preparation_cleans_startup_cache_when_custom_flags_are_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    proxy = _TestProxyMaster.__new__(_TestProxyMaster)
    modifier = SimpleNamespace(
        is_enabled=lambda: False,
        prepare_for_player_launch=lambda: calls.append('armed'),
        prime_startup_flag_cache=lambda: calls.append('seeded') or True,
    )
    _set_test_attr(proxy, 'custom_fflag_modifier', modifier)

    proxy.prepare_custom_fflags_for_player_launch()

    assert calls == ['seeded']


def test_master_rearms_delivery_after_outgoing_player_stops() -> None:
    calls: list[str] = []
    proxy = _TestProxyMaster.__new__(_TestProxyMaster)
    modifier = SimpleNamespace(
        is_enabled=lambda: True,
        prepare_for_player_launch=lambda: calls.append('rearmed'),
    )
    _set_test_attr(proxy, 'custom_fflag_modifier', modifier)

    proxy.rearm_custom_fflag_delivery_for_player_launch()

    assert calls == ['rearmed']


def test_successful_client_settings_injection_does_not_log_per_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def _capture_log(category: str, message: str) -> None:
        calls.append((category, message))

    monkeypatch.setattr(custom_fflags_module.log_buffer, 'log', _capture_log)
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    original = b'{"applicationSettings":{"Existing":"True"}}'

    modified = modifier.modify_response('/v2/settings/application/PCDesktopClient', original)

    assert modified != original
    assert calls == []


def test_repeated_client_settings_failures_are_rate_limited_and_report_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    now = [100.0]

    def _capture_log(category: str, message: str) -> None:
        calls.append((category, message))

    monkeypatch.setattr(custom_fflags_module.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(custom_fflags_module.log_buffer, 'log', _capture_log)
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)

    bad = b'not-json'
    modifier.modify_response('/v2/settings/application/PCDesktopClient', bad)
    now[0] = 101.0
    modifier.modify_response('/v2/settings/application/PCDesktopClient', bad)
    now[0] = 131.0
    modifier.modify_response('/v2/settings/application/PCDesktopClient', bad)

    assert len(calls) == 2
    assert 'Could not decode ClientSettings response' in calls[0][1]
    assert 'no successfully delivered ClientSettings response for 31s' in calls[1][1]


def test_successful_client_settings_response_resets_failure_stall_timer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    now = [200.0]

    def _capture_log(category: str, message: str) -> None:
        calls.append((category, message))

    monkeypatch.setattr(custom_fflags_module.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(custom_fflags_module.log_buffer, 'log', _capture_log)
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)

    modifier.log_response_failure('decode', 'first failure')
    now[0] = 220.0
    modifier.note_response_success()
    now[0] = 225.0
    modifier.log_response_failure('decode', 'second failure')

    assert len(calls) == 2
    assert calls[1][1] == 'second failure'


def test_runtime_flags_skip_members_of_disabled_fastflag_folders() -> None:
    config = SimpleNamespace(
        custom_fflags_enabled=True,
        custom_fflags={
            'FFlagFolderMember': 'True',
            'FFlagStillEnabled': 'False',
        },
        custom_fflag_disabled=[],
        custom_fflag_folders={'Visual': ['FFlagFolderMember']},
        custom_fflag_disabled_folders=['Visual'],
    )

    flags = CustomFFlagModifier(config).runtime_flags()

    assert 'FFlagFolderMember' not in flags
    assert flags['FFlagStillEnabled'] == 'False'


def test_cached_unconditional_zstd_requests_are_rate_limited() -> None:
    """Reproduce repeated GoogleAndroidApp.zst GETs without validators."""
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    path = '/v2/settings-compressed/application/GoogleAndroidApp.zst'
    original = b'{"applicationSettings":{"FFlagExample":"Upstream","Base":"Ok"}}'
    compressed = zstd_compress(original)
    upstream = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(compressed)}\r\n'.encode('ascii')
        + b'Content-Encoding: zstd\r\nCache-Control: public\r\n'
        + b'Connection: close\r\n\r\n'
        + compressed
    )
    initial, forwarded = _run_client_settings_session(
        modifier, upstream, cache=cache, path_override=path
    )
    assert initial.startswith(b'HTTP/1.1 200 OK') and forwarded
    for _ in range(8):
        started = time.monotonic()
        reply, forwarded = _run_client_settings_session(
            modifier, b'', cache=cache, path_override=path,
            local_hold_seconds=0.045,
        )
        elapsed = time.monotonic() - started
        assert 0.035 <= elapsed < 0.3, f'Unconditional cached request took {elapsed:.4f}s'
        assert reply.startswith(b'HTTP/1.1 200 OK')
        assert forwarded == b''
        response_body = reply.partition(b'\r\n\r\n')[2]
        decoded = _decompress_body(response_body, {b'content-encoding': b'zstd'})
        assert json.loads(decoded)['applicationSettings']['FFlagExample'] == 'True'


def test_cached_unconditional_request_wakes_when_a_flag_changes() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    body = b'{"applicationSettings":{"FFlagExample":"Upstream"}}'
    upstream = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Cache-Control: public\r\nConnection: close\r\n\r\n'
        + body
    )
    initial, _ = _run_client_settings_session(modifier, upstream, cache=cache)
    assert initial.startswith(b'HTTP/1.1 200 OK')
    started = time.monotonic()
    changed, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, local_hold_seconds=0.25,
        on_hold=lambda: (
            config.custom_fflags.update({'FFlagExample': 'False'}),
            modifier.change_signal.notify(),
        ),
        hold_change_after=0.025,
    )
    elapsed = time.monotonic() - started
    assert changed.startswith(b'HTTP/1.1 200 OK') and forwarded == b''
    assert 0.02 <= elapsed < 0.17
    assert json.loads(changed.partition(b'\r\n\r\n')[2])['applicationSettings'][
        'FFlagExample'
    ] == 'False'
    assert not modifier.requires_fresh_response()


def test_stale_conditional_validator_gets_immediate_cached_full_response() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    body = b'{"applicationSettings":{"FFlagExample":"Upstream"}}'
    upstream = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Cache-Control: public\r\n'
        + b'Last-Modified: Wed, 03 Dec 2025 10:00:00 GMT\r\n'
        + b'X-Signature-Ed25519: signed-placeholder\r\n'
        + b'Connection: close\r\n\r\n'
        + body
    )
    first, _ = _run_client_settings_session(modifier, upstream, cache=cache)
    assert first.startswith(b'HTTP/1.1 200 OK')
    # The client explicitly says it has an obsolete representation
    for headers in (
        {b'if-none-match': b'"obsolete-version"'},
        {b'if-modified-since': b'Tue, 02 Dec 2025 10:00:00 GMT'},
    ):
        started = time.monotonic()
        fresh, forwarded = _run_client_settings_session(
            modifier, b'', extra_headers=headers, cache=cache,
            local_hold_seconds=0.15,
        )
        assert time.monotonic() - started < 0.1
        assert fresh.startswith(b'HTTP/1.1 200 OK') and forwarded == b''


def test_matching_signed_last_modified_304_is_still_long_polled() -> None:
    config = SimpleNamespace(custom_fflags_enabled=True, custom_fflags={'FFlagExample': 'True'})
    modifier = CustomFFlagModifier(config)
    cache = ClientSettingsLocalCache()
    body = b'{"applicationSettings":{"FFlagExample":"Upstream"}}'
    last_modified = b'Wed, 03 Dec 2025 10:00:00 GMT'
    upstream = (
        b'HTTP/1.1 200 OK\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Cache-Control: public\r\nLast-Modified: '
        + last_modified
        + b'\r\nX-Signature-Ed25519: signed-placeholder'
        + b'\r\nConnection: close\r\n\r\n' + body
    )
    first, _ = _run_client_settings_session(modifier, upstream, cache=cache)
    assert first.startswith(b'HTTP/1.1 200 OK')
    started = time.monotonic()
    reply, forwarded = _run_client_settings_session(
        modifier, b'', cache=cache, local_hold_seconds=0.08,
        extra_headers={b'if-modified-since': last_modified},
    )
    elapsed = time.monotonic() - started
    # Signed matching Last-Modified replies must still be held before 304
    assert 0.07 <= elapsed < 0.3
    assert reply.startswith(b'HTTP/1.1 304 Not Modified') and forwarded == b''
