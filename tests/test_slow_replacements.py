"""Slow replacement downloads hold up only the batch that needs them, never other traffic."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.addons.texture_stripper import TextureStripper, synthetic_cdn_path
from fleasion.proxy.http.reader import read_body, read_head
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.session.daemon_executor import DaemonExecutor
from fleasion.proxy.session.features.asset_batch import AssetBatches
from fleasion.proxy.transport.upstream import UpstreamConnectResult
from tests.proxy_fakes import StaticReplacements

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.cache_scraper import CacheScraper

_API = 'assetdelivery.roblox.com'
_CDN = 'fts.rbxcdn.com'
_URL = 'https://example.com/slot.png'


class _NoScraper:
    enabled = False


class _SlowDownload:
    """A download that takes until the test lets it finish."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started, self.finish = threading.Event(), threading.Event()
        monkeypatch.setattr(
            'fleasion.proxy.addons.texture_stripper.router.download_remote_file', self._download
        )

    def _download(self, _url: str, dest: Path, _label: str) -> bool:
        self.started.set()
        assert self.finish.wait(5)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'replacement')
        return True


def _proxy(maps: ReplacementMaps) -> FleasionProxy:
    stripper = TextureStripper(StaticReplacements(maps))
    stripper.set_synthetic_cdn_default(True)
    return FleasionProxy(
        texture_stripper=stripper,
        cache_scraper=cast('CacheScraper', _NoScraper()),
        host_certs={},
        tls_splice=True,
        intercept_hosts={_API, _CDN},
    )


async def _answer_batch(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    head = await read_head(reader)
    assert head is not None
    entries = json.loads((await read_body(reader, head.headers)).payload)
    body = json.dumps(
        [{'requestId': entry.get('requestId', ''), 'location': f'https://{_CDN}/x'} for entry in entries]
    ).encode()
    writer.write(f'HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
    await writer.drain()
    writer.close()


async def _request(
    proxy: FleasionProxy,
    host: str,
    request: bytes,
    meanwhile: Callable[[asyncio.StreamWriter], Awaitable[None]],
) -> tuple[bytes, bytes]:
    """Send a request through the proxy, and return its response after the test's own steps."""

    async def client_side(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream = await asyncio.open_connection('127.0.0.1', upstream_port)
        await proxy.serve_decrypted_http_session(
            reader, writer, host, UpstreamConnectResult(*upstream, 'test', 'local')
        )
        writer.close()

    upstream_server = await asyncio.start_server(_answer_batch, '127.0.0.1', 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]
    async with (
        upstream_server,
        await asyncio.start_server(client_side, '127.0.0.1', 0) as server,
    ):
        reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
        writer.write(request)
        await meanwhile(writer)
        head = await asyncio.wait_for(read_head(reader), 5)
        if head is None:
            return b'', b''
        body = await asyncio.wait_for(read_body(reader, head.headers), 5)
        writer.close()
        return head.first_line, body.payload


def _batch_request(entries: list[dict[str, object]]) -> bytes:
    body = json.dumps(entries).encode()
    return (
        f'POST /v1/assets/batch HTTP/1.1\r\nHost: {_API}\r\nContent-Length: {len(body)}\r\n'
        'Connection: close\r\n\r\n'
    ).encode() + body


_MESH: dict[str, object] = {'requestId': 'a', 'assetId': 1111, 'assetType': 'Mesh'}
_MESH_RULE: ReplacementMaps = ({}, set(), {1111: 'https://example.com/a.obj'}, {})


def test_other_traffic_moves_while_a_batch_waits_for_a_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    download = _SlowDownload(monkeypatch)
    proxy = _proxy(_MESH_RULE)

    async def meanwhile(_writer: asyncio.StreamWriter) -> None:
        # The proxy's only event loop has to get here before the download is over
        assert await asyncio.to_thread(download.started.wait, 5)
        assert not download.finish.is_set()

        # A download that may belong to the batch still waits for its route
        assert proxy.texture_stripper.has_pending()
        event = proxy.batch_routes.event
        download.finish.set()
        await asyncio.wait_for(event.wait(), 5)

    async def run() -> bytes:
        try:
            return (await _request(proxy, _API, _batch_request([_MESH]), meanwhile))[1]
        finally:
            await proxy.stop()

    location = json.loads(asyncio.run(run()))[0]['location']
    assert '/__fleasion__/' in location
    assert not proxy.texture_stripper.has_pending()


def test_other_traffic_moves_while_a_response_waits_for_a_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    download = _SlowDownload(monkeypatch)
    proxy = _proxy(({}, set(), {'1111:0': _URL}, {}))

    # Without a request ID the route is only found once the response arrives
    entry: dict[str, object] = {
        'assetId': 1111, 'assetType': 'TexturePack', 'requestedBuildType': 'color'
    }  # fmt: skip

    async def meanwhile(_writer: asyncio.StreamWriter) -> None:
        assert await asyncio.to_thread(download.started.wait, 5)
        assert not download.finish.is_set()
        download.finish.set()

    async def run() -> bytes:
        try:
            return (await _request(proxy, _API, _batch_request([entry]), meanwhile))[1]
        finally:
            await proxy.stop()

    assert '/__fleasion__/' in json.loads(asyncio.run(run()))[0]['location']


def test_other_traffic_moves_while_an_old_slot_url_is_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    download = _SlowDownload(monkeypatch)
    proxy = _proxy(({}, set(), {'1111:0': _URL}, {}))
    path = synthetic_cdn_path(1111, 0, 63)

    async def meanwhile(_writer: asyncio.StreamWriter) -> None:
        assert await asyncio.to_thread(download.started.wait, 5)
        assert not download.finish.is_set()
        download.finish.set()

    async def run() -> tuple[bytes, bytes]:
        request = f'GET {path} HTTP/1.1\r\nHost: {_CDN}\r\nConnection: close\r\n\r\n'.encode()
        try:
            return await _request(proxy, _CDN, request, meanwhile)
        finally:
            await proxy.stop()

    first_line, body = asyncio.run(run())
    assert b' 200 ' in first_line
    assert body == b'replacement'


def test_a_batch_whose_connection_ended_leaves_nothing_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    download = _SlowDownload(monkeypatch)
    proxy = _proxy(_MESH_RULE)
    closed: list[bool] = []
    close = AssetBatches.close

    def note_close(self: AssetBatches) -> None:
        close(self)
        closed.append(True)

    monkeypatch.setattr(AssetBatches, 'close', note_close)

    async def run() -> None:
        stripper = proxy.texture_stripper

        async def client_side(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            upstream = await asyncio.open_connection('127.0.0.1', port)
            session = asyncio.create_task(
                proxy.serve_decrypted_http_session(
                    reader, writer, _API, UpstreamConnectResult(*upstream, 'test', 'local')
                )
            )
            sessions.append(session)
            await asyncio.gather(session, return_exceptions=True)
            upstream[1].close()
            writer.close()

        sessions: list[asyncio.Task[None]] = []
        upstream_server = await asyncio.start_server(_answer_batch, '127.0.0.1', 0)
        port = upstream_server.sockets[0].getsockname()[1]
        async with (
            upstream_server,
            await asyncio.start_server(client_side, '127.0.0.1', 0) as server,
        ):
            _reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
            writer.write(_batch_request([_MESH]))
            assert await asyncio.to_thread(download.started.wait, 5)
            sessions[0].cancel()
            await asyncio.wait(sessions, timeout=5)
            assert closed
            assert not stripper.has_pending()

            # The download that was still running must not queue a route now
            download.finish.set()
            for _ in range(50):
                await asyncio.sleep(0.01)
                assert not stripper.has_pending()
            assert stripper.routes.batch_generations == {}
            writer.close()
        await proxy.stop()

    asyncio.run(run())


def test_a_file_that_is_ready_is_served_while_downloads_use_every_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mesh = tmp_path / 'mesh'
    mesh.write_bytes(b'replacement')
    proxy = _proxy(({}, set(), {}, {1111: str(mesh)}))
    stripper = proxy.texture_stripper
    sent, _ = stripper.process_batch_request(json.dumps([_MESH]).encode(), {}, 'batch')
    announced = json.dumps([{'requestId': 'a', 'location': f'https://{_CDN}/x'}]).encode()
    rewritten = stripper.process_batch_response(sent, announced, {}, 'batch')
    assert rewritten is not None
    path = json.loads(rewritten)[0]['location'].removeprefix(f'https://{_CDN}')

    busy = DaemonExecutor(max_workers=1, thread_name='busy')
    monkeypatch.setattr('fleasion.proxy.session.features.base._WAITING_EXECUTOR', busy)
    finish = threading.Event()
    busy.submit(finish.wait, 10)

    async def meanwhile(_writer: asyncio.StreamWriter) -> None:
        pass

    async def run() -> tuple[bytes, bytes]:
        request = f'GET {path} HTTP/1.1\r\nHost: {_CDN}\r\nConnection: close\r\n\r\n'.encode()
        try:
            return await _request(proxy, _CDN, request, meanwhile)
        finally:
            finish.set()
            await proxy.stop()

    first_line, body = asyncio.run(run())
    assert b' 200 ' in first_line
    assert body == b'replacement'


def test_an_unfinished_download_does_not_keep_python_running() -> None:
    script = """
import threading
from fleasion.proxy.session.features import base

started = threading.Event()
base._WAITING_EXECUTOR.submit(lambda: (started.set(), threading.Event().wait(30)))
assert started.wait(5)
"""
    subprocess.run([sys.executable, '-c', script], check=True, timeout=20)  # noqa: S603


def test_waiting_work_shares_a_limited_number_of_threads() -> None:
    executor = DaemonExecutor(max_workers=2, thread_name='test')
    jobs = [executor.submit(threading.get_ident) for _ in range(20)]
    assert len({job.result(5) for job in jobs}) <= 2

    failing = executor.submit(int, 'x')
    with pytest.raises(ValueError, match='invalid literal'):
        failing.result(5)

    # A job given up while it waited is never started
    finish = threading.Event()
    blocking = [executor.submit(finish.wait, 5) for _ in range(2)]
    abandoned = executor.submit(pytest.fail, 'started')
    assert abandoned.cancel()
    finish.set()
    assert all(job.result(5) for job in blocking)
    assert executor.submit(int, '1').result(5) == 1
