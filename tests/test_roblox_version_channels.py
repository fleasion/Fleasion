"""The Roblox Version section: its channels, build labels and sortable tables."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fleasion.gui import roblox_version_section
from fleasion.gui.collapsible_section import CollapsibleSection
from fleasion.gui.roblox_version_browser import RobloxVersionBrowserDialog
from fleasion.gui.roblox_version_section import RobloxVersionSection
from fleasion.localization import tr
from fleasion.modifications.roblox_versions import (
    ClientVersion,
    Deployment,
    DeploymentClient,
    InstalledVersion,
    VersionSource,
    channels,
)
from fleasion.widgets.sortable_table import NO_SORT_COLUMN

if TYPE_CHECKING:
    import http.client
    from collections.abc import Generator
    from pathlib import Path

    from PySide6.QtWidgets import QTableWidget

    from fleasion.config import ConfigManager

_PATH = '/v2/client-version/WindowsPlayer/channel/'
_DAY = 24 * 60 * 60


class _FakeConnection:
    """Answer each channel with a status, private unless listed."""

    def __init__(self, statuses: dict[str, int]) -> None:
        self.statuses = statuses
        self.checked: list[str] = []
        self.closed = False

    def request(self, _method: str, url: str, *, headers: dict[str, str]) -> None:
        assert headers == {'X-Fleasion-Bypass-Custom-FFlags': '1'}
        self.checked.append(url.removeprefix(_PATH))

    def getresponse(self) -> SimpleNamespace:
        return SimpleNamespace(status=self.statuses.get(self.checked[-1], 401), read=lambda: b'')

    def close(self) -> None:
        self.closed = True


def _refresh(cache: Path, names: bytes | OSError, connection: _FakeConnection) -> list[str] | None:
    def get(_url: str, _timeout: int, _headers: dict[str, str] | None) -> bytes:
        if isinstance(names, OSError):
            raise names
        return names

    def connect(_host: str, _timeout: int) -> http.client.HTTPSConnection:
        return cast('http.client.HTTPSConnection', connection)

    return channels.refresh_channels(cache, get=get, connect=connect)


def test_a_check_remembers_the_channels_that_are_public_now(tmp_path: Path) -> None:
    cache = tmp_path / 'cache' / 'channels.json'
    names = json.dumps(['LIVE', 'production', 'ZNew', 'znew', 'zcanary', 'ZAFlag', '../etc', 7])
    connection = _FakeConnection({'znew': 200, 'zaflag': 200})
    assert channels.known_channels(cache) == list(channels.INITIAL_CHANNELS)

    assert _refresh(cache, names.encode(), connection) == ['LIVE', 'zaflag', 'znew']

    assert connection.checked == ['znew', 'zcanary', 'zaflag']
    assert connection.closed
    assert channels.known_channels(cache) == ['LIVE', 'zaflag', 'znew']


def test_channels_are_checked_at_most_once_a_day(tmp_path: Path) -> None:
    cache = tmp_path / 'channels.json'
    _refresh(cache, b'["zaflag"]', _FakeConnection({'zaflag': 200}))

    again = _FakeConnection({})
    assert _refresh(cache, b'["zaflag"]', again) is None
    assert again.checked == []

    checked_at = cache.stat().st_mtime - _DAY
    os.utime(cache, (checked_at, checked_at))
    # A channel Roblox has since closed is dropped
    assert _refresh(cache, b'["zaflag"]', again) == ['LIVE']


@pytest.mark.parametrize(
    'names,statuses',
    [
        (OSError('offline'), {}),
        (b'not json', {}),
        (b'{}', {}),
        (b'["zaflag", "zcontrol"]', {'zaflag': 200, 'zcontrol': 429}),
    ],
    ids=['offline', 'not json', 'not a list', 'rate limited'],
)
def test_an_unfinished_check_keeps_the_known_channels(
    tmp_path: Path, names: bytes | OSError, statuses: dict[str, int]
) -> None:
    cache = tmp_path / 'channels.json'
    cache.write_text('["zbeta"]', 'utf-8')
    os.utime(cache, (0, 0))
    connection = _FakeConnection(statuses)

    assert _refresh(cache, names, connection) is None

    assert channels.known_channels(cache) == ['LIVE', 'zbeta']
    assert connection.closed


@dataclass
class _Calls:
    looked_up: list[str] = field(default_factory=list[str])
    refreshes: int = 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> _Calls:
    """Replace the section's background work with a record of what it asked for."""
    recorded = _Calls()

    def load_live(_section: RobloxVersionSection, channel: str) -> None:
        recorded.looked_up.append(channel)

    def load_installed(_section: RobloxVersionSection) -> None:
        return

    def refresh(_section: RobloxVersionSection) -> None:
        recorded.refreshes += 1

    def known() -> list[str]:
        return ['LIVE', 'zaflag', 'zbeta']

    monkeypatch.setattr(RobloxVersionSection, '_load_live', load_live)
    monkeypatch.setattr(RobloxVersionSection, '_load_installed', load_installed)
    monkeypatch.setattr(RobloxVersionSection, '_refresh_channels', refresh)
    monkeypatch.setattr(roblox_version_section, 'known_channels', known)
    return recorded


@pytest.fixture
def section(calls: _Calls) -> Generator[RobloxVersionSection]:
    app = QApplication.instance() or QApplication([])
    widget = RobloxVersionSection(None)
    assert calls.looked_up == []
    yield widget
    widget.shutdown()
    widget.deleteLater()
    app.processEvents()


def _items(widget: RobloxVersionSection) -> list[str]:
    combo = widget._channel_combo  # pyright: ignore[reportPrivateUsage]
    return [combo.itemText(index) for index in range(combo.count())]


def _type_channel(widget: RobloxVersionSection, name: str) -> None:
    combo = widget._channel_combo  # pyright: ignore[reportPrivateUsage]
    edit = combo.lineEdit()
    assert edit is not None
    edit.selectAll()
    # The box has the keyboard focus and hands keys to its line edit
    QTest.keyClicks(combo, name)
    QTest.keyClick(combo, Qt.Key.Key_Return)


def test_nothing_is_read_until_the_section_is_first_opened(
    section: RobloxVersionSection, calls: _Calls
) -> None:
    collapsible = CollapsibleSection('Roblox Version', expanded=False)
    collapsible.add_widget(section)
    collapsible.opened.connect(section.on_opened)
    collapsible.show()
    QApplication.processEvents()
    assert (calls.looked_up, calls.refreshes) == ([], 0)
    assert _items(section) == ['LIVE', 'zaflag', 'zbeta']

    for _ in range(3):
        collapsible.toggle()

    assert (calls.looked_up, calls.refreshes) == (['LIVE'], 1)
    section.setParent(None)


def test_found_channels_replace_the_list_and_keep_what_was_typed(
    section: RobloxVersionSection, calls: _Calls
) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    combo.setCurrentText('zmi')

    section._apply_channels(['LIVE', 'znew'])  # pyright: ignore[reportPrivateUsage]

    assert _items(section) == ['LIVE', 'znew']
    assert combo.currentText() == 'zmi'
    assert calls.looked_up == []


@pytest.mark.parametrize(
    'typed,channel',
    [('ZMine', 'zmine'), ('zb', 'zb'), ('zbeta', 'zbeta'), ('ZBETA', 'zbeta')],
)
def test_enter_looks_up_a_typed_channel_once(
    section: RobloxVersionSection, calls: _Calls, typed: str, channel: str
) -> None:
    _type_channel(section, typed)

    assert calls.looked_up == [channel]


def test_choosing_a_listed_channel_looks_it_up_once(
    section: RobloxVersionSection, calls: _Calls
) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]

    # Pick the second entry from the open list, as a user does
    combo.showPopup()
    QTest.keyClick(combo.view(), Qt.Key.Key_Down)
    QTest.keyClick(combo.view(), Qt.Key.Key_Return)

    assert combo.currentText() == 'zaflag'
    assert calls.looked_up == ['zaflag']


def test_an_invalid_typed_channel_is_reported(section: RobloxVersionSection, calls: _Calls) -> None:
    _type_channel(section, '../etc')

    live_label = section._live_label  # pyright: ignore[reportPrivateUsage]
    assert live_label.text() == tr('modifications.versions.invalid_channel')
    assert calls.looked_up == []


def test_scrolling_over_the_channel_box_keeps_the_channel(
    section: RobloxVersionSection, calls: _Calls
) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    scroll = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )

    QApplication.sendEvent(combo, scroll)

    assert combo.currentText() == 'LIVE'
    assert calls.looked_up == []


_LIVE = ClientVersion('LIVE', '0.751.0.7511594', 'version-1111111111111111')
_JOINABLE = 'version-2222222222222222'
_TOO_OLD = 'version-3333333333333333'
_DELETED = 'version-4444444444444444'
_UNKNOWN = 'version-5555555555555555'


def _column(table: QTableWidget, column: int) -> list[str]:
    items = [table.item(row, column) for row in range(table.rowCount())]
    return [item.text() for item in items if item is not None]


def test_installed_builds_too_old_to_join_are_marked(
    section: RobloxVersionSection, tmp_path: Path
) -> None:
    builds = [(_JOINABLE, '0.747.0.7471481'), (_TOO_OLD, '0.746.0.7461267'), ('version-4', '')]
    section._apply_installed(  # pyright: ignore[reportPrivateUsage]
        [InstalledVersion(name, tmp_path, VersionSource.ROBLOX, text) for name, text in builds]
    )
    section._apply_live(_LIVE)  # pyright: ignore[reportPrivateUsage]

    table = section._table  # pyright: ignore[reportPrivateUsage]
    assert _column(table, 0) == ['0.747.0.7471481', '', '0.746.0.7461267']
    outdated = tr('modifications.versions.status.outdated')
    assert _column(table, 4) == [outdated, outdated, tr('modifications.versions.status.too_old')]


def test_a_pinned_build_too_old_to_join_warns(
    section: RobloxVersionSection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def pinned(_section: RobloxVersionSection) -> str:
        return _TOO_OLD

    def player_exe(_version_hash: str) -> Path:
        return tmp_path / 'RobloxPlayerBeta.exe'

    monkeypatch.setattr(RobloxVersionSection, '_pinned', pinned)
    monkeypatch.setattr(roblox_version_section, 'managed_player_exe', player_exe)
    build = InstalledVersion(_TOO_OLD, tmp_path, VersionSource.FLEASION, '0.746.0.7461267')
    section._apply_installed([build])  # pyright: ignore[reportPrivateUsage]
    section._apply_live(_LIVE)  # pyright: ignore[reportPrivateUsage]

    label = section._pinned_label  # pyright: ignore[reportPrivateUsage]
    assert tr('modifications.versions.status.too_old') in label.text()
    assert label.toolTip() == tr('modifications.versions.too_old_tooltip')


@pytest.mark.usefixtures('section')
def test_the_browser_says_which_builds_can_join_games(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(_dialog: RobloxVersionBrowserDialog) -> None:
        return

    monkeypatch.setattr(RobloxVersionBrowserDialog, '_load_history', load)
    dialog = RobloxVersionBrowserDialog(DeploymentClient(), live=_LIVE, installed=[], pinned='')
    dialog._apply_history(  # pyright: ignore[reportPrivateUsage]
        [
            Deployment(_JOINABLE, '0.747.0.7471481', None),
            Deployment(_TOO_OLD, '0.746.0.7461267', None),
            Deployment(_UNKNOWN, '', None),
        ]
    )

    table = dialog._table  # pyright: ignore[reportPrivateUsage]
    assert dict(zip(_column(table, 1), _column(table, 3), strict=True)) == {
        _LIVE.version_hash: tr('modifications.versions.status.live'),
        _JOINABLE: tr('modifications.versions.status.joinable'),
        _UNKNOWN: '',
        _TOO_OLD: tr('modifications.versions.status.too_old'),
    }
    dialog.deleteLater()


def _browser(
    monkeypatch: pytest.MonkeyPatch, *installed: InstalledVersion
) -> RobloxVersionBrowserDialog:
    def load(_dialog: RobloxVersionBrowserDialog) -> None:
        return

    monkeypatch.setattr(RobloxVersionBrowserDialog, '_load_history', load)
    dialog = RobloxVersionBrowserDialog(
        DeploymentClient(), live=_LIVE, installed=installed, pinned=''
    )
    dialog._apply_history(  # pyright: ignore[reportPrivateUsage]
        [Deployment(_DELETED, '0.514.0.5140398', None), Deployment(_TOO_OLD, '0.746.0.1', None)]
    )
    return dialog


def _row(dialog: RobloxVersionBrowserDialog, version_hash: str) -> int:
    return _column(dialog._table, 1).index(version_hash)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.usefixtures('section')
def test_the_browser_lists_deleted_builds_but_cannot_install_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = _browser(monkeypatch)
    table = dialog._table  # pyright: ignore[reportPrivateUsage]
    accept = dialog._accept_button  # pyright: ignore[reportPrivateUsage]
    row = _row(dialog, _DELETED)
    unavailable = tr('modifications.versions.unavailable_tooltip')
    assert _column(table, 3)[row] == tr('modifications.versions.status.unavailable')

    table.selectRow(row)
    assert not accept.isEnabled()
    assert accept.toolTip() == unavailable
    item = table.item(row, 0)
    assert item is not None
    table.itemDoubleClicked.emit(item)
    assert not dialog.selected_hash

    # Typing its hash is no way around it
    dialog._manual.setText(_DELETED)  # pyright: ignore[reportPrivateUsage]
    assert not accept.isEnabled()
    dialog._manual.clear()  # pyright: ignore[reportPrivateUsage]

    table.selectRow(_row(dialog, _TOO_OLD))
    assert accept.isEnabled()
    assert not accept.toolTip()
    dialog.deleteLater()


@pytest.mark.usefixtures('section')
def test_a_deleted_build_fleasion_already_has_can_still_be_pinned(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dialog = _browser(monkeypatch, InstalledVersion(_DELETED, tmp_path, VersionSource.FLEASION))
    dialog._table.selectRow(_row(dialog, _DELETED))  # pyright: ignore[reportPrivateUsage]

    assert dialog._accept_button.isEnabled()  # pyright: ignore[reportPrivateUsage]
    dialog.deleteLater()


def _click(table: QTableWidget, column: int) -> None:
    header = table.horizontalHeader()
    middle = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
    position = QPoint(middle, header.height() // 2)
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=position)


def _sortable_builds(folder: Path) -> list[InstalledVersion]:
    first = datetime.fromisoformat('2026-12-01T12:00:00+00:00')
    rows = [
        ('version-bbbbbbbbbbbbbbbb', VersionSource.FLEASION, '0.99.0.1', first),
        ('version-cccccccccccccccc', VersionSource.ROBLOX, '0.751.0.1', first + timedelta(days=2)),
        ('version-aaaaaaaaaaaaaaaa', VersionSource.BLOXSTRAP, '', None),
    ]
    return [
        InstalledVersion(name, folder / name, source, version, downloaded)
        for name, source, version, downloaded in rows
    ]


@pytest.mark.parametrize('column', range(4))
def test_clicking_a_column_sorts_the_installed_builds(
    section: RobloxVersionSection, tmp_path: Path, column: int
) -> None:
    table = section._table  # pyright: ignore[reportPrivateUsage]
    section.resize(900, 600)
    section.show()
    section._apply_installed(_sortable_builds(tmp_path))  # pyright: ignore[reportPrivateUsage]

    def order() -> str:
        return ''.join(text[-1] for text in _column(table, 2))

    header = table.horizontalHeader()
    assert order() == 'bca'
    assert header.sortIndicatorSection() == NO_SORT_COLUMN
    _click(table, column)
    assert order() == 'abc'
    assert header.sortIndicatorSection() == column
    _click(table, column)
    assert order() == 'cba'

    # A refresh keeps the chosen order
    section._apply_installed(_sortable_builds(tmp_path))  # pyright: ignore[reportPrivateUsage]
    assert order() == 'cba'

    # A third click returns to the default order, without an arrow
    _click(table, column)
    assert order() == 'bca'
    assert header.sortIndicatorSection() == NO_SORT_COLUMN


def test_installed_builds_start_sorted_by_status_with_live_first(
    section: RobloxVersionSection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def pinned(_section: RobloxVersionSection) -> str:
        return _JOINABLE

    monkeypatch.setattr(RobloxVersionSection, '_pinned', pinned)
    builds = [
        (_TOO_OLD, VersionSource.FLEASION, '0.746.0.1'),
        (_DELETED, VersionSource.ROBLOX, '0.750.0.1'),
        (_JOINABLE, VersionSource.FLEASION, '0.747.0.1'),
        (_LIVE.version_hash, VersionSource.ROBLOX, _LIVE.version),
    ]
    section._apply_installed(  # pyright: ignore[reportPrivateUsage]
        [InstalledVersion(name, tmp_path / name, source, text) for name, source, text in builds]
    )
    section._apply_live(_LIVE)  # pyright: ignore[reportPrivateUsage]

    table = section._table  # pyright: ignore[reportPrivateUsage]
    assert _column(table, 2) == [_LIVE.version_hash, _JOINABLE, _DELETED, _TOO_OLD]

    table.sortByColumn(4, Qt.SortOrder.DescendingOrder)
    assert _column(table, 2) == [_TOO_OLD, _DELETED, _JOINABLE, _LIVE.version_hash]


def test_the_selected_build_survives_sorting_and_refreshing(
    section: RobloxVersionSection, tmp_path: Path
) -> None:
    table = section._table  # pyright: ignore[reportPrivateUsage]
    builds = _sortable_builds(tmp_path)
    section._apply_installed(builds)  # pyright: ignore[reportPrivateUsage]
    table.selectRow(1)

    table.sortByColumn(2, Qt.SortOrder.DescendingOrder)
    assert section._selected() == builds[1]  # pyright: ignore[reportPrivateUsage]

    section._apply_installed(builds[1:])  # pyright: ignore[reportPrivateUsage]
    assert section._selected() == builds[1]  # pyright: ignore[reportPrivateUsage]

    # Once it is gone, no other build takes its place
    section._apply_installed(builds[:1])  # pyright: ignore[reportPrivateUsage]
    assert section._selected() is None  # pyright: ignore[reportPrivateUsage]


def test_the_pin_button_is_off_for_the_build_already_pinned(
    section: RobloxVersionSection, tmp_path: Path
) -> None:
    config = SimpleNamespace(roblox_version_pinned='', roblox_version_pin_enabled=False)
    section._config = cast('ConfigManager', config)  # pyright: ignore[reportPrivateUsage]
    builds = [
        InstalledVersion(_JOINABLE, tmp_path / 'joinable', VersionSource.FLEASION),
        InstalledVersion(_TOO_OLD, tmp_path / 'too-old', VersionSource.FLEASION),
        InstalledVersion(_DELETED, tmp_path / 'roblox', VersionSource.ROBLOX),
    ]
    section._apply_installed(builds)  # pyright: ignore[reportPrivateUsage]
    table = section._table  # pyright: ignore[reportPrivateUsage]
    button = section._pin_button  # pyright: ignore[reportPrivateUsage]

    def select(version_hash: str) -> None:
        table.selectRow(_column(table, 2).index(version_hash))

    select(_JOINABLE)
    assert button.isEnabled()
    button.click()
    assert (config.roblox_version_pinned, config.roblox_version_pin_enabled) == (_JOINABLE, True)
    assert not button.isEnabled()

    select(_TOO_OLD)
    assert button.isEnabled()
    # Another launcher's build has to be copied into Fleasion first
    select(_DELETED)
    assert not button.isEnabled()

    # With the pin switched off, the button switches it back on
    select(_JOINABLE)
    section._set_pin(_JOINABLE, enabled=False)  # pyright: ignore[reportPrivateUsage]
    assert button.isEnabled()
    button.click()
    assert config.roblox_version_pin_enabled
    assert not button.isEnabled()


@pytest.mark.usefixtures('section')
def test_clicking_a_column_sorts_the_browser_and_keeps_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = _browser(monkeypatch)
    table = dialog._table  # pyright: ignore[reportPrivateUsage]
    day = datetime.fromisoformat('2026-12-01T12:00:00')
    dialog._apply_history(  # pyright: ignore[reportPrivateUsage]
        [
            Deployment(_TOO_OLD, '0.99.0.1', day),
            Deployment(_JOINABLE, '0.750.0.1', day + timedelta(days=1)),
        ]
    )
    dialog.show()
    newest_first = [_LIVE.version_hash, _JOINABLE, _TOO_OLD]
    assert _column(table, 1) == newest_first
    assert table.horizontalHeader().sortIndicatorSection() == NO_SORT_COLUMN

    _click(table, 0)
    assert _column(table, 0) == ['0.99.0.1', '0.750.0.1', _LIVE.version]
    _click(table, 0)
    _click(table, 0)
    assert _column(table, 1) == newest_first
    assert table.horizontalHeader().sortIndicatorSection() == NO_SORT_COLUMN
    _click(table, 2)
    assert _column(table, 1) == newest_first[::-1]

    dialog._search.setText('0.99')  # pyright: ignore[reportPrivateUsage]
    _click(table, 1)
    shown = [text for row, text in enumerate(_column(table, 0)) if not table.isRowHidden(row)]
    assert shown == ['0.99.0.1']
    dialog.deleteLater()
