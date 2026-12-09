"""End-to-end coverage for HTTP session branches, driven through public proxy entry points."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import TYPE_CHECKING, Self, cast

from fleasion.proxy.flow import ProxyFlow
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.upstream import UpstreamConnectResult
from fleasion.utils.certs import generate_ca, generate_host_cert, generate_multi_host_cert

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path
    from types import TracebackType

    from fleasion.config.manager import ConfigManager
    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.cache_scraper import CacheScraper

    type _Upstream = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

_ASSET_HOST = 'assetdelivery.roblox.com'
_CDN_HOST = 'fts.rbxcdn.com'
_PROFILE_HOST = 'apis.roblox.com'
_HEADERS_END = b'\r\n\r\n'


#
# Harness
#


def _stripper(maps: ReplacementMaps) -> TextureStripper:
    config = SimpleNamespace(get_all_replacements=lambda: maps, enabled_configs=['Default'])
    return TextureStripper(cast('ConfigManager', config))


def _response(body: bytes, *, status: str = '200 OK', content_type: str = 'application/json') -> bytes:
    return (
        f'HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n'
        f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode()
        + body
    )


def _request(method: str, host: str, path: str, body: bytes = b'', *extra: str) -> bytes:
    headers = ''.join(f'{line}\r\n' for line in extra)
    return (
        f'{method} {path} HTTP/1.1\r\nHost: {host}\r\n{headers}'
        f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode()
        + body
    )


def _split(response: bytes) -> tuple[bytes, dict[str, str], bytes]:
    head, _, body = response.partition(_HEADERS_END)
    status, *lines = head.decode('latin-1').split('\r\n')
    headers = {
        name.strip().lower(): value.strip()
        for name, _, value in (line.partition(':') for line in lines)
    }
    return status.encode(), headers, body


async def _read_request(reader: asyncio.StreamReader) -> bytes:
    """Read one request with a Content-Length body, as an upstream would."""
    head = await reader.readuntil(_HEADERS_END)
    length = 0
    for line in head.split(b'\r\n'):
        name, _, value = line.partition(b':')
        if name.strip().lower() == b'content-length':
            length = int(value)
    return head + await reader.readexactly(length)


class _SpliceLoopback:
    """A proxy serving decrypted sessions, each wired to a per-host loopback upstream."""

    def __init__(self, stripper: TextureStripper) -> None:
        TextureStripper.reset_routes()
        self.stripper = stripper
        self.proxy = FleasionProxy(
            texture_stripper=stripper,
            cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
            host_certs={},
            tls_splice=True,
            intercept_hosts={_ASSET_HOST, _CDN_HOST, _PROFILE_HOST},
        )
        self._stack = AsyncExitStack()
        self._sessions: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        for task in self._sessions:
            task.cancel()
        await asyncio.gather(*self._sessions, return_exceptions=True)
        await self._stack.aclose()
        await self.proxy.stop()
        TextureStripper.reset_routes()

    async def _serve(self, handler: _Upstream) -> int:
        server = await asyncio.start_server(handler, '127.0.0.1', 0)
        self._stack.push_async_callback(server.wait_closed)
        self._stack.callback(server.close)
        return cast('list[socket.socket]', server.sockets)[0].getsockname()[1]

    async def connect(
        self, host: str, upstream: _Upstream
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open a client connection whose session forwards *host* to *upstream*."""
        upstream_port = await self._serve(upstream)

        # The proxy side of the connection runs one decrypted session
        async def downstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.current_task()
            if task is not None:
                self._sessions.add(task)
            up_reader, up_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
            try:
                await self.proxy.serve_decrypted_http_session(
                    reader,
                    writer,
                    host,
                    UpstreamConnectResult(
                        reader=up_reader, writer=up_writer, endpoint='loopback', method='test'
                    ),
                )
            finally:
                writer.close()

        proxy_port = await self._serve(downstream)
        reader, writer = await asyncio.open_connection('127.0.0.1', proxy_port)
        self._stack.callback(writer.close)
        return reader, writer

    async def exchange(self, host: str, upstream: _Upstream, request: bytes) -> bytes:
        """Send one request and read the complete response."""
        reader, writer = await self.connect(host, upstream)
        writer.write(request)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=4)


#
# Module API interceptors
#


class _ProfileRewriter:
    """Replaces the response body, noting which request it answered."""

    def __init__(self) -> None:
        self.seen_request: bytes | None = None

    def request(self, flow: ProxyFlow) -> None:
        msg = 'Profile API requests only run response hooks'
        raise AssertionError(msg)

    def response(self, flow: ProxyFlow) -> None:
        assert flow.response is not None
        self.seen_request = flow.request.content
        flow.response.content = b'{"rewritten":true}'


def test_module_interceptors_rewrite_profile_api_responses() -> None:
    rewriter = _ProfileRewriter()

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _read_request(reader)
        writer.write(_response(b'{"profiles":[]}'))
        await writer.drain()
        writer.close()

    async def run() -> bytes:
        async with _SpliceLoopback(_stripper(({}, set(), {}, {}))) as loopback:
            loopback.proxy.set_module_interceptors([rewriter])
            return await loopback.exchange(
                _PROFILE_HOST,
                upstream,
                _request('POST', _PROFILE_HOST, '/v1/user/profiles/get-profiles', b'{"ids":[1]}'),
            )

    status, headers, body = _split(asyncio.run(run()))

    # The interceptor saw the request and its replacement body is framed correctly
    assert status.startswith(b'HTTP/1.1 200')
    assert rewriter.seen_request == b'{"ids":[1]}'
    assert body == b'{"rewritten":true}'
    assert headers['content-length'] == str(len(body))


#
# Asset batches
#


def test_batch_with_unknown_encoding_reaches_roblox_unchanged() -> None:
    received: list[bytes] = []
    upstream_body = b'[{"requestId":"a","location":"https://fts.rbxcdn.com/x"}]'

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await _read_request(reader))
        writer.write(_response(upstream_body))
        await writer.drain()
        writer.close()

    # A rule is active, but an undecodable body must still pass through untouched
    request = _request(
        'POST',
        _ASSET_HOST,
        '/v1/assets/batch',
        b'\x00opaque-brotli',
        'Content-Type: application/json',
        'Content-Encoding: br',
    )

    async def run() -> bytes:
        maps: ReplacementMaps = ({}, set(), {555: 'https://example.net/r.png'}, {})
        async with _SpliceLoopback(_stripper(maps)) as loopback:
            return await loopback.exchange(_ASSET_HOST, upstream, request)

    status, _, body = _split(asyncio.run(run()))
    assert status.startswith(b'HTTP/1.1 200')
    assert body == upstream_body
    assert len(received) == 1
    assert received[0].endswith(b'\x00opaque-brotli')


def test_cdn_request_waits_for_a_batch_still_in_flight() -> None:
    destination = 'https://example.net/replacement.png'
    batch_seen = asyncio.Event()
    release_batch = asyncio.Event()

    # The batch upstream holds its answer until the CDN request is already waiting
    async def batch_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _read_request(reader)
        batch_seen.set()
        await release_batch.wait()
        body = json.dumps(
            [{'requestId': 'a', 'location': f'https://{_CDN_HOST}/original-hash'}]
        ).encode()
        writer.write(_response(body))
        await writer.drain()
        writer.close()

    async def cdn_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _read_request(reader)
        writer.write(_response(b'original', content_type='image/png'))
        await writer.drain()
        writer.close()

    async def run() -> bytes:
        maps: ReplacementMaps = ({}, set(), {555: destination}, {})
        async with _SpliceLoopback(_stripper(maps)) as loopback:
            batch = json.dumps([{'requestId': 'a', 'assetId': 555, 'assetType': 'Image'}])
            batch_reader, batch_writer = await loopback.connect(_ASSET_HOST, batch_upstream)
            batch_writer.write(
                _request(
                    'POST',
                    _ASSET_HOST,
                    '/v1/assets/batch',
                    batch.encode(),
                    'Content-Type: application/json',
                )
            )
            await batch_writer.drain()
            await asyncio.wait_for(batch_seen.wait(), timeout=4)

            # The CDN request arrives before the batch answer publishes its route
            cdn_reader, cdn_writer = await loopback.connect(_CDN_HOST, cdn_upstream)
            cdn_writer.write(_request('GET', _CDN_HOST, '/original-hash'))
            await cdn_writer.drain()
            await asyncio.sleep(0.05)
            release_batch.set()

            await asyncio.wait_for(batch_reader.read(), timeout=4)
            return await asyncio.wait_for(cdn_reader.read(), timeout=4)

    status, headers, _ = _split(asyncio.run(run()))
    assert status.startswith(b'HTTP/1.1 302')
    assert headers['location'] == destination


#
# Upstream failures
#


class _UnreachableHarness:
    """An explicit proxy whose every upstream connection attempt fails."""

    def __init__(self, tmp_path: Path) -> None:
        TextureStripper.reset_routes()
        self.ca, key = generate_ca(tmp_path)
        self.proxy = FleasionProxy(
            texture_stripper=_stripper(({}, set(), {}, {})),
            cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
            host_certs={_ASSET_HOST: generate_host_cert(_ASSET_HOST, self.ca, key, tmp_path)},
            default_cert=generate_multi_host_cert('harness', {_ASSET_HOST}, self.ca, key, tmp_path),
            upstream_endpoints={},
            explicit_proxy=True,
            port=0,
        )
        self.failures: list[str] = []

    async def _connect(self, host: str, **_: object) -> UpstreamConnectResult:
        self.failures.append(host)
        return UpstreamConnectResult(
            reader=None, writer=None, endpoint='stub', method='stub', error='refused'
        )

    async def request(self, path: str) -> bytes:
        self.proxy.__dict__['connect_upstream'] = self._connect
        await self.proxy.start()
        try:
            sockets = cast('list[socket.socket]', getattr(self.proxy.__dict__['_server'], 'sockets'))
            reader, writer = await asyncio.open_connection('127.0.0.1', sockets[0].getsockname()[1])
            writer.write(
                f'CONNECT {_ASSET_HOST}:443 HTTP/1.1\r\nHost: {_ASSET_HOST}:443\r\n\r\n'.encode()
            )
            await writer.drain()
            assert (await reader.readuntil(_HEADERS_END)).startswith(b'HTTP/1.1 200 ')
            await writer.start_tls(
                ssl.create_default_context(cafile=str(self.ca)), server_hostname=_ASSET_HOST
            )
            writer.write(_request('GET', _ASSET_HOST, path))
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), timeout=4)
            writer.close()
            return response
        finally:
            await self.proxy.stop()
            TextureStripper.reset_routes()


def test_unreachable_upstream_answers_with_a_gateway_error(tmp_path: Path) -> None:
    harness = _UnreachableHarness(tmp_path)
    response = asyncio.run(harness.request('/v1/asset?id=1'))
    status, _, body = _split(response)
    assert status.startswith(b'HTTP/1.1 502')
    assert _ASSET_HOST.encode() in body
    assert harness.failures == [_ASSET_HOST]
