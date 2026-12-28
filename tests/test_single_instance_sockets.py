"""Sockets of the requests another launch sends to the running Fleasion."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QApplication

from fleasion.app import single_instance

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from fleasion.app.tray import SystemTray

_CONNECTIONS = 5


def _process_until(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 5.0
    while not condition() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time.sleep(0.005)
    return condition()


def test_finished_launch_requests_free_their_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    app = cast('QApplication', QApplication.instance() or QApplication([]))
    name = f'fleasion-test-{uuid.uuid4().hex}'
    exits: list[None] = []

    class _Tray:
        def exit_app(self) -> None:
            exits.append(None)

    monkeypatch.setattr(single_instance, '_SINGLE_INSTANCE_CONTROL_SERVER', name)
    server = single_instance.start_single_instance_control_server(app, cast('SystemTray', _Tray()))
    assert server is not None

    try:
        for sent in range(1, _CONNECTIONS + 1):
            client = QLocalSocket()
            client.connectToServer(name)
            assert client.waitForConnected(1000)
            client.write(b'quit\n')
            client.waitForBytesWritten(1000)
            client.disconnectFromServer()

            # Every request still has to be read before its socket goes
            assert _process_until(lambda sent=sent: len(exits) == sent)

        assert _process_until(lambda: not server.findChildren(QLocalSocket))
    finally:
        server.close()
        server.deleteLater()
