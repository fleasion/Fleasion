"""Painting flat Glass windows and shaping their edges."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast, override
from weakref import WeakKeyDictionary

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRegion,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QDialog,
    QHeaderView,
    QMainWindow,
    QMenu,
    QScrollArea,
    QWidget,
)
from shiboken6 import isValid

from .chrome import sync_window_margins, window_framed, window_rim_width
from .itemview import ComboPopupEffect, ItemViewChrome, WidgetCorners
from .layered import LayeredResizeGuard
from .menus import PANEL_RADIUS, TOOLTIP_RADIUS
from .style import RADIUS, glass_colors
from .transparency import (
    RECREATING_PLATFORMS,
    enable_popup_transparency,
    enable_transparency,
    has_alpha,
    restore_popup_flags,
    restore_transparency,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QPaintEvent

    from .stylesheets import ControlStyles


# Qt creates combo popups and tooltips itself, so their Python wrappers can be
# collected while the widget lives on. The original attributes are therefore
# stored on the widget, as bit flags in a dynamic property
_ORIGINAL_TRANSPARENCY: Final = 'glassOriginalTransparency'
_ADDED_HOVER: Final = 'glassAddedViewportHover'
_TRANSLUCENT: Final = 1
_NO_SYSTEM_BACKGROUND: Final = 2


def paint_glass(
    painter: QPainter,
    rect: QRectF,
    radius: float,
    *,
    rim_width: int = 0,
) -> None:
    """Paint the opaque interior and clear stale pixels around rounded corners."""
    surface = glass_colors().surface
    if radius <= 0:
        painter.fillRect(rect.toAlignedRect(), surface)
        return

    painter.save()
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    painter.fillRect(rect.toAlignedRect(), Qt.GlobalColor.transparent)
    painter.restore()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    painter.fillPath(path, surface)

    if not rim_width:
        return

    # Rim: a bright top edge fading down the sides
    edge = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    edge.setColorAt(0.0, QColor(255, 255, 255, 60))
    edge.setColorAt(0.3, QColor(255, 255, 255, 22))
    edge.setColorAt(1.0, QColor(255, 255, 255, 14))
    painter.setPen(QPen(edge, rim_width))
    painter.drawPath(path)


#
# Helpers
#


def _is_window(obj: QObject | None) -> bool:
    return isinstance(obj, (QMainWindow, QDialog)) and obj.isWindow()


def _native_frame(window: QWidget) -> bool:
    # Only frameless windows draw their own rounded outline. A natively framed one
    # paints a square surface, where an alpha channel only adds compositing work
    # and, on X11 and Windows, a recreated native window
    return not window.windowFlags() & Qt.WindowType.FramelessWindowHint


#
# Windows
#


# Events the Glass window filter reacts to; it filters every event in the application
_SURFACE_EVENTS: Final = frozenset(
    {
        QEvent.Type.Polish,
        QEvent.Type.Show,
        QEvent.Type.Resize,
        QEvent.Type.WindowStateChange,
        QEvent.Type.Paint,
        QEvent.Type.UpdateRequest,
    }
)


class GlassWindows(QObject):
    """Paints the glass on top-level windows, giving frameless ones an alpha surface."""

    def __init__(
        self,
        app: QApplication,
        original_popup_masks: dict[QWidget, QRegion] | None = None,
        stylesheets: ControlStyles | None = None,
        original_popup_attributes: dict[QWidget, tuple[bool, bool]] | None = None,
    ) -> None:
        super().__init__(app)
        self._app = app
        self._stylesheets = stylesheets

        # State to undo when Glass is turned off
        self._original_popup_masks: WeakKeyDictionary[QWidget, QRegion] = WeakKeyDictionary(
            original_popup_masks or {}
        )
        self._original_popup_attributes: WeakKeyDictionary[QWidget, tuple[bool, bool]] = (
            WeakKeyDictionary(original_popup_attributes or {})
        )
        self._original_masks: WeakKeyDictionary[QWidget, QRegion] = WeakKeyDictionary()

        # Layered windows on Windows must not repaint ahead of a pending resize
        self._layered = LayeredResizeGuard(self)

    def restore(self) -> None:
        # Window transparency. Parents go before their popup children, since
        # recreating a native X11 parent may also invalidate its children's handles

        def parent_depth(window: QWidget) -> int:
            depth = 0
            parent = window.parentWidget()
            while parent is not None:
                depth += 1
                parent = parent.parentWidget()
            return depth

        remembered = [
            widget
            for widget in self._app.allWidgets()
            if isValid(widget) and isinstance(widget.property(_ORIGINAL_TRANSPARENCY), int)
        ]
        for window in sorted(remembered, key=parent_depth):
            if not isValid(window):
                continue

            original = window.property(_ORIGINAL_TRANSPARENCY)
            flags = original if isinstance(original, int) else 0

            # None removes the dynamic property again
            window.setProperty(_ORIGINAL_TRANSPARENCY, None)
            restore_popup_flags(window)
            restore_transparency(
                window,
                translucent=bool(flags & _TRANSLUCENT),
                no_system_background=bool(flags & _NO_SYSTEM_BACKGROUND),
            )
            window.update()

        # Window masks
        for widget, original_mask in list(self._original_masks.items()):
            if isValid(widget):
                if original_mask.isEmpty():
                    widget.clearMask()
                else:
                    widget.setMask(original_mask)
        self._original_masks.clear()

        # Item view hover, combo popups and header decorations
        for widget in self._app.allWidgets():
            if not isValid(widget):
                continue
            if widget.property(_ADDED_HOVER):
                widget.setAttribute(Qt.WidgetAttribute.WA_Hover, on=False)
                widget.setProperty(_ADDED_HOVER, None)
            if isinstance(effect := widget.graphicsEffect(), ComboPopupEffect):
                effect.detach()
        ItemViewChrome.detach_all(self._app.allWidgets())

        # Popup masks. QSS removal does not always undo the masks Qt adds to native popups
        for widget in self._app.allWidgets():
            if not isValid(widget) or not self.is_rounded_popup(widget):
                continue

            original = self._original_popup_masks.get(widget)
            if original is None or original.isEmpty():
                widget.clearMask()
            else:
                widget.setMask(original)
        self._original_popup_masks.clear()
        self._original_popup_attributes.clear()

    def remember_window(self, window: QWidget) -> None:
        # Root windows created during Glass predate their custom title bar, but
        # popup widgets may already have Glass QSS attributes when polished
        if isinstance(window.property(_ORIGINAL_TRANSPARENCY), int):
            return

        original = self._original_popup_attributes.get(window)
        if original is not None:
            translucent, no_background = original
        elif QApplication.platformName() == 'xcb' and self.is_rounded_popup(window):
            # Popups created during Glass should return to opaque X11 visuals
            translucent, no_background = False, False
        else:
            translucent = window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            no_background = window.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)

        flags = (_TRANSLUCENT if translucent else 0) | (
            _NO_SYSTEM_BACKGROUND if no_background else 0
        )
        window.setProperty(_ORIGINAL_TRANSPARENCY, flags)

    #
    # Shape
    #

    @staticmethod
    def is_combo_popup(widget: QWidget) -> bool:
        return widget.isWindow() and widget.metaObject().className() == 'QComboBoxPrivateContainer'

    @staticmethod
    def is_rounded_popup(widget: QWidget) -> bool:
        return widget.isWindow() and (
            isinstance(widget, QMenu)
            or GlassWindows.is_combo_popup(widget)
            or widget.windowType() == Qt.WindowType.ToolTip
        )

    @staticmethod
    def _mask_radius(widget: QWidget) -> int:
        if widget.property('glassOwnSurface'):
            return 0

        if _is_window(widget) and widget.property('glassChrome'):
            return RADIUS if window_framed(widget) else 0

        # Menus and combo popups
        if (
            widget.isWindow()
            and widget.windowFlags() & Qt.WindowType.Popup
            and (isinstance(widget, QMenu) or GlassWindows.is_combo_popup(widget))
        ):
            return round(PANEL_RADIUS)

        if widget.isWindow() and widget.windowType() == Qt.WindowType.ToolTip:
            return round(TOOLTIP_RADIUS)

        return 0

    def update_window_shape(self, widget: QWidget) -> None:
        # On X11 and Windows, a window made translucent after it was created can
        # keep an opaque surface. QSS border-radius alone does not clip it
        if not widget.isWindow():
            return

        # Windows with an alpha channel round themselves; drop any mask we added
        if has_alpha(widget):
            if widget in self._original_masks:
                original = self._original_masks.pop(widget)
                if original.isEmpty():
                    widget.clearMask()
                else:
                    widget.setMask(original)
            if self.is_rounded_popup(widget):
                widget.clearMask()
            return

        if QApplication.platformName() not in RECREATING_PLATFORMS:
            return

        # Nothing to round; restore the original mask
        if not widget.isWindow() or (radius := self._mask_radius(widget)) <= 0:
            if widget in self._original_masks:
                original = self._original_masks.pop(widget)
                if original.isEmpty():
                    widget.clearMask()
                else:
                    widget.setMask(original)
            return

        if widget.width() < 2 or widget.height() < 2:
            return

        # Clip the opaque window to its rounded outline
        if widget not in self._original_masks:
            self._original_masks[widget] = QRegion(widget.mask())
        rect = QRectF(0, 0, widget.width(), widget.height())
        path = QPainterPath()
        path.addRoundedRect(rect, min(radius, widget.width() / 2), min(radius, widget.height() / 2))
        widget.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def polish_scroll_area(self, widget: QWidget) -> None:
        # Framed scroll areas are wells, with corners rounded like the item views'
        if isinstance(widget, QScrollArea):
            ItemViewChrome.attach(widget)
            return
        if not isinstance(widget, QAbstractItemView) or isinstance(widget, QHeaderView):
            return

        # Qt tracks the hovered index and invalidates both rows on the viewport
        viewport = widget.viewport()
        if not viewport.testAttribute(Qt.WidgetAttribute.WA_Hover):
            viewport.setProperty(_ADDED_HOVER, True)  # ruff: ignore[boolean-positional-value-in-call] - Qt API
            viewport.setAttribute(Qt.WidgetAttribute.WA_Hover)

        if self.is_combo_popup(widget.window()) and widget.graphicsEffect() is None:
            widget.setGraphicsEffect(ComboPopupEffect(widget))
        ItemViewChrome.attach(widget)

    #
    # Events
    #

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Rejects most events by type before the costlier validity checks
        kind = event.type()
        if kind not in _SURFACE_EVENTS or not isinstance(watched, QWidget) or not isValid(watched):
            return False
        if kind == QEvent.Type.Polish:
            if self._stylesheets is not None:
                self._stylesheets.polish(watched)
            if isinstance(watched, QAbstractScrollArea):
                self.polish_scroll_area(watched)
            elif watched.isWindow():
                self.polish_window(watched)
            else:
                WidgetCorners.attach(watched)

        elif kind in {QEvent.Type.Show, QEvent.Type.Resize, QEvent.Type.WindowStateChange}:
            if not watched.isWindow():
                if kind == QEvent.Type.Show and isinstance(watched, QAbstractScrollArea):
                    self.polish_scroll_area(watched)
                return False
            if kind == QEvent.Type.Resize:
                self._layered.resized(watched)
            elif kind == QEvent.Type.WindowStateChange:
                sync_window_margins(watched)
            elif kind == QEvent.Type.Show and self._stylesheets is not None:
                self._stylesheets.polish(watched)
            self.update_window_shape(watched)

        elif kind == QEvent.Type.Paint and self._paints(watched):
            # Native decorations already outline the window, so only the
            # custom chrome draws its own rim
            painter = QPainter(watched)
            width = window_rim_width(watched)
            # Most control paints touch neither the rim nor the corners
            dirty = cast('QPaintEvent', event).rect()
            if width and watched.rect().adjusted(RADIUS, RADIUS, -RADIUS, -RADIUS).contains(dirty):
                painter.fillRect(dirty, glass_colors().surface)
            else:
                half = width / 2
                rect = QRectF(watched.rect()).adjusted(half, half, -half, -half)
                paint_glass(painter, rect, RADIUS if width else 0, rim_width=width)
            painter.end()

        elif kind == QEvent.Type.UpdateRequest:
            return self._layered.defer(watched)

        return False

    @staticmethod
    def _paints(widget: QWidget) -> bool:
        return (
            _is_window(widget)
            and (
                widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                or _native_frame(widget)
            )
            and not widget.property('glassOwnSurface')
        )

    #
    # Polish
    #

    def polish_window(self, widget: QWidget) -> None:
        # Frameless windows get an alpha channel for their rounded corners
        if _is_window(widget):
            self.remember_window(widget)
            if not _native_frame(widget):
                enable_transparency(widget)
            else:
                widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, on=False)
                widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, on=False)

        elif self.is_rounded_popup(widget):
            self.remember_window(widget)
            enable_popup_transparency(widget)
