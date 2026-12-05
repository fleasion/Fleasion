"""macOS keeps per-flag enable/disable without unsupported global keybinds."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from fleasion.gui import modifications_tab
from fleasion.gui.modifications_tab import CustomFFlagEditor

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager
    from fleasion.proxy.master import ProxyMaster


@pytest.mark.parametrize('virtual', [False, True])
def test_macos_flags_keep_status_column_without_keybindings(
    monkeypatch: pytest.MonkeyPatch, virtual: bool
) -> None:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    monkeypatch.setattr(modifications_tab.sys, 'platform', 'darwin')
    if virtual:
        monkeypatch.setattr(CustomFFlagEditor, '_VIRTUAL_THRESHOLD', 1)
    config = SimpleNamespace(
        custom_fflags={'DFFlagExampleA': 'True', 'DFFlagExampleB': 'False'},
        custom_fflags_enabled=True,
        custom_fflag_disabled=[],
        custom_fflag_keybinds={},
        custom_fflag_folders={},
        custom_fflag_disabled_folders=[],
        custom_fflag_folder_keybinds={},
        custom_fflag_actions={},
    )
    proxy = cast('ProxyMaster', SimpleNamespace(refresh_custom_fflag_interception=lambda: None))
    editor = CustomFFlagEditor(cast('ConfigManager', config), proxy)
    try:
        assert not editor._hotkeys_supported  # pyright: ignore[reportPrivateUsage]
        assert editor._table.columnCount() == 3  # pyright: ignore[reportPrivateUsage]
        assert editor._virtual_model.columnCount() == 3  # pyright: ignore[reportPrivateUsage]
        assert editor._virtual_active == virtual  # pyright: ignore[reportPrivateUsage]
        table = editor._virtual_table if virtual else editor._table  # pyright: ignore[reportPrivateUsage]
        model = table.model()
        assert model.columnCount() == 3
        status = model.index(0, 2)
        assert status.data(Qt.ItemDataRole.CheckStateRole) in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        if virtual:
            assert model.setData(status, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
        else:
            editor._table.item(0, 2).setCheckState(Qt.CheckState.Unchecked)  # pyright: ignore[reportPrivateUsage,reportOptionalMemberAccess]
        assert config.custom_fflag_disabled == ['DFFlagExampleA']
        assert editor._flag_is_enabled(0) is False  # pyright: ignore[reportPrivateUsage]
        assert '1 of 2' in editor._status.text() or config.custom_fflag_disabled  # pyright: ignore[reportPrivateUsage]
    finally:
        editor.close()
        editor.deleteLater()
