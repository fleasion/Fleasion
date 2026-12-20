"""Independent appearance preferences, migration, and palette integration."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QMenu

from tests.config_fakes import config_with
from fleasion.appearance import COLOR_MODES, DEFAULT_COLOR_MODE, STYLES
from fleasion.appearance.colors import contrast
from fleasion.appearance.palettes import theme_colors
from fleasion.app.tray import SystemTray
from fleasion.config import app_config as app_config_module
from fleasion.config.migrations import migrate
from fleasion.config.settings import Settings
from fleasion.gui import glass
from fleasion.gui.glass import style as glass_style
from fleasion.gui.glass.state import state
from fleasion.gui.settings_tab import SettingsTab
from fleasion.gui.theme import ThemeManager
from fleasion.gui.replacer_config import ReplacerConfigWindow
from fleasion.gui.appearance_controls import AccentSwatch, choice_label
from fleasion.localization import tr

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fleasion.appearance import AppearanceStyle, ColorMode
    from fleasion.utils.formats.json_types import JsonObject


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> app_config_module.AppConfig:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return app_config_module.AppConfig.load()


@pytest.fixture
def app() -> Iterator[QApplication]:
    instance = QApplication.instance()
    application = instance if isinstance(instance, QApplication) else QApplication([])
    ThemeManager.apply_theme('Light')
    original = QPalette(application.palette())
    yield application
    ThemeManager.apply_theme('Light')
    application.setPalette(original)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


def _upgraded(stored: JsonObject) -> Settings:
    """Settings as loaded from an unversioned file."""
    migrate(stored)
    return Settings.model_validate(stored)


@pytest.mark.parametrize('legacy', ['Glass', 'Dark', 'Light', 'System'])
def test_migrate_combined_theme_preserves_existing_choices(legacy: str) -> None:
    stored: JsonObject = {
        'theme': legacy,
        'glass_accent': 'Violet',
        'glass_opacity': 0.72,
        'glass_backdrop': 'wallpaper',
    }
    settings = _upgraded(stored)
    assert settings.appearance_style == ('Glass' if legacy == 'Glass' else 'Fusion')
    assert settings.color_mode == ('Dark' if legacy == 'Glass' else legacy)
    assert settings.accent_color == 'Violet'
    assert 'glass_opacity' not in stored
    assert 'glass_backdrop' not in stored
    assert 'theme' not in stored
    assert 'glass_accent' not in stored


def test_new_preferences_win_over_legacy_values() -> None:
    settings = _upgraded(
        {
            'theme': 'Glass',
            'glass_accent': 'Amber',
            'appearance_style': 'Fusion',
            'color_mode': 'Light',
            'accent_color': 'Teal',
        }
    )
    assert (settings.appearance_style, settings.color_mode, settings.accent_color) == (
        'Fusion',
        'Light',
        'Teal',
    )


def test_defaults_validation_and_persistence(config: app_config_module.AppConfig) -> None:
    assert (config.settings.appearance_style, config.settings.color_mode, config.settings.accent_color) == (
        'Glass',
        DEFAULT_COLOR_MODE,
        'Theme',
    )
    assert 'glass_opacity' not in config.file.stored()
    config.settings.appearance_style = 'Glass'
    config.settings.color_mode = 'Light'
    config.settings.accent_color = 'Coral'
    config.file.flush()
    config = app_config_module.AppConfig.load()
    assert (config.settings.appearance_style, config.settings.color_mode, config.settings.accent_color) == (
        'Glass',
        'Light',
        'Coral',
    )
    config = config_with(appearance_style=['bad'], color_mode=42, accent_color={'bad': True})
    assert (config.settings.appearance_style, config.settings.color_mode, config.settings.accent_color) == (
        'Fusion',
        'System',
        'Theme',
    )


@pytest.mark.parametrize('style', STYLES)
@pytest.mark.parametrize('mode', COLOR_MODES)
# Theme is not contrast-adjusted, Mono is near white, and Sweet is a dark magenta
@pytest.mark.parametrize('accent', ['Theme', 'Mono', 'Sweet'])
def test_all_combinations_have_readable_palettes(
    app: QApplication, style: AppearanceStyle, mode: ColorMode, accent: str
) -> None:
    ThemeManager.apply_appearance(style, mode, accent)
    palette = app.palette()
    assert glass.theme.active == (style == 'Glass')
    assert contrast(palette.text().color(), palette.base().color()) >= 4.5
    assert contrast(palette.highlightedText().color(), palette.highlight().color()) >= 4.5
    assert contrast(palette.link().color(), palette.base().color()) >= 4.5
    if mode != 'System':
        assert (palette.window().color().lightness() < 128) == theme_colors(mode).dark


def test_switching_style_preserves_mode_and_accent(
    app: QApplication, config: app_config_module.AppConfig
) -> None:
    ThemeManager.follow(config.settings)
    config.settings.color_mode = 'Light'
    config.settings.accent_color = 'Amber'
    config.settings.appearance_style = 'Fusion'
    for style in ('Glass', 'Fusion', 'Glass'):
        ThemeManager.set_preference(config.settings, 'style', style)
        assert config.settings.color_mode == 'Light'
        assert config.settings.accent_color == 'Amber'
        assert state.settings.accent == 'Amber'
        assert app.palette().window().color().lightness() > 128


def test_linux_system_keeps_native_style_and_glass_uses_native_colors(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fleasion.gui.theme as theme_module

    monkeypatch.setattr(theme_module.sys, 'platform', 'linux')
    native = QPalette()
    native.setColor(QPalette.ColorRole.Window, QColor('#d9e8d6'))
    native.setColor(QPalette.ColorRole.WindowText, QColor('#192d1b'))
    native.setColor(QPalette.ColorRole.Base, QColor('#f4fff0'))
    native.setColor(QPalette.ColorRole.Text, QColor('#0f2414'))
    monkeypatch.setattr(ThemeManager, '_system_palette', native)
    monkeypatch.setattr(ThemeManager, '_system_style_name', 'Windows')
    ThemeManager.apply_appearance('Fusion', 'System', 'Rose')
    assert app.style().objectName() == 'windows'
    assert app.palette().window().color().rgb() == native.window().color().rgb()
    ThemeManager.apply_appearance('Glass', 'System', 'Rose')
    assert glass.theme.active
    assert app.palette().window().color().rgb() == native.window().color().rgb()
    assert app.palette().text().color() == native.text().color()
    assert glass_style.glass_colors().well == native.base().color()
    ThemeManager.apply_appearance('Fusion', 'System', 'Rose')
    assert app.style().objectName() == 'windows'
    assert app.palette().window().color() == native.window().color()


@pytest.mark.parametrize('style', STYLES)
@pytest.mark.parametrize('light', [False, True])
def test_windows_system_resolves_os_preference_without_changing_style(
    app: QApplication, monkeypatch: pytest.MonkeyPatch, style: AppearanceStyle, light: bool
) -> None:
    import fleasion.gui.theme as theme_module

    monkeypatch.setattr(theme_module.sys, 'platform', 'win32')
    monkeypatch.setattr(theme_module, '_windows_apps_use_light_theme', lambda: light)
    ThemeManager.apply_appearance(style, 'System', 'Mint')
    assert glass.theme.active == (style == 'Glass')
    assert (app.palette().window().color().lightness() > 128) == light


def test_external_native_palette_update_refreshes_system_glass(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fleasion.gui.theme as theme_module

    monkeypatch.setattr(theme_module.sys, 'platform', 'linux')
    ThemeManager.apply_appearance('Glass', 'System', 'Violet')
    native = QPalette(app.palette())
    native.setColor(QPalette.ColorRole.Window, QColor('#253029'))
    native.setColor(QPalette.ColorRole.WindowText, QColor('#ecfff0'))
    native.setColor(QPalette.ColorRole.Base, QColor('#101c14'))
    app.setPalette(native)
    app.processEvents()
    assert app.palette().window().color().rgb() == QColor('#253029').rgb()
    assert glass_style.glass_colors().surface == QColor('#253029')
    assert state.settings.accent == 'Violet'
    assert glass.theme.active


def test_swatches_apply_live_and_settings_refresh_without_writes(
    app: QApplication, config: app_config_module.AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ThemeManager.follow(config.settings)
    tab = SettingsTab(config)
    try:
        button = tab.findChild(AccentSwatch, 'AccentTeal')
        assert button is not None
        button.click()
        assert config.settings.accent_color == 'Teal'
        assert tab._accent_selector.accent() == 'Teal'  # pyright: ignore[reportPrivateUsage]
        ThemeManager.set_preference(config.settings, 'style', 'Glass')
        ThemeManager.set_preference(config.settings, 'color_mode', 'Light')
        assert tab._style_buttons['Glass'].isChecked()  # pyright: ignore[reportPrivateUsage]
        assert tab._theme_selector.theme() == 'Light'  # pyright: ignore[reportPrivateUsage]
        assert tab.findChild(QComboBox, 'GlassBackdropCombo') is None
        config.file.flush()
        saved = json.loads((app_config_module.CONFIG_FILE).read_text())
        changes: list[bool] = []
        _subscription = config.settings.on_change(None, lambda _name: changes.append(True))
        shown_again = SettingsTab(config)
        shown_again.deleteLater()
        assert changes == []
        assert not config.file.has_pending_save
        assert json.loads(app_config_module.CONFIG_FILE.read_text()) == saved
    finally:
        tab.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_tray_actions_and_settings_stay_in_sync(
    app: QApplication, config: app_config_module.AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ThemeManager.follow(config.settings)
    tray = SystemTray.__new__(SystemTray)
    tray.app_config = config
    tray.menu = QMenu()
    monkeypatch.setattr(tray, '_is_cache_scraper_enabled', lambda: False)
    tray._create_settings_menu()  # pyright: ignore[reportPrivateUsage]
    events = ThemeManager.events()
    events.changed.connect(tray._sync_appearance_actions)  # pyright: ignore[reportPrivateUsage]
    tab = SettingsTab(config)
    try:
        tray.style_actions['Glass'].trigger()
        tray.color_mode_actions['Light'].trigger()
        tray.accent_actions['Coral'].trigger()
        assert (config.settings.appearance_style, config.settings.color_mode, config.settings.accent_color) == (
            'Glass',
            'Light',
            'Coral',
        )
        assert tab._style_buttons['Glass'].isChecked()  # pyright: ignore[reportPrivateUsage]
        assert tab._theme_selector.theme() == 'Light'  # pyright: ignore[reportPrivateUsage]
        assert tab._accent_selector.accent() == 'Coral'  # pyright: ignore[reportPrivateUsage]
        ThemeManager.set_preference(config.settings, 'style', 'Fusion')
        ThemeManager.set_preference(config.settings, 'accent', 'Teal')
        assert tray.style_actions['Fusion'].isChecked()
        assert not tray.style_actions['Glass'].isChecked()
        assert tray.accent_actions['Teal'].isChecked()
        assert tray.color_mode_actions['Light'].isChecked()
    finally:
        events.changed.disconnect(tray._sync_appearance_actions)  # pyright: ignore[reportPrivateUsage]
        tab.deleteLater()
        tray.menu.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_command_palette_changes_each_preference_independently(
    app: QApplication, config: app_config_module.AppConfig
) -> None:
    ThemeManager.follow(config.settings)
    window = ReplacerConfigWindow(config, system_tray=None)
    try:
        def run_choice(kind: str, title: str) -> None:
            commands = window._palette_commands()  # pyright: ignore[reportPrivateUsage]
            next(
                command for command in commands if command.kind == kind and command.title == title
            ).run()

        run_choice(tr('settings.appearance.style'), choice_label('Glass'))
        run_choice(tr('settings.appearance.color_mode'), choice_label('Light'))
        run_choice(tr('settings.appearance.accent'), 'Rose')
        assert (config.settings.appearance_style, config.settings.color_mode, config.settings.accent_color) == (
            'Glass',
            'Light',
            'Rose',
        )
        assert glass.theme.active
        assert app.palette().window().color().lightness() > 128
    finally:
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_theme_accent_follows_theme_and_system_theme_uses_desktop_accent(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fleasion.gui.theme as theme_module

    monkeypatch.setattr(theme_module.sys, 'platform', 'linux')
    # KDE reports its accent as Highlight and leaves Accent at Qt's default blue
    native = QPalette(app.palette())
    native.setColor(QPalette.ColorRole.Highlight, QColor('#e05a9a'))
    native.setColor(QPalette.ColorRole.Accent, QColor('#308cc6'))
    monkeypatch.setattr(ThemeManager, '_system_palette', native)
    ThemeManager.apply_appearance('Fusion', 'Nord', 'Theme')
    assert ThemeManager.theme_accent_color() == theme_colors('Nord').accent
    assert ThemeManager.system_accent_color() == QColor('#e05a9a')
    ThemeManager.apply_appearance('Fusion', 'System', 'Theme')
    assert ThemeManager.theme_accent_color() == QColor('#e05a9a')
    assert app.palette().accent().color() == ThemeManager.system_accent_color()


@pytest.mark.parametrize(('mode', 'tinted'), [('Nord', True), ('Latte', True), ('Dark', False)])
def test_glass_surfaces_follow_the_theme_except_dark_and_light(
    app: QApplication, mode: ColorMode, tinted: bool
) -> None:
    ThemeManager.apply_appearance('Glass', mode, 'Theme')
    surface = glass_style.glass_colors().surface
    if tinted:
        colors = theme_colors(mode)
        assert surface.rgb() == colors.window.rgb()
        assert state.dark == colors.dark
    else:
        assert surface == QColor('#101118')


def test_theme_cards_and_swatches_follow_preferences(
    app: QApplication, config: app_config_module.AppConfig
) -> None:
    ThemeManager.follow(config.settings)
    tab = SettingsTab(config)
    try:
        selector = tab._theme_selector  # pyright: ignore[reportPrivateUsage]
        selector.card('Dracula').click()
        assert config.settings.color_mode == 'Dracula'
        assert app.palette().window().color().rgb() == theme_colors('Dracula').window.rgb()
        ThemeManager.set_preference(config.settings, 'color_mode', 'Sand')
        assert selector.theme() == 'Sand'
        swatches = tab._accent_selector  # pyright: ignore[reportPrivateUsage]
        assert swatches.button('Theme').color() == ThemeManager.theme_accent_color()
    finally:
        tab.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_every_theme_accent_stands_out_from_its_window() -> None:
    # Theme accents are used as they are, without the contrast adjustment presets get
    for mode in COLOR_MODES[1:]:
        colors = theme_colors(mode)
        assert contrast(colors.accent, colors.window) >= 3.0, mode


def test_native_accent_reads_highlight_except_for_a_windows_accent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.appearance import palettes

    native = QPalette()
    native.setColor(QPalette.ColorRole.Highlight, QColor('#c50ed2'))
    native.setColor(QPalette.ColorRole.Accent, QColor('#308cc6'))
    for platform in ('linux', 'win32'):
        monkeypatch.setattr(palettes.sys, 'platform', platform)
        assert palettes.native_accent(native) == QColor('#c50ed2')
    native.setColor(QPalette.ColorRole.Accent, QColor('#0067c0'))
    assert palettes.native_accent(native) == QColor('#0067c0')
    monkeypatch.setattr(palettes.sys, 'platform', 'linux')
    assert palettes.native_accent(native) == QColor('#c50ed2')
