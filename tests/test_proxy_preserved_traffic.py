"""The Proxy tab's "Preserve" option: what it writes, reads back and leaves out."""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from fleasion.config.settings import Settings
from fleasion.gui import preserved_traffic
from fleasion.gui.preserved_traffic import TrafficFile
from fleasion.gui.proxy_tab import ProxyTrafficTab
from fleasion.proxy.inspection.traffic import TrafficInspector
from fleasion.utils.paths import PROXY_TRAFFIC_FILE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from fleasion.gui.proxy_tab import ProxyTrafficSource
    from fleasion.proxy.types import ProxyRequestLogEntry

_LOGIN = b'_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-lets-someone-log-in.|_SECRET0123'


class _Proxy:
    """Stands in for ``ProxyMaster``."""

    def __init__(self) -> None:
        self.inspector = TrafficInspector()
        self.is_running = True
        self.replayed: list[int] = []

    @staticmethod
    def get_env_proxy_intercept_match() -> str:
        return ''

    @staticmethod
    def get_env_proxy_intercept_all() -> bool:
        return False

    def replay_env_proxy_request(self, entry_id: int, edited_text: str | None = None) -> bool:
        assert edited_text is None
        self.replayed.append(entry_id)
        return True


def _record(
    inspector: TrafficInspector, host: str = 'example.com', path: str = '/', body: bytes = b'hello'
) -> ProxyRequestLogEntry:
    entry = inspector.record(host, 443, 'POST', path, intercepted=True)
    length = str(len(body)).encode()
    entry['request_raw'] = (
        b'POST ' + path.encode() + b' HTTP/1.1\r\nhost: ' + host.encode() + b'\r\n'
        b'Cookie: .ROBLOSECURITY=' + _LOGIN + b'; other=1\r\nX-CSRF-Token: CSRF9\r\n'
        b'content-length: ' + length + b'\r\n\r\n' + body
    )
    entry['response_raw'] = bytearray(
        b'HTTP/1.1 200 OK\r\nSet-Cookie: .ROBLOSECURITY=' + _LOGIN + b'; path=/\r\n'
        b'content-length: ' + length + b'\r\n\r\n' + body
    )
    entry['status'] = 200
    return entry


@pytest.fixture
def proxy() -> _Proxy:
    return _Proxy()


@pytest.fixture
def open_tab(proxy: _Proxy) -> Iterator[Callable[[], ProxyTrafficTab]]:
    app = cast('QApplication', QApplication.instance() or QApplication([]))
    tabs: list[ProxyTrafficTab] = []

    def build() -> ProxyTrafficTab:
        settings = Settings(proxy_traffic_preserve=True)
        tab = ProxyTrafficTab(settings, cast('ProxyTrafficSource', proxy))
        tabs.append(tab)
        tab.show()
        _settle(tab)
        return tab

    yield build
    for tab in tabs:
        tab.close()
        tab.deleteLater()
    app.processEvents()
    PROXY_TRAFFIC_FILE.unlink(missing_ok=True)


def _settle(tab: ProxyTrafficTab) -> None:
    """Let the tab's running load or save end, and deliver its result."""
    for job in list(tab._preserve_jobs._running):  # pyright: ignore[reportPrivateUsage]
        job.wait()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
    QApplication.processEvents()


def _save(tab: ProxyTrafficTab) -> None:
    tab._refresh_traffic()  # pyright: ignore[reportPrivateUsage]
    tab._maybe_save_preserved_traffic()  # pyright: ignore[reportPrivateUsage]
    _settle(tab)


def _saved_rows(path: Path = PROXY_TRAFFIC_FILE) -> list[dict[str, str]]:
    return json.loads(path.read_text(encoding='utf-8'))['entries']


def _messages(path: Path = PROXY_TRAFFIC_FILE) -> bytes:
    return b''.join(
        base64.b64decode(row[name] or '')
        for row in _saved_rows(path)
        for name in ('request_raw', 'response_raw')
    )


def _shown_hosts(tab: ProxyTrafficTab) -> list[str]:
    table = tab.ui.trafficTable
    items = [table.item(row, 3) for row in range(table.rowCount())]
    return [item.text() for item in items if item is not None]


#
# Logins
#


def test_saved_traffic_holds_no_login(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    _record(proxy.inspector, body=b'{"cookie":"' + _LOGIN + b'"}')
    _record(proxy.inspector, 'auth.roblox.com', '/v2/login', b'{"password":"hunter2"}')
    _record(proxy.inspector, 'apis.roblox.com', '/oauth/v1/token', b'refresh_token=REFRESH7')

    _save(open_tab())

    saved = _messages()
    assert b'host: example.com' in saved
    for secret in (b'SECRET0123', b'CSRF9', b'hunter2', b'REFRESH7'):
        assert secret not in saved


def test_live_rows_keep_their_headers(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    entry = _record(proxy.inspector)

    _save(open_tab())

    assert b'SECRET0123' in (entry['request_raw'] or b'')


def test_a_file_from_an_older_version_is_cleaned(open_tab: Callable[[], ProxyTrafficTab]) -> None:
    entry = _record(TrafficInspector())
    old: dict[str, object] = dict(entry)
    for name in ('request_raw', 'response_raw'):
        old[name] = base64.b64encode(bytes(entry[name] or b'')).decode()
    PROXY_TRAFFIC_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROXY_TRAFFIC_FILE.write_text(json.dumps({'entries': [old]}), encoding='utf-8')
    assert b'SECRET0123' in _messages()

    tab = open_tab()
    _save(tab)

    assert _shown_hosts(tab) == ['example.com']
    assert b'SECRET0123' not in _messages()


def test_a_file_left_over_while_preserve_is_off_is_deleted(proxy: _Proxy) -> None:
    _ = QApplication.instance() or QApplication([])
    PROXY_TRAFFIC_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROXY_TRAFFIC_FILE.write_text('{"entries": []}', encoding='utf-8')

    tab = ProxyTrafficTab(Settings(), cast('ProxyTrafficSource', proxy))
    tab.deleteLater()

    assert not PROXY_TRAFFIC_FILE.exists()


def _old_file(tmp_path: Path) -> Path:
    """A file in the format of older versions, which kept the login."""
    path = tmp_path / 'proxy_traffic.json'
    raw = b'GET / HTTP/1.1\r\nCookie: .ROBLOSECURITY=' + _LOGIN + b'\r\n\r\n'
    row = {
        'time': 1.0,
        'host': 'example.com',
        'method': 'GET',
        'path': '/kept',
        'request_raw': base64.b64encode(raw).decode('ascii'),
    }
    path.write_text(json.dumps({'entries': [row]}), encoding='utf-8')
    return path


def test_starting_without_a_dashboard_removes_an_old_login(tmp_path: Path) -> None:
    path = _old_file(tmp_path)

    TrafficFile(path).remove_old_sign_ins(keep_rows=True)

    (saved,) = json.loads(path.read_text(encoding='utf-8'))['entries']
    assert saved['path'] == '/kept'
    assert _LOGIN not in base64.b64decode(saved['request_raw'])

    # Only older files need it, so a full log isn't rewritten on every start
    cleaned = path.stat()
    TrafficFile(path).remove_old_sign_ins(keep_rows=True)
    assert path.stat().st_ino == cleaned.st_ino


def test_starting_without_a_dashboard_deletes_an_unwanted_file(tmp_path: Path) -> None:
    path = _old_file(tmp_path)

    TrafficFile(path).remove_old_sign_ins(keep_rows=False)

    assert not path.exists()


def test_starting_with_no_saved_traffic_creates_no_file(tmp_path: Path) -> None:
    path = tmp_path / 'proxy_traffic.json'

    TrafficFile(path).remove_old_sign_ins(keep_rows=True)

    assert not path.exists()


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows has no owner-only mode bits')
def test_the_file_is_readable_only_by_its_owner(tmp_path: Path) -> None:
    path = tmp_path / 'traffic.json'
    file = TrafficFile(path)
    file.save([_record(TrafficInspector())], file.next_save())

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


#
# Damaged files
#


@pytest.mark.parametrize(
    'content',
    [
        b'{"entries": [{"time": 1.0, "ho',
        b'\xff\xfe\x00garbage',
        b'[]',
        b'{"entries": [1, {"time": 1.0, "host": "a", "request_raw": "not base64"}]}',
        b'{"entries": [{"time": "soon", "host": null, "size": "big"}, {}]}',
    ],
    ids=['cut off', 'not text', 'wrong shape', 'bad body', 'bad fields'],
)
def test_a_damaged_file_does_not_stop_the_tab(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], content: bytes
) -> None:
    PROXY_TRAFFIC_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROXY_TRAFFIC_FILE.write_bytes(content)

    tab = open_tab()
    _record(proxy.inspector)
    _save(tab)

    assert _shown_hosts(tab) == ['example.com']
    assert len(_saved_rows()) == 1


def test_a_damaged_row_leaves_the_others(tmp_path: Path) -> None:
    path = tmp_path / 'traffic.json'
    good = {'time': 2.0, 'host': 'good.example'}
    path.write_text(json.dumps({'entries': [{'time': 1.0}, good]}), encoding='utf-8')

    assert [entry['host'] for entry in TrafficFile(path).load()] == ['good.example']


def test_a_file_that_cannot_be_read_right_now_is_not_replaced(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab], monkeypatch: pytest.MonkeyPatch
) -> None:
    PROXY_TRAFFIC_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROXY_TRAFFIC_FILE.write_text('{"entries": []}', encoding='utf-8')

    def locked(_file: TrafficFile, _live: object) -> list[ProxyRequestLogEntry]:
        raise PermissionError

    monkeypatch.setattr(TrafficFile, 'load', locked)
    tab = open_tab()
    _record(proxy.inspector)
    _save(tab)
    tab._save_preserved_traffic_on_quit()  # pyright: ignore[reportPrivateUsage]

    assert _saved_rows() == []


#
# Size
#


def test_the_oldest_rows_are_dropped_once_the_file_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preserved_traffic, 'MAX_SAVED_ROWS', 3)
    path = tmp_path / 'traffic.json'
    file = TrafficFile(path)
    inspector = TrafficInspector()
    entries = [_record(inspector, f'{index}.example') for index in range(5)]

    file.save(entries, file.next_save())
    assert [row['host'] for row in _saved_rows(path)] == ['2.example', '3.example', '4.example']

    size = sum(len(entry[name] or b'') for entry in entries[3:] for name in ('request_raw', 'response_raw'))
    monkeypatch.setattr(preserved_traffic, 'MAX_SAVED_BYTES', size)
    file.save(entries, file.next_save())
    assert [row['host'] for row in _saved_rows(path)] == ['3.example', '4.example']


def test_reopening_the_dashboard_does_not_repeat_live_rows(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    _record(proxy.inspector, 'one.example')
    _record(proxy.inspector, 'two.example')
    _save(open_tab())

    # Closing to the tray destroys the tab, while the proxy keeps its log
    second = open_tab()
    _save(second)

    assert _shown_hosts(second) == ['one.example', 'two.example']
    assert len(_saved_rows()) == 2


#
# Timing
#


def test_saving_does_not_run_on_the_gui_thread(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    tab = open_tab()
    PROXY_TRAFFIC_FILE.unlink(missing_ok=True)
    _record(proxy.inspector)
    tab._refresh_traffic()  # pyright: ignore[reportPrivateUsage]
    tab._maybe_save_preserved_traffic()  # pyright: ignore[reportPrivateUsage]

    assert tab._preserve_jobs._running  # pyright: ignore[reportPrivateUsage]
    _settle(tab)
    assert len(_saved_rows()) == 1


def test_a_save_still_running_cannot_bring_cleared_traffic_back(tmp_path: Path) -> None:
    path = tmp_path / 'traffic.json'
    file = TrafficFile(path)
    ticket = file.next_save()

    file.delete()
    file.save([_record(TrafficInspector())], ticket)

    assert list(tmp_path.iterdir()) == []


def test_quitting_saves_rows_the_timer_has_not_reached(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    tab = open_tab()
    _record(proxy.inspector)

    tab._save_preserved_traffic_on_quit()  # pyright: ignore[reportPrivateUsage]

    assert len(_saved_rows()) == 1


#
# Replaying
#


def test_replaying_a_preserved_row_sends_it_as_a_new_live_row(
    proxy: _Proxy, open_tab: Callable[[], ProxyTrafficTab]
) -> None:
    old = _Proxy()
    _record(old.inspector, path='/saved')
    TrafficFile(PROXY_TRAFFIC_FILE).save(old.inspector.entries(), 0)
    tab = open_tab()
    tab.ui.trafficTable.selectRow(0)

    tab._replay_selected()  # pyright: ignore[reportPrivateUsage]

    (live,) = proxy.inspector.entries()
    assert proxy.replayed == [live['id']]
    assert (live['host'], live['path']) == ('example.com', '/saved')
    assert (live['request_raw'] or b'').endswith(b'\r\n\r\nhello')
