"""Regression tests for stylesheet ownership."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.gui.glass import controller
from fleasion.gui.theme import ThemeManager

if TYPE_CHECKING:
    from collections.abc import Iterator


_STARTUP_STYLESHEET = 'QDialogButtonBox, QMessageBox { button-layout: 0; }'


@pytest.fixture
def app() -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    original_theme = ThemeManager._current_theme  # pyright: ignore[reportPrivateUsage]
    original_effective = ThemeManager._effective_theme  # pyright: ignore[reportPrivateUsage]
    original_stylesheet = application.styleSheet()
    yield application
    ThemeManager.apply_theme(original_theme)
    ThemeManager._effective_theme = original_effective  # pyright: ignore[reportPrivateUsage]
    application.setStyleSheet(original_stylesheet)
    application.processEvents()


def test_non_glass_themes_preserve_startup_stylesheet_without_ever_enabling_glass(
    app: QApplication,
) -> None:
    ThemeManager.apply_theme('Light')
    assert not controller.theme.active
    app.setStyleSheet(_STARTUP_STYLESHEET)
    for theme in ('System', 'Dark', 'Light', 'System'):
        ThemeManager.apply_theme(theme)
        assert app.styleSheet() == _STARTUP_STYLESHEET
        assert not controller.theme.active


def test_glass_restores_original_stylesheet_after_reenable_and_disable(
    app: QApplication,
) -> None:
    ThemeManager.apply_theme('Light')
    app.setStyleSheet(_STARTUP_STYLESHEET)
    ThemeManager.apply_theme('Glass')
    assert controller.theme.active
    assert app.styleSheet() == _STARTUP_STYLESHEET
    controller.theme.enable(app)
    ThemeManager.apply_theme('Dark')
    assert not controller.theme.active
    assert app.styleSheet() == _STARTUP_STYLESHEET
    # A redundant inactive disable must leave subsequent stylesheet changes alone
    new_stylesheet = _STARTUP_STYLESHEET + '\nQPushButton { padding: 4px; }'
    app.setStyleSheet(new_stylesheet)
    controller.theme.disable(app)
    assert app.styleSheet() == new_stylesheet
    ThemeManager.apply_theme('Glass')
    ThemeManager.apply_theme('System')
    assert app.styleSheet() == new_stylesheet
