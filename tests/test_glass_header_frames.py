"""Glass item views, row repaints and dashboard frames."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHeaderView,
    QListView,
    QListWidget,
    QScrollArea,
    QScrollBar,
    QStyle,
    QStyleOptionSlider,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fleasion.gui import glass
from fleasion.gui.theme import ThemeManager

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def app() -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    original_theme = ThemeManager._current_theme  # pyright: ignore[reportPrivateUsage]
    original_effective = ThemeManager._effective_theme  # pyright: ignore[reportPrivateUsage]
    original_sheet = application.styleSheet()
    try:
        yield application
    finally:
        ThemeManager.apply_theme('Light')
        ThemeManager.apply_theme(original_theme)
        ThemeManager._effective_theme = original_effective  # pyright: ignore[reportPrivateUsage]
        application.setStyleSheet(original_sheet)
        application.processEvents()


@pytest.mark.parametrize('theme_before_widgets', [True, False])
def test_tree_and_table_headers_have_no_second_rounded_frame(
    app: QApplication, theme_before_widgets: bool
) -> None:
    if theme_before_widgets:
        ThemeManager.apply_theme('Glass')
    else:
        ThemeManager.apply_theme('Dark')

    window = QDialog()
    layout = QVBoxLayout(window)
    tree = QTreeWidget()
    tree.setHeaderLabels(['Status', 'Profile Name', 'Mode'])
    tree.setColumnWidth(0, 90)
    tree.setColumnWidth(1, 160)
    for index in range(35):
        QTreeWidgetItem(tree, ['On', f'Profile {index}', 'Group'])
    layout.addWidget(tree)

    table = QTableWidget()
    table.setObjectName('ScraperAssetsTable')
    table.setColumnCount(3)
    table.setHorizontalHeaderLabels(['Hash/Name', 'Type', 'Updated At'])
    table.setRowCount(30)
    for index in range(30):
        table.setItem(index, 0, QTableWidgetItem(f'Asset {index}'))
    layout.addWidget(table)

    window.resize(830, 660)
    try:
        window.show()
        app.processEvents()
        if not theme_before_widgets:
            ThemeManager.apply_theme('Glass')
        QTest.qWait(25)

        for view, headers in (
            (tree, (tree.header(),)),
            (table, (table.horizontalHeader(), table.verticalHeader())),
        ):
            _assert_rounded_frame(view)
            assert view.graphicsEffect() is None
            assert view.viewport().autoFillBackground()
            assert view.viewport().palette().base().color().alpha() == 255
            for header in headers:
                assert header.frameWidth() == 0
                assert header.parentWidget() is view
                _assert_no_inner_corner_cutout(header)
                _assert_glass_header_clip_matches_view(view, header)
            if isinstance(view, QTableWidget):
                corner = next(
                    child
                    for child in view.findChildren(QWidget)
                    if child.metaObject().className() == 'QTableCornerButton'
                )
                _assert_glass_header_clip_matches_view(view, corner)

        # The shared header rule must stay stable when the item views resize
        window.resize(1040, 720)
        QTest.qWait(25)
        _assert_rounded_frame(tree)
        _assert_rounded_frame(table)
        for view, header in (
            (tree, tree.header()),
            (table, table.horizontalHeader()),
            (table, table.verticalHeader()),
        ):
            assert header.frameWidth() == 0
            _assert_no_inner_corner_cutout(header)
            _assert_glass_header_clip_matches_view(view, header)

        ThemeManager.apply_theme('System')
        app.processEvents()
        for widget in (tree.header(), table.horizontalHeader(), table.verticalHeader()):
            assert widget.mask().isEmpty()
        ThemeManager.apply_theme('Glass')
        app.processEvents()
        _assert_rounded_frame(table)
        _assert_glass_header_clip_matches_view(tree, tree.header())
    finally:
        ThemeManager.apply_theme('Light')
        window.close()
        window.deleteLater()
        app.processEvents()


def _assert_rounded_frame(view: QTableWidget | QTreeWidget) -> None:
    """The outer curve and header strip span the whole view, including the scrollbar cap."""
    image = view.grab().toImage()
    scale = image.devicePixelRatio()
    right = image.width() - 1
    bottom = image.height() - 1
    near = round(2 * scale)
    for x in (near, right - near):
        for y in (near, bottom - near):
            assert image.pixelColor(x, y).alpha() == 0
    assert image.pixelColor(image.width() // 2, bottom).alpha() > 0
    strip = image.pixelColor(image.width() // 2, near)
    assert strip.alpha() == 255
    y = round(8 * scale)
    assert image.pixelColor(round(50 * scale), y) == strip
    assert image.pixelColor(right - round(8 * scale), y) == strip


def _assert_no_inner_corner_cutout(header: QHeaderView) -> None:
    """The header edge facing the rows must stay square."""
    image = header.grab().toImage()
    assert image.width() > 25
    assert image.height() > 10
    if header.orientation() == Qt.Orientation.Horizontal:
        assert image.pixelColor(0, image.height() - 1).alpha() > 0
    else:
        assert header.mask().isEmpty() or header.mask().contains(header.rect().topRight())


def _assert_glass_header_clip_matches_view(view: QWidget, child: QWidget) -> None:
    """Only corners that touch the outer rim may be clipped."""
    assert view.graphicsEffect() is None
    if child.isHidden():
        return
    mask = child.mask()
    rect = child.rect()
    for point in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
        pos = child.mapTo(view, point)
        x = min(pos.x(), view.width() - 1 - pos.x())
        y = min(pos.y(), view.height() - 1 - pos.y())
        if x <= 2 and y <= 2:
            assert not mask.isEmpty() and not mask.contains(point)
        elif x >= 14 or y >= 14:
            assert mask.isEmpty() or mask.contains(point)


def _live_frame(app: QApplication, window: QWidget) -> QImage:
    """Read the displayed pixels without forcing a new paint through QWidget.grab()."""
    if app.platformName() == 'xcb':
        # X11 can scroll pixels on the server without copying the client image
        app.sync()
        return window.screen().grabWindow(window.winId()).toImage()
    store = window.backingStore()
    assert store is not None
    device = store.paintDevice()
    assert isinstance(device, QImage)
    return device.copy()


def test_framed_scroll_area_rounds_opaque_contents_and_scrolls_cleanly(app: QApplication) -> None:
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QPushButton

    ThemeManager.apply_theme('Glass')
    window = QDialog()
    area = QScrollArea()
    area.setWidgetResizable(True)
    # Opaque contents, as the Subplace Joiner's lists fill themselves
    contents = QWidget()
    contents.setAutoFillBackground(True)
    contents.setBackgroundRole(QPalette.ColorRole.Base)
    rows = QVBoxLayout(contents)
    for row in range(40):
        rows.addWidget(QPushButton(f'Place {row}'))
    area.setWidget(contents)
    QVBoxLayout(window).addWidget(area)
    window.resize(260, 300)
    viewport = area.viewport()
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        app.processEvents()

        # The viewport stops short of the corners it reaches, so the well's curve
        # shows. The scrollbar takes the right-hand side
        mask = viewport.mask()
        assert not mask.isEmpty()
        assert not mask.contains(QPoint(0, 0))
        assert not mask.contains(QPoint(0, viewport.height() - 1))
        assert mask.contains(viewport.rect().center())

        scale = window.devicePixelRatioF()
        for distance in (37, 90, 13, 0):
            area.verticalScrollBar().setValue(distance)
            app.processEvents()
            app.processEvents()
            live = _live_frame(app, window)
            fresh = window.grab().toImage()
            for x in (2, 3, area.width() - 4, area.width() - 3):
                for y in [*range(14), *range(area.height() - 14, area.height())]:
                    point = area.mapTo(window, QPoint(x, y)) * scale
                    assert live.pixelColor(point) == fresh.pixelColor(point), (distance, x, y)

        ThemeManager.apply_theme('Dark')
        assert viewport.mask().isEmpty()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_combo_popup_rim_is_painted_and_survives_row_repaints(app: QApplication) -> None:
    ThemeManager.apply_theme('Glass')
    window = QDialog()
    combo = QComboBox()
    # Enough rows for a scrollbar, as in the language list
    combo.addItems([f'Option {row}' for row in range(30)])
    QVBoxLayout(window).addWidget(combo)
    window.show()
    assert QTest.qWaitForWindowExposed(window)
    combo.showPopup()
    QTest.qWait(50)
    view = combo.view()
    popup = view.window()
    viewport = view.viewport()

    def left_edge() -> list[int]:
        app.processEvents()
        QTest.qWait(20)
        image = _live_frame(app, popup)
        scale = image.devicePixelRatio()
        y = round(view.mapTo(popup, view.rect().center()).y() * scale)
        return [image.pixelColor(x, y).rgba() for x in range(round(3 * scale))]

    try:
        first = left_edge()
        # The rim covers the outer pixel; the rows start inside it
        assert first[0] != first[-1]

        # A row repaint, a hover and a full repaint leave the rim exactly as it was
        viewport.update(view.visualRect(view.model().index(1, 0)))
        assert left_edge() == first
        viewport.update()
        assert left_edge() == first
    finally:
        combo.hidePopup()
        ThemeManager.apply_theme('Dark')
        assert viewport.autoFillBackground()
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('kind', ['table', 'tree', 'list'])
def test_dialog_hover_moves_and_clears_without_scrolling(app: QApplication, kind: str) -> None:
    ThemeManager.apply_theme('Glass')
    window = QDialog()
    if kind == 'table':
        view = QTableWidget(40, 2)
        view.setSelectionBehavior(view.SelectionBehavior.SelectRows)
    elif kind == 'tree':
        view = QTreeWidget()
        view.setHeaderHidden(True)
        for row in range(40):
            QTreeWidgetItem(view, [str(row)])
    else:
        view = QListWidget()
        view.addItems([str(row) for row in range(40)])
    QVBoxLayout(window).addWidget(view)
    # Keep synthetic pointer positions on the offscreen display at high DPI
    window.setGeometry(0, 0, 360, 260)
    viewport = view.viewport()

    def colors_at(position: QPoint, target: QWidget) -> tuple[int, int]:
        QTest.mouseMove(target, position)
        QTest.qWait(20)
        image = _live_frame(app, window)
        first = viewport.mapTo(window, one) * image.devicePixelRatio()
        second = viewport.mapTo(window, two) * image.devicePixelRatio()
        return image.pixel(first), image.pixel(second)

    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        one = QPoint(60, view.visualRect(view.model().index(1, 0)).center().y())
        two = QPoint(60, view.visualRect(view.model().index(2, 0)).center().y())
        initial = colors_at(QPoint(3, 3), window)
        first_hover = colors_at(one, viewport)
        second_hover = colors_at(two, viewport)
        assert first_hover[0] != initial[0] == second_hover[0]
        assert first_hover[1] == initial[1] != second_hover[1]
        assert colors_at(QPoint(3, 3), window) == initial
        assert view.verticalScrollBar().value() == 0
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_glass_restores_existing_viewport_hover_settings(app: QApplication) -> None:
    ThemeManager.apply_theme('Dark')
    window = QDialog()
    layout = QVBoxLayout(window)
    table = QTableWidget()
    tree = QTreeWidget()
    layout.addWidget(table)
    layout.addWidget(tree)
    window.show()
    app.processEvents()
    hover = Qt.WidgetAttribute.WA_Hover
    table.viewport().setAttribute(hover, on=False)
    tree.viewport().setAttribute(hover)
    try:
        ThemeManager.apply_theme('Glass')
        assert table.viewport().testAttribute(hover)
        assert tree.viewport().testAttribute(hover)
        ThemeManager.apply_theme('Dark')
        assert not table.viewport().testAttribute(hover)
        assert tree.viewport().testAttribute(hover)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_opaque_dashboard_page_preserves_both_window_edges(app: QApplication) -> None:
    ThemeManager.apply_theme('Glass')
    window = QDialog()
    glass.theme.prepare(window)
    tabs = QTabWidget()
    tabs.setObjectName('DashboardTabs')
    QVBoxLayout(window).addWidget(tabs)
    tabs.addTab(QWidget(), 'Empty')
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    panel = QWidget()
    panel.setMinimumHeight(900)
    scroll.setWidget(panel)
    ThemeManager.apply_panel_background(panel)
    tabs.addTab(scroll, 'Modifications')
    glass.theme.attach(window)
    window.resize(620, 400)
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        original = window.grab().toImage()
        tabs.setCurrentIndex(1)
        for offset in (0, 80):
            scroll.verticalScrollBar().setValue(offset)
            app.processEvents()
            painted = window.grab().toImage()
            for x in (0, painted.width() - 1):
                y = painted.height() // 2
                assert painted.pixelColor(x, y) == original.pixelColor(x, y)
                assert painted.pixelColor(x, y) != painted.pixelColor(painted.width() // 2, y)

        # Windows meeting the screen edges drop the rim and its inset
        for fill_screen in (window.showMaximized, window.showFullScreen):
            fill_screen()
            app.processEvents()
            assert scroll.width() == window.width()
            window.showNormal()
            app.processEvents()
            assert scroll.width() == tabs.width() < window.width()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('kind', ['table', 'tree', 'list'])
def test_rows_reach_rounded_rim_and_leave_no_trails(app: QApplication, kind: str) -> None:
    ThemeManager.apply_theme('Glass')
    window = QDialog()
    if kind == 'tree':
        view = QTreeWidget()
        view.setRootIsDecorated(False)
        for row in range(30):
            QTreeWidgetItem(view, [str(row)])
        selected = view.topLevelItem(2)
        assert selected is not None
        view.setCurrentItem(selected)
    elif kind == 'list':
        view = QListWidget()
        view.addItems([str(row) for row in range(30)])
        view.setCurrentRow(2)
    else:
        view = QTableWidget(30, 1)
        view.verticalHeader().hide()
        view.horizontalHeader().setStretchLastSection(True)
        view.selectRow(2)
    view.setAlternatingRowColors(True)
    view.setVerticalScrollMode(view.ScrollMode.ScrollPerPixel)
    view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    QVBoxLayout(window).addWidget(view)
    window.resize(420, 240)
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        app.processEvents()
        image = view.grab().toImage()
        scale = image.devicePixelRatio()
        assert view.viewport().geometry().left() == 1
        assert view.viewport().geometry().right() == view.width() - 2
        colors: set[int] = set()
        for row in range(3):
            center = view.visualRect(view.model().index(row, 0)).center()
            y = round(view.viewport().mapTo(view, center).y() * scale)
            color = image.pixelColor(image.width() // 2, y)
            colors.add(color.rgba())
            assert image.pixelColor(round(2 * scale), y) == color
            assert image.pixelColor(image.width() - 1 - round(2 * scale), y) == color
        assert len(colors) == 3

        for distance in (31, 22, 0):
            view.verticalScrollBar().setValue(distance)
            app.processEvents()
            app.processEvents()
            live = _live_frame(app, window)
            fresh = window.grab().toImage()
            for x in (2, view.width() - 3):
                for y in range(view.height() - 55, view.height()):
                    point = view.mapTo(window, QPoint(x, y)) * scale
                    assert live.pixelColor(point) == fresh.pixelColor(point), (distance, x, y)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('rtl', [False, True])
def test_scrollbar_handles_center_between_cells_and_rounded_rim(
    app: QApplication, rtl: bool
) -> None:
    ThemeManager.apply_theme('Glass')
    table = QTableWidget(40, 10)
    table.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight
    )
    table.resize(540, 340)
    table.show()
    app.processEvents()

    def handle(bar: QScrollBar) -> QRect:
        option = QStyleOptionSlider()
        bar.initStyleOption(option)
        control = QStyle.ComplexControl.CC_ScrollBar
        slider = QStyle.SubControl.SC_ScrollBarSlider
        rect = bar.style().subControlRect(control, option, slider, bar)
        assert bar.style().hitTestComplexControl(control, option, rect.center(), bar) == slider
        return rect.translated(bar.mapTo(table, QPoint()))

    try:
        viewport = table.viewport().geometry()
        vertical = handle(table.verticalScrollBar())
        horizontal = handle(table.horizontalScrollBar())
        if rtl:
            assert vertical.left() - 1 == viewport.left() - vertical.right() - 1 == 4
        else:
            assert (
                table.width() - vertical.right() - 2 == vertical.left() - viewport.right() - 1 == 4
            )
        assert vertical.top() - viewport.top() == 4
        assert (
            table.height() - horizontal.bottom() - 2
            == horizontal.top() - viewport.bottom() - 1
            == 4
        )
        frame = table.contentsRect()
        if rtl:
            assert frame.right() - horizontal.right() == 10
        else:
            assert horizontal.left() - frame.left() == 10
        bar = table.verticalScrollBar()
        bar.setValue(bar.maximum())
        assert viewport.bottom() - handle(bar).bottom() == 4

        # With no horizontal bar the thumb ends beside the rounded corner
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        app.processEvents()
        bar.setValue(bar.minimum())
        start = bar.mapFrom(table, handle(bar).center())
        finish = QPoint(start.x(), bar.height() - 1)
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(bar, finish)
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=finish)
        assert bar.value() == bar.maximum()
        assert frame.bottom() - handle(bar).bottom() == 10

        bar.setValue(bar.minimum())
        table.horizontalHeader().hide()
        app.processEvents()
        assert handle(bar).top() - frame.top() == 10
    finally:
        table.close()
        table.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('view_type', ['list', 'list_widget', 'tree', 'table'])
def test_glass_directly_paints_headerless_and_model_backed_item_views_on_x11(
    app: QApplication, view_type: str
) -> None:
    """Direct painting works for every Qt view type, including list viewports."""
    if QApplication.platformName() != 'xcb':
        pytest.skip('Requires native X11 widget lifecycle')

    from PySide6.QtCore import QStringListModel
    from PySide6.QtGui import QStandardItemModel
    from PySide6.QtWidgets import QTableView, QTreeView

    ThemeManager.apply_theme('System')
    window = QDialog()
    layout = QVBoxLayout(window)
    if view_type == 'list':
        view = QListView(window)
        view.setModel(QStringListModel(['entry one', 'entry two', 'entry three'], view))
    elif view_type == 'list_widget':
        view = QListWidget(window)
        view.addItems(['entry one', 'entry two', 'entry three'])
    elif view_type == 'tree':
        view = QTreeView(window)
        view.setModel(QStandardItemModel(12, 3, view))
    else:
        view = QTableView(window)
        view.setModel(QStandardItemModel(12, 3, view))
    layout.addWidget(view)
    window.resize(420, 340)
    try:
        window.show()
        QTest.qWait(20)
        original_masks = {
            child: QRegion(child.mask())
            for child in view.findChildren(QWidget)
            if child.parentWidget() is view
        }
        ThemeManager.apply_theme('Glass')
        QTest.qWait(30)
        children = [
            child
            for child in view.findChildren(QWidget)
            if child.parentWidget() is view
            and (
                child is view.viewport()
                or isinstance(child, QHeaderView)
                or child.metaObject().className() == 'QTableCornerButton'
            )
        ]
        assert view.viewport() in children
        assert view.graphicsEffect() is None
        for child in children:
            _assert_glass_header_clip_matches_view(view, child)

        # Viewport geometry changes without changing the item-view type
        window.resize(740, 520)
        QTest.qWait(40)
        for child in children:
            _assert_glass_header_clip_matches_view(view, child)

        ThemeManager.apply_theme('System')
        app.processEvents()
        assert view.graphicsEffect() is None
        for child in children:
            assert child.mask() == original_masks[child]

        ThemeManager.apply_theme('Glass')
        QTest.qWait(30)
        for child in children:
            _assert_glass_header_clip_matches_view(view, child)
    finally:
        ThemeManager.apply_theme('Light')
        window.close()
        window.deleteLater()
        app.processEvents()


def test_first_glass_tab_visit_shows_live_table_immediately(app: QApplication) -> None:
    ThemeManager.apply_theme('Glass')
    tabs = QTabWidget()
    tabs.addTab(QWidget(), 'First')
    tabs.resize(700, 500)
    tabs.show()
    app.processEvents()

    # Built while hidden, as the dashboard preloads its tabs
    page = QWidget()
    table = QTableWidget(60, 3)
    for row in range(60):
        table.setItem(row, 0, QTableWidgetItem(f'Asset {row}'))
    QVBoxLayout(page).addWidget(table)
    tabs.addTab(page, 'Table')
    QTest.qWait(50)
    try:
        tabs.setCurrentIndex(1)
        assert table.isVisible()
        assert table.graphicsEffect() is None
        assert table.viewport().autoFillBackground()
    finally:
        ThemeManager.apply_theme('Light')
        tabs.close()
        tabs.deleteLater()
        app.processEvents()
