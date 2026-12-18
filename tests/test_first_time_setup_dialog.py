"""First-launch presentation and commitment of setup choices."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from fleasion import localization
from fleasion.app.dialogs import startup
from fleasion.app.dialogs.onboarding import (
    FirstTimeSetupDialog,
    StartupOptions,
    prompt_first_time_setup,
)
from fleasion.config import manager
from fleasion.gui.glass.chrome import GlassTitleBar
from fleasion.gui.theme import ThemeManager
from fleasion.utils.integration import autostart, shortcuts
from fleasion.utils.linux import desktop
from fleasion.utils.linux.client_registry import (
    ROSEMARY_CLIENT,
    SOBER_CLIENT,
    LinuxClientInstallation,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fleasion.app.tray import SystemTray


@pytest.fixture
def app() -> Iterator[QApplication]:
    instance = QApplication.instance()
    application = instance if isinstance(instance, QApplication) else QApplication([])
    previous = localization.get_language()
    direction = application.layoutDirection()
    localization.set_language('en')
    localization.apply_language_direction(application)
    yield application
    localization.set_language(previous)
    application.setLayoutDirection(direction)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    ThemeManager.apply_theme('System')


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> manager.ConfigManager:
    monkeypatch.setattr(manager, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(manager, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(manager, 'CONFIGS_FOLDER', tmp_path / 'configs')
    monkeypatch.setattr(desktop, 'linux_client_installations', lambda: ())
    return manager.ConfigManager()


def test_glass_from_first_paint_and_keyboard_navigation(
    app: QApplication, config: manager.ConfigManager
) -> None:
    ThemeManager.apply_from_config(config)
    dialog = FirstTimeSetupDialog(config)
    try:
        assert dialog.property('glassChrome')
        assert dialog.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert dialog.windowFlags() & Qt.WindowType.FramelessWindowHint
        dialog.show()
        app.processEvents()
        assert dialog.findChild(GlassTitleBar) is not None
        available = dialog.screen().availableGeometry()
        assert dialog.width() <= int(available.width() * 0.90)
        assert dialog.height() <= int(available.height() * 0.85)
        english = dialog.languages.choices.checkedButton()
        assert english is not None
        assert english is dialog.languages.button_for('en')
        assert english.hasFocus()
        QTest.keyClick(english, Qt.Key.Key_Return)
        assert dialog.pages.currentWidget() is dialog.guide
        assert dialog.isVisible()
        dialog.guide.intro.setText('Long setup instructions ' * 300)
        dialog.resize(540, 340)
        app.processEvents()
        assert dialog.guide.verticalScrollBar().maximum() > 0
        assert dialog.next_button.isVisible()
        assert dialog.next_button.geometry().bottom() < dialog.height()
    finally:
        dialog.deleteLater()


def test_safety_requires_explicit_acknowledgment(
    app: QApplication, config: manager.ConfigManager
) -> None:
    dialog = FirstTimeSetupDialog(config)
    try:
        dialog.resize(540, 340)
        dialog.show()
        dialog.next_button.click()
        dialog.next_button.click()
        app.processEvents()

        safety = dialog.safety
        check = safety.acknowledgment
        assert dialog.pages.currentWidget() is safety
        assert safety.memory.text() == localization.tr('onboarding.safety.memory')
        assert safety.account.text() == localization.tr('onboarding.safety.account')
        assert safety.liability.text() == localization.tr('onboarding.safety.liability')
        assert safety.verticalScrollBar().maximum() > 0
        assert check.isVisible() and not check.isChecked()
        assert check.geometry().bottom() < dialog.next_button.geometry().top()
        assert not dialog.next_button.isEnabled()

        # Neither the button nor Enter gets past an unchecked acknowledgment
        dialog.next_button.click()
        QTest.keyClick(dialog, Qt.Key.Key_Return)
        assert dialog.isVisible()
        assert dialog.pages.currentWidget() is safety
        assert not config.first_time_setup_complete

        QTest.keyClick(check, Qt.Key.Key_Space)
        assert dialog.next_button.isEnabled()
        dialog.next_button.click()
        assert dialog.pages.currentWidget() is dialog.preferences
        assert not check.isVisible()
        if sys.platform.startswith('linux'):
            assert not dialog.preferences.client.isVisible()
            assert dialog.preferences.note.text() == localization.tr(
                'settings.linux_client.not_found'
            )
    finally:
        dialog.deleteLater()


def test_back_preserves_choices_and_allows_withdrawing_acknowledgment(
    app: QApplication, config: manager.ConfigManager
) -> None:
    dialog = FirstTimeSetupDialog(config)
    try:
        dialog.show()
        dialog.next_button.click()
        dialog.next_button.click()
        safety = dialog.safety
        check = safety.acknowledgment
        check.click()
        dialog.next_button.click()
        dialog.preferences.boot.toggle()
        dialog.back.click()
        assert dialog.pages.currentWidget() is safety
        assert check.isChecked()
        check.click()
        assert not dialog.next_button.isEnabled()
        check.click()
        dialog.next_button.click()
        assert dialog.preferences.boot.isChecked() != config.run_on_boot
        dialog.next_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def test_escape_steps_back_and_exits_only_from_the_first_page(
    app: QApplication, config: manager.ConfigManager
) -> None:
    dialog = FirstTimeSetupDialog(config)
    try:
        dialog.show()
        dialog.next_button.click()
        dialog.next_button.click()
        assert dialog.pages.currentWidget() is dialog.safety

        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert dialog.pages.currentWidget() is dialog.guide
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert dialog.pages.currentWidget() is dialog.languages
        assert dialog.isVisible()

        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert dialog.result() == QDialog.DialogCode.Rejected
        assert not dialog.isVisible()
    finally:
        dialog.deleteLater()


def test_language_preview_mirrors_and_cancel_keeps_settings(
    app: QApplication, config: manager.ConfigManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    config.appearance_style = 'Fusion'
    ThemeManager.apply_from_config(config)

    def cancel(dialog: FirstTimeSetupDialog) -> int:
        assert not dialog.property('glassChrome')
        arabic = dialog.languages.button_for('ar')
        arabic.click()
        assert dialog.isRightToLeft()
        assert dialog.languages.title.text() == 'اختيار اللغة'
        assert dialog.next_button.text() == localization.tr('onboarding.next')
        assert config.language == 'en'
        dialog.next_button.click()
        assert localization.tr('replacer.rules.add_new') in dialog.guide.replace_asset.text()
        dialog.next_button.click()
        assert dialog.safety.memory.text() == localization.tr('onboarding.safety.memory')
        dialog.safety.acknowledgment.click()
        dialog.back.click()
        dialog.back.click()
        assert dialog.languages.choices.checkedButton() is arabic
        dialog.languages.button_for('en').click()
        assert not dialog.safety.acknowledgment.isChecked()
        arabic.click()
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(FirstTimeSetupDialog, 'exec', cancel)
    assert prompt_first_time_setup(app, config) is None
    assert localization.get_language() == config.language == 'en'
    assert not config.first_time_setup_complete


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux client choice')
@pytest.mark.parametrize('preference', ['auto', 'rosemary'])
def test_linux_first_client_choice_preselects_saved_preference(
    app: QApplication,
    config: manager.ConfigManager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    preference: str,
) -> None:
    installed = tuple(
        LinuxClientInstallation(client, client.paths(home=tmp_path), tmp_path / 'flatpak')
        for client in (SOBER_CLIENT, ROSEMARY_CLIENT)
    )
    config.linux_client = preference
    monkeypatch.setattr(desktop, 'linux_client_installations', lambda: installed)

    def finish(dialog: FirstTimeSetupDialog) -> int:
        dialog.languages.button_for('ar').click()
        dialog.next_button.click()
        dialog.next_button.click()
        dialog.safety.acknowledgment.click()
        dialog.next_button.click()
        options = dialog.preferences
        assert options.client.currentData() == preference
        options.client.setCurrentIndex(options.client.findData('sober'))
        options.boot.setChecked(False)
        options.shortcut.setChecked(True)
        dialog.next_button.click()
        return dialog.result()

    monkeypatch.setattr(FirstTimeSetupDialog, 'exec', finish)
    choices = prompt_first_time_setup(app, config)
    assert choices is not None
    assert choices == StartupOptions(False, True)
    assert config.linux_client == 'sober'
    assert config.language == 'ar'
    assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert not config.first_time_setup_complete
    sync_boot = Mock(return_value=True)
    sync_desktop = Mock(return_value=True)
    monkeypatch.setattr(autostart, 'sync_autostart', sync_boot)
    monkeypatch.setattr(shortcuts, 'sync_desktop_integration', sync_desktop)
    startup.complete_first_time_setup(config, cast('SystemTray', Mock()), choices)
    sync_boot.assert_called_once_with(
        enabled=False, config_dir=startup.CONFIG_DIR, proxy_mode=config.proxy_mode
    )
    sync_desktop.assert_called_once_with(enabled=True)
    assert not config.run_on_boot
    assert config.desktop_integration
    assert config.first_time_setup_complete
