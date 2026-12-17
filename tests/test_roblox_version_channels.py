"""The Roblox Version section's channel dropdown lists public channels and takes typed names."""

from __future__ import annotations

import json
import os
import time
import urllib.error
from email.message import Message
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from fleasion.gui.roblox_version_section import RobloxVersionSection
from fleasion.localization import tr
from fleasion.modifications.roblox_versions import ClientVersion, DeploymentClient
from fleasion.modifications.roblox_versions.deployment import CHANNEL_LIST_URL

if TYPE_CHECKING:
    from collections.abc import Generator

_CLIENT_VERSION = 'https://clientsettingscdn.roblox.com/v2/client-version/WindowsPlayer'
_LIVE = ClientVersion('LIVE', '0.751.0.7511591', 'version-0123456789abcdef')
_BETA = ClientVersion('zbeta', '0.752.0.7520001', 'version-fedcba9876543210')
_WAIT_SECONDS = 5.0


def _answer(version: ClientVersion) -> bytes:
    return json.dumps(
        {
            'version': version.version,
            'clientVersionUpload': version.version_hash,
        }
    ).encode()


_RESPONSES: dict[str, bytes] = {
    CHANNEL_LIST_URL: json.dumps(['zbeta', 'zcanary']).encode(),
    _CLIENT_VERSION: _answer(_LIVE),
    f'{_CLIENT_VERSION}/channel/zbeta': _answer(_BETA),
}


def _get(url: str, _timeout: int, _headers: dict[str, str] | None) -> bytes:
    body = _RESPONSES.get(url)
    if body is None:
        raise urllib.error.HTTPError(url, 401, 'private', Message(), None)
    return body


@pytest.fixture
def section() -> Generator[RobloxVersionSection]:
    app = QApplication.instance() or QApplication([])
    widget = RobloxVersionSection(None, client=DeploymentClient(get=_get))
    yield widget
    widget.shutdown()
    widget.deleteLater()
    app.processEvents()


def _items(widget: RobloxVersionSection) -> list[str]:
    combo = widget._channel_combo  # pyright: ignore[reportPrivateUsage]
    return [combo.itemText(index) for index in range(combo.count())]


def _wait_for_items(widget: RobloxVersionSection, count: int) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    while len(_items(widget)) != count and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)


def test_opening_the_section_lists_the_channels_that_answer(
    section: RobloxVersionSection,
) -> None:
    assert _items(section) == ['LIVE']

    section.show()
    _wait_for_items(section, 2)

    assert _items(section) == ['LIVE', 'zbeta']


def test_listed_channels_keep_the_typed_name_and_show_their_version(
    section: RobloxVersionSection,
) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    combo.setCurrentText('zmine')

    section._apply_channels([_LIVE, _BETA])  # pyright: ignore[reportPrivateUsage]

    assert _items(section) == ['LIVE', 'zbeta']
    assert combo.currentText() == 'zmine'
    assert combo.itemData(1, Qt.ItemDataRole.ToolTipRole) == tr(
        'modifications.versions.channel_serves', version=_BETA.version
    )


def test_choosing_a_channel_looks_up_its_build(section: RobloxVersionSection) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    section._apply_channels([_LIVE, _BETA])  # pyright: ignore[reportPrivateUsage]
    live_label = section._live_label  # pyright: ignore[reportPrivateUsage]

    combo.setCurrentIndex(1)
    combo.textActivated.emit('zbeta')
    deadline = time.monotonic() + _WAIT_SECONDS
    while _BETA.version not in live_label.text() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)

    assert _BETA.version in live_label.text()


def test_an_invalid_typed_channel_is_reported(section: RobloxVersionSection) -> None:
    combo = section._channel_combo  # pyright: ignore[reportPrivateUsage]
    combo.setCurrentText('../etc')

    section._on_channel_entered()  # pyright: ignore[reportPrivateUsage]

    live_label = section._live_label  # pyright: ignore[reportPrivateUsage]
    assert live_label.text() == tr('modifications.versions.invalid_channel')
