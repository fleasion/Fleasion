"""The asset type filter popup: categories of types to check, shown without loading any 3D preview."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fleasion.cache.asset_types import (
    CATEGORY_TYPES,
    TypeFilter,
    asset_type_display_name,
    category_label,
)
from fleasion.localization import tr
from fleasion.widgets.menu_items import sync_widget_menu_surface
from fleasion.widgets.scrolling_menu import ScrollingMenu
from fleasion.widgets.text import style_text


class CategoryFilterPopup(ScrollingMenu):
    filters_changed = Signal(set)

    def __init__(
        self,
        parent: QWidget | None = None,
        active_filters: set[TypeFilter] | None = None,
    ) -> None:
        super().__init__(parent, horizontal_scroll=True)
        self.scroll_area.setObjectName('FilterScrollArea')

        self.active_filters: set[TypeFilter] = set(active_filters) if active_filters else set()
        self._updating = False

        self.container = QWidget()
        self.container.setObjectName('FilterContainer')
        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(10, 10, 10, 10)

        grid = QGridLayout()
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(4)

        self.categories: dict[str, list[TypeFilter]] = {
            key: list(type_ids) for key, type_ids in CATEGORY_TYPES.items()
        }

        self.checkboxes: dict[TypeFilter, QCheckBox] = {}
        self.category_checkboxes: dict[str, QCheckBox] = {}

        col = 0
        row = 0
        fm = QFontMetrics(self.font())

        for cat_name, type_ids in self.categories.items():
            cat_frame = QFrame()
            cat_frame.setObjectName('CategoryCard')
            cat_frame.setStyleSheet("""
                QFrame#CategoryCard {
                    border: 1px solid palette(mid);
                    border-radius: 6px;
                    background-color: palette(base);
                }
            """)
            vbox = QVBoxLayout(cat_frame)
            vbox.setContentsMargins(6, 6, 6, 6)
            vbox.setSpacing(3)

            cat_cb = QCheckBox(category_label(cat_name))
            style_text(cat_cb, tone='info', bold=True)
            cat_cb.setTristate(True)
            self.category_checkboxes[cat_name] = cat_cb
            vbox.addWidget(cat_cb)

            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            line.setStyleSheet(
                'background-color: palette(mid); margin-bottom: 2px; margin-top: 2px;'
            )
            vbox.addWidget(line)

            cat_types: list[TypeFilter] = []
            for tid in type_ids:
                name = asset_type_display_name(tid)
                elided = fm.elidedText(name, Qt.TextElideMode.ElideRight, 130)
                cb = QCheckBox(elided)
                if elided != name:
                    cb.setToolTip(name)
                cb.setChecked(tid in self.active_filters)
                self.checkboxes[tid] = cb
                vbox.addWidget(cb)
                cat_types.append(tid)

            def toggle_category(
                _checked: bool = False,
                category_types: list[TypeFilter] = cat_types,
                category_name: str = cat_name,
            ) -> None:
                self._on_category_clicked(category_types, category_name)

            cat_cb.clicked.connect(toggle_category)
            for tid in cat_types:
                cb = self.checkboxes[tid]

                def toggle_type(
                    checked: bool = False,
                    type_id: TypeFilter = tid,
                    category_name: str = cat_name,
                ) -> None:
                    self._on_type_clicked(type_id, category_name, checked)

                cb.clicked.connect(toggle_type)

            self._update_category_state(cat_name)
            vbox.addStretch()
            grid.addWidget(cat_frame, row, col)
            col += 1
            if col >= 4:
                col = 0
                row += 1

        layout.addLayout(grid)

        btn_layout = QHBoxLayout()
        clear_btn = QPushButton(tr('ui.cache.asset_type_filter.clear_filters'))
        clear_btn.setStyleSheet(
            'padding: 5px 15px; border: 1px solid palette(mid); border-radius: 3px;'
        )
        clear_btn.clicked.connect(self._clear_all)
        btn_layout.addWidget(clear_btn)
        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        self._sync_surface()
        self.aboutToShow.connect(self._sync_surface)
        self.set_content(self.container)

    def _sync_surface(self) -> None:
        sync_widget_menu_surface(self, self.container, checkbox_padding='1px')

    def set_active_filters(self, active_filters: set[TypeFilter] | None) -> None:
        """Update the popup checks without rebuilding the widget."""
        self.active_filters: set[TypeFilter] = set(active_filters) if active_filters else set()
        self._updating = True
        for tid, cb in self.checkboxes.items():
            with QSignalBlocker(cb):
                cb.setChecked(tid in self.active_filters)
        for cat_name in self.categories:
            self._update_category_state(cat_name)
        self._updating = False

    def _on_category_clicked(self, type_ids: list[TypeFilter], cat_name: str) -> None:
        if self._updating:
            return
        self._updating = True

        checked_count = sum(
            1 for tid in type_ids if tid in self.checkboxes and self.checkboxes[tid].isChecked()
        )
        total_count = sum(1 for tid in type_ids if tid in self.checkboxes)
        new_state = checked_count < total_count

        for tid in type_ids:
            if tid in self.checkboxes:
                cb = self.checkboxes[tid]
                with QSignalBlocker(cb):
                    cb.setChecked(new_state)
                if new_state:
                    self.active_filters.add(tid)
                else:
                    self.active_filters.discard(tid)

        self._update_category_state(cat_name)
        self._updating = False
        self.filters_changed.emit(self.active_filters)

    def _on_type_clicked(self, tid: TypeFilter, cat_name: str, checked: bool) -> None:
        if self._updating:
            return
        self._updating = True
        if checked:
            self.active_filters.add(tid)
        else:
            self.active_filters.discard(tid)

        self._update_category_state(cat_name)
        self._updating = False
        self.filters_changed.emit(self.active_filters)

    def _update_category_state(self, cat_name: str) -> None:
        cat_cb = self.category_checkboxes[cat_name]
        type_ids = self.categories[cat_name]
        checked_count = sum(
            1 for tid in type_ids if tid in self.checkboxes and self.checkboxes[tid].isChecked()
        )
        total_count = sum(1 for tid in type_ids if tid in self.checkboxes)

        with QSignalBlocker(cat_cb):
            if checked_count == 0:
                cat_cb.setCheckState(Qt.CheckState.Unchecked)
            elif checked_count == total_count and total_count > 0:
                cat_cb.setCheckState(Qt.CheckState.Checked)
            else:
                cat_cb.setCheckState(Qt.CheckState.PartiallyChecked)

    def _clear_all(self) -> None:
        if self._updating:
            return
        self._updating = True
        self.active_filters.clear()
        for cb in self.checkboxes.values():
            with QSignalBlocker(cb):
                cb.setChecked(False)
        for cat_name in self.categories:
            self._update_category_state(cat_name)
        self._updating = False
        self.filters_changed.emit(self.active_filters)
