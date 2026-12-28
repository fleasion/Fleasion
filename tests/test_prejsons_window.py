"""The PreJsons window: what it fetches, and its cards while it is closed."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QApplication, QMenu

from fleasion.gui import prejsons_dialog
from fleasion.gui.prejsons_dialog import GameCard, PreJsonsDialog

if TYPE_CHECKING:
    from collections.abc import Iterator

_IMPORT_WITHOUT_NETWORK = """
import socket
import threading

requests = []


def refuse(*args, **kwargs):
    requests.append(args)
    raise OSError('no network')


socket.getaddrinfo = refuse
import fleasion.gui.prejsons_dialog

for thread in threading.enumerate():
    if thread is not threading.current_thread():
        thread.join(10)
print(len(requests))
"""


def test_importing_the_window_fetches_nothing() -> None:
    result = subprocess.run(
        [sys.executable, '-c', _IMPORT_WITHOUT_NETWORK],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    assert result.stdout.split() == ['0']


@pytest.fixture
def dialog(monkeypatch: pytest.MonkeyPatch) -> Iterator[PreJsonsDialog]:
    app = cast('QApplication', QApplication.instance() or QApplication([]))

    def start_load(_dialog: PreJsonsDialog) -> None: ...

    monkeypatch.setattr(PreJsonsDialog, '_start_load', start_load)
    monkeypatch.setattr(prejsons_dialog, '_default_thumb_bytes_cache', [b'default'])
    dialog = PreJsonsDialog()
    for name in ('Arsenal', 'Bee Swarm', 'Arcade'):
        card = GameCard(dialog.container)
        card.set_data(name)
        vars(dialog)['_cards'].append(card)
    dialog._place_all()  # pyright: ignore[reportPrivateUsage]
    dialog.show()
    app.processEvents()
    yield dialog
    dialog.close()
    dialog.deleteLater()
    app.processEvents()


def _placed(dialog: PreJsonsDialog) -> list[str]:
    cards = vars(dialog)['_cards']
    return [card.game_name for card in cards if dialog.grid.indexOf(card) >= 0]


def test_a_resize_that_settles_after_closing_keeps_every_card(dialog: PreJsonsDialog) -> None:
    dialog.resize(1400, 600)
    dialog.close()
    dialog._on_resize_settled()  # pyright: ignore[reportPrivateUsage]

    assert _placed(dialog) == ['Arsenal', 'Bee Swarm', 'Arcade']


def test_a_resize_keeps_the_search(dialog: PreJsonsDialog) -> None:
    dialog.search_edit.setText('arc')
    dialog._apply_filter()  # pyright: ignore[reportPrivateUsage]
    dialog.resize(1400, 600)
    dialog._on_resize_settled()  # pyright: ignore[reportPrivateUsage]
    assert _placed(dialog) == ['Arcade']


def test_opening_the_window_fetches_the_default_thumbnail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = QApplication.instance() or QApplication([])
    fetched = threading.Event()

    def start_load(_dialog: PreJsonsDialog) -> None: ...

    monkeypatch.setattr(PreJsonsDialog, '_start_load', start_load)
    monkeypatch.setattr(prejsons_dialog, '_default_thumb_bytes_cache', [])
    monkeypatch.setattr(prejsons_dialog, '_get_default_thumb_bytes', fetched.set)

    dialog = PreJsonsDialog()

    assert fetched.wait(5)
    dialog.deleteLater()


def test_a_closed_card_menu_is_deleted(
    dialog: PreJsonsDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Menu(QMenu):
        def exec(self, *_args: object) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
            return

    monkeypatch.setattr(prejsons_dialog, 'QMenu', _Menu)
    card = vars(dialog)['_cards'][0]
    card._show_context_menu(QPoint())
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert not card.findChildren(QMenu)
