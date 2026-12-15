"""Fusion controls that Fleasion draws differently: visible slider ticks and padded text edits."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QLine, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QPlainTextEdit, QSlider, QStyle, QStyleOptionSlider, QTextEdit

from .spacing import GAP

if TYPE_CHECKING:
    from PySide6.QtWidgets import QStyleOption, QWidget


#
# Slider ticks
#


TICK_ALPHA: Final = 0.35
"""Opacity of the text color the ticks take; Fusion's outline color vanishes on dark palettes."""


def without_ticks(option: QStyleOptionSlider) -> QStyleOptionSlider | None:
    """A copy of a slider's option with no tick marks, or None if it draws none anyway."""
    if option.tickPosition == QSlider.TickPosition.NoTicks or not (
        option.subControls & QStyle.SubControl.SC_SliderTickmarks
    ):
        return None
    changed = QStyleOptionSlider(option)
    changed.subControls &= ~QStyle.SubControl.SC_SliderTickmarks
    return changed


def paint_slider_ticks(
    style: QStyle, painter: QPainter, option: QStyleOptionSlider, widget: QWidget | None
) -> None:
    """Draw a slider's ticks where Fusion places them, in a color that shows on any palette."""
    horizontal = option.orientation == Qt.Orientation.Horizontal
    rect = option.rect  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    above = option.tickPosition in {
        QSlider.TickPosition.TicksAbove,
        QSlider.TickPosition.TicksBothSides,
    }
    below = option.tickPosition in {
        QSlider.TickPosition.TicksBelow,
        QSlider.TickPosition.TicksBothSides,
    }

    # Fusion steps by the tick interval, else the single step, else the page step
    interval = option.tickInterval or option.singleStep or option.pageStep or 1
    handle = style.pixelMetric(QStyle.PixelMetric.PM_SliderLength, option, widget)
    tick = style.pixelMetric(QStyle.PixelMetric.PM_SliderTickmarkOffset, option, widget)
    span = (rect.width() if horizontal else rect.height()) - handle

    # Each tick runs inwards from the edge, the end ticks a pixel longer
    lines: list[QLine] = []
    value = option.minimum
    while value <= option.maximum:
        pos = handle // 2 + QStyle.sliderPositionFromValue(
            option.minimum, option.maximum, value, span, option.upsideDown
        )
        extra = 1 if value in {option.minimum, option.maximum} else 2
        if horizontal:
            x = rect.left() + pos
            if above:
                lines.append(QLine(x, rect.top() + extra, x, rect.top() + tick))
            if below:
                lines.append(QLine(x, rect.bottom() - extra, x, rect.bottom() - tick))
        else:
            y = rect.top() + pos
            if above:
                lines.append(QLine(rect.left() + extra, y, rect.left() + tick, y))
            if below:
                lines.append(QLine(rect.right() - extra, y, rect.right() - tick, y))
        value += interval

    color = QColor(option.palette.color(QPalette.ColorRole.WindowText))  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    color.setAlphaF(TICK_ALPHA)
    painter.save()
    painter.setPen(QPen(color, 1.0))
    painter.drawLines(lines)
    painter.restore()


#
# Text edits
#


TEXT_EDIT_FRAME: Final = 1 + GAP
"""A text edit's rim and the padding inside it, as Glass pads its text edits."""


def is_text_edit(widget: QWidget | None) -> bool:
    return isinstance(widget, QTextEdit | QPlainTextEdit)


def paint_text_edit_frame(painter: QPainter, option: QStyleOption) -> None:
    """Fill a text edit's padding with its field color, beneath Fusion's rim."""
    painter.fillRect(option.rect, option.palette.base())  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
