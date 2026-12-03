"""Owned macOS Rosemary launches and their private TLS-secret-only key channel.

`libfleasion.keyscan.RosemaryChannel` speaks the key protocol; this module
launches the process that inherits the channel's other end and owns its
lifetime.
"""

from __future__ import annotations

import atexit
import os
import signal
import socket
import subprocess
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from libfleasion.keyscan import RosemaryChannel

from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from collections.abc import Sequence

    from libfleasion.keyscan import StopToken


@dataclass(slots=True)
class RosemarySession:
    process: subprocess.Popen[bytes]
    channel: RosemaryChannel

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def close(self) -> None:
        self.channel.close()


_active: RosemarySession | None = None
_active_lock = threading.Lock()
_cleanup_registered = threading.Event()


def active_session() -> RosemarySession | None:
    """Return only the session Fleasion itself launched and still owns."""
    with _active_lock:
        session = _active
        return session if session is not None and session.running else None


def set_active_session(session: RosemarySession | None) -> None:
    global _active
    with _active_lock:
        if session is not None and not _cleanup_registered.is_set():
            atexit.register(shutdown_active_session)
            _cleanup_registered.set()
        previous, _active = _active, session
    if previous is not None and previous is not session:
        previous.close()


def shutdown_active_session(*, terminate: bool = False) -> None:
    """Drop the owned channel; optionally close only Fleasion's process group."""
    global _active
    with _active_lock:
        session, _active = _active, None
    if session is None:
        return
    session.close()
    if terminate and session.running:
        # launch_with_private_memory uses start_new_session=True, so this group
        # is dedicated to our Roblox launch and any helpers it spawned.
        try:
            os.killpg(session.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def launch_with_private_memory(
    command: Sequence[str], *, env: dict[str, str], stdout: int | None = None
) -> RosemarySession:
    """Spawn a Rosemary-owned process with one inherited AF_UNIX capability."""
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        environment = env.copy()
        environment['FLEASION_ROSEMARY_IPC_FD'] = str(child.fileno())
        environment['FLEASION_ROSEMARY_LAUNCHER_PID'] = str(os.getpid())
        process = subprocess.Popen(
            list(command),
            env=environment,
            pass_fds=(child.fileno(),),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=stdout if stdout is not None else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except BaseException:
        parent.close()
        raise
    finally:
        child.close()
    return RosemarySession(process, RosemaryChannel(parent.detach()))


def scan_active(
    *, client_random: str, stop: StopToken | None = None
) -> dict[str, dict[str, bytes]]:
    """Recover only matching, cryptographically validated TLS secrets."""
    session = active_session()
    if session is None:
        return {}
    try:
        if stop is not None and stop.is_set():
            return {}
        return session.channel.secrets_for(client_random)
    except (OSError, ValueError) as exc:
        # A native scanner failure is not equivalent to a key that has not
        # appeared yet. It must reach the connection as an explicit failure
        log_buffer.log('Error', f'Managed Rosemary TLS key extraction failed: {exc}')
        raise
