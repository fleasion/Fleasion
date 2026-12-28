"""A scene viewport above a bar of its camera and display controls."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QHBoxLayout, QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidget

from fleasion.localization import tr

from .viewport import SceneViewport

if TYPE_CHECKING:
    from .settings import SceneSettings


class SceneView(QWidget):
    """A `SceneViewport` with reset, options and help buttons around a space for a scene's own controls.

    The grid and wireframe options are remembered in the settings, when given.
    """

    def __init__(
        self, parent: QWidget | None = None, *, settings: SceneSettings | None = None
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self.viewport = SceneViewport()
        if settings is not None:
            self.viewport.show_grid = settings.obj_show_grid
            self.viewport.show_wireframe = settings.obj_show_wireframe

        # Options for any scene; a scene's own go after a separator
        self.options_menu = QMenu(self)
        auto_rotate = self.options_menu.addAction(tr('ui.cache.scene.auto_rotate'))
        auto_rotate.setCheckable(True)
        auto_rotate.toggled.connect(self.viewport.set_auto_rotate)
        self.viewport.flight_started.connect(partial(auto_rotate.setChecked, False))  # ruff: ignore[boolean-positional-value-in-call] - Qt API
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
        message.deleteLater()

    def _set_grid(self, enabled: bool) -> None:
        self.viewport.set_grid(enabled)
        if self._settings is not None:
            self._settings.obj_show_grid = enabled

    def _set_wireframe(self, enabled: bool) -> None:
        self.viewport.set_wireframe(enabled)
        if self._settings is not None:
            self._settings.obj_show_wireframe = enabled
