"""Control checks for a failed ordinary Env tunnel on the launch observer thread."""

from __future__ import annotations

import asyncio
import socket
import sys
from ipaddress import ip_address
from typing import TYPE_CHECKING

from fleasion.proxy.http.relay import copy_stream
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    import ssl
    import threading


async def _local_echo() -> None:
    """Exercise the relay's read and write path using only synthetic bytes."""
    left, right = socket.socketpair()
    with right:
        try:
            reader, writer = await asyncio.open_connection(sock=left)
        except BaseException:
            left.close()
            raise
        try:
            client, sender = await asyncio.open_connection(sock=right)
            echo = asyncio.create_task(copy_stream(reader, writer))
            try:
                for size in (512, 4096):
                    payload = b'x' * size
                    sender.write(payload)
                    await sender.drain()
                    if await client.readexactly(size) != payload:
                        msg = 'Local echo mismatch'
                        raise OSError(msg)
            finally:
                sender.close()
                echo.cancel()
                await asyncio.gather(echo, sender.wait_closed(), return_exceptions=True)
        finally:
            writer.close()
            await writer.wait_closed()


async def _control(host: str, address: str, context: ssl.SSLContext, prefix: str) -> None:
    loop = type(asyncio.get_running_loop()).__name__
    try:
        await asyncio.wait_for(_local_echo(), timeout=2)
    except (OSError, EOFError, RuntimeError, ValueError) as exc:
        local = f'{exc!r}'
    else:
        local = 'ok'
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(address, 443, ssl=context, server_hostname=host), timeout=5
        )
    except (OSError, EOFError, RuntimeError, ValueError) as exc:
        direct = f'{exc!r}'
    else:
        writer.close()
        direct = 'verified TLS'
    log_buffer.log('ProxyDiag', f'{prefix} {loop} local echo={local}, direct={direct}')


def compare_route(
    host: str, address: str, context: ssl.SSLContext, pid: int, cancel: threading.Event | None
) -> None:
    """Keep the original destination and certificate checks fixed across controls."""
    if (cancel and cancel.is_set()) or not ip_address(address).is_global:
        return
    prefix = f'Env control PID {pid} {host} via {address}'
    stage = 'TCP'
    try:
        with socket.create_connection((address, 443), timeout=5) as raw:
            stage = 'TLS'
            with context.wrap_socket(raw, server_hostname=host) as session:
                result = f'verified {session.version()}'
    except (OSError, ValueError) as exc:
        result = f'{stage} failed: {exc!r}'
    log_buffer.log('ProxyDiag', f'{prefix} blocking direct={result}')
    if sys.platform != 'win32':
        return
    for factory in (None, asyncio.SelectorEventLoop):
        if cancel and cancel.is_set():
            break
        try:
            asyncio.run(_control(host, address, context, prefix), loop_factory=factory)
        except (RuntimeError, OSError, ValueError) as exc:
            log_buffer.log('ProxyDiag', f'{prefix} loop unavailable: {exc!r}')
