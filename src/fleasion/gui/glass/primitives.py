"""Glass primitives drawn by the application style instead of the style sheet."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QStyle,
    QStyleFactory,
    QStyleOptionComboBox,
    QTableView,
    QToolButton,
    QTreeView,
)

from fleasion.widgets.focus_rings import keyboard_focus

from .buttons import (
    label_option as button_label_option,
    paint_button,
    paint_flat_bevel,
    transitioning,
)
from .groups import frame_kind, group_box_rect, paint_frame, paint_group_box, paint_splitter
from .inputs import (
    combo_box_rect,
    input_size,
    line_edit_contents,
    paint_combo_box,
    paint_line_edit,
    paint_spin_box,
    spin_box_rect,
)
from .itemview import paint_item_focus
from .menus import (
    MENU_METRICS,
    menu_item_size,
    paint_menu_item,
    paint_menu_panel,
    paint_tooltip,
)
from .scrollbars import SLIDER_MIN, paint_scroll_bar, scroll_bar_extent, scroll_bar_rect
from .sliders import HANDLE, paint_slider, slider_rect
from .style import glass_colors
from .tabs import FLAT_TAB_METRICS, paint_tab, tab_label_option
from .views import (
    header_size,
    item_option,
    item_rect,
    item_size,
    paint_header_label,
    paint_header_section,
    paint_header_strip,
    paint_item_panel,
    paint_item_row,
    paint_plain_item,
    paint_table_frame,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtCore import QRect, QSize
    from PySide6.QtWidgets import QStyleOption, QStyleOptionComplex, QWidget


_PE = QStyle.PrimitiveElement
_CE = QStyle.ControlElement
_CC = QStyle.ComplexControl
_State = QStyle.StateFlag

# Marks are drawn on a 16px grid centred in the indicator, as the old glyphs were
_MARK_GRID: Final = 16
_CHECK_RADIUS: Final = 5.0


def _tint(color: QColor, alpha: float) -> QColor:
    tinted = QColor(color)
    tinted.setAlphaF(alpha)
    return tinted


def _state(option: QStyleOption) -> _State:
    return option.state  # pyright: ignore[reportAttributeAccessIssue] - Qt option field


def _accent() -> tuple[QColor, QColor]:
    """The accent and the text drawn on it; Glass's own, as a platform palette can differ per class."""
    colors = glass_colors()
    return colors.accent, colors.accent_text


#
# Check boxes and radio buttons
#


def _mark(kind: str, rect: QRectF) -> QPainterPath:
    """The check, dash or dot inside an indicator, on the 16px grid at its centre."""
    origin = rect.center() - QPointF(_MARK_GRID / 2, _MARK_GRID / 2)

    def point(x: float, y: float) -> QPointF:
        return origin + QPointF(x, y)

    path = QPainterPath()
    if kind == 'check':
        path.moveTo(point(3.5, 8.5))
        path.lineTo(point(6.5, 11.5))
        path.lineTo(point(12.5, 4.5))
    elif kind == 'dash':
        path.moveTo(point(4.5, 8))
        path.lineTo(point(11.5, 8))
    else:
        path.addEllipse(point(8, 8), 3.2, 3.2)
    return path


def _paint_indicator(painter: QPainter, option: QStyleOption, *, radio: bool) -> None:
    """Paint a check box or radio button like a recessed glass well."""
    colors = glass_colors()
    accent, on_accent = _accent()
    state = _state(option)
    rect = QRectF(option.rect).adjusted(0.5, 0.5, -0.5, -0.5)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    radius = rect.height() / 2 if radio else _CHECK_RADIUS

    on = bool(state & _State.State_On)
    partial = bool(state & _State.State_NoChange)
    hovered = bool(state & _State.State_MouseOver and state & _State.State_Enabled)

    # Focus moved here from the keyboard; a click leaves no ring behind
    ring = keyboard_focus(state)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if not state & _State.State_Enabled:
        painter.setOpacity(0.45)

    # A filled accent well when set, otherwise a faint recess
    if on or partial:
        painter.setBrush(accent)
        border = _tint(colors.ink, 0.30)
    else:
        painter.setBrush(_tint(colors.well, 0.28))
        border = _tint(accent, 0.8) if hovered else _tint(colors.ink, 0.06)
    if ring:
        border = _tint(colors.ink if on or partial else accent, 0.95)
    painter.setPen(QPen(border, 1.5 if ring else 1.0))
    painter.drawRoundedRect(rect, radius, radius)

    if on or partial:
        kind = 'dot' if radio else 'dash' if partial else 'check'
        mark = _mark(kind, QRectF(option.rect))  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
        if kind == 'dot':
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(on_accent)
        else:
            pen = QPen(on_accent, 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(mark)

    painter.restore()


#
# Registration
#


def _label_option(
    element: QStyle.ControlElement, option: QStyleOption, widget: QWidget | None
) -> QStyleOption | None:
    """A copy of a label's option with Glass text colors, or None to keep it."""
    match element:
        case _CE.CE_PushButtonLabel:
            return button_label_option(option, widget)
        case _CE.CE_TabBarTabLabel:
            return tab_label_option(option)
        case _CE.CE_ItemViewItem:
            return item_option(option)
        case _CE.CE_ComboBoxLabel if isinstance(option, QStyleOptionComboBox):
            # A selector's value reads as input text, like the line edits beside it
            changed = QStyleOptionComboBox(option)
            palette = QPalette(option.palette)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
            palette.setColor(QPalette.ColorRole.ButtonText, palette.color(QPalette.ColorRole.Text))
            changed.palette = palette  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
            return changed
        case _:
            return None


_PM = QStyle.PixelMetric

# Metrics Glass sets for every widget
_METRICS: Final[dict[QStyle.PixelMetric, int]] = {
    _PM.PM_ScrollBarSliderMin: SLIDER_MIN,
    _PM.PM_SliderThickness: HANDLE,
    _PM.PM_SliderLength: HANDLE,
    _PM.PM_SliderControlThickness: HANDLE,
    **dict.fromkeys(FLAT_TAB_METRICS, 0),
    **MENU_METRICS,
}


class GlassPresentation:
    """The parts of Glass that the application style draws."""

    tinted_selection = True

    def __init__(self) -> None:
        # Standalone Fusion paints simple cells without calling back through
        # the Python proxy for each text, decoration and indicator rectangle
        self._item_style = QStyleFactory.create('Fusion')

    @staticmethod
    def draw_primitive(
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None,
    ) -> bool:
        drawn = True
        match element:
            case _PE.PE_FrameFocusRect if isinstance(widget, QAbstractItemView) and not isinstance(
                widget, QHeaderView
            ):
                paint_item_focus(painter, option, widget)
            case _PE.PE_IndicatorCheckBox | _PE.PE_IndicatorItemViewItemCheck:
                _paint_indicator(painter, option, radio=False)
            case _PE.PE_IndicatorRadioButton:
                _paint_indicator(painter, option, radio=True)
            case _PE.PE_PanelButtonCommand:
                paint_button(painter, option, widget)
            case _PE.PE_PanelButtonTool if isinstance(widget, QToolButton):
                paint_button(painter, option, widget)
            case _PE.PE_PanelLineEdit:
                drawn = paint_line_edit(painter, option, widget)
            case _PE.PE_FrameTabWidget | _PE.PE_FrameTabBarBase:
                # Tab pages and tab bars sit directly on the glass
                pass
            case _PE.PE_PanelMenu:
                drawn = paint_menu_panel(painter, option, widget)
            case _PE.PE_PanelTipLabel:
                drawn = paint_tooltip(painter, option)
            case _PE.PE_FrameMenu if isinstance(widget, QMenu):
                # The panel draws its own rim
                pass
            case _PE.PE_Frame if isinstance(widget, QTableView | QTreeView):
                paint_table_frame(painter, option, widget)
            case _PE.PE_Frame if isinstance(widget, QAbstractItemView) and not isinstance(
                widget, QHeaderView
            ):
                if widget.frameWidth():
                    painter.save()
                    painter.setPen(_tint(glass_colors().ink, 0.14))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRect(option.rect.adjusted(0, 0, -1, -1))
                    painter.restore()
            case _PE.PE_PanelItemViewItem:
                drawn = paint_item_panel(painter, option, widget)
            case _PE.PE_PanelItemViewRow:
                drawn = paint_item_row(painter, option, widget)
            case _:
                drawn = False
        return drawn

    def draw_control(
        self,
        element: QStyle.ControlElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None,
        fusion: Callable[[QStyleOption], None],
    ) -> bool:
        if element == _CE.CE_ItemViewItem and paint_plain_item(
            self._item_style, painter, option, widget
        ):
            return True
        match element:
            case _CE.CE_TabBarTabShape:
                drawn = paint_tab(painter, option, widget)
            case _CE.CE_MenuItem:
                drawn = paint_menu_item(painter, option, fusion)
            case _CE.CE_HeaderEmptyArea if (
                isinstance(widget, QHeaderView)
                and widget.orientation() == Qt.Orientation.Horizontal
            ):
                paint_header_strip(painter, option.rect)
                drawn = True
            case _CE.CE_MenuEmptyArea | _CE.CE_HeaderEmptyArea:
                # The panel or view already covers the area around the items
                drawn = True
            case _CE.CE_HeaderSection:
                drawn = paint_header_section(painter, option)
            case _CE.CE_HeaderLabel:
                drawn = paint_header_label(painter, option, fusion)
            case _CE.CE_ShapedFrame:
                drawn = paint_frame(painter, option, widget)
            case _CE.CE_Splitter:
                drawn = paint_splitter(painter, option)
            case _CE.CE_PushButtonBevel:
                drawn = paint_flat_bevel(painter, option, widget, fusion)
            case _:
                # Otherwise Fusion draws the control, with Glass text colors where they differ
                changed = _label_option(element, option, widget)
                if changed is not None:
                    fusion(changed)
                drawn = changed is not None
        return drawn

    @staticmethod
    def draw_complex_control(
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex,
        painter: QPainter,
        widget: QWidget | None,
    ) -> bool:
        match control:
            case _CC.CC_ComboBox:
                return paint_combo_box(painter, option, widget)
            case _CC.CC_SpinBox:
                return paint_spin_box(painter, option, widget)
            case _CC.CC_ScrollBar:
                return paint_scroll_bar(painter, option, widget)
            case _CC.CC_Slider:
                return paint_slider(painter, option, widget)
            case _CC.CC_GroupBox:
                return paint_group_box(painter, option, widget)
            case _:
                return False

    @staticmethod
    def sub_control_rect(
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex,
        sub_control: QStyle.SubControl,
        widget: QWidget | None,
    ) -> QRect | None:
        match control:
            case _CC.CC_ComboBox:
                return combo_box_rect(option, sub_control, widget)
            case _CC.CC_SpinBox:
                return spin_box_rect(option, sub_control, widget)
            case _CC.CC_ScrollBar:
                return scroll_bar_rect(option, sub_control, widget)
            case _CC.CC_Slider:
                return slider_rect(option, sub_control, widget)
            case _CC.CC_GroupBox:
                return group_box_rect(option, sub_control, widget)
            case _:
                return None

    @staticmethod
    def sub_element_rect(
        element: QStyle.SubElement, option: QStyleOption, widget: QWidget | None, rect: QRect
    ) -> QRect | None:
        match element:
            case QStyle.SubElement.SE_LineEditContents:
                return line_edit_contents(option, widget, rect)
            case (
                QStyle.SubElement.SE_ItemViewItemText
                | QStyle.SubElement.SE_ItemViewItemDecoration
                | QStyle.SubElement.SE_ItemViewItemCheckIndicator
            ):
                return item_rect(element, rect, option)
            case QStyle.SubElement.SE_TabWidgetTabContents:
                # No pane frame is drawn, so pages fill the whole pane
                style = widget.style() if widget is not None else QApplication.style()
                return style.subElementRect(QStyle.SubElement.SE_TabWidgetTabPane, option, widget)  # pyright: ignore[reportArgumentType] - Qt accepts a null widget
            case _:
                return None

    @staticmethod
    def size_from_contents(
        contents_type: QStyle.ContentsType,
        option: QStyleOption,
        size: QSize,
        widget: QWidget | None,
        result: QSize,
    ) -> QSize | None:
        if contents_type == QStyle.ContentsType.CT_MenuItem:
            return menu_item_size(option, result)
        if contents_type == QStyle.ContentsType.CT_ItemViewItem:
            return item_size(result)
        if contents_type == QStyle.ContentsType.CT_HeaderSection:
            return header_size(option, result)
        return input_size(contents_type, size, widget, result)

    @staticmethod
    def transitioning(option: QStyleOption, widget: QWidget | None) -> bool:
        return transitioning(option, widget)

    @staticmethod
    def style_hint(
        hint: QStyle.StyleHint, option: QStyleOption | None, widget: QWidget | None
    ) -> int | None:
        del option
        if hint == QStyle.StyleHint.SH_ItemView_ShowDecorationSelected and isinstance(
            widget, QTreeView
        ):
            # A selected row's band runs through its branch gutter too
            return 1
        if hint == QStyle.StyleHint.SH_Table_GridLineColor:
            # Qt returns the opaque QRgb through a signed 32-bit style hint
            return glass_colors().grid.rgb() - (1 << 32)
        return None

    @staticmethod
    def pixel_metric(
        metric: QStyle.PixelMetric, option: QStyleOption | None, widget: QWidget | None
    ) -> int | None:
        del option
        if metric == QStyle.PixelMetric.PM_ScrollBarExtent:
            return scroll_bar_extent(widget)
        if metric == QStyle.PixelMetric.PM_DefaultFrameWidth:
            item_view = isinstance(widget, QAbstractItemView) and not isinstance(
                widget, QHeaderView
            )
            return 1 if item_view or frame_kind(widget) is not None else None
        return _METRICS.get(metric)
