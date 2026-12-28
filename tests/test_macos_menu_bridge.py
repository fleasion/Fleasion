"""macOS menu helper protocol regressions."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import os
import subprocess
import sys
import json
import time
from types import SimpleNamespace
from typing import cast

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from fleasion.app import macos_menu_bridge
from fleasion.app.macos_menu_bridge import MacOSMenuBridge
from fleasion.app.tray import SystemTray


def _request_with_events(
    app: QApplication,
    bridge: MacOSMenuBridge,
    kind: str,
    **kwargs: object,
) -> dict[str, object] | None:
    payload = json.dumps({'kind': kind, **kwargs})
    script = (
        'import json,os; from fleasion.app.macos_menu_bridge import _request; '
        'print(json.dumps(_request(os.environ["TEST_SOCKET"], '
        'os.environ["TEST_SECRET"], json.loads(os.environ["TEST_MESSAGE"]))))'
    )
    child = subprocess.Popen(
        [sys.executable, '-c', script],
        env={**os.environ,
             'TEST_SOCKET': bridge._name,
             'TEST_SECRET': bridge._token,
             'TEST_MESSAGE': payload},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 5

    def check() -> None:
        if child.poll() is not None or time.monotonic() >= deadline:
            app.quit()
        else:
            QTimer.singleShot(5, check)

    QTimer.singleShot(5, check)
    app.exec()
    stdout, stderr = child.communicate(timeout=2)
    assert child.returncode == 0, stderr
    result = json.loads(stdout)
    return cast('dict[str, object] | None', result)


def test_macos_menu_bridge_roundtrip_and_dynamic_actions() -> None:
    current_app = QApplication.instance()
    app = current_app if isinstance(current_app, QApplication) else QApplication([])
    menu = QMenu()
    dashboard = menu.addAction('Dashboard')
    submenu = menu.addMenu('Configs')
    submenu.aboutToShow.connect(
        lambda: (submenu.clear(), submenu.addAction('Current config'))
    )
    menu.addSeparator()
    checked = menu.addAction('Toggle')
    checked.setCheckable(True)
    checked.setChecked(True)
    actions: list[str] = []
    dashboard.triggered.connect(lambda: actions.append('dashboard'))
    tray_icon = QSystemTrayIcon()
    tray_icon.setToolTip('Current status')
    stub = SimpleNamespace(menu=menu, tray=tray_icon)
    bridge = MacOSMenuBridge(app, cast('SystemTray', stub))
    assert bridge._server.listen(bridge._name)
    bridge._server.newConnection.connect(bridge._on_connection)
    try:
        result = _request_with_events(app, bridge, 'snapshot')
        assert result is not None and result['ok'] is True
        nodes = result['menu']
        assert isinstance(nodes, list)
        nodes = cast('list[dict[str, object]]', nodes)
        assert nodes[0]['text'] == 'Dashboard'
        assert nodes[1]['kind'] == 'menu'
        children = cast('list[dict[str, object]]', nodes[1]['children'])
        assert children[0]['text'] == 'Current config'
        assert nodes[3]['checked'] is True
        response = _request_with_events(
            app, bridge, 'trigger', id=nodes[0]['id'], text='Dashboard'
        )
        assert response is not None and response['ok'] is True
        app.processEvents()
        assert actions == ['dashboard']
        rejected = _request_with_events(
            app, bridge, 'trigger', id=nodes[0]['id'], text='Different action'
        )
        assert rejected is not None and rejected['ok'] is False
        assert actions == ['dashboard']
    finally:
        bridge.stop()
        menu.close()
        tray_icon.deleteLater()


def test_macos_menu_bridge_large_menu_and_notifications() -> None:
    current_app = QApplication.instance()
    app = current_app if isinstance(current_app, QApplication) else QApplication([])
    menu = QMenu()
    for number in range(300):
        menu.addAction(f'Config {number} — ' + ('x' * 100))
    tray_icon = QSystemTrayIcon()
    stub = SimpleNamespace(menu=menu, tray=tray_icon)
    bridge = MacOSMenuBridge(app, cast('SystemTray', stub))
    assert bridge._server.listen(bridge._name)
    bridge._server.newConnection.connect(bridge._on_connection)
    bridge.queue_notification('Fleasion', 'Window remains in the menu bar')
    try:
        result = _request_with_events(app, bridge, 'snapshot')
        assert result is not None and result['ok'] is True
        nodes = cast('list[dict[str, object]]', result['menu'])
        assert len(nodes) == 300
        assert nodes[-1]['text'] == 'Config 299 — ' + ('x' * 100)
        notices = cast('list[dict[str, object]]', result['notifications'])
        assert notices == [
            {'title': 'Fleasion', 'message': 'Window remains in the menu bar', 'timeout': 10000}
        ]
        status = _request_with_events(app, bridge, 'status')
        assert status is not None and status['notifications'] == []
    finally:
        bridge.stop()
        menu.close()
        tray_icon.deleteLater()


def test_macos_menu_bridge_falls_back_to_local_tray() -> None:
    current_app = QApplication.instance()
    app = current_app if isinstance(current_app, QApplication) else QApplication([])
    menu = QMenu()
    tray_icon = QSystemTrayIcon()
    stub = SimpleNamespace(menu=menu, tray=tray_icon)
    bridge = MacOSMenuBridge(app, cast('SystemTray', stub))
    try:
        bridge._launches = 3
        bridge._ensure_child()
        assert bridge._fallback_active
        assert tray_icon.contextMenu() is menu
        assert tray_icon.isVisible()
    finally:
        bridge.stop()
        tray_icon.hide()
        menu.close()
        tray_icon.deleteLater()


def test_macos_menu_agent_does_not_count_as_gui_process() -> None:
    from fleasion.app.process_control import _looks_like_fleasion_gui_command

    command = '/Applications/Fleasion.app/Contents/MacOS/Fleasion-v2.4.2 --macos-menu-agent'
    assert not _looks_like_fleasion_gui_command(command)
    assert _looks_like_fleasion_gui_command(command.replace(' --macos-menu-agent', ''))


def test_refreshing_the_menu_frees_the_old_submenus(monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    snapshot: dict[str, object] = {
        'menu': [
            {'kind': 'action', 'id': 'exit', 'text': 'Exit'},
            {
                'kind': 'menu',
                'text': 'Configs',
                'children': [{'kind': 'menu', 'text': 'More', 'children': []}],
            },
        ]
    }
    menus: list[QMenu] = []
    submenu_counts: list[int] = []

    def answer(*_args: object) -> dict[str, object]:
        return snapshot

    class _Tray(QSystemTrayIcon):
        def setContextMenu(self, menu: QMenu) -> None:
            menus.append(menu)
            super().setContextMenu(menu)

    class _App:
        def __init__(self, _args: list[str]) -> None:
            pass

        def setQuitOnLastWindowClosed(self, _quit: bool) -> None:
            pass

        def exec(self) -> None:
            for _ in range(3):
                menus[0].aboutToShow.emit()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                submenu_counts.append(len(menus[0].findChildren(QMenu)))

    monkeypatch.setattr(macos_menu_bridge, 'QApplication', _App)
    monkeypatch.setattr(macos_menu_bridge, 'QSystemTrayIcon', _Tray)
    monkeypatch.setattr(macos_menu_bridge, '_request', answer)
    monkeypatch.setattr(macos_menu_bridge.sys, 'platform', 'darwin')
    monkeypatch.setenv(macos_menu_bridge._NAME_ENV, 'test')
    monkeypatch.setenv(macos_menu_bridge._TOKEN_ENV, 'test')
    monkeypatch.setenv(macos_menu_bridge._PARENT_ENV, '1234')

    macos_menu_bridge.run_macos_menu_agent()

    assert submenu_counts == [2, 2, 2]
    assert [action.text() for action in menus[0].actions()] == ['Exit', 'Configs']
