"""Regression tests for Glass settings layout, refresh, and Qt widget lifetimes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QScrollArea,
    QVBoxLayout,
)

from fleasion.config import app_config as app_config_module
from fleasion.gui.glass import chrome
from fleasion.gui.settings_tab import SettingsTab

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def app() -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    yield application
    application.processEvents()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> app_config_module.AppConfig:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return app_config_module.load_app_config()


@pytest.mark.parametrize('width', [680, 720, 740, 780])
def test_appearance_glass_controls_do_not_force_horizontal_scrolling(
    app: QApplication,
    config: app_config_module.AppConfig,
    width: int,
) -> None:
    config.settings.appearance_style = 'Glass'
    tab = SettingsTab(config)
    try:
        tab.resize(width, 700)
        tab.show()
        app.processEvents()
        scroll = tab.findChild(QScrollArea)
        assert scroll is not None
        assert scroll.horizontalScrollBar().maximum() == 0
        assert tab._accent_selector.isVisible()  # pyright: ignore[reportPrivateUsage]
    finally:
        tab.close()
        tab.deleteLater()
        app.processEvents()


def test_settings_tab_follows_accent_setting_without_signals(
    app: QApplication, config: app_config_module.AppConfig
) -> None:
    config.settings.appearance_style = 'Glass'
    tab = SettingsTab(config)
    try:
        changes: list[str] = []

        def on_accent(_text: str) -> None:
            changes.append('accent')

        tab._accent_selector.accent_changed.connect(on_accent)  # pyright: ignore[reportPrivateUsage]
        config.settings.accent_color = 'Violet'
        assert tab._accent_selector.accent() == 'Violet'  # pyright: ignore[reportPrivateUsage]
        assert changes == []
        assert config.settings.accent_color == 'Violet'
    finally:
        tab.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('margins', [(17, 19, 23, 29), (0, 0, 0, 0)])
def test_glass_chrome_restores_registered_window_layout_margins(
    app: QApplication, margins: tuple[int, int, int, int]
) -> None:
    window = QDialog()
    window.setContentsMargins(1, 2, 3, 4)
    original = window.contentsMargins()
    layout = QVBoxLayout(window)
    layout.setContentsMargins(*margins)
    layout.setSpacing(9)
    chrome.register(window)
    try:
        for _ in range(2):
            chrome.apply_chrome(window, enabled=True)
            edge = layout.contentsMargins()
            assert (edge.left(), edge.top(), edge.right(), edge.bottom()) == (0, 0, 0, 0)
            assert layout.spacing() == 0
            assert window.contentsMargins() == original + chrome.window_rim_width(window)
            chrome.apply_chrome(window, enabled=False)
            assert window.contentsMargins() == original
            restored = layout.contentsMargins()
            assert (restored.left(), restored.top(), restored.right(), restored.bottom()) == margins
            assert layout.spacing() == 9
    finally:
        chrome.apply_chrome(window, enabled=False)
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
