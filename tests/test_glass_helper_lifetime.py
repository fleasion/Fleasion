"""Glass helpers on views Qt builds itself survive the garbage collector."""

from __future__ import annotations

import gc
import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QTreeView

from fleasion.gui.glass.itemview import ItemViewChrome, RoundedItemViewEffect
from fleasion.gui.glass.views import ViewSurface
from fleasion.gui.theme import ThemeManager

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def app() -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    try:
        yield application
    finally:
        ThemeManager.apply_appearance('Fusion', 'Dark', 'Ice')


def _file_dialog_tree() -> tuple[QFileDialog, QTreeView]:
    """A file dialog's detail view, which Qt creates with no Python reference."""
    dialog = QFileDialog()
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
    dialog.show()
    QTest.qWaitForWindowExposed(dialog)
    tree = dialog.findChild(QTreeView)
    assert tree is not None
    return dialog, tree


@pytest.mark.usefixtures('app')
def test_helpers_keep_their_state_through_a_collection() -> None:
    ThemeManager.apply_appearance('Glass', 'Dark', 'Ice')
    dialog, tree = _file_dialog_tree()
    del tree
    gc.collect()

    # Qt hands back fresh wrappers; the helpers must still be the originals
    tree = dialog.findChild(QTreeView)
    assert tree is not None
    chrome = tree.findChild(ItemViewChrome, options=Qt.FindChildOption.FindDirectChildrenOnly)
    surface = tree.viewport().findChild(
        ViewSurface, options=Qt.FindChildOption.FindDirectChildrenOnly
    )
    assert chrome is not None
    assert surface is not None
    assert isinstance(tree.graphicsEffect(), RoundedItemViewEffect)
    assert hasattr(chrome, '_header')
    assert hasattr(surface, '_viewport')

    # Events still reach a working filter
    tree.resize(tree.width() + 1, tree.height())
    QTest.qWait(20)
    dialog.close()
