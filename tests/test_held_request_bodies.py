"""Held and rewritten requests reach Roblox whole, and hold up nothing but themselves."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.http.reader import read_body, read_head
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.transport.upstream import UpstreamConnectResult
from fleasion.proxy.types import AutoReplaceType, Direction, InterceptAction

if TYPE_CHECKING:
    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper
    from fleasion.proxy.http.message import HttpBody, HttpHead
    from fleasion.proxy.types import AutoReplaceRule

_HOST = 'apis.roblox.com'
_LARGE = bytes(range(256)) * 4096


def _proxy(*, hold: bool = False, rules: tuple[AutoReplaceRule, ...] = ()) -> FleasionProxy:
    return FleasionProxy(
        texture_stripper=cast('TextureStripper', SimpleNamespace()),
        cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
        host_certs={},
        tls_splice=True,
        intercept_hosts={_HOST},
        intercept_all_hosts=hold,
        auto_replace_rules=rules,
    )


def _upload(
    framing: bytes,
    wire: bytes,
    *,
    rules: tuple[AutoReplaceRule, ...] = (),
    hold: bool = False,
    edit: tuple[str, str] = ('', ''),
) -> tuple[HttpHead, HttpBody]:
    """POST a body through a real session and return what Roblox receives.

    A held request is forwarded with the first text of *edit* replaced by the second.
    """

    async def run() -> tuple[HttpHead, HttpBody]:
        received: asyncio.Future[tuple[HttpHead, HttpBody]] = asyncio.Future()
        proxy = _proxy(hold=hold, rules=rules)
        if hold:
            proxy.inspector.set_match('upload')

        async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            head = await read_head(reader)
            assert head is not None
            received.set_result((head, await read_body(reader, head.headers)))
            writer.close()

        async def client_side(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            up_reader, up_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
            await proxy.serve_decrypted_http_session(
                reader, writer, _HOST, UpstreamConnectResult(up_reader, up_writer, 'test', 'local')
            )
            writer.close()

        async def forward() -> None:
            while not proxy.inspector.held():
                await asyncio.sleep(0.01)
            proxy.inspector.set_match('')

            # As the GUI does: format in its own thread, then submit the text box
            entry = proxy.inspector.entries()[0]
            text = await asyncio.to_thread(proxy.inspector.request_preview, entry)
            shown = text.replace('\r\n', '\n').replace(*edit, 1)
            assert proxy.inspector.submit(
                entry['id'], Direction.REQUEST, InterceptAction.FORWARD, shown
            )

        upstream_server = await asyncio.start_server(upstream, '127.0.0.1', 0)
        upstream_port = upstream_server.sockets[0].getsockname()[1]
        async with (
            upstream_server,
            await asyncio.start_server(client_side, '127.0.0.1', 0) as server,
        ):
            try:
                _, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
                head = f'POST /upload HTTP/1.1\r\nHost: {_HOST}\r\n'.encode()
                writer.write(head + framing + b'\r\n\r\n' + wire)
                if hold:
                    await asyncio.wait_for(forward(), timeout=2)
                result = await asyncio.wait_for(received, timeout=2)
                writer.close()
            finally:
                await proxy.stop()
        return result

    # A body that never arrives must fail the test instead of hanging it
    return asyncio.run(asyncio.wait_for(run(), timeout=5))


@pytest.mark.parametrize('body', [b'small body', _LARGE], ids=['small', 'large'])
@pytest.mark.parametrize('chunked', [True, False])
@pytest.mark.parametrize('path', ['/upload', '/other'], ids=['untouched', 'other path'])
def test_a_held_request_keeps_its_body(path: str, body: bytes, chunked: bool) -> None:
    if chunked:
        framing = b'Transfer-Encoding: chunked'
        wire = f'{len(body):x}'.encode() + b'\r\n' + body + b'\r\n0\r\n\r\n'
    else:
        framing, wire = b'Content-Length: ' + str(len(body)).encode(), body
    head, received = _upload(framing, wire, hold=True, edit=('/upload', path))
    assert head.first_line == f'POST {path} HTTP/1.1'.encode()
    assert received.payload == body


def test_rules_leave_a_body_they_cannot_decode_compressed_and_labelled() -> None:
    body = b'\x0bmatch\x80\xff'
    rules: tuple[AutoReplaceRule, ...] = (
        {'type': AutoReplaceType.PLAIN, 'match': 'match', 'replacement': 'other'},
        {'type': AutoReplaceType.HEADER, 'match': 'x-added', 'replacement': 'yes'},
    )
    framing = b'Content-Encoding: br\r\nContent-Length: ' + str(len(body)).encode()
    head, received = _upload(framing, body, rules=rules)
    assert received.payload == body
    assert head.headers[b'content-encoding'] == b'br'
    assert head.headers[b'x-added'] == b'yes'


#
# Holding
#


async def _sessions(proxy: FleasionProxy, answer: bytes, *paths: str) -> list[_Session]:
    """Request each path in a session of its own, which Roblox answers the same way."""
    return [await _Session.open(proxy, answer, path) for path in paths]


class _Session:
    """One request in a session the test can cancel, as a reset HTTP/2 stream is."""

    def __init__(self, task: asyncio.Task[None], reader: asyncio.StreamReader) -> None:
        self.task = task
        self.reader = reader

    @classmethod
    async def open(cls, proxy: FleasionProxy, answer: bytes, path: str) -> _Session:
        request = asyncio.StreamReader()
        head = f'GET {path} HTTP/1.1\r\nHost: {_HOST}\r\nConnection: close\r\n\r\n'
        request.feed_data(head.encode())
        upstream = asyncio.StreamReader()
        if answer:
            upstream.feed_data(answer)
            upstream.feed_eof()
        received = asyncio.StreamReader()
        connection = UpstreamConnectResult(
            upstream, cast('asyncio.StreamWriter', _Writer()), 'test', 'local'
        )
        session = proxy.serve_decrypted_http_session(
            request, cast('asyncio.StreamWriter', _Writer(received)), _HOST, connection
        )
        return cls(asyncio.create_task(session), received)


class _Writer:
    """The side of a connection a session writes to, read by the test if at all."""

    def __init__(self, reader: asyncio.StreamReader | None = None) -> None:
        self._reader = reader

    def write(self, data: bytes) -> None:
        if self._reader is not None:
            self._reader.feed_data(data)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False


async def _until_held(proxy: FleasionProxy, stage: Direction, count: int = 1) -> list[int]:
    """Wait for messages of one kind to be held, returning the IDs of their rows."""
    async with asyncio.timeout(2):
        while True:
            rows = [row for row, held in proxy.inspector.held() if held is stage]
            if len(rows) == count:
                return rows
            await asyncio.sleep(0.01)


def test_held_messages_use_up_no_threads() -> None:
    answer = b'HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nold'
    rules: tuple[AutoReplaceRule, ...] = (
        {'type': AutoReplaceType.REGEX, 'match': 'o.d', 'replacement': 'new'},
    )

    async def run() -> None:
        # Rules with a regex run on this pool
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        proxy = _proxy(hold=True, rules=rules)
        try:
            proxy.inspector.set_match('held')
            sessions = await _sessions(proxy, answer, '/held/1', '/held/2', '/held/3')
            rows = await _until_held(proxy, Direction.REQUEST, 3)

            # Other traffic moves on, and so does a held request once it is forwarded
            (other,) = await _sessions(proxy, answer, '/other')
            received = await asyncio.wait_for(other.reader.readexactly(len(answer)), 2)
            assert received.endswith(b'new')
            assert proxy.inspector.submit(rows[0], Direction.REQUEST, InterceptAction.FORWARD)
            assert await _until_held(proxy, Direction.RESPONSE) == rows[:1]

            # Stopping lets go of the rest
            proxy.inspector.drop_all()
            await asyncio.wait_for(asyncio.gather(*(session.task for session in sessions)), 2)
            assert proxy.inspector.held() == []
        finally:
            proxy.inspector.drop_all()

    asyncio.run(asyncio.wait_for(run(), timeout=10))


@pytest.mark.parametrize('stage', ['request', 'waiting for Roblox', 'response'])
def test_a_client_that_leaves_takes_its_held_message_along(stage: str) -> None:
    answer = b'HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nold' if stage == 'response' else b''

    async def run() -> None:
        proxy = _proxy(hold=True)
        try:
            proxy.inspector.set_match('held')
            (session,) = await _sessions(proxy, answer, '/held')
            (row,) = await _until_held(proxy, Direction.REQUEST)
            if stage != 'request':
                proxy.inspector.submit(row, Direction.REQUEST, InterceptAction.FORWARD)
                await _until_held(proxy, Direction.RESPONSE, count=stage == 'response')
                await _until_held(proxy, Direction.REQUEST, count=0)

            session.task.cancel()
            await asyncio.wait([session.task], timeout=2)
            assert session.task.done()
            assert proxy.inspector.held() == []
            assert proxy.inspector.entries()[0].get('pending_stage') is None
        finally:
            proxy.inspector.drop_all()

    asyncio.run(asyncio.wait_for(run(), timeout=10))
