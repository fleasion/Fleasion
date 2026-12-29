"""Check the ordinary CONNECT relay with isolated sockets and a local test server."""

from __future__ import annotations

import asyncio
import re
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.startup import route_checks, self_tests
from fleasion.proxy.transport import tunnel
from fleasion.utils.security.certs import generate_ca, generate_host_cert

if TYPE_CHECKING:
    from pathlib import Path

# pyright: reportPrivateUsage=false


@pytest.mark.parametrize('silent', [False, True])
def test_actual_env_tunnel_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, silent: bool
) -> None:
    ca, key = generate_ca(tmp_path)
    cert, server_key = generate_host_cert('probe.test', ca, key, tmp_path)
    context = ssl.create_default_context(cafile=str(ca))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, server_key)
    server.num_tickets = 0
    events: list[str] = []

    def record(_category: str, message: str) -> None:
        events.append(message)

    monkeypatch.setattr(self_tests.log_buffer, 'log', record)

    async def run() -> None:
        client, downstream = socket.socketpair()
        upstream, peer = socket.socketpair()
        reader, writer = await asyncio.open_connection(sock=downstream)
        server_reader, server_writer = await asyncio.open_connection(sock=upstream)

        def connect(_address: tuple[str, int], *, timeout: float) -> socket.socket:
            client.settimeout(0.5 if silent else timeout)
            return client

        async def open_test_tunnel(host: str, port: int) -> tunnel.TunnelConnectResult:
            assert (host, port) == ('probe.test', 443)
            return tunnel.TunnelConnectResult(server_reader, server_writer, 'test endpoint', address='192.0.2.1')

        def respond() -> None:
            with peer:
                peer.settimeout(4)
                if silent:
                    assert peer.recv(4096)
                    while peer.recv(4096):
                        pass
                else:
                    with server.wrap_socket(peer, server_side=True) as session:
                        assert session.version()

        async def relay() -> None:
            request = await reader.readuntil(b'\r\n\r\n')
            assert request.startswith(b'CONNECT probe.test:443 ')
            await tunnel.serve_tunnel(reader, writer, 'probe.test', 443)

        monkeypatch.setattr(socket, 'create_connection', connect)
        monkeypatch.setattr(tunnel, 'open_tunnel', open_test_tunnel)
        results = await asyncio.wait_for(
            asyncio.gather(
                relay(),
                asyncio.to_thread(respond),
                asyncio.to_thread(self_tests._check_env_route, ('127.0.0.1', 1234), 'probe.test', context, 5),
            ),
            timeout=7,
        )
        assert results[2] == ('192.0.2.1' if silent else None)
        assert not tunnel._probes

    asyncio.run(run())
    assert len(events) == 1
    event = events[0]
    assert 'plain tunnel via test endpoint' in event
    assert re.search(r'to server=[1-9]\d*/[1-9]\d*', event)
    if silent:
        assert 'TLS failed: TimeoutError' in event
        assert 'to client=0/0' in event
    else:
        assert 'verified TLS' in event
        assert re.search(r'to client=[1-9]\d*/[1-9]\d*', event)


def test_only_the_exact_probe_socket_is_observed() -> None:
    class Client:
        def getsockname(self) -> tuple[str, int]:
            return ('127.0.0.1', 55555)

        def getpeername(self) -> tuple[str, int]:
            return ('127.0.0.1', 58443)

    class Writer:
        def __init__(self, peer: int, local: int) -> None:
            self.ports = {'peername': peer, 'sockname': local}

        def get_extra_info(self, name: str) -> tuple[str, int]:
            return ('127.0.0.1', self.ports[name])

    def lookup(peer: int, local: int) -> tunnel.TunnelProgress | None:
        return tunnel._probe_for(cast('asyncio.StreamWriter', Writer(peer, local)))

    with tunnel.observe_tunnel(cast('socket.socket', Client())) as progress:
        assert lookup(55555, 58443) is progress
        assert lookup(55556, 58443) is None
        assert lookup(55555, 58444) is None
    assert lookup(55555, 58443) is None


def test_local_control() -> None:
    asyncio.run(asyncio.wait_for(route_checks._local_echo(), timeout=2))


def test_control_reuses_ip_and_validates_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ca, key = generate_ca(tmp_path)
    cert, server_key = generate_host_cert('probe.test', ca, key, tmp_path)
    context = ssl.create_default_context(cafile=str(ca))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, server_key)
    server.num_tickets = 0
    events: list[str] = []
    stop = threading.Event()

    def record(_category: str, message: str) -> None:
        events.append(message)
        stop.set()

    def respond(peer: socket.socket) -> None:
        with peer:
            peer.settimeout(3)
            with server.wrap_socket(peer, server_side=True) as session:
                assert session.version()

    client, peer = socket.socketpair()

    def connect(address: tuple[str, int], *, timeout: float) -> socket.socket:
        assert address == ('128.116.30.3', 443)
        client.settimeout(timeout)
        return client

    monkeypatch.setattr(socket, 'create_connection', connect)
    monkeypatch.setattr(route_checks.log_buffer, 'log', record)
    route_checks.compare_route('probe.test', '127.0.0.1', context, 5, stop)
    assert not events
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(respond, peer)
        route_checks.compare_route('probe.test', '128.116.30.3', context, 5, stop)
        task.result(timeout=4)
    assert len(events) == 1
    assert 'blocking direct=verified TLS' in events[0]


def test_loop_control_reports_failure_separately(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    context = ssl.create_default_context()
    original = asyncio.open_connection

    def record(_category: str, message: str) -> None:
        events.append(message)

    async def connect(
        host: str | None = None, port: int | None = None, *, sock: socket.socket | None = None,
        ssl: object = None, server_hostname: str | None = None,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if sock is not None:
            return await original(sock=sock)
        assert (host, port) == ('128.116.30.3', 443)
        assert ssl is context and server_hostname == 'probe.test'
        raise TimeoutError

    monkeypatch.setattr(asyncio, 'open_connection', connect)
    monkeypatch.setattr(route_checks.log_buffer, 'log', record)
    asyncio.run(route_checks._control('probe.test', '128.116.30.3', context, 'test'))
    assert 'local echo=ok, direct=TimeoutError' in events[0]
