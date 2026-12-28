"""Finding out who is signed in never holds up other traffic, or tells anyone but Roblox."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import TYPE_CHECKING, cast

import pytest
import requests
from requests.adapters import HTTPAdapter

from fleasion.proxy.addons import username_spoofer
from fleasion.proxy.addons.username_spoofer import UsernameSpoofer
from fleasion.proxy.http.reader import read_body, read_head
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.transport.upstream import UpstreamConnectResult
from fleasion.utils.roblox import auth as roblox_auth

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper

_JOIN_HOST = 'gamejoin.roblox.com'


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    def cookie(**_kwargs: object) -> str:
        return 'secret'

    monkeypatch.setattr(roblox_auth, 'get_roblosecurity', cookie)
    monkeypatch.setattr(username_spoofer, '_known_user', None, raising=False)


def _fetch_user_id() -> int | None:
    fetch = cast(
        'Callable[[], int | None]', getattr(UsernameSpoofer, '_fetch_authenticated_user_id')
    )
    return fetch()


def _answer(request: requests.PreparedRequest, status: int, body: bytes, location: str = '') -> object:
    response = requests.Response()
    response.status_code = status
    response.url = request.url or ''
    response.request = request
    response.__dict__['_content'] = body
    if location:
        response.headers['Location'] = location
    return response


@pytest.mark.parametrize(
    ('location', 'cookies'),
    [
        ('https://example.com/a', ['.ROBLOSECURITY=secret', None]),
        ('https://roblox.com.example.com/a', ['.ROBLOSECURITY=secret', None]),
        ('https://apis.roblox.com/a', ['.ROBLOSECURITY=secret', '.ROBLOSECURITY=secret']),
    ],
)
def test_a_redirect_only_keeps_the_cookie_on_roblox(
    location: str, cookies: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str | None] = []

    def send(_self: object, request: requests.PreparedRequest, **_kwargs: object) -> object:
        sent.append(cast('str | None', request.headers.get('Cookie')))
        if len(sent) == 1:
            return _answer(request, 302, b'', location)
        return _answer(request, 200, b'{"id": 5}')

    monkeypatch.setattr(HTTPAdapter, 'send', send)

    assert _fetch_user_id() == 5
    assert sent == cookies


def test_the_signed_in_user_is_looked_up_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups: list[str] = []

    def send(_self: object, request: requests.PreparedRequest, **_kwargs: object) -> object:
        lookups.append(request.url or '')
        failed = len(lookups) == 1
        return _answer(request, 503 if failed else 200, b'{"id": 5}')

    monkeypatch.setattr(HTTPAdapter, 'send', send)

    # A failure is not remembered
    assert [_fetch_user_id() for _ in range(3)] == [None, 5, 5]
    assert len(lookups) == 2


def test_other_traffic_moves_while_a_join_waits_for_the_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looking_up, answer = threading.Event(), threading.Event()

    def slow_lookup() -> int:
        looking_up.set()
        assert answer.wait(5)
        return 5

    monkeypatch.setattr(UsernameSpoofer, '_fetch_authenticated_user_id', staticmethod(slow_lookup))
    spoofer = UsernameSpoofer()
    spoofer.set_runtime_state({'self_game_creator': True})

    async def run() -> bytes:
        proxy = FleasionProxy(
            texture_stripper=cast('TextureStripper', object()),
            cache_scraper=cast('CacheScraper', object()),
            host_certs={},
            tls_splice=True,
            intercept_hosts={_JOIN_HOST},
        )
        proxy.module_interceptors.append(spoofer)

        async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await read_head(reader)
            body = b'{"joinScript":{"CreatorId":1}}'
            writer.write(f'HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
            await writer.drain()
            writer.close()

        async def client_side(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            up_reader, up_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
            await proxy.serve_decrypted_http_session(
                reader,
                writer,
                _JOIN_HOST,
                UpstreamConnectResult(up_reader, up_writer, 'test', 'local'),
            )
            writer.close()

        upstream_server = await asyncio.start_server(upstream, '127.0.0.1', 0)
        upstream_port = upstream_server.sockets[0].getsockname()[1]
        async with (
            upstream_server,
            await asyncio.start_server(client_side, '127.0.0.1', 0) as server,
        ):
            try:
                reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
                writer.write(
                    f'POST /v1/join-game HTTP/1.1\r\nHost: {_JOIN_HOST}\r\n'
                    'Content-Length: 2\r\nConnection: close\r\n\r\n{}'.encode()
                )

                # The proxy's only event loop has to get here before the lookup is over
                assert await asyncio.to_thread(looking_up.wait, 5)
                answer.set()
                head = await asyncio.wait_for(read_head(reader), 5)
                assert head is not None
                body = await read_body(reader, head.headers)
                writer.close()
            finally:
                await proxy.stop()
        return body.payload

    assert json.loads(asyncio.run(run()))['joinScript']['CreatorId'] == 5
