"""TLS-splice startup must probe CONNECT transport, not synthetic TLS 1.2."""

from __future__ import annotations
# This module deliberately exercises internal proxy startup invariants.
# pyright: reportPrivateUsage=false

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from tests.proxy_fakes import attach_runtime
from fleasion.proxy.runtime.ca_guard import RobloxCaGuard
from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.startup import self_tests
from fleasion.proxy.system import host_os, roblox_ca, roblox_installs
from fleasion.proxy.transport.upstream import UpstreamEndpoint
from fleasion.utils.linux.client_keys import LinuxClientKey

if TYPE_CHECKING:
    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper


def test_direct_hosts_splice_probe_requires_upstream_tls_handshake(tmp_path: Path) -> None:
    """Hosts mode must not report ready based on its bare TCP listener alone."""
    import ssl

    from fleasion.utils.security.certs import generate_ca, generate_host_cert

    host = 'gamejoin.roblox.com'

    async def run() -> None:
        ca_path, key_path = generate_ca(tmp_path)
        cert_path, cert_key = generate_host_cert(host, ca_path, key_path, tmp_path)
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(str(cert_path), str(cert_key))
        names: list[str] = []
        ssl_context.set_servername_callback(
            lambda _ssl_obj, name, _ctx: names.append(name or '')
        )

        async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.read()
            writer.close()

        listener = await asyncio.start_server(
            upstream, '127.0.0.1', 0, ssl=ssl_context
        )
        upstream_port = listener.sockets[0].getsockname()[1]
        proxy = FleasionProxy(
            texture_stripper=cast('TextureStripper', SimpleNamespace()),
            cache_scraper=cast('CacheScraper', SimpleNamespace()),
            host_certs={},
            port=0,
            tls_splice=True,
            intercept_hosts={host},
            upstream_endpoints={host: [UpstreamEndpoint(host, upstream_port, '127.0.0.1')]},
        )
        try:
            await proxy.start()
            connected: set[int] = set()
            accepted: set[int] = set()
            progress: dict[int, str] = {}
            proxy.connections.startup_progress = progress
            proxy.connections.startup_peer_ports = accepted
            ok, failures = await self_tests.splice_connect_probe_result(
                {host}, proxy.port, explicit_proxy=False, connected_ports=connected
            )
            proxy.connections.startup_peer_ports = None
            assert ok, failures
            assert len(connected) == 1
            proxy.connections.startup_progress = None
            assert accepted == connected
            assert [progress[p] for p in connected] == ['upstream TCP connected']
            assert names == [host]
            listener.close()
            await listener.wait_closed()
            ok, failures = await self_tests.splice_connect_probe_result(
                {host}, proxy.port, explicit_proxy=False
            )
            assert not ok
            assert len(failures) == 1

            # A failed direct splice probe must not enter the unrelated local
            # TLS certificate fallback; it must report upstream failure
            owner = ProxyMaster.__new__(ProxyMaster)
            attach_runtime(owner)
            owner._proxy = proxy
            owner._running = True
            reported: list[tuple[str, object]] = []
            def capture_error(code: str, details: object) -> None:
                reported.append((code, details))

            owner.__dict__['_emit_proxy_start_error'] = capture_error
            verified = await owner._verify_proxy_startup_tls(
                False,
                {'ca_cert_path': ca_path},  # type: ignore[arg-type]
                {'active_hosts': {host}, 'listen_port': proxy.port},  # type: ignore[arg-type]
            )
            assert not verified
            assert not owner._running
            assert reported and reported[0][0] == 'tls_self_test_failed'
            assert 'upstream' in str(reported[0][1]).lower()
        finally:
            await proxy.stop()
            listener.close()
            await listener.wait_closed()

    asyncio.run(run())


def test_splice_startup_checks_real_connect_route_without_synthetic_tls() -> None:
    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read()
        finally:
            writer.close()

    async def run() -> None:
        target = await asyncio.start_server(upstream, '127.0.0.1', 0)
        target_port = target.sockets[0].getsockname()[1]
        proxy = FleasionProxy(
            texture_stripper=cast('TextureStripper', SimpleNamespace()),
            cache_scraper=cast('CacheScraper', SimpleNamespace()),
            host_certs={},
            port=0,
            explicit_proxy=True,
            tls_splice=True,
            intercept_hosts={'probe.test'},
            upstream_endpoints={
                'probe.test': [UpstreamEndpoint('probe.test', target_port, '127.0.0.1')]
            },
        )
        try:
            await proxy.start()
            owner = ProxyMaster.__new__(ProxyMaster)
            attach_runtime(owner)
            owner._proxy = proxy
            ok = await owner._run_startup_tls_self_test(
                {'probe.test'},
                Path('/does-not-exist/ca.pem'),
                proxy.port,
                explicit_proxy=True,
            )
            assert ok is True
            assert owner._tls_startup_attempts[0]['mode'] == 'splice_connect'
            # CONNECT-only probes must not create 20-second TLS key waiters
            # or misleading "TLS splice failed" events.
            await asyncio.sleep(0.1)
            assert not proxy.splice.tasks
        finally:
            await proxy.stop()
            target.close()
            await target.wait_closed()

    asyncio.run(run())


def test_splice_transport_probe_reports_bad_connect_response() -> None:

    async def reject(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b'\r\n\r\n')
        writer.write(b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n')
        await writer.drain()
        writer.close()

    async def run() -> None:
        listener = await asyncio.start_server(reject, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        try:
            ok, failures = await self_tests.splice_connect_probe_result(
                {'probe.test'}, port, explicit_proxy=True
            )
            assert not ok
            assert len(failures) == 1
            assert '502 Bad Gateway' in failures[0]
        finally:
            listener.close()
            await listener.wait_closed()

    asyncio.run(run())


def test_rosemary_splice_is_default_before_player_process_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fleasion.proxy.master as master

    monkeypatch.setattr(host_os, 'IS_WINDOWS', False)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(host_os, 'IS_LINUX', True)
    monkeypatch.delenv('FLEASION_SPLICE', raising=False)
    monkeypatch.delenv('FLEASION_SPLICE_BACKEND', raising=False)
    def no_active_target(_mode: str) -> bool:
        return False

    monkeypatch.setattr(
        master.ProxyMaster, '_has_active_linux_splice_target', staticmethod(no_active_target)
    )
    owner = master.ProxyMaster.__new__(master.ProxyMaster)
    attach_runtime(owner)
    owner.linux_client.key = LinuxClientKey.ROSEMARY
    assert owner._use_splice_transport() is True
    owner.linux_client.key = LinuxClientKey.SOBER
    assert owner._use_splice_transport() is True
    owner.linux_client.key = LinuxClientKey.MOCKTAIL
    assert owner._use_splice_transport() is True
    monkeypatch.setenv('FLEASION_SPLICE', '0')
    owner.linux_client.key = LinuxClientKey.ROSEMARY
    assert owner._use_splice_transport() is False


def test_rosemary_splice_skips_all_legacy_ca_installation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import fleasion.proxy.master as master

    monkeypatch.setattr(host_os, 'IS_WINDOWS', False)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(host_os, 'IS_LINUX', True)
    monkeypatch.delenv('FLEASION_SPLICE', raising=False)

    owner = master.ProxyMaster.__new__(master.ProxyMaster)
    attach_runtime(owner)
    owner.linux_client.key = LinuxClientKey.ROSEMARY
    owner.ca_guard = RobloxCaGuard(owner._use_splice_transport, lambda: None)

    def unexpected(*_args: object, **_kwargs: object) -> None:
        raise AssertionError('Splice must not access a legacy CA installation path')

    monkeypatch.setattr(roblox_ca, 'install_ca_into_roblox', unexpected)
    monkeypatch.setattr(master, 'get_ca_pem', unexpected)
    certificates: master._ProxyCertificateState = {  # pyright: ignore[reportPrivateUsage]
        'ca_cert_path': tmp_path / 'missing-ca.crt',
        'ca_key_path': tmp_path / 'missing-ca.key',
        'proxy_ca_dir': tmp_path,
        'host_certs': {},
        'default_cert': (tmp_path / 'missing-host.crt', tmp_path / 'missing-host.key'),
    }
    state = owner._configure_proxy_startup_trust(True, certificates)
    assert state is not None
    assert state['ca_patch_ok'] is True
    assert state['ca_pem'] == ''
    assert state['selected_linux_client_key'] == 'rosemary'

    assert owner.ca_guard.ensure(tmp_path / 'RobloxPlayer')['success'] is True
    import threading
    assert owner.ca_guard.monitor(
        tmp_path / 'RobloxPlayer', threading.Event()
    )['success'] is True


def test_rosemary_running_cert_patch_guard_respects_explicit_legacy_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(host_os, 'IS_WINDOWS', False)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(host_os, 'IS_LINUX', True)
    monkeypatch.setattr(
        roblox_installs, 'selected_linux_client_installation',
        lambda: SimpleNamespace(key=LinuxClientKey.ROSEMARY)
    )
    monkeypatch.delenv('FLEASION_SPLICE', raising=False)
    assert roblox_ca._splice_ca_patch_unneeded()
    monkeypatch.setenv('FLEASION_SPLICE', '0')
    assert not roblox_ca._splice_ca_patch_unneeded()


@pytest.mark.parametrize(
    ('connected', 'accepted', 'already_retried', 'retry'),
    [
        ({51001, 51002}, {52000}, False, True),
        ({51001, 51002}, {51001}, False, False),
        (set(), set(), False, False),
        ({51001}, set(), True, False),
    ],
)
def test_windows_hosts_listener_retry(
    monkeypatch: pytest.MonkeyPatch,
    connected: set[int],
    accepted: set[int],
    already_retried: bool,
    retry: bool,
) -> None:
    from fleasion.proxy.runtime.event_loop import RetryWithSelectorError

    class FakeProactorEventLoop(asyncio.AbstractEventLoop):
        pass

    stopped: list[bool] = []
    errors: list[str] = []
    connections = SimpleNamespace(startup_peer_ports=None)

    async def stop() -> None:
        stopped.append(True)

    async def probe(
        _hosts: set[str], _port: int, *, explicit_proxy: bool, connected_ports: set[int]
    ) -> tuple[bool, list[str]]:
        assert not explicit_proxy
        connected_ports.update(connected)
        connections.startup_peer_ports.update(accepted)
        return False, ['probe.test: TimeoutError']

    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(self_tests, 'splice_connect_probe_result', probe)
    owner = ProxyMaster.__new__(ProxyMaster)
    attach_runtime(owner)
    owner._loop = FakeProactorEventLoop()
    owner._loop_fallback.selector_attempted = already_retried
    owner._proxy = cast(
        'FleasionProxy', SimpleNamespace(tls_splice=True, connections=connections, stop=stop)
    )
    owner.__dict__['_emit_proxy_start_error'] = lambda code, _details: errors.append(code)
    check = owner._verify_proxy_startup_tls(
        False,
        {'ca_cert_path': Path('unused')},  # type: ignore[arg-type]
        {'active_hosts': {'probe.test'}, 'listen_port': 443},  # type: ignore[arg-type]
    )
    if retry:
        with pytest.raises(RetryWithSelectorError):
            asyncio.run(check)
        assert not errors
    else:
        assert not asyncio.run(check)
        assert errors == ['tls_self_test_failed']
    assert stopped == [True]
    assert connections.startup_peer_ports is None
    assert connections.startup_progress is None
