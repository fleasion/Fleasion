"""The Proxy tab's row actions: forward, drop, replay and importing rules."""

from __future__ import annotations

import gzip
import json
import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from fleasion.gui.proxy_tab import AutoReplaceRulesDialog, ProxyTrafficTab
from fleasion.proxy.inspection.preview import PREVIEW_CAPTURE_CAP, capture_preview
from fleasion.proxy.inspection.traffic import TrafficInspector
from fleasion.proxy.types import Direction, InterceptAction

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from fleasion.gui.proxy_tab import ProxyTrafficSource
    from fleasion.proxy.types import AutoReplaceRule, ProxyRequestLogEntry

_BINARY = bytes(range(256)) * 4


class _Proxy:
    """Stands in for ``ProxyMaster``, keeping what a replay would send."""

    def __init__(self) -> None:
        self.inspector = TrafficInspector()
        self.rules: list[AutoReplaceRule] = []
        self.sent: list[tuple[int, bytes]] = []
        self.is_running = True

    def get_auto_replace_rules(self) -> list[AutoReplaceRule]:
        return self.rules

    def set_auto_replace_rules(self, rules: list[AutoReplaceRule]) -> None:
        self.rules = rules

    @staticmethod
    def get_env_proxy_intercept_match() -> str:
        return ''

    @staticmethod
    def get_env_proxy_intercept_all() -> bool:
        return False

    def replay_env_proxy_request(self, entry_id: int, edited_text: str | None = None) -> bool:
        from fleasion.proxy.inspection.preview import (  # ruff: ignore[import-outside-top-level]
            rebuild_edited_message,
        )

        entry = self.inspector.find(entry_id)
        if entry is None or not self.is_running:
            return False
        raw = entry['request_raw'] if edited_text is None else rebuild_edited_message(edited_text)
        self.sent.append((entry_id, bytes(raw or b'')))
        return True

    def record(self, raw: bytes, path: str = '/upload') -> ProxyRequestLogEntry:
        entry = self.inspector.record('example.com', 443, 'POST', path, intercepted=True)
        entry['request_raw'] = capture_preview(raw, b'')
        return entry


def _post(body: bytes, *headers: bytes) -> bytes:
    lines = [b'POST /upload HTTP/1.1', b'host: example.com', *headers]
    lines.append(b'content-length: ' + str(len(body)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    shown: list[str] = []

    def warning(_parent: object, _title: str, text: str) -> None:
        shown.append(text)

    monkeypatch.setattr(QMessageBox, 'warning', warning)
    return shown


@pytest.fixture
def proxy() -> _Proxy:
    return _Proxy()


@pytest.fixture
def open_tab(proxy: _Proxy) -> Iterator[Callable[[], ProxyTrafficTab]]:
    app = cast('QApplication', QApplication.instance() or QApplication([]))
    tabs: list[ProxyTrafficTab] = []

    def build() -> ProxyTrafficTab:
        tab = ProxyTrafficTab(None, cast('ProxyTrafficSource', proxy))
        tabs.append(tab)
        tab.show()
        app.processEvents()
        return tab

    yield build
    for tab in tabs:
        tab.close()
        tab.deleteLater()
    app.processEvents()


#
# Forward and drop
#


@pytest.mark.parametrize('action', list(InterceptAction))
def test_forward_and_drop_selected_act_on_every_selected_row(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], action: InterceptAction
) -> None:
    raw = _post(_BINARY)
    held = [
        proxy.inspector.hold(proxy.record(raw, f'/{index}'), Direction.REQUEST, raw)
        for index in range(3)
    ]
    tab = open_tab()
    table = tab.ui.trafficTable
    table.selectRow(0)
    table.selectAll()
    table.item(2, 0).setSelected(False)  # pyright: ignore[reportOptionalMemberAccess]
    for column in range(table.columnCount()):
        table.item(2, column).setSelected(False)  # pyright: ignore[reportOptionalMemberAccess]

    tab._resolve_action(action, all_rows=False)  # pyright: ignore[reportPrivateUsage]

    decisions = [pending._decision for pending in held]  # pyright: ignore[reportPrivateUsage]
    assert [decision.done() for decision in decisions] == [True, True, False]
    assert [decision.result(0) for decision in decisions[:2]] == [action, action]
    assert [bytes(pending.data) for pending in held] == [raw, raw, raw]


def test_forwarding_selected_rows_keeps_the_edit_in_the_text_box(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    raw = _post(b'hello')
    held = [
        proxy.inspector.hold(proxy.record(raw, f'/{index}'), Direction.REQUEST, raw)
        for index in range(2)
    ]
    tab = open_tab()
    tab.ui.trafficTable.selectAll()
    tab.ui.trafficTable.setCurrentCell(0, 0)
    tab.ui.trafficTable.selectAll()
    tab.ui.requestText.setPlainText(tab.ui.requestText.toPlainText().replace('hello', 'goodbye'))

    tab._resolve_action(InterceptAction.FORWARD, all_rows=False)  # pyright: ignore[reportPrivateUsage]

    assert bytes(held[0].data).endswith(b'\r\n\r\ngoodbye')
    assert bytes(held[1].data) == raw


#
# Replay
#


@pytest.mark.parametrize(
    'raw',
    [
        _post(_BINARY),
        _post(gzip.compress(b'{"a": 1}'), b'content-encoding: gzip'),
        _post(b'{"a":1}'),
        b'POST /upload HTTP/1.1\r\nhost: example.com\r\ntransfer-encoding: chunked\r\n\r\n'
        b'3\r\n\x00\xff\x01\r\n0\r\n\r\n',
    ],
    ids=['binary', 'compressed', 'compact json', 'chunked'],
)
def test_replaying_an_unedited_request_sends_its_exact_bytes(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], raw: bytes
) -> None:
    entry = proxy.record(raw)
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert proxy.sent == [(entry['id'], raw)]


def test_replaying_with_an_edited_header_keeps_a_binary_body(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    proxy.record(_post(_BINARY))
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)
    text = tab.ui.requestText.toPlainText()
    tab.ui.requestText.setPlainText(text.replace('example.com', 'other.example'))

    # A second press must build on the same original, not on the first replay
    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]
    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    for _entry_id, sent in proxy.sent:
        assert b'host: other.example\r\n' in sent
        assert sent.endswith(b'\r\n\r\n' + _BINARY)
    assert len(proxy.sent) == 2


def test_replaying_a_request_the_log_shortened_is_refused(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], warnings: list[str]
) -> None:
    proxy.record(_post(bytes(PREVIEW_CAPTURE_CAP + 1)))
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert not proxy.sent
    assert len(warnings) == 1


def test_replaying_a_tunnel_row_is_refused(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], warnings: list[str]
) -> None:
    proxy.inspector.record('example.com', 443, 'CONNECT', '', intercepted=False)
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert not proxy.sent
    assert len(warnings) == 1


def test_replaying_while_the_proxy_is_off_says_so_and_keeps_the_row(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], warnings: list[str]
) -> None:
    raw = _post(b'hello')
    entry = proxy.record(raw)
    proxy.is_running = False
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)
    tab.ui.requestText.setPlainText(tab.ui.requestText.toPlainText() + '!')

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert len(warnings) == 1
    assert entry['request_raw'] == raw


#
# Imported rules
#


def _import(
    proxy: _Proxy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rules: list[dict[str, object]]
) -> AutoReplaceRulesDialog:
    _ = QApplication.instance() or QApplication([])
    path = tmp_path / 'rules.json'
    path.write_text(json.dumps({'rules': rules}), encoding='utf-8')

    def choose(*_args: object) -> tuple[str, str]:
        return str(path), ''

    monkeypatch.setattr(QFileDialog, 'getOpenFileName', choose)
    dialog = AutoReplaceRulesDialog(cast('ProxyTrafficSource', proxy))
    dialog._import_rules()  # pyright: ignore[reportPrivateUsage]
    dialog.deleteLater()
    return dialog


def test_an_imported_rule_with_a_number_is_stored_as_text(
    proxy: _Proxy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dialog = _import(proxy, monkeypatch, tmp_path, [{'match': 123, 'replacement': 4.5}])

    assert proxy.rules[0].get('match') == '123'
    assert proxy.rules[0].get('replacement') == '4.5'
    assert proxy.rules[0].get('enabled') is True
    item = dialog.ui.rulesTable.item(0, 3)
    assert item is not None
    assert item.text() == '123'


def test_an_invalid_imported_rule_is_refused_and_keeps_the_current_rules(
    proxy: _Proxy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, warnings: list[str]
) -> None:
    current: AutoReplaceRule = {'match': 'keep'}
    proxy.rules = [current]

    _import(proxy, monkeypatch, tmp_path, [{'match': 'ok'}, {'match': ['a', 'b']}])

    assert proxy.rules == [current]
    assert len(warnings) == 1
    assert '"match"' in warnings[0]
