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
from fleasion.proxy.types import Direction, InterceptAction
from tests.proxy_tab_fakes import FakeProxy

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from PySide6.QtWidgets import QWidget

    from fleasion.gui.proxy_tab import ProxyTrafficSource
    from fleasion.proxy.types import AutoReplaceRule, ProxyRequestLogEntry

_BINARY = bytes(range(256)) * 4


def _post(body: bytes, *headers: bytes) -> bytes:
    lines = [b'POST /upload HTTP/1.1', b'host: example.com', *headers]
    lines.append(b'content-length: ' + str(len(body)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


def _record(proxy: FakeProxy, raw: bytes, path: str = '/upload') -> ProxyRequestLogEntry:
    entry = proxy.inspector.record('example.com', 443, 'POST', path, intercepted=True)
    entry['request_raw'] = capture_preview(raw, b'')
    return entry


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    shown: list[str] = []

    def warning(_parent: object, _title: str, text: str) -> None:
        shown.append(text)

    monkeypatch.setattr(QMessageBox, 'warning', warning)
    return shown


@pytest.fixture
def proxy() -> FakeProxy:
    return FakeProxy()


@pytest.fixture
def open_tab(
    qapp: QApplication, opened: list[QWidget], proxy: FakeProxy
) -> Callable[[], ProxyTrafficTab]:
    def build() -> ProxyTrafficTab:
        tab = ProxyTrafficTab(None, cast('ProxyTrafficSource', proxy))
        opened.append(tab)
        tab.show()
        qapp.processEvents()
        return tab

    return build


#
# Forward and drop
#


@pytest.mark.parametrize('action', list(InterceptAction))
def test_forward_and_drop_selected_act_on_every_selected_row(
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab], action: InterceptAction
) -> None:
    raw = _post(_BINARY)
    held = [
        proxy.inspector.hold(_record(proxy, raw, f'/{index}'), Direction.REQUEST, raw)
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
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    raw = _post(b'hello')
    held = [
        proxy.inspector.hold(_record(proxy, raw, f'/{index}'), Direction.REQUEST, raw)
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
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab], raw: bytes
) -> None:
    entry = _record(proxy, raw)
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert proxy.sent == [(entry['id'], raw)]


def test_replaying_with_an_edited_header_keeps_a_binary_body(
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    _record(proxy, _post(_BINARY))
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
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab], warnings: list[str]
) -> None:
    _record(proxy, _post(bytes(PREVIEW_CAPTURE_CAP + 1)))
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert not proxy.sent
    assert len(warnings) == 1


def test_replaying_a_tunnel_row_is_refused(
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab], warnings: list[str]
) -> None:
    proxy.inspector.record('example.com', 443, 'CONNECT', '', intercepted=False)
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    assert not proxy.sent
    assert len(warnings) == 1


def test_replaying_while_the_proxy_is_off_says_so_and_keeps_the_row(
    proxy: FakeProxy, open_tab: Callable[[], ProxyTrafficTab], warnings: list[str]
) -> None:
    raw = _post(b'hello')
    entry = _record(proxy, raw)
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
    proxy: FakeProxy,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rules: list[dict[str, object]],
) -> AutoReplaceRulesDialog:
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
    proxy: FakeProxy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dialog = _import(proxy, monkeypatch, tmp_path, [{'match': 123, 'replacement': 4.5}])

    assert proxy.rules[0].get('match') == '123'
    assert proxy.rules[0].get('replacement') == '4.5'
    assert proxy.rules[0].get('enabled') is True
    item = dialog.ui.rulesTable.item(0, 3)
    assert item is not None
    assert item.text() == '123'


def test_an_invalid_imported_rule_is_refused_and_keeps_the_current_rules(
    proxy: FakeProxy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, warnings: list[str]
) -> None:
    current: AutoReplaceRule = {'match': 'keep'}
    proxy.rules = [current]

    _import(proxy, monkeypatch, tmp_path, [{'match': 'ok'}, {'match': ['a', 'b']}])

    assert proxy.rules == [current]
    assert len(warnings) == 1
    assert '"match"' in warnings[0]
