"""The dashboard's links to the replacer tab."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fleasion.cache import cache_manager as cache_module
from fleasion.config import app_config as config_module
from fleasion.gui.dashboard import DashboardWindow
from fleasion.utils.qt.gui_work import GuiWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fleasion.config.app_config import AppConfig
    from fleasion.proxy.master import ProxyMaster


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    monkeypatch.setattr(config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return config_module.AppConfig.load()


@pytest.fixture
def window(
    app: QApplication, config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> Iterator[DashboardWindow]:
    def skip_preload(_work: GuiWork, _steps: object) -> None:
        pass

    monkeypatch.setattr(GuiWork, 'start', skip_preload)
    config.profiles.set_rules('Default', [
        {'name': 'First', 'replace_ids': [1], 'mode': 'remove'},
        {'name': 'Second', 'replace_ids': [2], 'mode': 'remove'},
    ])
    dashboard = DashboardWindow(config)
    yield dashboard
    dashboard.close()
    dashboard.deleteLater()
    app.processEvents()


def test_proxy_gate_covers_the_replacer_rules(window: DashboardWindow) -> None:
    tree = window.replacer_tab.tree

    window.set_proxy_features_enabled(False)
    assert not tree.isEnabled()
    assert window.replacer_tab.name_entry.isEnabled()

    window.set_proxy_features_enabled(True)
    assert tree.isEnabled()


def test_undo_and_redo_shortcuts_reach_the_replacer(
    app: QApplication, window: DashboardWindow
) -> None:
    tree = window.replacer_tab.tree
    window.show()
    window.activateWindow()
    tree.setFocus()
    app.processEvents()

    first = tree.topLevelItem(0)
    assert first is not None
    first.setSelected(True)  # ruff: ignore[boolean-positional-value-in-call]
    QTest.keyClick(tree, Qt.Key.Key_Delete)
    assert tree.topLevelItemCount() == 1

    QTest.keyClick(tree, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert tree.topLevelItemCount() == 2

    QTest.keyClick(tree, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert tree.topLevelItemCount() == 1


def test_scraper_sends_assets_to_the_replacer_tab(
    window: DashboardWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_module, 'CONFIG_DIR', tmp_path)
    proxy = SimpleNamespace(cache_manager=cache_module.CacheManager(), cache_scraper=None)
    window.proxy_master = cast('ProxyMaster', proxy)
    pages = window._tab_pages  # pyright: ignore[reportPrivateUsage]
    pages['scraper'] = pages['settings']
    try:
        scraper = window._create_cache_tab()  # pyright: ignore[reportPrivateUsage]
        assert scraper.replacer_tab is window.replacer_tab
        assert scraper.window() is window
    finally:
        window.proxy_master = None
