"""A HEAD response keeps the file's length across the HTTP/2 bridge."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import ResponseReceived, StreamEnded

from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.transport.upstream import UpstreamConnectResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper

    type _Headers = Sequence[tuple[bytes, bytes]]

# Not wire-preserving, so requests are rebuilt from their parsed headers
_HOST = 'apis.roblox.com'


async def _answer_to_head(response: _Headers) -> list[tuple[bytes, bytes]]:
    """Return the headers the client gets back when Roblox answers with *response*."""
    proxy = FleasionProxy(
        texture_stripper=cast('TextureStripper', SimpleNamespace()),
        cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
        host_certs={},
        tls_splice=True,
        intercept_hosts={_HOST},
    )

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = H2Connection(H2Configuration(client_side=False))
        connection.initiate_connection()
        while data := await reader.read(65536):
            for event in connection.receive_data(data):
                if isinstance(event, StreamEnded):
                    connection.send_headers(event.stream_id, list(response), end_stream=True)
            writer.write(connection.data_to_send())
            await writer.drain()
        writer.close()

    async def bridge(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
        await proxy.serve_decrypted_h2_session(
            reader, writer, _HOST, UpstreamConnectResult(up_reader, up_writer, 'test', 'local')
        )
        up_writer.close()
        writer.close()

    upstream_server = await asyncio.start_server(upstream, '127.0.0.1', 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]
    async with upstream_server, await asyncio.start_server(bridge, '127.0.0.1', 0) as server:
        reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
        client = H2Connection()
        client.initiate_connection()
        request = [
            (b':method', b'HEAD'),
            (b':scheme', b'https'),
            (b':authority', _HOST.encode()),
            (b':path', b'/'),
        ]
        client.send_headers(1, request, end_stream=True)
        answered: list[tuple[bytes, bytes]] = []
        while not answered:
            writer.write(client.data_to_send())
            data = await asyncio.wait_for(reader.read(65536), timeout=5)
            assert data
            for event in client.receive_data(data):
                if isinstance(event, ResponseReceived):
                    answered = list(event.headers)
        writer.close()
    await proxy.stop()
    return answered


def test_head_response_keeps_the_length_of_the_file() -> None:
    answered = asyncio.run(_answer_to_head([(b':status', b'200'), (b'content-length', b'12345')]))
    assert (b'content-length', b'12345') in answered
