"""Glass presentation details for item views and wells: corners, focus, headers and scrollbars."""

from __future__ import annotations

from functools import lru_cache
from math import sqrt
from typing import TYPE_CHECKING, cast, override

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRegion
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QGraphicsEffect,
    QHeaderView,
    QTableView,
    QTreeView,
    QWidget,
)
from shiboken6 import isValid

from fleasion.widgets.focus_rings import focus_visible
from fleasion.widgets.lifetime import keep_alive

from .groups import WELL_RADIUS, frame_kind
from .menus import PANEL_RADIUS
from .style import RADIUS, glass_colors
from .views import column_header, header_rule_color, paint_header_strip, stripe_color

if TYPE_CHECKING:
    from PySide6.QtGui import QPaintEvent
    from PySide6.QtWidgets import QStyleOption


# Current-item highlight, inset from the cell so it floats over the selection band
_FOCUS_INSET_X = 3.5
_FOCUS_INSET_Y = 2.5
_FOCUS_RADIUS = 6.0


def paint_item_focus(painter: QPainter, option: QStyleOption, view: QAbstractItemView) -> None:
    """Paint the current item as a small glass pill tinted with the accent.

    Only keyboard navigation shows it; after a click the selection band already
    marks the item, and a pill on top of it would linger as a second highlight.
    """
    # Qt marks every item focus rect as keyboard focus, so the window's flag decides
    if not focus_visible(view):
        return

    # Qt passes the text area; the whole cell keeps the pill clear of the text
    current = view.currentIndex()
    cell = view.visualRect(current) if current.isValid() else QRect()
    target = cell if cell.isValid() and cell.intersects(option.rect) else option.rect
    rect = QRectF(target).adjusted(_FOCUS_INSET_X, _FOCUS_INSET_Y, -_FOCUS_INSET_X, -_FOCUS_INSET_Y)
    if rect.width() < 4 or rect.height() < 4:
        return
    radius = min(_FOCUS_RADIUS, rect.height() / 2)
    colors = glass_colors()
    pill = QPainterPath()
    pill.addRoundedRect(rect, radius, radius)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Accent tint, a little denser at the top like the glass buttons
    tint = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    accent = QColor(colors.accent)
    accent.setAlphaF(0.24)
    tint.setColorAt(0, accent)
    accent.setAlphaF(0.14)
    tint.setColorAt(1, accent)
    painter.fillPath(pill, tint)

    # Sheen across the upper half
    sheen = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    ink = QColor(colors.ink)
    ink.setAlphaF(0.08)
    sheen.setColorAt(0, ink)
    ink.setAlphaF(0)
    sheen.setColorAt(0.55, ink)
    painter.fillPath(pill, sheen)

    rim = QColor(colors.accent)
    rim.setAlphaF(0.70)
    painter.setPen(QPen(rim, 1))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(pill)
    painter.restore()


class _HeaderCap(QWidget):
    """The corner above a view's scrollbar, continuing the column header's strip."""

    @override
    def paintEvent(self, _event: QPaintEvent, /) -> None:
        painter = QPainter(self)
        paint_header_strip(painter, self.rect())
        painter.end()


@lru_cache(maxsize=32)
def _cutouts(width: int, height: int, radius: int) -> QRegion:
    """Mirror the same pixel boundary at each corner, just inside the rim."""
    radius = min(radius, width // 2, height // 2)
    outside = QRegion()
    for y in range(radius):
        inset = round(radius - sqrt(radius**2 - (radius - y - 0.5) ** 2))
        if not inset:
            break
        for x in (0, width - inset):
            outside |= QRect(x, y, inset, 1)
            outside |= QRect(x, height - y - 1, inset, 1)
    return outside


class _ViewCorners(QObject):
    """Clip a scroll area's children at the four corners of their shared frame.

    The children stay opaque, so Qt can still scroll them by copying pixels.
    """

    def __init__(self, view: QAbstractScrollArea, radius: int) -> None:
        super().__init__(view)
        self._view = view
        # The curve just inside the rim, which is stroked half a pixel in
        self._radius = radius - 1
        self._children = view.findChildren(
            QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
        )
        self._original: dict[QWidget, QRegion] = {}
        self._outside = QRegion()
        self._offset = self._scroll_offset()
        self._sync_frame()
        view.installEventFilter(self)
        for child in self._children:
            child.installEventFilter(self)
        view.verticalScrollBar().valueChanged.connect(self._scrolled)
        view.horizontalScrollBar().valueChanged.connect(self._scrolled)
        keep_alive(self)

    def detach(self) -> None:
        self._view.removeEventFilter(self)
        self._view.verticalScrollBar().valueChanged.disconnect(self._scrolled)
        self._view.horizontalScrollBar().valueChanged.disconnect(self._scrolled)
        for child in self._children:
            if isValid(child):
                child.removeEventFilter(self)
                self._restore(child)
        # Leave the view at once, so a later attach or detach does not find it again
        self.setParent(None)  # pyright: ignore[reportArgumentType]
        self.deleteLater()

    def _restore(self, child: QWidget) -> None:
        if (original := self._original.pop(child, None)) is not None:
            if original.isEmpty():
                child.clearMask()
            else:
                child.setMask(original)

    def _sync_frame(self) -> None:
        interior = self._view.contentsRect()
        self._outside = QRegion()
        if self._view.frameWidth() and not interior.isEmpty():
            self._outside = _cutouts(interior.width(), interior.height(), self._radius).translated(
                interior.topLeft()
            )
        for child in self._children:
            if isValid(child):
                self._clip(child)

    def _clip(self, child: QWidget) -> None:
        if not self._outside.intersects(child.geometry()):
            self._restore(child)
            return
        if child not in self._original:
            self._original[child] = child.mask()
        original = self._original[child]
        area = QRegion(child.rect()) if original.isEmpty() else original
        child.setMask(area.subtracted(self._outside.translated(-child.pos())))

    def _scroll_offset(self) -> QPoint:
        view = self._view
        # Item views may scroll by whole items, so their offsets are not the bar values
        if isinstance(view, QAbstractItemView):
            x, y = view.horizontalOffset(), view.verticalOffset()
        else:
            x, y = view.horizontalScrollBar().value(), view.verticalScrollBar().value()
        return QPoint(-x if view.isRightToLeft() else x, y)

    def _scrolled(self) -> None:
        # Qt copies rectangles when scrolling. Redraw the corners and any pixels
        # copied from them, without invalidating the rest of the viewport
        offset = self._scroll_offset()
        delta = self._offset - offset
        self._offset = offset
        view = self._view
        self._repair(view.viewport(), view.viewport(), delta)
        header = column_header(view) if isinstance(view, QAbstractItemView) else None
        if delta.x() and header is not None and header.isVisible():
            self._repair(header, header.viewport(), QPoint(delta.x(), 0))
        if delta.y() and isinstance(view, QTableView) and view.verticalHeader().isVisible():
            rows = view.verticalHeader()
            self._repair(rows, rows.viewport(), QPoint(0, delta.y()))

    def _repair(self, child: QWidget, viewport: QWidget, delta: QPoint) -> None:
        clipped = self._outside.intersected(child.geometry())
        if not clipped.isEmpty():
            self._view.update(clipped)
            viewport.update(clipped.translated(delta - child.pos()))

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if watched is self._view:
            if kind in {QEvent.Type.Resize, QEvent.Type.StyleChange, QEvent.Type.Show}:
                self._sync_frame()
        elif kind in {QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show} and isinstance(
            watched, QWidget
        ):
            self._clip(watched)
        return False


class WidgetCorners(QObject):
    """Round an opaque widget's own corners, for widgets that ask with the ``glassRoundCorners`` property.

    A mask cuts the corners away, so the widget keeps painting opaque frames
    without its parent being repainted beneath each one.
    """

    PROPERTY = 'glassRoundCorners'
    """The dynamic property a widget sets to True to have its corners rounded."""

    def __init__(self, widget: QWidget, radius: int) -> None:
        super().__init__(widget)
        self._widget = widget
        self._radius = radius
        self._original = QRegion(widget.mask())
        self._sync()
        widget.installEventFilter(self)
        keep_alive(self)

    @staticmethod
    def attach(widget: QWidget) -> None:
        """Round a widget's corners once, if it asks for them."""
        if widget.property(WidgetCorners.PROPERTY) and not widget.findChild(
            WidgetCorners, options=Qt.FindChildOption.FindDirectChildrenOnly
        ):
            WidgetCorners(widget, RADIUS)

    def detach(self) -> None:
        if isValid(self._widget):
            self._widget.removeEventFilter(self)
            if self._original.isEmpty():
                self._widget.clearMask()
            else:
                self._widget.setMask(self._original)
        # Glass may be re-enabled before Qt processes the deferred deletion
        self.setParent(None)  # pyright: ignore[reportArgumentType]
        self.deleteLater()

    def _sync(self) -> None:
        widget = self._widget
        area = QRegion(widget.rect()) if self._original.isEmpty() else self._original
        widget.setMask(area.subtracted(_cutouts(widget.width(), widget.height(), self._radius)))

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._widget and event.type() == QEvent.Type.Resize:
            self._sync()
        return False


class ItemViewChrome(QObject):
    """
    Header-aware extras for one table or tree while Glass is active.

    The vertical scrollbar starts below the column header, behind a cap painted
    like the header, and a table's row numbers carry its alternating row colours.
    """

    def __init__(self, view: QTableView | QTreeView) -> None:
        super().__init__(view)
        self._view = view
        self._header = view.horizontalHeader() if isinstance(view, QTableView) else view.header()
        self._rows = view.verticalHeader() if isinstance(view, QTableView) else None

        # Kept so the filter compares identities without calling into Qt, which
        # may already have destroyed these children while the view tears down
        self._rows_viewport = self._rows.viewport() if self._rows is not None else None

        # Qt lays scrollbar widgets out above the bar inside the scrollbar column
        self._cap = _HeaderCap()
        view.addScrollBarWidget(self._cap, Qt.AlignmentFlag.AlignTop)
        self._corners = _ViewCorners(view, RADIUS)

        self._header.installEventFilter(self)
        if self._rows_viewport is not None:
            self._rows_viewport.installEventFilter(self)
        self._sync_cap()

        # Views Qt builds itself, such as a file dialog's, keep no Python reference to
        # this, and its filter and slots would outlive its attributes
        keep_alive(self)

    @staticmethod
    def attach(view: QWidget) -> None:
        """Give a table or tree its chrome once, and other views and wells their rounded corners."""
        direct = Qt.FindChildOption.FindDirectChildrenOnly
        if isinstance(view, QTableView | QTreeView):
            if not view.findChild(ItemViewChrome, options=direct):
                ItemViewChrome(view)
            return

        # Lists share the tables' frame; framed scroll areas are recessed wells
        if isinstance(view, QAbstractItemView) and not isinstance(view, QHeaderView):
            radius = RADIUS
        elif frame_kind(view) == 'well':
            radius = round(WELL_RADIUS)
        else:
            return
        if not view.findChild(_ViewCorners, options=direct):
            _ViewCorners(cast('QAbstractScrollArea', view), radius)

    @staticmethod
    def detach_all(views: list[QWidget]) -> None:
        direct = Qt.FindChildOption.FindDirectChildrenOnly
        for view in views:
            if not isValid(view):
                continue
            for chrome in view.findChildren(ItemViewChrome, options=direct):
                chrome.detach()
            # Lists and wells carry the corners alone
            for corners in view.findChildren(_ViewCorners, options=direct):
                corners.detach()
            for corners in view.findChildren(WidgetCorners, options=direct):
                corners.detach()

    def detach(self) -> None:
        self._corners.detach()
        if isValid(self._cap):
            self._cap.setParent(None)  # pyright: ignore[reportArgumentType]
            self._cap.deleteLater()
        if isValid(self._header):
            self._header.removeEventFilter(self)
        if self._rows_viewport is not None and isValid(self._rows_viewport):
            self._rows_viewport.removeEventFilter(self)
            self._rows_viewport.update()
        # Glass may be re-enabled before Qt processes the deferred deletion
        self.setParent(None)  # pyright: ignore[reportArgumentType]
        self.deleteLater()

    def _sync_cap(self) -> None:
        visible = self._header.isVisibleTo(self._view)
        height = self._header.height() if visible else 0
        if self._cap.minimumHeight() != height:
            # The header strip continues into the frame on both sides
            self._view.update()
        self._cap.setFixedHeight(height)
        self._cap.setVisible(visible)

    def _paint_row_stripes(self, rows: QHeaderView) -> None:
        if not self._view.alternatingRowColors():
            return
        color = stripe_color()
        viewport = rows.viewport()
        first = rows.visualIndexAt(0)
        last = rows.visualIndexAt(viewport.height() - 1)
        if first < 0:
            return
        if last < 0:
            last = rows.count() - 1

        # QTableView stripes odd visual rows; the header sections paint over this
        painter = QPainter(viewport)
        for visual in range(first | 1, last + 1, 2):
            logical = rows.logicalIndex(visual)
            if rows.isSectionHidden(logical):
                continue
            top = rows.sectionViewportPosition(logical)
            painter.fillRect(QRect(0, top, viewport.width(), rows.sectionSize(logical)), color)
        painter.end()

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if watched is self._header and kind in {
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.Hide,
        }:
            self._sync_cap()
        elif (
            watched is self._rows_viewport and self._rows is not None and kind == QEvent.Type.Paint
        ):
            self._paint_row_stripes(self._rows)
        return False


class ComboPopupEffect(QGraphicsEffect):
    """Clip the small, floating list inside a native combo popup and draw its rim."""

    def __init__(self, view: QAbstractItemView) -> None:
        super().__init__(view)
        self._view = view

        # Qt paints an opaque viewport on its own, skipping this effect, so it would
        # cover the rim until a row repaints. The short list needs no scroll copying
        self._viewport = view.viewport()
        self._filled = self._viewport.autoFillBackground()
        self._viewport.setAutoFillBackground(False)
        keep_alive(self)

    def detach(self) -> None:
        if isValid(self._viewport):
            self._viewport.setAutoFillBackground(self._filled)
        # Removing the effect deletes it
        if isValid(self._view):
            self._view.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]

    @override
    def draw(self, painter: QPainter) -> None:
        offset = QPoint()
        pixmap = self.sourcePixmap(
            Qt.CoordinateSystem.LogicalCoordinates, offset, self.PixmapPadMode.NoPad
        )
        if pixmap.isNull():
            return

        rect = QRectF(QPointF(), pixmap.deviceIndependentSize())
        frame = QPainterPath()
        frame.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), PANEL_RADIUS, PANEL_RADIUS)

        # Cut the corners with fractional coverage. A clip path is aliased, and its
        # edge through pixel centres rounds differently in full and partial repaints
        outside = QPainterPath()
        outside.addRect(rect)
        cut = QPainter(pixmap)
        cut.setRenderHint(QPainter.RenderHint.Antialiasing)
        cut.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        cut.fillPath(outside.subtracted(frame), Qt.GlobalColor.black)
        cut.end()

        # The menu surface behind the transparent viewport, the rows, then the rim
        painter.save()
        painter.translate(offset)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(frame, glass_colors().popup)
        painter.drawPixmap(0, 0, pixmap)
        painter.setPen(QPen(header_rule_color(), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(frame)
        painter.restore()
