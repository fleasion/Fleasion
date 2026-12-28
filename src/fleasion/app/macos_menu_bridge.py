"""macOS tray agent IPC: native menu belongs to an accessory-only child process."""

from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
import subprocess
import sys
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, QTimer
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from fleasion.utils import get_icon_path, log_buffer

if TYPE_CHECKING:
    from fleasion.app.tray import SystemTray


_AGENT_FLAG = '--macos-menu-agent'
_NAME_ENV = 'FLEASION_MENU_SOCKET'
_TOKEN_ENV = 'FLEASION_MENU_TOKEN'  # ruff: ignore[hardcoded-password-string] - Environment key, not a credential
_PARENT_ENV = 'FLEASION_MENU_PARENT'
_MAX_REQUEST_BYTES = 2 * 1024 * 1024


def _request(name: str, token: str, message: dict[str, object]) -> dict[str, object] | None:
    """Make a bounded request to the main process without an extra thread."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        return None
    request = {'token': token, **message}
    socket.write(json.dumps(request, separators=(',', ':')).encode() + b'\n')
    socket.flush()
    if socket.bytesToWrite() and not socket.waitForBytesWritten(500):
        socket.abort()
        return None
    response = bytearray()
    while len(response) < _MAX_REQUEST_BYTES:
        if not socket.bytesAvailable() and not socket.waitForReadyRead(750):
            break
        response.extend(socket.readAll().data())
        if b'\n' in response:
            break
    socket.disconnectFromServer()
    try:
        result = json.loads(bytes(response).split(b'\n', 1)[0])
    except ValueError, UnicodeDecodeError:
        return None
    return cast('dict[str, object]', result) if isinstance(result, dict) else None


def _icon_data(icon: QIcon) -> str:
    if icon.isNull():
        return ''
    pixmap = icon.pixmap(18, 18)
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not pixmap.save(buffer, 'PNG'):
        return ''
    buffer.close()
    return base64.b64encode(data.data()).decode('ascii')


def _load_icon(encoded: object) -> QIcon:
    if not isinstance(encoded, str) or not encoded:
        return QIcon()
    try:
        png = base64.b64decode(encoded, validate=True)
    except ValueError, binascii.Error:
        return QIcon()
    pixmap = QPixmap()
    return QIcon(pixmap) if pixmap.loadFromData(png, 'PNG') else QIcon()


class MacOSMenuBridge(QObject):
    """Expose the main process's existing QAction tree to the accessory agent."""

    def __init__(self, app: QApplication, tray: SystemTray) -> None:
        super().__init__(app)
        self._tray = tray
        self._server = QLocalServer(self)
        self._name = f'FleasionMenu-{os.getpid()}-{secrets.token_hex(5)}'
        self._token = secrets.token_hex(24)
        self._actions: dict[str, QAction] = {}
        self._sockets: set[QLocalSocket] = set()
        self._pending: dict[QLocalSocket, bytearray] = {}
        self._child: subprocess.Popen[bytes] | None = None
        self._stopping = False
        self._fallback_active = False
        self._notifications: list[dict[str, object]] = []
        self._launches = 0
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(2000)
        self._watchdog.timeout.connect(self._ensure_child)

    def start(self) -> bool:
        if not self._server.listen(self._name):
            log_buffer.log('Tray', f'macOS menu IPC failed to listen: {self._server.errorString()}')
            self._activate_fallback()
            return False
        self._server.newConnection.connect(self._on_connection)
        self._watchdog.start()
        self._ensure_child()
        return True

    def _ensure_child(self) -> None:
        if self._stopping or (self._child is not None and self._child.poll() is None):
            return
        if self._launches >= 3:
            self._watchdog.stop()
            log_buffer.log('Tray', 'macOS menu agent failed repeatedly; using the main tray')
            self._activate_fallback()
            return
        self._launches += 1
        args = (
            [sys.executable, _AGENT_FLAG]
            if getattr(sys, 'frozen', False)
            else [sys.executable, '-m', 'fleasion', _AGENT_FLAG]
        )
        env = os.environ.copy()
        env.update(
            {
                _NAME_ENV: self._name,
                _TOKEN_ENV: self._token,
                _PARENT_ENV: str(os.getpid()),
            }
        )
        try:
            self._child = subprocess.Popen(
                args,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            log_buffer.log('Tray', f'macOS menu agent launch failed: {exc}')
            return
        log_buffer.log('Tray', f'macOS menu agent PID {self._child.pid}')

    def _activate_fallback(self) -> None:
        if self._fallback_active or self._stopping:
            return
        self._fallback_active = True
        self._tray.tray.setContextMenu(self._tray.menu)
        self._tray.tray.show()

    def queue_notification(self, title: str, message: str, timeout_ms: int = 10000) -> None:
        """Relay notifications from the hidden main tray to the visible agent."""
        if self._fallback_active:
            self._tray.tray.showMessage(
                title, message, QSystemTrayIcon.MessageIcon.Information, timeout_ms
            )
        else:
            self._notifications.append({'title': title, 'message': message, 'timeout': timeout_ms})

    def _take_notifications(self) -> list[dict[str, object]]:
        messages, self._notifications = self._notifications, []
        return messages

    def stop(self) -> None:
        self._stopping = True
        self._watchdog.stop()
        self._server.close()
        if self._child is not None and self._child.poll() is None:
            self._child.terminate()
        self._child = None
        for socket in tuple(self._sockets):
            socket.abort()
        self._sockets.clear()
        self._pending.clear()

    def _on_connection(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            self._sockets.add(socket)
            self._pending[socket] = bytearray()
            socket.readyRead.connect(lambda s=socket: self._on_data(s))
            socket.disconnected.connect(lambda s=socket: self._forget(s))
            if socket.bytesAvailable():
                self._on_data(socket)

    def _forget(self, socket: QLocalSocket) -> None:
        self._sockets.discard(socket)
        self._pending.pop(socket, None)
        socket.deleteLater()

    def _on_data(self, socket: QLocalSocket) -> None:
        buffer = self._pending.get(socket)
        if buffer is None:
            return
        buffer.extend(socket.readAll().data())
        if len(buffer) > _MAX_REQUEST_BYTES:
            socket.abort()
            return
        if b'\n' not in buffer:
            return
        try:
            request = json.loads(bytes(buffer).split(b'\n', 1)[0])
        except ValueError, UnicodeDecodeError:
            socket.abort()
            return
        if not isinstance(request, dict):
            socket.abort()
            return
        request = cast('dict[str, object]', request)
        if request.get('token') != self._token:
            socket.abort()
            return
        kind = request.get('kind')
        result: dict[str, object] = {'ok': True}
        if kind == 'snapshot':
            result['menu'] = self._snapshot()
            result['tooltip'] = self._tray.tray.toolTip()
            result['icon'] = _icon_data(self._tray.tray.icon())
            result['notifications'] = self._take_notifications()
        elif kind == 'status':
            result['tooltip'] = self._tray.tray.toolTip()
            result['notifications'] = self._take_notifications()
        elif kind == 'trigger':
            key = request.get('id')
            action = self._actions.get(key) if isinstance(key, str) else None
            if action is not None and action.text() == request.get('text') and action.isEnabled():
                QTimer.singleShot(0, action.trigger)
            else:
                result['ok'] = False
        else:
            result['ok'] = False
        socket.write(json.dumps(result, separators=(',', ':')).encode() + b'\n')
        socket.flush()
        socket.disconnectFromServer()

    def _snapshot(self) -> list[dict[str, object]]:
        self._actions.clear()

        def walk(menu: QMenu, prefix: str) -> list[dict[str, object]]:
            menu.aboutToShow.emit()
            nodes: list[dict[str, object]] = []
            for index, action in enumerate(menu.actions()):
                key = f'{prefix}.{index}'
                if action.isSeparator():
                    nodes.append({'kind': 'separator'})
                    continue
                submenu = action.menu()
                node: dict[str, object] = {
                    'text': action.text(),
                    'enabled': action.isEnabled(),
                    'checked': action.isChecked(),
                    'checkable': action.isCheckable(),
                }
                if isinstance(submenu, QMenu):
                    node['kind'] = 'menu'
                    node['children'] = walk(submenu, key)
                else:
                    node['kind'] = 'action'
                    node['id'] = key
                    self._actions[key] = action
                if not action.icon().isNull():
                    node['icon'] = _icon_data(action.icon())
                nodes.append(node)
            return nodes

        return walk(self._tray.menu, '')


def run_macos_menu_agent() -> None:
    """Run only the Qt native status item, without loading Fleasion's backend."""
    name = os.environ.get(_NAME_ENV, '')
    token = os.environ.get(_TOKEN_ENV, '')
    parent_text = os.environ.get(_PARENT_ENV, '')
    try:
        parent = int(parent_text)
    except ValueError:
        return
    if not name or not token or parent <= 1 or sys.platform != 'darwin':
        return

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    menu = QMenu()
    tray = QSystemTrayIcon()
    tray.setContextMenu(menu)
    icon_path = get_icon_path()
    if icon_path is not None:
        tray.setIcon(QIcon(str(icon_path)))

    def render(nodes: object, target: QMenu) -> None:
        if not isinstance(nodes, list):
            return
        # Clearing removes the entries but keeps the submenus behind them
        target.clear()
        for submenu in target.findChildren(
            QMenu, options=Qt.FindChildOption.FindDirectChildrenOnly
        ):
            submenu.deleteLater()

        for node in nodes:
            if not isinstance(node, dict):
                continue
            kind = node.get('kind')
            if kind == 'separator':
                target.addSeparator()
                continue
            label = str(node.get('text') or '')
            if kind == 'menu':
                submenu = target.addMenu(label)
                if submenu is not None:
                    submenu.setEnabled(bool(node.get('enabled', True)))
                    render(node.get('children'), submenu)
                continue
            if kind != 'action':
                continue
            action = target.addAction(label)
            action.setEnabled(bool(node.get('enabled', True)))
            action.setCheckable(bool(node.get('checkable', False)))
            action.setChecked(bool(node.get('checked', False)))
            icon = _load_icon(node.get('icon'))
            if not icon.isNull():
                action.setIcon(icon)
            action_id = str(node.get('id') or '')
            action.triggered.connect(
                lambda _checked=False, key=action_id, text=label: _request(
                    name, token, {'kind': 'trigger', 'id': key, 'text': text}
                )
            )

    def show_notifications(result: dict[str, object]) -> None:
        notices = result.get('notifications')
        if not isinstance(notices, list):
            return
        for notice in notices:
            if not isinstance(notice, dict):
                continue
            title = notice.get('title')
            message = notice.get('message')
            timeout = notice.get('timeout')
            if isinstance(title, str) and isinstance(message, str):
                tray.showMessage(
                    title,
                    message,
                    QSystemTrayIcon.MessageIcon.Information,
                    timeout if isinstance(timeout, int) else 10000,
                )

    def refresh() -> None:
        result = _request(name, token, {'kind': 'snapshot'})
        if result is None:
            return
        render(result.get('menu'), menu)
        tooltip = result.get('tooltip')
        if isinstance(tooltip, str):
            tray.setToolTip(tooltip)
        icon = _load_icon(result.get('icon'))
        if not icon.isNull():
            tray.setIcon(icon)
        show_notifications(result)

    # A refresh at the start of menu tracking preserves live state and configs.
    menu.aboutToShow.connect(refresh)
    refresh()
    tray.show()

    status_timer = QTimer()

    def refresh_tooltip() -> None:
        result = _request(name, token, {'kind': 'status'})
        if result is not None:
            if isinstance(result.get('tooltip'), str):
                tray.setToolTip(cast('str', result['tooltip']))
            show_notifications(result)

    status_timer.timeout.connect(refresh_tooltip)
    status_timer.start(2000)

    def check_parent() -> None:
        if os.getppid() != parent:
            app.quit()

    timer = QTimer()
    timer.timeout.connect(check_parent)
    timer.start(1000)
    app.exec()
    tray.hide()
