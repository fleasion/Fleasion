"""Theme management for PySide6."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Final

lazy from . import glass
lazy from .glass.state import state
lazy from .glass.style import glass_colors

if sys.platform == 'win32':
    import winreg

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPalette, QPixmapCache
from PySide6.QtWidgets import QApplication, QColorDialog, QStyle, QWidget

from fleasion.appearance import DEFAULT_ACCENT, accent_name, appearance_style, color_mode
from fleasion.appearance.colors import apply_accent, luminance
from fleasion.appearance.palettes import (
    ThemeColors,
    native_accent,
    theme_colors as resolve_theme_colors,
    to_qpalette,
)
from fleasion.localization import tr
from fleasion.widgets.style import ButtonOrderStyle, LayoutStyle

from .appearance_events import AppearanceEvents

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Literal

    from fleasion.appearance import AppearanceStyle, ColorMode
    from fleasion.config.manager import ConfigManager
    from fleasion.config.settings import Settings


@dataclass(frozen=True)
class PanelThemeColors:
    """Resolved colors for custom-painted tab panels."""

    section_background: QColor
    section_border: QColor
    container_background: QColor | None = None

    @property
    def container_background_css(self) -> str:
        if self.container_background is None:
            return 'background-color: palette(window);'
        if self.container_background.alpha() == 0:
            return 'background-color: transparent;'
        color = self.container_background
        return f'background-color: rgb({color.red()}, {color.green()}, {color.blue()});'


def _windows_apps_use_light_theme() -> bool | None:
    if sys.platform != 'win32':
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',
            0,
            winreg.KEY_QUERY_VALUE,
        ) as key:
            use_light, _value_type = winreg.QueryValueEx(key, 'AppsUseLightTheme')
        return bool(int(use_light))
    except OSError, TypeError, ValueError:
        return None


APPEARANCE_FIELDS: Final = ('appearance_style', 'color_mode', 'accent_color')
"""The settings the applied appearance is made from."""


class ThemeManager:
    """Manages application theme."""

    _system_style_name: ClassVar[str | None] = None
    _current_theme: ClassVar[str] = 'System'
    # Visual theme after resolving the System option.  Windows System maps to
    # one of Fleasion's explicit Light/Dark palettes; Linux and macOS keep
    # their Qt-provided system theme behavior.
    _effective_theme: ClassVar[str] = 'System'
    _system_palette: ClassVar[QPalette | None] = None
    _style: ClassVar[AppearanceStyle] = 'Fusion'
    _color_mode: ClassVar[ColorMode] = 'System'
    _accent: ClassVar[str] = DEFAULT_ACCENT
    _theme_accent: ClassVar[QColor | None] = None
    _applying: ClassVar[bool] = False
    _events: ClassVar[AppearanceEvents | None] = None
    _followed: ClassVar[tuple[Settings, Callable[[], None]] | None] = None

    @staticmethod
    def _widget_style_name(app: QApplication) -> str:
        style = app.style()
        if name := style.objectName():
            return name
        # The application stylesheet wraps the native style in an unnamed proxy
        return next(
            (child.objectName() for child in style.findChildren(QStyle) if child.objectName()), ''
        )

    @staticmethod
    def ensure_widget_style(app: QApplication, name: str) -> None:
        fusion = name.casefold() == 'fusion'
        if ThemeManager._widget_style_name(app).casefold() == name.casefold():
            current = app.style()
            wanted = LayoutStyle if fusion else ButtonOrderStyle
            if isinstance(current, wanted) or current.findChild(wanted) is not None:
                return
        app.setStyle(LayoutStyle() if fusion else ButtonOrderStyle(name))

    @staticmethod
    def events() -> AppearanceEvents:
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            msg = 'Appearance events require a QApplication'
            raise TypeError(msg)
        if ThemeManager._events is None:
            ThemeManager._events = AppearanceEvents(app)
        return ThemeManager._events

    @staticmethod
    def follow(config: ConfigManager) -> None:
        """Apply the saved appearance now, and again whenever one of its settings changes."""
        glass.theme.configure(config)
        settings = config.settings

        def apply() -> None:
            ThemeManager.apply_appearance(
                settings.appearance_style, settings.color_mode, settings.accent_color
            )

        # Only one settings object drives the appearance at a time
        if ThemeManager._followed is not None:
            previous, previous_apply = ThemeManager._followed
            for field in APPEARANCE_FIELDS:
                previous.events[field].disconnect(previous_apply)  # pyright: ignore[reportUnknownMemberType]

        for field in APPEARANCE_FIELDS:
            settings.events[field].connect(apply, thread='main')
        ThemeManager._followed = (settings, apply)
        apply()

    @staticmethod
    def set_preference(
        config: ConfigManager, preference: Literal['style', 'color_mode', 'accent'], value: str
    ) -> None:
        if preference == 'style':
            style = appearance_style(value)
            if config.settings.appearance_style == style:
                return
            config.settings.appearance_style = style
        elif preference == 'color_mode':
            mode = color_mode(value)
            if config.settings.color_mode == mode:
                return
            config.settings.color_mode = mode
        else:
            if value == 'Custom':
                picked = QColorDialog.getColor(
                    QColor(config.settings.custom_accent_color),
                    QApplication.activeWindow(),
                    tr('settings.appearance.accent'),
                )
                if not picked.isValid():
                    return
                value = picked.name()
            resolved = accent_name(value)
            if resolved.startswith('#'):
                config.settings.custom_accent_color = resolved
            if config.settings.accent_color == resolved:
                return
            config.settings.accent_color = resolved

    @staticmethod
    def apply_theme(theme: str) -> None:
        """Apply a legacy combined theme choice."""
        ThemeManager.apply_appearance(
            'Glass' if theme == 'Glass' else 'Fusion',
            'Dark' if theme == 'Glass' else color_mode(theme),
            ThemeManager._accent,
        )

    @staticmethod
    def apply_appearance(style: AppearanceStyle, color_mode: ColorMode, accent: str) -> None:
        app = QApplication.instance()
        if not isinstance(app, QApplication) or ThemeManager._applying:
            return
        ThemeManager._remember_system_theme(app)
        if ThemeManager._system_palette is None:
            ThemeManager._system_palette = QPalette(app.palette())
        events = ThemeManager.events()
        style_changed = glass.theme.active != (style == 'Glass')
        ThemeManager._style = style
        ThemeManager._color_mode = color_mode
        ThemeManager._accent = accent_name(accent)
        ThemeManager._current_theme = 'Glass' if style == 'Glass' else color_mode
        ThemeManager._effective_theme = color_mode

        native_accent = ThemeManager.system_accent_color()
        state.system_accent = QColor(native_accent)
        ThemeManager._applying = True
        try:
            if style == 'Fusion':
                glass.theme.disable(app)
            base, widget_style = ThemeManager._resolve_palette(app, style, color_mode)
            ThemeManager.ensure_widget_style(app, widget_style)
            ThemeManager._theme_accent = ThemeManager.theme_colors().accent
            state.theme_accent = QColor(ThemeManager._theme_accent)
            if style == 'Glass':
                # Glass keeps its own surfaces for Dark and Light and tints them otherwise
                follows_palette = ThemeManager._effective_theme not in {'Dark', 'Light'}
                state.base_palette = base if follows_palette else None
                state.dark = luminance(base.window().color()) < 0.3
                glass.theme.enable(app, accent=ThemeManager._accent, base_palette=base)
            else:
                app.setPalette(
                    apply_accent(
                        base,
                        ThemeManager._accent,
                        system_accent=native_accent,
                        theme_accent=ThemeManager._theme_accent,
                    )
                )
            # Cached control pixmaps belong to the previous look
            QPixmapCache.clear()
            ThemeManager._refresh_widgets(app, style_changed=style_changed)
        finally:
            ThemeManager._applying = False
        events.changed.emit()

    @staticmethod
    def _resolve_palette(
        app: QApplication, style: AppearanceStyle, color_mode: ColorMode
    ) -> tuple[QPalette, str]:
        """Resolve colors without installing an intermediate application palette."""
        if color_mode != 'System':
            colors = resolve_theme_colors(color_mode)
            ThemeManager._set_color_scheme(app, 'Dark' if colors.dark else 'Light')
            return ThemeManager.theme_palette(color_mode), 'Fusion'
        ThemeManager._set_color_scheme(app, 'Unknown')
        if sys.platform == 'win32':
            effective = ThemeManager._windows_system_theme(app)
            ThemeManager._effective_theme = effective
            return ThemeManager.theme_palette('Dark' if effective == 'Dark' else 'Light'), 'Fusion'
        widget_style = (
            ThemeManager._system_style_name or 'Fusion'
            if style == 'Fusion' and sys.platform.startswith('linux')
            else 'Fusion'
        )
        return QPalette(ThemeManager._system_palette), widget_style

    @staticmethod
    def current_color_mode() -> ColorMode:
        return ThemeManager._color_mode

    @staticmethod
    def follows_system() -> bool:
        return ThemeManager._color_mode == 'System' and not ThemeManager._applying

    @staticmethod
    def system_accent_color() -> QColor:
        palette = ThemeManager._system_palette
        if palette is not None:
            return native_accent(palette)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            return native_accent(app.style().standardPalette())
        return QColor('#8ab4ff')

    @staticmethod
    def theme_accent_color() -> QColor:
        if ThemeManager._theme_accent is not None:
            return QColor(ThemeManager._theme_accent)
        return ThemeManager.theme_colors().accent

    @staticmethod
    def theme_colors(mode: str | None = None) -> ThemeColors:
        """Colors of a theme, or of the current one, with System resolved for this platform."""
        if mode is None:
            mode = ThemeManager._effective_theme
        resolved = color_mode(mode)
        if resolved == 'System':
            if sys.platform != 'win32':
                return resolve_theme_colors('System', ThemeManager._system_palette)
            resolved = 'Light' if _windows_apps_use_light_theme() else 'Dark'
        return resolve_theme_colors(resolved)

    @staticmethod
    def set_accent(name: str) -> None:
        ThemeManager.apply_appearance(ThemeManager._style, ThemeManager._color_mode, name)

    @staticmethod
    def remember_native_palette(palette: QPalette) -> bool:
        # Qt can deliver Glass palette changes after the synchronous apply guard ends
        if ThemeManager._applying or palette.window().color().alpha() == 0:
            return False
        ThemeManager._system_palette = QPalette(palette)
        return ThemeManager.follows_system()

    @staticmethod
    def refresh_system() -> None:
        if ThemeManager.follows_system():
            ThemeManager.apply_appearance(ThemeManager._style, 'System', ThemeManager._accent)

    @staticmethod
    def _remember_system_theme(app: QApplication) -> None:
        if ThemeManager._system_style_name is not None:
            return

        ThemeManager._system_style_name = ThemeManager._widget_style_name(app) or None

    @staticmethod
    def _windows_system_theme(app: QApplication) -> str:
        """Return the Windows app appearance as ``Light`` or ``Dark``.

        Read the Windows personalization setting directly instead of inferring
        it from Qt's palette -- the palette is the part we intentionally do not
        trust for System mode on Windows.  Qt/palette checks are only fallbacks
        for unusual environments where the registry value is unavailable.
        """
        use_light = _windows_apps_use_light_theme()
        if use_light is not None:
            return 'Light' if use_light else 'Dark'

        style_hints = app.styleHints()
        color_scheme_getter = getattr(style_hints, 'colorScheme', None)
        if callable(color_scheme_getter):
            color_scheme = color_scheme_getter()
            if color_scheme == ThemeManager._qt_color_scheme('Dark'):
                return 'Dark'
            if color_scheme == ThemeManager._qt_color_scheme('Light'):
                return 'Light'

        return 'Dark' if app.palette().window().color().lightness() < 128 else 'Light'

    @staticmethod
    def theme_palette(mode: ColorMode) -> QPalette:
        """Qt palette of a theme from the catalog, before the accent is applied."""
        return to_qpalette(resolve_theme_colors(mode))

    @staticmethod
    def _set_color_scheme(app: QApplication, color_scheme_name: str) -> None:
        color_scheme = ThemeManager._qt_color_scheme(color_scheme_name)
        if color_scheme is None:
            return

        style_hints = app.styleHints()
        set_color_scheme = getattr(style_hints, 'setColorScheme', None)
        if callable(set_color_scheme):
            set_color_scheme(color_scheme)

    @staticmethod
    def _qt_color_scheme(color_scheme_name: str) -> object | None:
        color_scheme_type = getattr(Qt, 'ColorScheme', None)
        return getattr(color_scheme_type, color_scheme_name, None)

    @staticmethod
    def _refresh_widgets(app: QApplication, *, style_changed: bool) -> None:
        for window in app.topLevelWidgets():
            if window.parentWidget() is not None:
                continue
            for widget in (window, *window.findChildren(QWidget)):
                # Local style sheets cache inherited palettes even for padding-only rules
                if widget.testAttribute(Qt.WidgetAttribute.WA_StyleSheet):
                    widget.style().polish(widget)
                # Fusion and Glass share a proxy, so Qt cannot see the metrics change
                if style_changed:
                    app.sendEvent(widget, QEvent(QEvent.Type.StyleChange))
            window.update()

    @staticmethod
    def panel_colors(palette: QPalette | None = None) -> PanelThemeColors:
        """Return colors for custom panels without losing forced-theme styling.

        Forced Light/Dark keep the Fleasion palette.  Windows System resolves
        to one of those same palettes, while Linux/macOS System continue using
        the active Qt palette.
        """
        app = QApplication.instance()
        if palette is None:
            palette = app.palette() if isinstance(app, QApplication) else QPalette()

        panel_theme = ThemeManager._current_theme
        if panel_theme == 'System':
            panel_theme = ThemeManager._effective_theme

        if panel_theme == 'System':
            return PanelThemeColors(
                section_background=palette.alternateBase().color(),
                section_border=palette.mid().color(),
            )

        if panel_theme == 'Glass':
            colors = glass_colors()
            # Opaque scrolling content lets Qt reuse pixels when the page moves
            return PanelThemeColors(
                section_background=QColor(
                    colors.well.red(), colors.well.green(), colors.well.blue(), 77
                ),
                section_border=QColor(colors.ink.red(), colors.ink.green(), colors.ink.blue(), 20),
                container_background=colors.surface,
            )

        colors = resolve_theme_colors(color_mode(panel_theme))
        return PanelThemeColors(
            section_background=colors.section, section_border=colors.section_border
        )

    @staticmethod
    def apply_panel_background(widget: QWidget) -> None:
        """Paint the panel without a local stylesheet that freezes inherited colors."""
        color = ThemeManager.panel_colors().container_background
        palette = QPalette()
        role = QPalette.ColorRole.Window
        if color is not None:
            palette.setColor(role, color)
        widget.setPalette(palette)
        widget.setBackgroundRole(role)
        widget.setAutoFillBackground(color is None or color.alpha() != 0)
