"""Detect the Windows BBR2 loopback stall without changing network settings."""

from __future__ import annotations

import asyncio
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

from fleasion.proxy.http.relay import copy_stream
from fleasion.proxy.system import host_os
from fleasion.utils import log_buffer

NETSH = Path(os.environ.get(host_os.SYSTEM_ROOT_ENV_KEY, r'C:\Windows')) / 'System32' / 'netsh.exe'
_PENDING = threading.Event()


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


def internet_provider() -> str | None:
    """Read the Internet template without depending on translated field names."""
    if not host_os.IS_WINDOWS:
        return None
    try:
        result = subprocess.run(
            [str(NETSH), 'interface', 'tcp', 'show', 'supplemental', 'template=internet'],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            timeout=3,
            check=False,
            cwd=NETSH.parent,
        )
    except OSError, subprocess.SubprocessError:
        return None
    providers = re.findall(rb'\b(BBR2|CUBIC|DCTCP|CTCP)\b', result.stdout, re.IGNORECASE)
    if result.returncode or len(providers) != 1:
        return None
    return providers[0].decode('ascii').upper()


async def _exchange(client: asyncio.StreamReader, sender: asyncio.StreamWriter) -> None:
    for size in (512, 4096):
        payload = b'x' * size
        sender.write(payload)
        await sender.drain()
        if await client.readexactly(size) != payload:
            msg = 'Unexpected loopback reply'
            raise OSError(msg)


async def _echo_stalled() -> bool:
    """Repeat two small exchanges on one Windows TCP pair, timing only the data."""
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
                await asyncio.wait_for(_exchange(client, sender), timeout=2)
            except TimeoutError:
                return not echo.done()
            finally:
                echo.cancel()
                sender.close()
                await asyncio.gather(echo, return_exceptions=True)
        finally:
            writer.close()
    return False


def confirmed_stall() -> bool:
    """Confirm a Windows launch or handshake failure with a local data timeout."""
    if internet_provider() != 'BBR2':
        return False
    try:
        stalled = asyncio.run(_echo_stalled())
    except OSError, EOFError, ValueError, RuntimeError:
        return False
    log_buffer.log('ProxyDiag', f'Windows Internet TCP provider=BBR2, local echo stalled={stalled}')
    return stalled


def check_hidden_player(cancel: threading.Event | None) -> None:
    """Coalesce retries from players launched while the first is stuck."""
    if (cancel and cancel.is_set()) or not _launch_check.claim():
        return
    if confirmed_stall() and not (cancel and cancel.is_set()):
        _PENDING.set()


def take_prompt() -> bool:
    if not _PENDING.is_set():
        return False
    _PENDING.clear()
    return True
