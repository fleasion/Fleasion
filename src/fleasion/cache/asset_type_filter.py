"""Asset-type filter popup shared by UI surfaces that should avoid OpenGL imports."""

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

from fleasion.localization import tr
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.widgets.menu_items import sync_widget_menu_surface
from fleasion.widgets.scrolling_menu import ScrollingMenu
from fleasion.widgets.text import style_text

from .asset_content import AssetContent

type TypeFilter = int | str
"""An asset type ID, or the name of a virtual type such as ``R6Animation`` or ``Json``."""

_JSON = AssetContent.JSON.type_name or ''
"""The filter for assets whose payload is JSON."""


_CATEGORY_TYPES: dict[str, list[TypeFilter]] = {
    'models_3d': [
        AssetType.Mesh,
        AssetType.Model,
        AssetType.SolidModel,
        AssetType.MeshPart,
        AssetType.Package,
        AssetType.Head,
        AssetType.DynamicHead,
        AssetType.MeshHiddenSurfaceRemoval,
    ],
    'images_textures': [
        AssetType.Image,
        AssetType.Decal,
        AssetType.TexturePack,
        AssetType.Badge,
        AssetType.GroupEmblem,
        AssetType.Face,
    ],
    'audio_video': [AssetType.Audio, AssetType.Video, AssetType.YouTubeVideo],
    'animations': [
        AssetType.Animation,
        'R6Animation',
        'R15Animation',
        'NonPlayerAnimation',
        AssetType.ClimbAnimation,
        AssetType.DeathAnimation,
        AssetType.FallAnimation,
        AssetType.IdleAnimation,
        AssetType.JumpAnimation,
        AssetType.RunAnimation,
        AssetType.SwimAnimation,
        AssetType.WalkAnimation,
        AssetType.PoseAnimation,
        AssetType.EmoteAnimation,
        AssetType.MoodAnimation,
    ],
    'avatar_parts': [
        AssetType.Avatar,
        AssetType.Arms,
        AssetType.Legs,
        AssetType.Torso,
        AssetType.RightArm,
        AssetType.LeftArm,
        AssetType.LeftLeg,
        AssetType.RightLeg,
    ],
    'clothing': [AssetType.TShirt, AssetType.Shirt, AssetType.Pants, AssetType.Hat, AssetType.Gear],
    'accessories': [
        AssetType.HairAccessory,
        AssetType.FaceAccessory,
        AssetType.NeckAccessory,
        AssetType.ShoulderAccessory,
        AssetType.FrontAccessory,
        AssetType.BackAccessory,
        AssetType.WaistAccessory,
        AssetType.EarAccessory,
        AssetType.EyeAccessory,
        AssetType.TShirtAccessory,
        AssetType.ShirtAccessory,
        AssetType.PantsAccessory,
        AssetType.JacketAccessory,
        AssetType.SweaterAccessory,
        AssetType.ShortsAccessory,
        AssetType.LeftShoeAccessory,
        AssetType.RightShoeAccessory,
        AssetType.DressSkirtAccessory,
        AssetType.EyebrowAccessory,
        AssetType.EyelashAccessory,
    ],
    'scripts_data': [
        AssetType.Lua,
        AssetType.HTML,
        AssetType.Text,
        AssetType.Code,
        AssetType.Plugin,
        AssetType.CodeSnippet,
        AssetType.LocalizationTableManifest,
        AssetType.FontFace,
        AssetType.FontFamily,
        AssetType.App,
        AssetType.GamePass,
        AssetType.Place,
        _JSON,
    ],
}


def _category_label(category: str) -> str:
    return {
        'models_3d': tr('asset_filter.category.models_3d'),
        'images_textures': tr('asset_filter.category.images_textures'),
        'audio_video': tr('asset_filter.category.audio_video'),
        'animations': tr('asset_filter.category.animations'),
        'avatar_parts': tr('asset_filter.category.avatar_parts'),
        'clothing': tr('asset_filter.category.clothing'),
        'accessories': tr('asset_filter.category.accessories'),
        'scripts_data': tr('asset_filter.category.scripts_data'),
    }[category]


def asset_type_display_name(type_id: TypeFilter) -> str:
    if type_id == 'R6Animation':
        return tr('asset_filter.type.r6_animation')
    if type_id == 'R15Animation':
        return tr('asset_filter.type.r15_animation')
    if type_id == 'NonPlayerAnimation':
        return tr('asset_filter.type.non_player_animation')
    if type_id == _JSON:
        return tr('asset_filter.type.json')
    labels: dict[TypeFilter, str] = {
        AssetType.Image: tr('asset_filter.type.1'),
        AssetType.TShirt: tr('asset_filter.type.2'),
        AssetType.Audio: tr('asset_filter.type.3'),
        AssetType.Mesh: tr('asset_filter.type.4'),
        AssetType.Lua: tr('asset_filter.type.5'),
        AssetType.HTML: tr('asset_filter.type.6'),
        AssetType.Text: tr('asset_filter.type.7'),
        AssetType.Hat: tr('asset_filter.type.8'),
        AssetType.Place: tr('asset_filter.type.9'),
        AssetType.Model: tr('asset_filter.type.10'),
        AssetType.Shirt: tr('asset_filter.type.11'),
        AssetType.Pants: tr('asset_filter.type.12'),
        AssetType.Decal: tr('asset_filter.type.13'),
        AssetType.Avatar: tr('asset_filter.type.16'),
        AssetType.Head: tr('asset_filter.type.17'),
        AssetType.Face: tr('asset_filter.type.18'),
        AssetType.Gear: tr('asset_filter.type.19'),
        AssetType.Badge: tr('asset_filter.type.21'),
        AssetType.GroupEmblem: tr('asset_filter.type.22'),
        AssetType.Animation: tr('asset_filter.type.24'),
        AssetType.Arms: tr('asset_filter.type.25'),
        AssetType.Legs: tr('asset_filter.type.26'),
        AssetType.Torso: tr('asset_filter.type.27'),
        AssetType.RightArm: tr('asset_filter.type.28'),
        AssetType.LeftArm: tr('asset_filter.type.29'),
        AssetType.LeftLeg: tr('asset_filter.type.30'),
        AssetType.RightLeg: tr('asset_filter.type.31'),
        AssetType.Package: tr('asset_filter.type.32'),
        AssetType.YouTubeVideo: tr('asset_filter.type.33'),
        AssetType.GamePass: tr('asset_filter.type.34'),
        AssetType.App: tr('asset_filter.type.35'),
        AssetType.Code: tr('asset_filter.type.37'),
        AssetType.Plugin: tr('asset_filter.type.38'),
        AssetType.SolidModel: tr('asset_filter.type.39'),
        AssetType.MeshPart: tr('asset_filter.type.40'),
        AssetType.HairAccessory: tr('asset_filter.type.41'),
        AssetType.FaceAccessory: tr('asset_filter.type.42'),
        AssetType.NeckAccessory: tr('asset_filter.type.43'),
        AssetType.ShoulderAccessory: tr('asset_filter.type.44'),
        AssetType.FrontAccessory: tr('asset_filter.type.45'),
        AssetType.BackAccessory: tr('asset_filter.type.46'),
        AssetType.WaistAccessory: tr('asset_filter.type.47'),
        AssetType.ClimbAnimation: tr('asset_filter.type.48'),
        AssetType.DeathAnimation: tr('asset_filter.type.49'),
        AssetType.FallAnimation: tr('asset_filter.type.50'),
        AssetType.IdleAnimation: tr('asset_filter.type.51'),
        AssetType.JumpAnimation: tr('asset_filter.type.52'),
        AssetType.RunAnimation: tr('asset_filter.type.53'),
        AssetType.SwimAnimation: tr('asset_filter.type.54'),
        AssetType.WalkAnimation: tr('asset_filter.type.55'),
        AssetType.PoseAnimation: tr('asset_filter.type.56'),
        AssetType.EarAccessory: tr('asset_filter.type.57'),
        AssetType.EyeAccessory: tr('asset_filter.type.58'),
        AssetType.LocalizationTableManifest: tr('asset_filter.type.59'),
        AssetType.EmoteAnimation: tr('asset_filter.type.61'),
        AssetType.Video: tr('asset_filter.type.62'),
        AssetType.TexturePack: tr('asset_filter.type.63'),
        AssetType.TShirtAccessory: tr('asset_filter.type.64'),
        AssetType.ShirtAccessory: tr('asset_filter.type.65'),
        AssetType.PantsAccessory: tr('asset_filter.type.66'),
        AssetType.JacketAccessory: tr('asset_filter.type.67'),
        AssetType.SweaterAccessory: tr('asset_filter.type.68'),
        AssetType.ShortsAccessory: tr('asset_filter.type.69'),
        AssetType.LeftShoeAccessory: tr('asset_filter.type.70'),
        AssetType.RightShoeAccessory: tr('asset_filter.type.71'),
        AssetType.DressSkirtAccessory: tr('asset_filter.type.72'),
        AssetType.FontFamily: tr('asset_filter.type.73'),
        AssetType.FontFace: tr('asset_filter.type.74'),
        AssetType.MeshHiddenSurfaceRemoval: tr('asset_filter.type.75'),
        AssetType.EyebrowAccessory: tr('asset_filter.type.76'),
        AssetType.EyelashAccessory: tr('asset_filter.type.77'),
        AssetType.MoodAnimation: tr('asset_filter.type.78'),
        AssetType.DynamicHead: tr('asset_filter.type.79'),
        AssetType.CodeSnippet: tr('asset_filter.type.80'),
    }
    return labels.get(type_id, str(type_id))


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
            key: list(type_ids) for key, type_ids in _CATEGORY_TYPES.items()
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

            cat_cb = QCheckBox(_category_label(cat_name))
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
