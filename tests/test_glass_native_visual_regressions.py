"""Visual/lifecycle checks for Glass native surfaces and compact dashboard controls."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QMenu,
    QPushButton,
    QVBoxLayout,
)

from fleasion.config import app_config as app_config_module
from fleasion.gui import dashboard, glass
from fleasion.gui.theme import ThemeManager
from fleasion.widgets.tab_footer import TabFooter

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def app() -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    theme_before = ThemeManager._current_theme  # pyright: ignore[reportPrivateUsage]
    effective_before = ThemeManager._effective_theme  # pyright: ignore[reportPrivateUsage]
    stylesheet_before = application.styleSheet()
    ThemeManager.apply_theme('Light')
    try:
        yield application
    finally:
        ThemeManager.apply_theme('Light')
        ThemeManager.apply_theme(theme_before)
        ThemeManager._effective_theme = effective_before  # pyright: ignore[reportPrivateUsage]
        application.setStyleSheet(stylesheet_before)
        application.processEvents()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> app_config_module.AppConfig:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return app_config_module.AppConfig.load()


def _no_user_resolution(_tab: dashboard.SubplaceJoinerTab) -> None:
    return


def test_dashboard_created_while_glass_active_restores_opaque_window(
    app: QApplication, config: app_config_module.AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dashboard.SubplaceJoinerTab, '_resolve_current_user', _no_user_resolution)
    ThemeManager.apply_theme('Glass')
    window = dashboard.DashboardWindow(config)
    window.resize(900, 730)
    try:
        window.show()
        app.processEvents()
        assert window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        ThemeManager.apply_theme('System')
        app.processEvents()
        assert not window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert not window.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        if QApplication.platformName() == 'xcb':
            assert window.windowHandle().format().alphaBufferSize() <= 0
        assert window.mask().isEmpty()
        image = window.grab().toImage()
        assert image.pixelColor(window.width() // 2, window.height() // 2).alpha() == 255
        assert image.pixelColor(0, 0).alpha() == 255
        for theme in ('Glass', 'Dark', 'Glass', 'Light', 'Glass', 'System'):
            ThemeManager.apply_theme(theme)
            app.processEvents()
            assert window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) == (
                theme == 'Glass'
            )
            if QApplication.platformName() == 'xcb':
                alpha = window.windowHandle().format().alphaBufferSize()
                assert (alpha > 0) == (theme == 'Glass')
            if theme != 'Glass':
                assert window.mask().isEmpty()
                assert window.grab().toImage().pixelColor(0, 0).alpha() == 255
    finally:
        ThemeManager.apply_theme('Light')
        window.close()
        window.deleteLater()
        app.processEvents()


def test_existing_registered_dialog_preserves_custom_mask_after_glass(
    app: QApplication,
) -> None:
    window = QDialog()
    QVBoxLayout(window)
    window.resize(200, 150)
    initial_mask = QRegion(0, 0, 190, 140)
    window.setMask(initial_mask)
    glass.theme.attach(window)
    window.show()
    try:
        ThemeManager.apply_theme('Glass')
        app.processEvents()
        ThemeManager.apply_theme('System')
        app.processEvents()
        assert window.mask() == initial_mask
        assert not window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('popup_type', ['menu', 'combo'])
def test_x11_rounded_popups_use_alpha_and_restore_native_shape(
    app: QApplication, popup_type: str
) -> None:
    if QApplication.platformName() != 'xcb':
        pytest.skip('Actual X11 window shape requires the xcb platform')
    ThemeManager.apply_theme('Glass')
    menu: QMenu | None = None
    combo: QComboBox | None = None
    if popup_type == 'menu':
        menu = QMenu()
        menu.addAction('First')
        menu.addAction('Second')
        menu.popup(QPoint(150, 150))
        window = menu
    else:
        combo = QComboBox()
        combo.addItems(['First', 'Second'])
        combo.move(150, 150)
        combo.show()
        combo.showPopup()
        window = combo.view().window()
    try:
        QTest.qWait(80)
        assert window.isVisible()
        assert window.windowHandle().format().alphaBufferSize() > 0
        assert window.mask().isEmpty()
        ThemeManager.apply_theme('System')
        app.processEvents()
        assert window.mask().isEmpty()
        assert window.windowHandle().format().alphaBufferSize() <= 0
    finally:
        if combo is not None:
            combo.hidePopup()
            combo.close()
            combo.deleteLater()
        if menu is not None:
            menu.close()
            menu.deleteLater()
        app.processEvents()


def test_x11_existing_translucent_popup_keeps_its_original_visual(app: QApplication) -> None:
    if QApplication.platformName() != 'xcb':
        pytest.skip('Native popup visuals require the xcb platform')
    ThemeManager.apply_theme('Dark')
    menu = QMenu()
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    menu.addAction('First')
    menu.popup(QPoint(150, 150))
    try:
        QTest.qWait(40)
        assert menu.windowHandle().format().alphaBufferSize() > 0
        ThemeManager.apply_theme('Glass')
        ThemeManager.apply_theme('Dark')
        app.processEvents()
        assert menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert menu.windowHandle().format().alphaBufferSize() > 0
    finally:
        menu.close()
        menu.deleteLater()
        app.processEvents()


@pytest.mark.parametrize(
    'themes',
    [
        ('Glass', 'Fusion', 'Glass'),
        ('Fusion', 'Glass', 'Fusion'),
    ],
)
@pytest.mark.parametrize('open_at_each_theme', [False, True])
def test_x11_config_menus_keep_matching_native_visual_after_repeated_theme_changes(
    app: QApplication,
    config: app_config_module.AppConfig,
    monkeypatch: pytest.MonkeyPatch,
    themes: tuple[str, str, str],
    open_at_each_theme: bool,
) -> None:
    if QApplication.platformName() != 'xcb':
        pytest.skip('Native popup visuals require the xcb platform')

    from fleasion.utils.qt.gui_work import GuiWork

    def skip_preload(_self: GuiWork, _work: object) -> None:
        return

    monkeypatch.setattr(GuiWork, 'start', skip_preload)
    ThemeManager.apply_theme(themes[0])
    window = dashboard.DashboardWindow(config)
    window.show()
    app.processEvents()
    previous_menus = (window.replacer_tab.config_menu, window.replacer_tab.enabled_menu)
    try:
        for index, theme in enumerate(themes):
            ThemeManager.apply_theme(theme)
            app.processEvents()
            menus = (
                (window.replacer_tab.config_menu_btn, window.replacer_tab.config_menu),
                (window.replacer_tab.enabled_menu_btn, window.replacer_tab.enabled_menu),
            )
            if index:
                assert all(menu is not old for (_, menu), old in zip(menus, previous_menus))
            previous_menus = tuple(menu for _button, menu in menus)
            expected_alpha = theme == 'Glass'
            assert (window.windowHandle().format().alphaBufferSize() > 0) == expected_alpha
            if not open_at_each_theme and index != len(themes) - 1:
                continue
            for button, menu in menus:
                menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
                QTest.qWait(50)
                assert menu.isVisible()
                assert (menu.windowHandle().format().alphaBufferSize() > 0) == expected_alpha
                assert menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) == (
                    theme == 'Glass'
                )
                assert menu.sizeHint() == menu.size()
                menu.hide()
    finally:
        window.replacer_tab.config_menu.close()
        window.replacer_tab.enabled_menu.close()
        ThemeManager.apply_theme('Light')
        window.close()
        window.deleteLater()
        app.processEvents()


def test_x11_existing_combo_mask_survives_glass_roundtrip(app: QApplication) -> None:
    if QApplication.platformName() != 'xcb':
        pytest.skip('Actual X11 window shape requires the xcb platform')
    ThemeManager.apply_theme('System')
    combo = QComboBox()
    combo.addItems(['First', 'Second'])
    combo.move(175, 190)
    combo.show()
    combo.showPopup()
    popup = combo.view().window()
    QTest.qWait(40)
    existing_mask = QRegion(0, 0, max(1, popup.width() - 3), max(1, popup.height() - 3))
    popup.setMask(existing_mask)
    try:
        ThemeManager.apply_theme('Glass')
        QTest.qWait(40)
        ThemeManager.apply_theme('System')
        app.processEvents()
        assert popup.mask() == existing_mask
    finally:
        combo.hidePopup()
        combo.close()
        combo.deleteLater()
        app.processEvents()


def test_footer_keybind_help_matches_the_other_buttons_in_all_themes(
    app: QApplication, config: app_config_module.AppConfig
) -> None:
    window = dashboard.DashboardWindow(config)
    try:
        button = next(
            button
            for button in window.findChildren(QPushButton)
            if button.toolTip() == dashboard.tr('ui.gui.replacer_config.view_keybinds')
        )
        footer = button.parentWidget()
        assert isinstance(footer, TabFooter)
        last = footer.content_layout.itemAt(footer.content_layout.count() - 1)
        assert last is not None
        assert last.widget() is button

        for theme in ('Dark', 'Glass', 'System'):
            ThemeManager.apply_theme(theme)
            assert not button.isFlat()
            assert button.width() == 28
    finally:
        ThemeManager.apply_theme('Light')
        window.close()
        window.deleteLater()
        app.processEvents()


def test_misc_and_proxy_help_buttons_are_flat_and_small(
    app: QApplication, config: app_config_module.AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dashboard.SubplaceJoinerTab, '_resolve_current_user', _no_user_resolution)
    window = dashboard.DashboardWindow(config)
    window.resize(950, 750)
    window.show()
    try:
        for _ in range(150):
            app.processEvents()
            if all(window.tab_widget.isTabEnabled(i) for i in range(window.tab_widget.count())):
                break
            QTest.qWait(10)
        tooltips = {
            dashboard.tr('ui.gui.rando_stuff_tab.what_is_a_reserved_server'),
            dashboard.tr('ui.gui.proxy_tab.about_this_tab'),
        }
        buttons = [
            btn for btn in window.findChildren(QPushButton) if btn.toolTip() in tooltips
        ]
        assert len(buttons) == 2
        for theme in ('Dark', 'Glass', 'System'):
            ThemeManager.apply_theme(theme)
            app.processEvents()
            for button in buttons:
                assert button.isFlat()
                assert button.maximumWidth() == 24
    finally:
        ThemeManager.apply_theme('Light')
        window.close()
        window.deleteLater()
        app.processEvents()
