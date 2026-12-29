"""Exercise the Env launch check without a listener or external network."""

from __future__ import annotations

# Test individual startup probe stages with isolated socket pairs
# pyright: reportPrivateUsage=false

import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from fleasion.proxy.startup import self_tests
from fleasion.utils.security.certs import generate_ca, generate_host_cert

if TYPE_CHECKING:
    from pathlib import Path


def test_env_check_distinguishes_connect_from_tls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages: list[str] = []
    name = 'probe.test'
    ca, key = generate_ca(tmp_path)
    cert, server_key = generate_host_cert(name, ca, key, tmp_path)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, server_key)
    server.num_tickets = 0
    context = ssl.create_default_context(cafile=str(ca))

    def record(_tag: str, message: str) -> None:
        messages.append(message)

    def respond(peer: socket.socket, mode: str) -> None:
        with peer:
            peer.settimeout(3)
            request = b''
            while b'\r\n\r\n' not in request:
                chunk = peer.recv(4096)
                assert chunk
                request += chunk
            assert request.startswith(b'CONNECT probe.test:443 HTTP/1.1')
            if mode == 'reject':
                peer.sendall(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
                return
            peer.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            if mode == 'stall':
                while peer.recv(4096):
                    pass
                return
            with server.wrap_socket(peer, server_side=True) as session:
                assert session.version() is not None

    monkeypatch.setattr(self_tests.log_buffer, 'log', record)
    with ThreadPoolExecutor(max_workers=1) as pool:
        for mode in ('reject', 'stall', 'ok'):
            client, peer = socket.socketpair()
            client.settimeout(0.3 if mode == 'stall' else 3)

            def connect(
                _address: tuple[str, int], *, timeout: float, sock: socket.socket = client
            ) -> socket.socket:
                return sock

            monkeypatch.setattr(socket, 'create_connection', connect)
            task = pool.submit(respond, peer, mode)
            self_tests._check_env_route(('127.0.0.1', 1234), name, context, 12)
            task.result(timeout=4)
    assert 'CONNECT failed' in messages[0]
    assert 'TLS failed: TimeoutError' in messages[1]
    assert 'verified TLS' in messages[2]


def test_env_check_only_uses_local_proxy_and_limits_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def probe(address: tuple[str, int], host: str, context: ssl.SSLContext, pid: int) -> None:
        assert address == ('127.0.0.1', 58443)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        assert pid == 5
        calls.append(host)

    monkeypatch.setattr(self_tests, '_launch_check', self_tests._LaunchCheck())
    monkeypatch.setattr(self_tests, '_check_env_route', probe)
    local = 'http://127.0.0.1:58443'
    cancel = threading.Event()
    cancel.set()
    self_tests.diagnose_env_launch(local, 1, cancel)
    self_tests.diagnose_env_launch('http://other.test:58443', 2, None)
    self_tests.diagnose_env_launch('http://127.0.0.1:invalid', 3, None)
    self_tests.diagnose_env_launch(local, 5, None)
    self_tests.diagnose_env_launch(local, 6, None)
    assert calls == ['clientsettingscdn.roblox.com', 'assetdelivery.roblox.com']
