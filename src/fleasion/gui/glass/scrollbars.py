"""Glass scroll bars: a slim rounded handle on a transparent track."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractItemView, QStyle, QStyleOptionSlider

from .style import RADIUS, glass_colors

if TYPE_CHECKING:
    from PySide6.QtWidgets import QStyleOptionComplex, QWidget


_SC = QStyle.SubControl
_State = QStyle.StateFlag

EXTENT: Final = 10
SLIDER_MIN: Final = 30
_RADIUS: Final = 3.0

# Space kept between the handle and the track's ends and sides
_END_MARGIN: Final = 4
_SIDE_MARGIN: Final = 2
# Align the center of the rounded thumb tip with the start of the rim's curve
_CORNER_MARGIN: Final = RADIUS - 1 - int(_RADIUS)


def _tint(color: QColor, alpha: float) -> QColor:
    tinted = QColor(color)
    tinted.setAlphaF(alpha)
    return tinted


def _framed_view(widget: QWidget | None) -> QAbstractItemView | None:
    # Qt keeps a view's scrollbar in a container widget directly inside the view
    container = widget.parentWidget() if widget is not None else None
    view = container.parentWidget() if container is not None else None
    return view if isinstance(view, QAbstractItemView) and view.frameWidth() else None


def scroll_bar_extent(widget: QWidget | None) -> int:
    """Keep a 6px thumb centered in the wider track inside a rounded frame."""
    return EXTENT + 2 * _SIDE_MARGIN if _framed_view(widget) is not None else EXTENT


def scroll_bar_rect(
    option: QStyleOptionComplex, sub_control: QStyle.SubControl, widget: QWidget | None
) -> QRect | None:
    if not isinstance(option, QStyleOptionSlider):
        return None

    rect = QRect(option.rect)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    vertical = option.orientation == Qt.Orientation.Vertical
    start = end = _END_MARGIN
    margin = _SIDE_MARGIN
    if widget is not None and (view := _framed_view(widget)) is not None:
        margin *= 2
        # Only ends against the rim need extra space. Headers and perpendicular
        # scrollbars already keep the other ends clear of the curve
        frame = view.contentsRect()
        track = QStyle.visualRect(
            option.direction, frame, rect.translated(widget.mapTo(view, QPoint()))
        )
        # Preserve thumb travel in compact views
        extent = rect.height() if vertical else rect.width()
        corner = min(_CORNER_MARGIN, max(_END_MARGIN, (extent - SLIDER_MIN - 1) // 2))
        if vertical:
            start = corner if track.top() == frame.top() else _END_MARGIN
            end = corner if track.bottom() == frame.bottom() else _END_MARGIN
        else:
            start = corner if track.left() == frame.left() else _END_MARGIN
            end = corner if track.right() == frame.right() else _END_MARGIN
    if vertical:
        groove = rect.adjusted(margin, start, -margin, -end)
        length = groove.height()
    else:
        groove = rect.adjusted(start, margin, -end, -margin)
        length = groove.width()

    # The handle covers the visible share of the range, but never less than the minimum
    span = option.maximum - option.minimum
    handle = length if span <= 0 else round(length * option.pageStep / (span + option.pageStep))
    handle = min(length, max(SLIDER_MIN, handle))
    offset = QStyle.sliderPositionFromValue(
        option.minimum, option.maximum, option.sliderPosition, length - handle, option.upsideDown
    )

    def along(begin: int, size: int) -> QRect:
        if vertical:
            return QRect(groove.left(), groove.top() + begin, groove.width(), size)
        return QRect(groove.left() + begin, groove.top(), size, groove.height())

    match sub_control:
        case _SC.SC_ScrollBarGroove:
            part = groove
        case _SC.SC_ScrollBarSlider:
            part = along(offset, handle)
        case _SC.SC_ScrollBarSubPage:
            part = along(0, offset)
        case _SC.SC_ScrollBarAddPage:
            part = along(offset + handle, length - offset - handle)
        case (
            _SC.SC_ScrollBarAddLine
            | _SC.SC_ScrollBarSubLine
            | _SC.SC_ScrollBarFirst
            | _SC.SC_ScrollBarLast
        ):
            # No step buttons; the whole track belongs to the handle
            return QRect()
        case _:
            return None
    return QStyle.visualRect(option.direction, rect, part)


def paint_scroll_bar(
    painter: QPainter, option: QStyleOptionComplex, widget: QWidget | None
) -> bool:
    if not isinstance(option, QStyleOptionSlider):
        return False
    handle = scroll_bar_rect(option, _SC.SC_ScrollBarSlider, widget)
    if handle is None or handle.isEmpty():
        return True

    # The handle brightens under the pointer and while dragged
    state = option.state  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    active = bool(option.activeSubControls & _SC.SC_ScrollBarSlider) and bool(
        state & (_State.State_MouseOver | _State.State_Sunken)
    )
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_tint(glass_colors().ink, 0.36 if active else 0.20))
    painter.drawRoundedRect(QRectF(handle), _RADIUS, _RADIUS)
    painter.restore()
    return True
