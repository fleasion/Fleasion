"""Single-instance state and the local command server."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QSharedMemory
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from fleasion.app.process_control import (
    SINGLE_INSTANCE_CONTROL_SERVER as _SINGLE_INSTANCE_CONTROL_SERVER,
    other_fleasion_pids as _other_fleasion_pids,
)
from fleasion.app.roblox_launch import launch_roblox_uri_for_instance
from fleasion.utils import (
    log_buffer,
    run_in_thread,
)

if TYPE_CHECKING:
    from collections.abc import Collection

    from PySide6.QtWidgets import (
        QApplication,
    )

    from fleasion.app.tray import SystemTray


SINGLE_INSTANCE_KEY = 'FleasionSingleInstance'


@dataclass(slots=True)
class SingleInstanceState:
    shared_memory: QSharedMemory | None = None
    control_server: QLocalServer | None = None
    app: QApplication | None = None
    tray: SystemTray | None = None

    handed_over: bool = False
    """Whether a verified replacement has taken over, and this process only has to exit."""


single_instance_state = SingleInstanceState()


def should_reclaim_stale_single_instance(
    error: QSharedMemory.SharedMemoryError, replacement_pids: Collection[int] = ()
) -> bool:
    """Return True when a stale Qt singleton marker can be safely reclaimed."""
    if error != QSharedMemory.SharedMemoryError.AlreadyExists:
        return False
    if not (sys.platform == 'darwin' or sys.platform.startswith('linux')):
        return False
    return not set(_other_fleasion_pids()).difference(replacement_pids)


def claim_single_instance(
    replacement_pids: Collection[int] = (),
) -> QSharedMemory.SharedMemoryError:
    """Take the single-instance lock, and keep it for as long as Fleasion runs.

    Parameters
    ----------
    replacement_pids : Collection[int]
        Processes of a replacement that is waiting for this one, so they can't
        be what holds the lock.

    Returns
    -------
    QSharedMemory.SharedMemoryError
        ``NoError`` once the lock is held, otherwise what stopped it.
    """
    lock = QSharedMemory(SINGLE_INSTANCE_KEY)
    created = lock.create(1)
    if not created and should_reclaim_stale_single_instance(lock.error(), replacement_pids):
        # A hard termination can leave Qt's native shared-memory segment behind
        # on Unix-like platforms. Attach/detach removes it when no real
        # Fleasion GUI process still owns it; Linux proxy helpers are ignored by
        # other_fleasion_pids() because they are not app instances
        stale = QSharedMemory(SINGLE_INSTANCE_KEY)
        if stale.attach():
            stale.detach()
        lock = QSharedMemory(SINGLE_INSTANCE_KEY)
        created = lock.create(1)

    if not created:
        return lock.error()
    single_instance_state.shared_memory = lock
    return QSharedMemory.SharedMemoryError.NoError


def is_held_by_another_instance(error: QSharedMemory.SharedMemoryError) -> bool:
    """Whether claiming the lock failed because another Fleasion holds it."""
    if error == QSharedMemory.SharedMemoryError.AlreadyExists:
        return True
    # Windows doesn't let a normal process open what an elevated one created
    return sys.platform == 'win32' and error == QSharedMemory.SharedMemoryError.PermissionDenied


def handle_single_instance_command(socket: QLocalSocket, tray: SystemTray) -> None:
    try:
        command = bytes(socket.readAll().data()).decode('utf-8', errors='replace').strip()
    except RuntimeError:
        return
    if command.lower() == 'quit':
        tray.exit_app()
    elif command.lower() == 'quit-preserve-env-player':
        tray.exit_app(preserve_roblox=True)
    elif command.lower().startswith('launch-roblox\n'):
        target = command.split('\n', 1)[1].strip()
        if target.startswith(('roblox:', 'roblox-player:')):
            run_in_thread(launch_roblox_uri_for_instance)(tray, target)


def start_single_instance_control_server(
    app: QApplication, tray: SystemTray
) -> QLocalServer | None:
    """Start a local control endpoint for clean single-instance handoff."""
    server = QLocalServer(app)

    if not server.listen(_SINGLE_INSTANCE_CONTROL_SERVER):
        QLocalServer.removeServer(_SINGLE_INSTANCE_CONTROL_SERVER)
        if not server.listen(_SINGLE_INSTANCE_CONTROL_SERVER):
            log_buffer.log('App', 'Single-instance control server could not start')
            return None

    def _handle_connection() -> None:
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            socket.readyRead.connect(lambda s=socket: handle_single_instance_command(s, tray))
            if socket.bytesAvailable() > 0:
                handle_single_instance_command(socket, tray)

            # The server would otherwise keep every socket until Fleasion exits
            socket.disconnected.connect(socket.deleteLater)
            if socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
                socket.deleteLater()

    server.newConnection.connect(_handle_connection)
    return server
