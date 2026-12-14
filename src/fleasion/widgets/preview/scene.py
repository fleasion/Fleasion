"""The 3D preview: meshes, solid models and animations in one reused scene viewport."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from libfleasion.animation import Rig
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QLabel, QPushButton, QSlider, QVBoxLayout, QWidget, QWidgetAction

from fleasion.localization import tr
from fleasion.widgets.scene.camera import Framing
from fleasion.widgets.scene.view import SceneView
from fleasion.widgets.scene.viewport import Draw, SceneMesh
from fleasion.widgets.text import style_text

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from fleasion.config.types import SettingsSource
    from libfleasion import animation, mesh

MESH_FRAMING: Final = Framing()
"""A mesh is scaled to a unit size, so the default framing suits every one."""

RIG_FRAMING: Final = Framing(
    target=(0.0, 2.0, 0.0),
    distance=20.0,
    yaw=205.0,
    fov=30.0,
    far=500.0,
    fly_speed=0.1,
    grid_size=10.0,
    grid_step=0.5,
    floor=0.0,
)
"""A rig stands on the floor in studs, facing the camera."""

_PART_COLOR = (0.82, 0.82, 0.84)
"""The color of a rig's visible parts."""

_HIDDEN_PART_COLOR = (1.0, 0.2, 0.2, 0.5)
"""The see-through red marking a part Roblox doesn't draw, such as the HumanoidRootPart."""

_MATRIX_BYTES = 16 * 4
"""The size of one part's transform in `animation.Playback.transforms`."""

_DIGITS = re.compile(r'\d')
"""Any digit, to find the widest a time can be by making each an eight."""

_SLIDER_STEPS = 1000
"""The positions of the time slider, from the start of an animation to its end."""

_rig_meshes: dict[tuple[Rig, str], SceneMesh] = {}
"""The mesh of each rig part seen so far, kept so every animation of a rig reuses its display lists."""


class MeshScene:
    """One mesh, framed to fit the view."""

    def __init__(self, geometry: mesh.Geometry) -> None:
        self._mesh = SceneMesh(geometry.normalized())

    @property
    def framing(self) -> Framing:
        return MESH_FRAMING

    @property
    def meshes(self) -> Sequence[SceneMesh]:
        return (self._mesh,)

    def draws(self) -> Iterator[Draw]:
        yield Draw(self._mesh)


def _part_mesh(rig: Rig, part: animation.RigPart) -> SceneMesh:
    """A rig part's mesh, the same one for every animation of a player rig."""
    if rig is Rig.UNKNOWN:
        return SceneMesh(part.geometry, vertex_colors=False)
    key = (rig, part.name)
    scene_mesh = _rig_meshes.get(key)
    if scene_mesh is None:
        scene_mesh = SceneMesh(part.geometry, vertex_colors=False, keep=True)
        _rig_meshes[key] = scene_mesh
    return scene_mesh


class RigScene:
    """An animation's rig, posed at the playback's current time."""

    def __init__(self, playback: animation.Playback) -> None:
        self.playback = playback
        self.time = 0.0
        parts = playback.parts
        self._meshes = tuple(_part_mesh(playback.rig, part) for part in parts)
        self._colors = tuple(
            _HIDDEN_PART_COLOR
            if part.transparency >= 1.0
            else (*_PART_COLOR, 1.0 - part.transparency)
            for part in parts
        )

    @property
    def framing(self) -> Framing:
        return RIG_FRAMING

    @property
    def meshes(self) -> Sequence[SceneMesh]:
        return self._meshes

    def draws(self) -> Iterator[Draw]:
        transforms = self.playback.transforms(self.time)
        for index, (scene_mesh, color) in enumerate(zip(self._meshes, self._colors, strict=True)):
            matrix = transforms[index * _MATRIX_BYTES : (index + 1) * _MATRIX_BYTES]
            yield Draw(scene_mesh, matrix, color)


class ScenePreview(SceneView):
    """The scene viewport with a mesh's counts or an animation's playback controls."""

    def __init__(
        self, parent: QWidget | None = None, *, settings: SettingsSource | None = None
    ) -> None:
        super().__init__(parent, settings=settings)
        self._rig: RigScene | None = None
        self._playing = False
        self._timescale = 1.0
        self._scrubbing = False

        # A mesh shows its counts
        self.stats_label = QLabel('')
        self.controls.addStretch(1)
        self.controls.addWidget(self.stats_label)

        # An animation shows play, a time slider and its time
        self.play_button = QPushButton(tr('ui.cache.scene.play'))
        self.play_button.setFixedWidth(80)
        self.play_button.clicked.connect(self.toggle_playing)
        self.time_slider = QSlider(Qt.Orientation.Horizontal)
        self.time_slider.setRange(0, _SLIDER_STEPS)
        self.time_slider.sliderPressed.connect(self._start_scrubbing)
        self.time_slider.sliderReleased.connect(self._stop_scrubbing)
        self.time_slider.valueChanged.connect(self._on_slider_moved)
        self.time_label = QLabel(tr('ui.cache.scene.0_00s_0_00s'))
        self.controls.insertWidget(0, self.play_button)
        self.controls.insertWidget(1, self.time_slider, stretch=1)
        self.controls.insertWidget(2, self.time_label)

        # The timescale is an option of animations only
        self._timescale_separator = self.options_menu.addSeparator()
        timescale = QWidget()
        timescale_layout = QVBoxLayout(timescale)
        timescale_layout.setContentsMargins(10, 2, 10, 2)
        timescale_layout.setSpacing(0)
        self.timescale_label = QLabel(tr('ui.cache.scene.timescale_1_0x'))
        style_text(self.timescale_label, bold=False)
        timescale_slider = QSlider(Qt.Orientation.Horizontal)
        timescale_slider.setRange(1, 80)
        timescale_slider.setValue(10)
        timescale_slider.setFixedWidth(120)
        timescale_slider.valueChanged.connect(self._on_timescale_changed)
        timescale_layout.addWidget(self.timescale_label)
        timescale_layout.addWidget(timescale_slider)
        self._timescale_action = QWidgetAction(self)
        self._timescale_action.setDefaultWidget(timescale)
        self.options_menu.addAction(self._timescale_action)

        self.viewport.ticked.connect(self._advance)
        self._show_animation_controls(visible=False)

    def show_geometry(self, geometry: mesh.Geometry) -> None:
        """Show a mesh, in place of whatever the scene showed."""
        self._rig = None
        self._playing = False
        self._show_animation_controls(visible=False)
        self.stats_label.setText(
            tr(
                'ui.cache.scene.value_verts_value_faces',
                value0=geometry.vertex_count,
                value1=geometry.triangle_count,
            )
        )
        self.viewport.set_scene(MeshScene(geometry))

    def show_playback(self, playback: animation.Playback) -> None:
        """Play an animation on its rig, in place of whatever the scene showed."""
        self._rig = RigScene(playback)
        self.stats_label.setText('')
        self._show_animation_controls(visible=True)
        self._fit_time_label(playback.duration)
        self._set_time(0.0)
        self.viewport.set_scene(self._rig)
        self.set_playing(playing=True)

    def clear(self) -> None:
        """Stop playback and empty the scene."""
        self._rig = None
        self.set_playing(playing=False)
        self.stats_label.setText('')
        self.viewport.set_scene(None)

    def stop(self) -> None:
        """Pause the animation, if one plays."""
        self.set_playing(playing=False)

    def toggle_playing(self) -> None:
        """Play the animation if it is paused, or pause it."""
        self.set_playing(playing=not self._playing)

    def set_playing(self, *, playing: bool) -> None:
        """Play or pause the animation."""
        self._playing = playing and self._rig is not None
        self.play_button.setText(
            tr('ui.cache.scene.pause') if self._playing else tr('ui.cache.scene.play')
        )

    def _fit_time_label(self, duration: float) -> None:
        """Fix the time label's size to the widest time it will show.

        A label whose size can change asks its parents to lay out again each
        time its text changes, which during playback repaints the whole tab.
        """
        widest = _DIGITS.sub(
            '8', tr('ui.cache.scene.value_s_value_s', value0=duration, value1=duration)
        )
        hint = self.time_label.sizeHint()
        width = self.time_label.fontMetrics().horizontalAdvance(widest)
        self.time_label.setFixedSize(width + hint.width() - self._text_width(), hint.height())

    def _text_width(self) -> int:
        """The width of the time label's current text, without its margins."""
        return self.time_label.fontMetrics().horizontalAdvance(self.time_label.text())

    def _show_animation_controls(self, *, visible: bool) -> None:
        for widget in (self.play_button, self.time_slider, self.time_label):
            widget.setVisible(visible)
        self.stats_label.setVisible(not visible)
        self._timescale_separator.setVisible(visible)
        self._timescale_action.setVisible(visible)

    def _advance(self, dt: float) -> None:
        """Move the animation on by a tick, looping at its end."""
        rig = self._rig
        if rig is None or not self._playing or self._scrubbing:
            return
        time = rig.time + dt * self._timescale
        self._set_time(0.0 if time >= rig.playback.duration else time)

    def _set_time(self, time: float) -> None:
        """Pose the rig at a time, and show it on the slider and label."""
        rig = self._rig
        if rig is None:
            return
        duration = rig.playback.duration
        rig.time = max(0.0, min(time, duration))
        with QSignalBlocker(self.time_slider):
            self.time_slider.setValue(
                round(rig.time / duration * _SLIDER_STEPS) if duration > 0 else 0
            )
        self.time_label.setText(
            tr('ui.cache.scene.value_s_value_s', value0=rig.time, value1=duration)
        )
        self.viewport.update()

    def _start_scrubbing(self) -> None:
        self._scrubbing = True

    def _stop_scrubbing(self) -> None:
        self._scrubbing = False

    def _on_slider_moved(self, value: int) -> None:
        if self._rig is not None:
            self._set_time(value / _SLIDER_STEPS * self._rig.playback.duration)

    def _on_timescale_changed(self, value: int) -> None:
        self._timescale = value / 10.0
        self.timescale_label.setText(tr('ui.cache.scene.timescale_value_x', value0=self._timescale))
