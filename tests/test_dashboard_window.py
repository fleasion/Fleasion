"""The dashboard's window size and its links to the replacer tab."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fleasion.cache import cache_manager as cache_module
from fleasion.config import app_config as config_module
from fleasion.gui import dashboard as dashboard_module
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


def _put_cursor_on_screen(monkeypatch: pytest.MonkeyPatch, width: int, height: int) -> None:
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, width, height))

    def screen_at(_position: object) -> SimpleNamespace:
        return screen

    monkeypatch.setattr(dashboard_module.QApplication, 'screenAt', screen_at)


@pytest.mark.parametrize(
    ('available', 'size', 'minimum'),
    [
        ((1920, 1032), (1280, 800), (920, 600)),
        ((1280, 672), (1152, 605), (920, 600)),
        ((960, 540), (864, 486), (864, 486)),
    ],
)
def test_default_size_fits_the_screen_it_opens_on(
    app: QApplication,
    config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
    available: tuple[int, int],
    size: tuple[int, int],
    minimum: tuple[int, int],
) -> None:
    del app
    _put_cursor_on_screen(monkeypatch, *available)
    window = DashboardWindow(config)
    try:
        assert window.size().toTuple() == size
        assert window.minimumSize().toTuple() == minimum
    finally:
        window.close()
        window.deleteLater()


def test_saved_geometry_wins_over_the_default_size(
    app: QApplication, config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_cursor_on_screen(monkeypatch, 1920, 1032)
    first = DashboardWindow(config)
    first.setMinimumSize(1, 1)
    first.resize(700, 610)
    first.close()
    first.deleteLater()
    app.processEvents()
    saved = config.layout.window_geometry
    assert saved

    # The smaller screen lowers the minimum below the saved size
    _put_cursor_on_screen(monkeypatch, 700, 600)
    second = DashboardWindow(config)
    try:
        assert second.size().toTuple() == (700, 610)
    finally:
        second.close()
        second.deleteLater()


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


def test_replacer_shortcuts_do_nothing_on_other_tabs(
    app: QApplication, window: DashboardWindow
) -> None:
    tree = window.replacer_tab.tree
    settings = window._tab_indices['settings']  # pyright: ignore[reportPrivateUsage]
    window.show()
    window.activateWindow()
    app.processEvents()

    tree.selectAll()
    window.tab_widget.setTabEnabled(settings, True)  # ruff: ignore[boolean-positional-value-in-call]
    window.tab_widget.setCurrentIndex(settings)
    app.processEvents()
    QTest.keyClick(window.tab_widget, Qt.Key.Key_Delete)
    assert tree.topLevelItemCount() == 2

    window.tab_widget.setCurrentIndex(0)
    app.processEvents()
    QTest.keyClick(window.tab_widget, Qt.Key.Key_Delete)
    assert tree.topLevelItemCount() == 0


def test_undo_and_redo_reach_an_empty_config(app: QApplication, window: DashboardWindow) -> None:
    replacer = window.replacer_tab
    window.show()
    window.activateWindow()
    replacer.tree.setFocus()
    app.processEvents()

    replacer.tree.selectAll()
    QTest.keyClick(replacer.tree, Qt.Key.Key_Delete)
    replacer.undo()
    assert replacer.tree.topLevelItemCount() == 2
    replacer.redo()
    assert replacer.tree.topLevelItemCount() == 0

    # Adding the first rule can be undone too
    replacer.undo_manager.clear()
    replacer.undo_manager.save_state([])
    replacer.replace_entry.setText('5')
    replacer._add_rule()  # pyright: ignore[reportPrivateUsage]
    assert replacer.tree.topLevelItemCount() == 1
    replacer.undo()
    assert replacer.tree.topLevelItemCount() == 0


def test_scraper_sends_assets_to_the_replacer_tab(
    window: DashboardWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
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
