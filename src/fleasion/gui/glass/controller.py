"""Applying and removing the Glass theme, and changing its settings live."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QRegion
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from fleasion.widgets.style import LayoutStyle
lazy from fleasion.appearance import accent_name
lazy from fleasion.gui.theme import ThemeManager

from .chrome import apply_chrome, prepare_frameless, register, registered_windows
from .itemview import WidgetCorners
from .primitives import GlassPresentation
from .state import state
from .style import palette, stylesheet
from .stylesheets import ControlStyles
from .surface import GlassWindows

if TYPE_CHECKING:
    from PySide6.QtGui import QPalette

    from fleasion.config.settings import Settings


# Object names of the settings controls kept in step from outside the settings tab
ACCENT_COMBO = 'GlassAccentCombo'


def _app() -> QApplication | None:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else None


def _refresh_windows(app: QApplication) -> None:
    for widget in app.topLevelWidgets():
        widget.update()


def _sync_combo(app: QApplication, text: str) -> None:
    for widget in app.allWidgets():
        if not isinstance(widget, QComboBox) or widget.objectName() != ACCENT_COMBO:
            continue

        index = widget.findText(text)
        if index >= 0 and index != widget.currentIndex():
            blocked = widget.blockSignals(True)  # ruff: ignore[boolean-positional-value-in-call] - Qt API
            widget.setCurrentIndex(index)
            widget.blockSignals(blocked)


class GlassTheme:
    """Applies and removes the theme; owns the app-wide event filter."""

    def __init__(self) -> None:
        self._filter: GlassWindows | None = None
        self._stylesheets = ControlStyles()
        # Built on first use, once a QApplication can host its Fusion style
        self._presentation: GlassPresentation | None = None

    @property
    def active(self) -> bool:
        return self._filter is not None

    @staticmethod
    def configure(settings: Settings) -> None:
        """Read and remember the Glass accent through these settings."""
        state.configure(settings)

    #
    # On and off
    #

    def enable(
        self, app: QApplication, *, accent: str | None = None, base_palette: QPalette | None = None
    ) -> None:
        entering = not self.active
        state.reload()
        if accent is not None:
            state.settings.accent = accent

        # Keep a stable Wayland app ID for docks
        if not app.desktopFileName():
            app.setDesktopFileName('fleasion')

        ThemeManager.ensure_widget_style(app, 'Fusion')
        app.setPalette(palette(state.settings, base_palette=base_palette))
        if self._presentation is None:
            self._presentation = GlassPresentation()
        LayoutStyle.presentation = self._presentation

        # Popups that already exist, with the masks and attributes to restore later
        original_popups = (
            [widget for widget in app.allWidgets() if GlassWindows.is_rounded_popup(widget)]
            if self._filter is None
            else []
        )
        original_popup_masks = {widget: QRegion(widget.mask()) for widget in original_popups}
        original_popup_attributes = {
            widget: (
                widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
                widget.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground),
            )
            for widget in original_popups
        }

        self._stylesheets.apply(app, stylesheet(state.settings))

        if self._filter is None:
            self._filter = GlassWindows(
                app, original_popup_masks, self._stylesheets, original_popup_attributes
            )
            app.installEventFilter(self._filter)

        # Existing widgets predate the filter
        if entering:
            # Chrome makes a window frameless, which decides its alpha surface below.
            # Remember the attributes it had first, so leaving Glass restores them
            chromed = registered_windows()
            for window in chromed:
                self._filter.remember_window(window)
                apply_chrome(window, enabled=True)

            for widget in app.allWidgets():
                self._filter.polish_window(widget)
                self._filter.polish_scroll_area(widget)
                WidgetCorners.attach(widget)

            for window in chromed:
                self._filter.update_window_shape(window)

    def disable(self, app: QApplication) -> None:
        if self._filter is None:
            return
        window_filter = self._filter

        # Qt may create native combo popups without delivering a Polish event
        # to the application filter, so include any still-live popup windows
        for widget in app.allWidgets():
            if GlassWindows.is_rounded_popup(widget):
                window_filter.remember_window(widget)

        app.removeEventFilter(window_filter)
        self._filter = None
        self._stylesheets.restore(app)
        LayoutStyle.presentation = None

        for window in registered_windows():
            apply_chrome(window, enabled=False)

        window_filter.restore()
        window_filter.deleteLater()
        _refresh_windows(app)

    def prepare(self, window: QWidget) -> None:
        """Go frameless before a window builds its children, if Glass is active.

        Call it before attach(). The window's original transparency is
        remembered first, so leaving Glass still restores an opaque window.
        """
        if self._filter is None:
            return
        self._filter.remember_window(window)
        prepare_frameless(window)

    def attach(self, window: QWidget) -> None:
        """Let Glass replace this window's title bar while the theme is active."""
        register(window)
        if self._filter is not None:
            self._filter.remember_window(window)
            apply_chrome(window, enabled=True)
            self._filter.update_window_shape(window)

    #
    # Settings
    #

    def set_accent(self, name: str) -> None:
        if accent_name(name) != name and name != 'Custom':
            return
        if name == 'Custom':
            return

        state.set_accent(name)
        if (app := _app()) is not None:
            _sync_combo(app, name)

            ThemeManager.set_accent(name)


theme = GlassTheme()
