"""Accepted client connections, routed to the session that serves them."""

from __future__ import annotations

import asyncio
import contextlib
from functools import partial
from http import HTTPMethod
from typing import TYPE_CHECKING

from fleasion.proxy.http.message import host_header
from fleasion.proxy.http.reader import read_head
from fleasion.proxy.roblox_hosts import INTERCEPT_HOSTS
from fleasion.proxy.system import host_os
from fleasion.proxy.transport.splice import SpliceConnection, read_client_hello, read_record
from fleasion.utils import is_roblox_running, log_buffer
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate

from .tunnel import serve_tunnel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fleasion.proxy.http.message import HttpHead
    from fleasion.proxy.server import FleasionProxy

# Clients must send their first request or ClientHello within this window
_FIRST_MESSAGE_TIMEOUT = 15.0

# After a CONNECT, a ClientHello must follow promptly. Startup probes close
# without one, which is not a key-recovery failure
_CLIENT_HELLO_TIMEOUT = 10.0
_TLS_HANDSHAKE = 22

_ESTABLISHED = b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: Fleasion\r\n\r\n'
_FORBIDDEN = b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n'
_BAD_GATEWAY = b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n'

# A Player exit can reset every open stream at once
_PLAYER_EXIT_GRACE_SECONDS = 0.15
_RESET_ERRORS = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)


def player_is_running() -> bool:
    """Check the real Player process, only after a connection-level failure."""
    return is_roblox_running()


async def closed_by_player_exit(exc: BaseException) -> bool:
    """Whether a reset came from the Player quitting rather than from a proxy fault.

    The process is checked after a short grace period, so the active request
    path is never slowed and malformed TLS is still reported.
    """
    if not isinstance(exc, _RESET_ERRORS):
        return False
    await asyncio.sleep(_PLAYER_EXIT_GRACE_SECONDS)
    try:
        return not await asyncio.to_thread(player_is_running)
    except OSError, RuntimeError, AttributeError, ImportError:
        # Without a process detector, keep the original diagnosis
        return False


async def _read_first_head(reader: asyncio.StreamReader) -> HttpHead | None:
    try:
        return await asyncio.wait_for(read_head(reader), timeout=_FIRST_MESSAGE_TIMEOUT)
    except TimeoutError:
        return None


def _peer_port(writer: asyncio.StreamWriter) -> int | None:
    """Return the local port the client connected from."""
    match writer.get_extra_info('peername'):
        case (str(), int(port), *_):
            return port
        case _:
            return None


class ConnectionHandler:
    """Serves each accepted connection the way the proxy's routing mode requires.

    Hosts-file mode receives TLS directly. Explicit-proxy mode receives
    CONNECT requests, which are decrypted or tunneled per host. Splice mode
    relays the client's TLS and decrypts it with keys read from the client.
    """

    def __init__(self, proxy: FleasionProxy) -> None:
        self._proxy = proxy
        self.startup_peer_ports: set[int] | None = None
        self.startup_progress: dict[int, str] | None = None

    def _startup_stage(self, writer: asyncio.StreamWriter, stage: str) -> None:
        """Record only startup milestones, without collecting request data."""
        if self.startup_progress is not None and (port := _peer_port(writer)) is not None:
            self.startup_progress[port] = stage

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.startup_peer_ports is not None and (port := _peer_port(writer)) is not None:
            self.startup_peer_ports.add(port)
        if not self._proxy.tls_splice:
            if self._proxy.explicit_proxy:
                await self._serve_connect(reader, writer)
            else:
                await self._serve_hosts_tls(reader, writer)
            return

        # Spliced connections are tracked so stopping the proxy can cancel them
        task = asyncio.current_task()
        tasks = self._proxy.splice.tasks
        if task is not None:
            tasks.add(task)
        try:
            if self._proxy.explicit_proxy:
                await self._serve_connect(reader, writer)
            else:
                await self._serve_direct_splice(reader, writer)
        finally:
            writer.close()
            if task is not None:
                tasks.discard(task)

    async def _run_session(
        self,
        first: HttpHead,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        *,
        error_label: str,
    ) -> None:
        """Serve one decrypted connection, logging instead of raising on failure."""
        try:
            await self._proxy.run_http_session(first, reader, writer, host)
        except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError:
            return
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - One session must not stop the listener
            log_buffer.log('Proxy', f'{error_label} for {host}: {exc}')
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    #
    # Hosts-file mode
    #

    async def _serve_hosts_tls(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Serve a connection the hosts file redirected, already decrypted by the listener."""
        first = await _read_first_head(reader)
        host = host_header(first.headers) if first is not None else ''
        if first is None or host not in INTERCEPT_HOSTS:
            writer.close()
            return
        await self._run_session(first, reader, writer, host, error_label='Session error')

    #
    # Explicit-proxy mode
    #

    async def _serve_connect(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        connect = await _read_first_head(reader)
        if connect is None:
            writer.close()
            return

        parts = connect.first_line.split()
        method = parts[0].upper() if parts else b''
        target = parts[1].decode('ascii', errors='replace') if len(parts) >= 2 else ''
        host, _, port_text = target.rpartition(':')
        host = host.strip('[]').lower()
        try:
            port = int(port_text)
        except ValueError:
            port = 0
        if method != b'CONNECT' or not host or not 0 < port <= 65535:
            writer.write(_FORBIDDEN)
            try:
                await writer.drain()
            finally:
                writer.close()
            return

        # Unrelated hosts are only logged while "intercept all" is on
        proxy = self._proxy
        if not proxy.intercept.should_intercept(host, port):
            entry = (
                proxy.inspector.record(host, port, HTTPMethod.CONNECT, '', intercepted=False)
                if proxy.intercept.all_hosts
                else None
            )
            await serve_tunnel(reader, writer, host, port, log_entry=entry)
            return

        if self._proxy.tls_splice:
            await self.serve_splice(reader, writer, host, port, explicit=True)
            return
        await self._serve_decrypted_connect(reader, writer, host)

    async def _serve_decrypted_connect(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, host: str
    ) -> None:
        """Upgrade a CONNECT tunnel to TLS with the proxy's own certificate."""
        writer.write(_ESTABLISHED)
        await writer.drain()
        context = self._proxy.tls.default
        if context is None:
            writer.close()
            return

        try:
            await writer.start_tls(context, ssl_handshake_timeout=_FIRST_MESSAGE_TIMEOUT)
        except (ConnectionResetError, BrokenPipeError) as exc:
            log_buffer.log('TLS', f'Explicit proxy TLS upgrade connection closed for {host}: {exc}')
            return
        except OSError as exc:
            log_buffer.log('TLS', f'Explicit proxy TLS upgrade socket error for {host}: {exc!r}')
            return
        except (RuntimeError, ValueError) as exc:
            log_buffer.log('Proxy', f'Explicit proxy TLS upgrade failed for {host}: {exc}')
            writer.close()
            return

        first = await _read_first_head(reader)
        if first is None:
            writer.close()
            return
        await self._run_session(
            first, reader, writer, host, error_label='Explicit proxy session error'
        )

    #
    # Splice mode
    #

    async def _serve_direct_splice(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Splice a connection the hosts file redirected, routed by its ClientHello."""
        self._startup_stage(writer, 'waiting for local handshake')
        try:
            host, records = await asyncio.wait_for(
                read_client_hello(reader), timeout=_FIRST_MESSAGE_TIMEOUT
            )
            if host not in self._proxy.intercept.hosts:
                self._startup_stage(writer, 'route not selected')
                writer.close()
                return
            await self.serve_splice(
                reader, writer, host, 443, explicit=False, client_records=records
            )
        except asyncio.IncompleteReadError, TimeoutError:
            writer.close()
        except (OSError, ValueError) as exc:
            if not await closed_by_player_exit(exc):
                log_buffer.log('Proxy', f'Direct TLS splice failed: {exc}')
            writer.close()

    async def serve_splice(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
        *,
        explicit: bool,
        client_records: Sequence[bytes] = (),
    ) -> None:
        """Relay the client's TLS to Roblox, decrypting it once its keys are found."""
        del port
        keys = self._proxy.splice.keys
        if keys is None:
            msg = 'Splice key provider is unavailable'
            raise ValueError(msg)

        # The client's own TLS is relayed, so the upstream is plain TCP
        upstreams = self._proxy.upstreams
        self._startup_stage(writer, 'waiting for upstream TCP')
        result = await upstreams.connect(host, tls=False)
        self._startup_stage(writer, 'upstream TCP connected' if result.writer else 'TCP failed')
        if result.reader is None or result.writer is None:
            log_buffer.log(
                'Proxy',
                f'Upstream connect failed for {host}; tried {result.error or "no targets"}',
            )
            upstreams.report_failure(host, result)

            # The client may have given up by now, which makes the reply raise
            if explicit:
                writer.write(_BAD_GATEWAY)
                await writer.drain()
            writer.close()
            return

        if explicit:
            writer.write(_ESTABLISHED)
            await writer.drain()
            first_record = await self._read_client_hello_record(reader, host)
            if first_record is None:
                result.writer.close()
                writer.close()
                return
            client_records = (*client_records, first_record)

        connection = SpliceConnection(
            reader,
            writer,
            result.reader,
            result.writer,
            keys=keys,
            client_records=client_records,
            require_interception=(
                host_os.IS_MACOS and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
            ),
            client_port=_peer_port(writer),
            on_unreadable=partial(self._proxy.report_unreadable, host),
        )
        trace = self._proxy.asset_trace
        trace.splice(host, 'open')
        try:
            await connection.run(self._proxy, host)
            if connection.transparent_passthrough:
                log_buffer.log(
                    'TLS',
                    f'TLS connection for {host} used transparent passthrough '
                    f'({connection.passthrough_reason})',
                )
        except (OSError, ValueError, TimeoutError) as exc:
            if not await closed_by_player_exit(exc):
                self._log_splice_failure(connection, host, exc)
        finally:
            trace.splice(host, 'closed', detail=connection.diagnostic_state())
            result.writer.close()
            writer.close()

    @staticmethod
    async def _read_client_hello_record(reader: asyncio.StreamReader, host: str) -> bytes | None:
        """Read the first TLS record after a CONNECT, which must be a ClientHello."""
        try:
            record = await asyncio.wait_for(read_record(reader), timeout=_CLIENT_HELLO_TIMEOUT)
        except asyncio.IncompleteReadError, ConnectionResetError, TimeoutError:
            return None
        except (OSError, ValueError) as exc:
            log_buffer.log(
                'Proxy', f'Invalid TLS record after CONNECT for {host}: {type(exc).__name__}: {exc}'
            )
            return None
        if record[0] != _TLS_HANDSHAKE:
            log_buffer.log('Proxy', f'Expected TLS ClientHello after CONNECT for {host}')
            return None
        return record

    def _log_splice_failure(self, connection: SpliceConnection, host: str, exc: Exception) -> None:
        # Required interception must say plainly that the connection was not bypassed
        if connection.require_interception and isinstance(exc, TimeoutError):
            self._proxy.report_unreadable(host)
            log_buffer.log(
                'Error',
                f'Required TLS interception failed for {host}: key recovery timed out; '
                'the connection was closed, not bypassed',
            )
        self._proxy.asset_trace.splice(host, 'error', detail=type(exc).__name__)
        log_buffer.log(
            'Proxy',
            f'TLS splice failed for {host}: {type(exc).__name__}: {exc}; '
            f'{connection.diagnostic_state()}',
        )
