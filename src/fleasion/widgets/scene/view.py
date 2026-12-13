"""A scene viewport above a bar of its camera and display controls."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QHBoxLayout, QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidget

from fleasion.config.values import bool_value
from fleasion.localization import tr

from .viewport import SceneViewport

if TYPE_CHECKING:
    from fleasion.config.types import SettingsSource

# The settings that remember the display options between previews
_GRID_SETTING = 'obj_show_grid'
_WIREFRAME_SETTING = 'obj_show_wireframe'


class SceneView(QWidget):
    """A `SceneViewport` with reset, options and help buttons around a space for a scene's own controls.

    The grid and wireframe options are remembered in the settings, when given.
    """

    def __init__(
        self, parent: QWidget | None = None, *, settings: SettingsSource | None = None
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self.viewport = SceneViewport()
        if settings is not None:
            values = settings.settings
            self.viewport.show_grid = bool_value(values.get(_GRID_SETTING), default=True)
            self.viewport.show_wireframe = bool_value(values.get(_WIREFRAME_SETTING))

        # Options for any scene; a scene's own go after a separator
        self.options_menu = QMenu(self)
        auto_rotate = self.options_menu.addAction(tr('ui.cache.scene.auto_rotate'))
        auto_rotate.setCheckable(True)
        auto_rotate.toggled.connect(self.viewport.set_auto_rotate)
        wireframe = self.options_menu.addAction(tr('ui.cache.scene.wireframe'))
        wireframe.setCheckable(True)
        wireframe.setChecked(self.viewport.show_wireframe)
        wireframe.toggled.connect(self._set_wireframe)
        grid = self.options_menu.addAction(tr('ui.cache.scene.grid'))
        grid.setCheckable(True)
        grid.setChecked(self.viewport.show_grid)
        grid.toggled.connect(self._set_grid)

        reset_button = QPushButton(tr('ui.cache.scene.reset_view'))
        reset_button.clicked.connect(self.viewport.reset_view)
        options_button = QPushButton(tr('ui.cache.scene.options'))
        options_button.setMenu(self.options_menu)
        help_button = QPushButton(tr('ui.cache.scene.text'))
        help_button.setMaximumWidth(30)
        help_button.setToolTip(tr('ui.cache.scene.view_camera_controls'))
        help_button.clicked.connect(self.show_help)

        # The scene's controls sit between the camera buttons and help
        self.controls = QHBoxLayout()
        self.controls.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(reset_button)
        bar.addWidget(options_button)
        bar.addLayout(self.controls, stretch=1)
        bar.addWidget(help_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.viewport, stretch=1)
        layout.addLayout(bar)

    def show_help(self) -> None:
        """Explain the camera controls."""
        message = QMessageBox(self)
        message.setWindowTitle(tr('ui.cache.scene.camera_controls'))
        message.setText(tr('ui.cache.scene.h3_orbit_mode_default_h3_ul_li'))
        message.exec()

    def _set_grid(self, enabled: bool) -> None:
        self.viewport.set_grid(enabled)
        self._remember(_GRID_SETTING, enabled)

    def _set_wireframe(self, enabled: bool) -> None:
        self.viewport.set_wireframe(enabled)
        self._remember(_WIREFRAME_SETTING, enabled)

    def _remember(self, setting: str, enabled: bool) -> None:
        if self._settings is not None:
            self._settings.settings[setting] = enabled
            self._settings.save()
