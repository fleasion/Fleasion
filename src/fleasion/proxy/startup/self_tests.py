"""Checks that the proxy's TLS path works before Roblox relies on it."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
import threading
import time
from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

from fleasion.proxy.startup.route_checks import compare_route
from fleasion.proxy.transport.tls import PROXY_TLS_MAX_VERSION
from fleasion.proxy.transport.tunnel import observe_tunnel
from fleasion.utils import format_count, log_buffer

if TYPE_CHECKING:
    from pathlib import Path

type _PeerCertificate = Mapping[str, object]


#
# Connecting
#


def _connect_tls_for_self_test(
    host: str | None,
    ca_cert_path: Path,
    port: int,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> _PeerCertificate:
    ctx = ssl.create_default_context(cafile=str(ca_cert_path))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.maximum_version = tls_max_version
    if host is None:
        ctx.check_hostname = False
    with (
        socket.create_connection((loopback_host, port), timeout=5.0) as raw_sock,
        ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock,
    ):
        cert = tls_sock.getpeercert()
        return cert if isinstance(cert, dict) else {}


def _connect_explicit_proxy_tls_for_self_test(
    host: str | None,
    ca_cert_path: Path,
    port: int,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> _PeerCertificate:
    if host is None:
        return _connect_tls_for_self_test(
            host,
            ca_cert_path,
            port,
            loopback_host=loopback_host,
            tls_max_version=tls_max_version,
        )
    ctx = ssl.create_default_context(cafile=str(ca_cert_path))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.maximum_version = tls_max_version
    with socket.create_connection((loopback_host, port), timeout=5.0) as raw_sock:
        request = (
            f'CONNECT {host}:443 HTTP/1.1\r\n'
            f'Host: {host}:443\r\n'
            'Proxy-Connection: keep-alive\r\n'
            '\r\n'
        ).encode('ascii')
        raw_sock.sendall(request)
        response = b''
        while b'\r\n\r\n' not in response and len(response) < 4096:
            chunk = raw_sock.recv(4096)
            if not chunk:
                break
            response += chunk
        first_line = response.split(b'\r\n', 1)[0]
        if b' 200 ' not in first_line:
            msg = f'CONNECT self-test failed: {first_line!r}'
            raise OSError(msg)
        with ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock:
            cert = tls_sock.getpeercert()
            return cert if isinstance(cert, dict) else {}


#
# Splice route
#


def _probe_splice_route(
    host: str, port: int, *, explicit_proxy: bool, connected_ports: set[int] | None = None
) -> None:
    with socket.create_connection(('127.0.0.1', port), timeout=5.0) as connection:
        if connected_ports is not None:
            connected_ports.add(connection.getsockname()[1])
        connection.settimeout(15.0)
        if not explicit_proxy:
            # A bare TCP connect succeeds even when the direct splice cannot
            # reach Roblox upstream, making broken Hosts mode appear healthy
            # Exercise SNI routing and upstream TLS without exchanging HTTP
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            ctx.set_alpn_protocols(['http/1.1'])
            with ctx.wrap_socket(connection, server_hostname=host) as tls_connection:
                if tls_connection.version() is None:
                    msg = f'Direct splice route did not complete TLS for {host}'
                    raise OSError(msg)
            return
        _establish_connect(connection, host)


def _establish_connect(connection: socket.socket, host: str) -> None:
    connection.sendall((f'CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n').encode('ascii'))
    response = bytearray()
    while b'\r\n\r\n' not in response and len(response) < 4096:
        chunk = connection.recv(4096)
        if not chunk:
            break
        response.extend(chunk)
    status_line = bytes(response).split(b'\r\n', 1)[0]
    if status_line != b'HTTP/1.1 200 Connection Established':
        msg = f'CONNECT route failed: {status_line!r}'
        raise OSError(msg)


# Keep synthetic handshakes off the launch path. A failed Player may
# be followed by several retries while the first one is still running
class _LaunchCheck:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.last = float('-inf')

    def claim(self) -> bool:
        with self.lock:
            now = time.monotonic()
            if now - self.last < 60:
                return False
            self.last = now
            return True


_launch_check = _LaunchCheck()


def _check_env_route(
    address: tuple[str, int], host: str, context: ssl.SSLContext, pid: int
) -> str | None:
    failed_address = None
    start = time.monotonic()
    stage = 'local TCP'
    try:
        raw = socket.create_connection(address, timeout=5.0)
    except OSError as exc:
        result = f'{stage} failed: {exc}'
    else:
        with raw as connection, observe_tunnel(connection) as progress:
            stage = 'CONNECT'
            try:
                _establish_connect(connection, host)
                stage = 'TLS'
                with context.wrap_socket(connection, server_hostname=host) as client:
                    result = f'verified {client.version()}'
            except (OSError, ValueError) as exc:
                result = f'{stage} failed: {type(exc).__name__}: {exc}'
                if stage == 'TLS':
                    failed_address = progress.address
            result += progress.summary()
    log_buffer.log(
        'ProxyDiag',
        f'Env diagnostic after PID {pid}: {host} {result} ({time.monotonic() - start:.2f}s)',
    )
    return failed_address


def diagnose_env_launch(proxy_url: str, pid: int, cancel: threading.Event | None) -> None:
    """Compare verified TLS on two routes without sending application requests."""
    if cancel is not None and cancel.is_set():
        return
    try:
        proxy = urlsplit(proxy_url)
        host, port = proxy.hostname, proxy.port
    except ValueError:
        return
    if proxy.scheme != 'http' or host not in {'127.0.0.1', '::1'} or not port:
        return
    if not _launch_check.claim():
        return
    try:
        context = ssl.create_default_context()
        context.set_alpn_protocols(['http/1.1'])
    except OSError as exc:
        log_buffer.log('ProxyDiag', f'Env diagnostic unavailable: {exc}')
        return
    controls: list[tuple[str, str]] = []
    for target in ('clientsettingscdn.roblox.com', 'assetdelivery.roblox.com'):
        if cancel is not None and cancel.is_set():
            break
        address = _check_env_route((host, port), target, context, pid)
        if address:
            controls.append((target, address))
    for target, address in controls:
        if cancel and cancel.is_set():
            return
        compare_route(target, address, context, pid, cancel)
    if controls and not (cancel and cancel.is_set()):
        log_buffer.log('ProxyDiag', f'Env checks complete for PID {pid}')


def _run_splice_connect_probe_sync(
    hosts: set[str],
    port: int,
    *,
    explicit_proxy: bool,
    connected_ports: set[int] | None = None,
) -> tuple[bool, list[str]]:
    """Verify splice transport routing, not synthetic client TLS decryption."""
    failures: list[str] = []
    for host in sorted(hosts):
        try:
            _probe_splice_route(
                host, port, explicit_proxy=explicit_proxy, connected_ports=connected_ports
            )
        except (OSError, RuntimeError, ValueError) as exc:
            if connected_ports is not None:
                log_buffer.log('ProxyDiag', f'Hosts probe failed for {host}: {type(exc).__name__}')
            failures.append(f'{host}: {type(exc).__name__}: {exc}')
    return not failures, failures


async def splice_connect_probe_result(
    hosts: set[str],
    port: int,
    *,
    explicit_proxy: bool,
    connected_ports: set[int] | None = None,
) -> tuple[bool, list[str]]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        partial(
            _run_splice_connect_probe_sync,
            hosts,
            port,
            explicit_proxy=explicit_proxy,
            connected_ports=connected_ports,
        ),
    )


#
# TLS self-test
#


def _cert_dict_san_hosts(cert: _PeerCertificate) -> set[str]:
    names: set[str] = set()
    subject_alt_names = cert.get('subjectAltName', ())
    if not isinstance(subject_alt_names, tuple):
        return names
    for entry_value in cast('tuple[object, ...]', subject_alt_names):
        if not isinstance(entry_value, tuple):
            continue
        entry = cast('tuple[object, ...]', entry_value)
        if len(entry) != 2:
            continue
        kind, value = entry
        if kind in {'DNS', 'IP Address'} and isinstance(value, str):
            names.add(value.lower())
    return names


def _run_tls_self_test_sync(
    hosts: set[str],
    ca_cert_path: Path,
    port: int,
    *,
    explicit_proxy: bool = False,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    connector = (
        _connect_explicit_proxy_tls_for_self_test if explicit_proxy else _connect_tls_for_self_test
    )
    for host in sorted(hosts):
        try:
            connector(
                host,
                ca_cert_path,
                port,
                loopback_host=loopback_host,
                tls_max_version=tls_max_version,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            failures.append(f'{host}: {type(exc).__name__}: {exc}')

    if not explicit_proxy:
        try:
            default_cert = _connect_tls_for_self_test(
                None,
                ca_cert_path,
                port,
                loopback_host=loopback_host,
                tls_max_version=tls_max_version,
            )
            san_hosts = _cert_dict_san_hosts(default_cert)
            missing = sorted(host for host in hosts if host.lower() not in san_hosts)
            if missing:
                failures.append(f'default cert missing SAN hosts: {", ".join(missing)}')
        except (OSError, RuntimeError, ValueError) as exc:
            failures.append(f'default cert without SNI: {type(exc).__name__}: {exc}')

    return not failures, failures


async def tls_self_test_result(  # ruff: ignore[too-many-positional-parameters]
    hosts: set[str],
    ca_cert_path: Path,
    port: int,
    explicit_proxy: bool = False,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, list[str]]:
    loop = asyncio.get_running_loop()
    operation = partial(
        _run_tls_self_test_sync,
        set(hosts),
        ca_cert_path,
        port,
        explicit_proxy=explicit_proxy,
        loopback_host=loopback_host,
        tls_max_version=tls_max_version,
    )
    return await loop.run_in_executor(None, operation)


#
# Raw TLS loopback probe
#


def _record_raw_tls_server_session(
    raw_sock: socket.socket,
    server_ctx: ssl.SSLContext,
    server_result: dict[str, str],
) -> None:
    with raw_sock:
        raw_sock.settimeout(5.0)
        with server_ctx.wrap_socket(raw_sock, server_side=True) as tls_sock:
            server_result['protocol'] = tls_sock.version() or 'unknown'
            cipher = tls_sock.cipher()
            server_result['cipher'] = cipher[0] if cipher else 'unknown'


def _serve_raw_tls_probe_once(
    listener: socket.socket,
    server_ctx: ssl.SSLContext,
    server_result: dict[str, str],
) -> None:
    try:
        raw_sock, _address = listener.accept()
        server_result['accepted'] = 'yes'
        _record_raw_tls_server_session(raw_sock, server_ctx, server_result)
    except (OSError, RuntimeError, ValueError) as exc:
        server_result['error'] = f'{type(exc).__name__}: {exc}'


def _run_raw_tls_client_handshake(
    host: str,
    ca_cert_path: Path,
    loopback_host: str,
    port: int,
    tls_max_version: ssl.TLSVersion,
) -> tuple[str, str]:
    client_ctx = ssl.create_default_context(cafile=str(ca_cert_path))
    client_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    client_ctx.maximum_version = tls_max_version
    with (
        socket.create_connection((loopback_host, port), timeout=5.0) as raw_sock,
        client_ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock,
    ):
        protocol = tls_sock.version() or 'unknown'
        cipher = tls_sock.cipher()
        return protocol, cipher[0] if cipher else 'unknown'


def _run_raw_tls_loopback_probe_sync(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    *,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    """Test local TLS over a blocking loopback socket, without asyncio."""
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_path), str(key_path))
    server_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ctx.maximum_version = tls_max_version
    server_ctx.set_alpn_protocols(['http/1.1'])

    server_result: dict[str, str] = {}

    def _capture_sni(
        _ssl_obj: ssl.SSLSocket | ssl.SSLObject,
        server_name: str | None,
        _initial_ctx: ssl.SSLContext,
    ) -> None:
        server_result['sni'] = server_name or '<none>'

    # Typeshed currently models the third callback argument as an
    # SSLSocket even though CPython passes the initial SSLContext here.
    server_ctx.set_servername_callback(_capture_sni)  # pyright: ignore[reportArgumentType]

    family = socket.AF_INET6 if ':' in loopback_host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((loopback_host, 0))
    listener.listen(1)
    listener.settimeout(6.0)
    port = int(listener.getsockname()[1])

    def _serve_once() -> None:
        _serve_raw_tls_probe_once(listener, server_ctx, server_result)

    server_thread = threading.Thread(
        target=_serve_once,
        name='FleasionRawTlsLoopbackProbe',
        daemon=True,
    )
    server_thread.start()

    client_error: str | None = None
    client_protocol = 'unknown'
    client_cipher = 'unknown'
    try:
        client_protocol, client_cipher = _run_raw_tls_client_handshake(
            host, ca_cert_path, loopback_host, port, tls_max_version
        )
    except (OSError, RuntimeError, ValueError) as exc:
        client_error = f'{type(exc).__name__}: {exc}'
    finally:
        with contextlib.suppress(OSError):
            listener.close()

    server_thread.join(timeout=6.0)
    if client_error is not None:
        server_error = server_result.get('error', 'none')
        accepted = server_result.get('accepted', 'no')
        sni = server_result.get('sni', 'not-seen')
        alive = 'yes' if server_thread.is_alive() else 'no'
        return (
            False,
            (
                f'client={client_error}; server={server_error}; accepted={accepted}; '
                f'sni={sni}; server_thread_alive={alive}'
            ),
        )
    if server_thread.is_alive():
        return False, 'server thread did not finish after client handshake'
    if 'error' in server_result:
        return False, f'server={server_result["error"]}'
    return True, f'protocol={client_protocol}; cipher={client_cipher}'


async def run_raw_tls_loopback_probe(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    *,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    loop = asyncio.get_running_loop()
    operation = partial(
        _run_raw_tls_loopback_probe_sync,
        host,
        ca_cert_path,
        cert_path,
        key_path,
        loopback_host=loopback_host,
        tls_max_version=tls_max_version,
    )
    return await loop.run_in_executor(None, operation)


#
# In-memory TLS probe
#


def _advance_in_memory_tls_endpoint(
    endpoint: ssl.SSLObject,
    outbound: ssl.MemoryBIO,
    peer_inbound: ssl.MemoryBIO,
    *,
    done: bool,
) -> bool:
    if not done:
        try:
            endpoint.do_handshake()
        except ssl.SSLWantReadError:
            pass
        else:
            done = True
    pending = outbound.read()
    if pending:
        peer_inbound.write(pending)
    return done


def _run_in_memory_tls_probe_sync(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    """Exercise OpenSSL/certificates without touching the socket layer."""
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_path), str(key_path))
    server_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ctx.maximum_version = tls_max_version
    server_ctx.set_alpn_protocols(['http/1.1'])

    client_ctx = ssl.create_default_context(cafile=str(ca_cert_path))
    client_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    client_ctx.maximum_version = tls_max_version
    client_ctx.set_alpn_protocols(['http/1.1'])

    client_in = ssl.MemoryBIO()
    client_out = ssl.MemoryBIO()
    server_in = ssl.MemoryBIO()
    server_out = ssl.MemoryBIO()
    client = client_ctx.wrap_bio(
        client_in,
        client_out,
        server_side=False,
        server_hostname=host,
    )
    server = server_ctx.wrap_bio(server_in, server_out, server_side=True)
    client_done = False
    server_done = False

    try:
        for _ in range(64):
            client_done = _advance_in_memory_tls_endpoint(
                client,
                client_out,
                server_in,
                done=client_done,
            )
            server_done = _advance_in_memory_tls_endpoint(
                server,
                server_out,
                client_in,
                done=server_done,
            )
            if client_done and server_done:
                cipher = client.cipher()
                cipher_name = cipher[0] if cipher else 'unknown'
                return True, f'protocol={client.version() or "unknown"}; cipher={cipher_name}'
    except (OSError, RuntimeError, ValueError) as exc:
        return False, f'{type(exc).__name__}: {exc}'

    return False, 'handshake did not complete after 64 in-memory exchanges'


async def run_in_memory_tls_probe(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        _run_in_memory_tls_probe_sync,
        host,
        ca_cert_path,
        cert_path,
        key_path,
        tls_max_version,
    )


#
# Reporting
#


def log_tls_self_test_passed(hosts: set[str], explicit_proxy: bool = False) -> None:
    mode = 'explicit proxy TLS' if explicit_proxy else 'TLS'
    log_buffer.log(
        'TLS',
        f'Startup {mode} self-test passed for {format_count(hosts, "intercept host")}',
    )


def log_tls_self_test_failures(failures: list[str]) -> None:
    for failure in failures:
        log_buffer.log('TLS', f'Startup TLS self-test failed: {failure}')


async def run_tls_self_test(
    hosts: set[str],
    ca_cert_path: Path,
    port: int,
    explicit_proxy: bool = False,
) -> bool:
    ok, failures = await tls_self_test_result(hosts, ca_cert_path, port, explicit_proxy)
    if ok:
        log_tls_self_test_passed(hosts, explicit_proxy)
        return True
    log_tls_self_test_failures(failures)
    return False


async def run_privileged_relay_tls_self_test(
    hosts: set[str],
    ca_cert_path: Path,
    port: int,
    *,
    attempts: int = 3,
    retry_delay: float = 0.5,
) -> tuple[bool, list[str]]:
    """Test the relay, retrying a small representative probe before giving up."""
    attempts = max(1, int(attempts))
    ok, failures = await tls_self_test_result(hosts, ca_cert_path, port)
    if ok:
        log_tls_self_test_passed(hosts)
        return True, []

    representative_hosts: set[str] = {min(hosts)} if hosts else set()
    full_failures = list(failures)
    last_failures = list(failures)
    for attempt in range(2, attempts + 1):
        log_buffer.log(
            'ProxyHelper',
            f'Privileged relay TLS probe attempt {attempt - 1}/{attempts} failed; '
            f'retrying in {retry_delay:.1f}s',
        )
        await asyncio.sleep(retry_delay)
        recovered, retry_failures = await tls_self_test_result(
            representative_hosts,
            ca_cert_path,
            port,
        )
        last_failures = list(retry_failures)
        if not recovered:
            continue

        ok, failures = await tls_self_test_result(hosts, ca_cert_path, port)
        if ok:
            log_buffer.log(
                'ProxyHelper',
                f'Privileged relay TLS probe recovered on attempt {attempt}/{attempts}',
            )
            log_tls_self_test_passed(hosts)
            return True, []
        full_failures = list(failures)
        last_failures = list(failures)

    final_failures = full_failures
    if last_failures != full_failures:
        final_failures = [
            *full_failures,
            *(f'relay retry check: {failure}' for failure in last_failures),
        ]
    log_tls_self_test_failures(final_failures)
    return False, final_failures
