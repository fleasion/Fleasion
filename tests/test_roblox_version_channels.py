"""The Roblox Version section's channel box offers public channels and takes typed names."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fleasion.gui.roblox_version_section import RobloxVersionSection
from fleasion.localization import tr
from fleasion.modifications.roblox_versions import (
    PUBLIC_CHANNELS,
    ClientVersion,
    DeploymentClient,
    normalise_channel,
)

if TYPE_CHECKING:
    from collections.abc import Generator


class _FakeClient(DeploymentClient):
    """Answer every channel, and record the ones that were looked up."""

    def __init__(self) -> None:
        super().__init__()
        self.looked_up: list[str] = []

    def client_version(self, channel: str = 'LIVE') -> ClientVersion:
        self.looked_up.append(channel)
        return ClientVersion(channel, '0.751.0.7511591', 'version-0123456789abcdef')


@pytest.fixture
def client() -> _FakeClient:
    return _FakeClient()


@pytest.fixture
def section(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch
) -> Generator[RobloxVersionSection]:
    app = QApplication.instance() or QApplication([])

    # Look channels up on the calling thread, so each test sees the result at once
    def load_live(_section: RobloxVersionSection, channel: str) -> None:
        client.client_version(channel)

    monkeypatch.setattr(RobloxVersionSection, '_load_live', load_live)
    widget = RobloxVersionSection(None, client=client)
    yield widget
    widget.shutdown()
    widget.deleteLater()
    app.processEvents()


def _type_channel(widget: RobloxVersionSection, name: str) -> None:
    combo = widget._channel_combo  # pyright: ignore[reportPrivateUsage]
    edit = combo.lineEdit()
    assert edit is not None
    edit.selectAll()
    # The box has the keyboard focus and hands keys to its line edit
    QTest.keyClicks(combo, name)
    QTest.keyClick(combo, Qt.Key.Key_Return)


def test_opening_the_section_lists_channels_without_looking_them_up(
    section: RobloxVersionSection, client: _FakeClient
) -> None:
    section.show()
    QApplication.processEvents()

    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    assert [combo.itemText(index) for index in range(combo.count())] == list(PUBLIC_CHANNELS)
    assert combo.currentText() == 'LIVE'
    assert client.looked_up == ['LIVE']


def test_public_channels_are_canonical_names() -> None:
    assert [normalise_channel(channel) for channel in PUBLIC_CHANNELS] == list(PUBLIC_CHANNELS)


@pytest.mark.parametrize(
    'typed,channel', [('ZMine', 'zmine'), ('zc', 'zc'), ('zbeta', 'zbeta'), ('ZBETA', 'zbeta')]
)
def test_enter_looks_up_a_typed_channel_once(
    section: RobloxVersionSection, client: _FakeClient, typed: str, channel: str
) -> None:
    client.looked_up.clear()

    _type_channel(section, typed)

    assert client.looked_up == [channel]


def test_choosing_a_listed_channel_looks_it_up_once(
    section: RobloxVersionSection, client: _FakeClient
) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    client.looked_up.clear()

    # Pick the second entry from the open list, as a user does
    combo.showPopup()
    QTest.keyClick(combo.view(), Qt.Key.Key_Down)
    QTest.keyClick(combo.view(), Qt.Key.Key_Return)

    assert combo.currentText() == PUBLIC_CHANNELS[1]
    assert client.looked_up == [PUBLIC_CHANNELS[1]]


def test_an_invalid_typed_channel_is_reported(
    section: RobloxVersionSection, client: _FakeClient
) -> None:
    client.looked_up.clear()

    _type_channel(section, '../etc')

    live_label = section._live_label  # pyright: ignore[reportPrivateUsage]
    assert live_label.text() == tr('modifications.versions.invalid_channel')
    assert client.looked_up == []


def test_scrolling_over_the_channel_box_keeps_the_channel(
    section: RobloxVersionSection, client: _FakeClient
) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    client.looked_up.clear()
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
    assert client.looked_up == []
