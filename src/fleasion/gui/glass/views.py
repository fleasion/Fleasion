"""Glass item views: opaque wells, tinted selections and quiet headers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QMargins, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPalette, QPen, QRegion
from PySide6.QtWidgets import (
    QStyle,
    QStyleOptionHeader,
    QStyleOptionViewItem,
    QTableView,
    QTreeView,
)

from .style import RADIUS, glass_colors

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QStyleOption, QWidget


_SE = QStyle.SubElement
_State = QStyle.StateFlag

# Items are padded inside their cells, as the panes are
_ITEM_PADDING: Final = QSize(4, 2)
_INTERACTIVE: Final = _State.State_Selected | _State.State_HasFocus | _State.State_MouseOver
_DECORATED: Final = (
    QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
    | QStyleOptionViewItem.ViewItemFeature.HasDecoration
)

# Column headers form a faint strip; row numbers sit on the view itself
_HEADER_PADDING: Final = 4
_HEADER_FILL: Final = 0.045
_HEADER_RULE: Final = 0.10

# The view's own outline, a little stronger than the header rule inside it
_FRAME: Final = 0.14


def _tint(color: QColor, alpha: float) -> QColor:
    tinted = QColor(color)
    tinted.setAlphaF(alpha)
    return tinted


def header_strip_color() -> QColor:
    return _tint(glass_colors().ink, _HEADER_FILL)


def header_rule_color() -> QColor:
    return _tint(glass_colors().ink, _HEADER_RULE)


def frame_color() -> QColor:
    """The hairline outlining an item view."""
    return _tint(glass_colors().ink, _FRAME)


#
# Surfaces
#


def column_header(view: QAbstractItemView) -> QHeaderView | None:
    """The header above a table's or tree's columns; other views have none."""
    if isinstance(view, QTableView):
        return view.horizontalHeader()
    if isinstance(view, QTreeView):
        return view.header()
    return None


def paint_view_frame(painter: QPainter, option: QStyleOption, view: QAbstractItemView) -> None:
    """Round the frame outside the opaque viewport so Qt can still scroll by copying pixels."""
    if not view.frameWidth():
        return
    rect = QRectF(option.rect).adjusted(0.5, 0.5, -0.5, -0.5)
    outline = QPainterPath()
    outline.addRoundedRect(rect, RADIUS - 0.5, RADIUS - 0.5)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillPath(outline, option.palette.button())

    # Continue the column header across the top corners and down to its rule
    header = column_header(view)
    if header is not None and header.isVisibleTo(view):
        strip = QRect(option.rect)
        strip.setBottom(header.geometry().bottom())
        painter.save()
        edges = QRegion(strip).subtracted(QRegion(view.contentsRect()))
        painter.setClipRegion(edges, Qt.ClipOperation.IntersectClip)
        painter.fillPath(outline, header_strip_color())
        painter.fillRect(strip.left(), strip.bottom(), strip.width(), 1, header_rule_color())
        painter.restore()

    painter.strokePath(outline, QPen(frame_color(), 1))
    painter.restore()


def stripe_color() -> QColor:
    return _tint(glass_colors().ink, 0.025)


def selection_color(view: QWidget | None) -> QColor:
    """The band under selected items, in Glass's own accent.

    An item view can carry a platform palette of its own, so the band does not
    read the view's palette. A table's band runs across every column, so it is
    a little stronger to read as one row.
    """
    return _tint(glass_colors().accent, 0.28 if isinstance(view, QTableView) else 0.24)


#
# Items
#


def paint_item_panel(painter: QPainter, option: QStyleOption, widget: QWidget | None) -> bool:
    """An item's own background, its selection band, or a faint hover tint."""
    if not isinstance(option, QStyleOptionViewItem):
        return False

    state = option.state  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    rect = option.rect  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    if option.backgroundBrush.style() != Qt.BrushStyle.NoBrush:
        painter.fillRect(rect, option.backgroundBrush)
    if state & _State.State_Selected:
        painter.fillRect(rect, selection_color(widget))  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    elif state & _State.State_MouseOver and state & _State.State_Enabled:
        painter.fillRect(rect, _tint(glass_colors().ink, 0.05))
    return True


def paint_item_row(painter: QPainter, option: QStyleOption, widget: QWidget | None) -> bool:
    """Alternate rows carry a faint stripe; a selected row's band reaches its tree gutter."""
    if not isinstance(option, QStyleOptionViewItem):
        return False
    rect = option.rect  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    if option.features & QStyleOptionViewItem.ViewItemFeature.Alternate:
        painter.fillRect(rect, stripe_color())
    # Items paint their own band; only a tree's branch gutter needs the row to
    if isinstance(widget, QTreeView) and option.state & _State.State_Selected:  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
        painter.fillRect(rect, selection_color(widget))  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    return True


def paint_plain_item(
    style: QStyle | None, painter: QPainter, option: QStyleOption, widget: QWidget | None
) -> bool:
    """Leave interactive cells and custom indicators to the full Glass style."""
    if style is None or not isinstance(option, QStyleOptionViewItem):
        return False

    if option.state & _INTERACTIVE or option.features & _DECORATED:  # pyright: ignore[reportAttributeAccessIssue]
        return False

    cell = QStyleOptionViewItem(option)

    if option.backgroundBrush.style() != Qt.BrushStyle.NoBrush:
        painter.fillRect(option.rect, option.backgroundBrush)  # pyright: ignore[reportAttributeAccessIssue]
        cell.backgroundBrush = QBrush()

    pad = _ITEM_PADDING.width()
    cell.rect = option.rect.adjusted(pad, 0, -pad, 0)  # pyright: ignore[reportAttributeAccessIssue]
    style.drawControl(QStyle.ControlElement.CE_ItemViewItem, cell, painter, widget)
    return True


def item_option(option: QStyleOption) -> QStyleOption | None:
    """Selected items keep the normal text color on the tinted band."""
    if not isinstance(option, QStyleOptionViewItem):
        return None

    if not option.state & _State.State_Selected:  # pyright: ignore[reportAttributeAccessIssue]
        return None

    changed = QStyleOptionViewItem(option)
    palette = QPalette(option.palette)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    palette.setColor(QPalette.ColorRole.HighlightedText, palette.color(QPalette.ColorRole.Text))
    changed.palette = palette  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    return changed


def item_rect(element: QStyle.SubElement, rect: QRect, option: QStyleOption) -> QRect | None:
    """Move an item's parts inside its padding."""
    if not isinstance(option, QStyleOptionViewItem):
        return None
    pad = _ITEM_PADDING.width()
    match element:
        case _SE.SE_ItemViewItemText:
            return rect.adjusted(pad, 0, -pad, 0)
        case _SE.SE_ItemViewItemDecoration | _SE.SE_ItemViewItemCheckIndicator:
            rtl = option.direction == Qt.LayoutDirection.RightToLeft  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
            return rect.translated(-pad if rtl else pad, 0)
        case _:
            return None


def item_size(result: QSize) -> QSize:
    pad = _ITEM_PADDING
    return result.grownBy(QMargins(pad.width(), pad.height(), pad.width(), pad.height()))


#
# Headers
#


def _vertical(option: QStyleOption) -> bool:
    return isinstance(option, QStyleOptionHeader) and option.orientation == Qt.Orientation.Vertical


def paint_header_strip(painter: QPainter, rect: QRect) -> None:
    painter.fillRect(rect, header_strip_color())
    painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, header_rule_color())


def paint_header_section(painter: QPainter, option: QStyleOption) -> bool:
    if not isinstance(option, QStyleOptionHeader):
        return False

    rect = QRectF(option.rect)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    painter.save()
    if _vertical(option):
        # Row numbers: plain cells ruled like the grid, banded when their row is selected
        if option.state & _State.State_On:  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
            accent = glass_colors().accent
            painter.fillRect(rect, _tint(accent, 0.11))
        painter.setPen(QPen(glass_colors().grid, 1.0))
        painter.drawLine(
            QPointF(rect.right() - 0.5, rect.top()), QPointF(rect.right() - 0.5, rect.bottom())
        )
        painter.drawLine(
            QPointF(rect.left(), rect.bottom() - 0.5),
            QPointF(rect.right(), rect.bottom() - 0.5),
        )
    else:
        paint_header_strip(painter, option.rect)  # pyright: ignore[reportAttributeAccessIssue]
    painter.restore()
    return True


def paint_header_label(
    painter: QPainter, option: QStyleOption, fusion: Callable[[QStyleOption], None]
) -> bool:
    """Muted column titles; row numbers in input text without Qt's bold highlight."""
    if not isinstance(option, QStyleOptionHeader):
        return False

    changed = QStyleOptionHeader(option)

    # Centre the label clear of the section's rules
    vertical = _vertical(option)
    changed.rect = QRect(option.rect).adjusted(0, 0, -1 if vertical else 0, -1)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    palette = QPalette(option.palette)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    text = palette.color(QPalette.ColorRole.Text)
    palette.setColor(
        QPalette.ColorRole.ButtonText, text if _vertical(option) else _tint(text, 0.62)
    )
    changed.palette = palette  # pyright: ignore[reportAttributeAccessIssue] - Qt option field

    painter.save()
    if _vertical(option):
        font = QFont(painter.font())
        font.setBold(False)
        painter.setFont(font)
    fusion(changed)
    painter.restore()
    return True


def header_size(option: QStyleOption, result: QSize) -> QSize | None:
    """Pad header sections and leave room for their rule."""
    if not isinstance(option, QStyleOptionHeader):
        return None
    extra = 2 * _HEADER_PADDING + 1
    if _vertical(option):
        return QSize(result.width() + extra, result.height())
    return QSize(result.width(), result.height() + extra)
