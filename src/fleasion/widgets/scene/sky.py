"""A skybox from inside or outside, laid out the way Roblox lays out its six faces."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QPoint, Qt, Signal

from .gl import GL
from .gl_format import legacy_gl_format, set_perspective
from .offscreen_gl import OffscreenOpenGLWidget

if TYPE_CHECKING:
    from libfleasion.texture import RgbaImage
    from PySide6.QtGui import QMouseEvent, QWheelEvent
    from PySide6.QtWidgets import QWidget

    from .camera import Vector


class SkyFace(StrEnum):
    """A face of a skybox, by the suffix Roblox gives its file."""

    FRONT = 'ft'
    BACK = 'bk'
    LEFT = 'lf'
    RIGHT = 'rt'
    UP = 'up'
    DOWN = 'dn'


# Turning right goes from the right face to the front, left and back: the left face is on the
# right of the front one. The top and bottom are turned a quarter from the front as well.
# This is the only layout in which the edges of Roblox's own sky meet
_FACE_AXES: Final[dict[SkyFace, tuple[Vector, Vector, Vector]]] = {
    SkyFace.FRONT: ((0, 0, -1), (1, 0, 0), (0, 1, 0)),
    SkyFace.LEFT: ((1, 0, 0), (0, 0, 1), (0, 1, 0)),
    SkyFace.BACK: ((0, 0, 1), (-1, 0, 0), (0, 1, 0)),
    SkyFace.RIGHT: ((-1, 0, 0), (0, 0, -1), (0, 1, 0)),
    SkyFace.UP: ((0, 1, 0), (0, 0, -1), (1, 0, 0)),
    SkyFace.DOWN: ((0, -1, 0), (0, 0, -1), (-1, 0, 0)),
}
"""Where each face is, and which ways the right and top of its image point, seen from inside."""


@dataclass(frozen=True, slots=True)
class _Mode:
    """How the camera looks at the skybox."""

    field_of_view: float
    """The vertical field of view without zoom, in degrees."""

    distance: float
    """How far the camera is from the middle, where a face is 1 away."""

    drag_degrees: float
    """Degrees the view turns per pixel of mouse drag, without zoom."""

    tilt: tuple[float, float]
    """Degrees to turn away from a face's middle when it is chosen, around and up."""


_INSIDE: Final = _Mode(field_of_view=70.0, distance=0.0, drag_degrees=0.3, tilt=(0.0, 0.0))
"""The view in Roblox, with its camera's field of view."""

# The near side of the cube follows the mouse, which turns the view the other way
_OUTSIDE: Final = _Mode(field_of_view=35.0, distance=6.0, drag_degrees=-0.5, tilt=(30.0, 20.0))
"""The whole cube, tilted so that it shows more than one face."""

_ZOOM_RANGE = (0.3, 1.4)
"""The narrowest and widest the field of view can become, as multiples of its normal size."""

_ZOOM_PER_NOTCH = 0.9

_FACE_ANGLES: Final[dict[SkyFace, tuple[float, float]]] = {
    SkyFace.FRONT: (0.0, 0.0),
    SkyFace.LEFT: (90.0, 0.0),
    SkyFace.BACK: (180.0, 0.0),
    SkyFace.RIGHT: (270.0, 0.0),
    SkyFace.UP: (0.0, -90.0),
    SkyFace.DOWN: (0.0, 90.0),
}
"""The yaw and pitch that look straight at each face."""


def face_point(face: SkyFace, u: float, v: float) -> Vector:
    """Return where a point of a face's image is on the cube.

    Parameters
    ----------
    face
        The face the image belongs to.
    u
        How far the point is from the left of the image, from 0 to 1.
    v
        How far the point is from the top of the image, from 0 to 1.
    """
    normal, right, up = _FACE_AXES[face]
    across, rise = 2.0 * u - 1.0, 1.0 - 2.0 * v
    x, y, z = (n + across * r + rise * t for n, r, t in zip(normal, right, up, strict=True))
    return x, y, z


def face_toward(yaw: float, pitch: float) -> SkyFace:
    """Return the face in the middle of the view at these angles, in degrees."""
    yaw, pitch = math.radians(yaw), math.radians(pitch)
    direction = (
        math.cos(pitch) * math.sin(yaw),
        -math.sin(pitch),
        -math.cos(pitch) * math.cos(yaw),
    )
    return max(SkyFace, key=lambda face: math.sumprod(_FACE_AXES[face][0], direction))


class SkyViewport(OffscreenOpenGLWidget):
    """Shows a skybox from its middle or from outside, turned by dragging and zoomed by scrolling.

    Outside, every image reads the same way as inside and meets the same neighbors, so a sky
    without seams has none in either view.

    It draws only when the view or a face changes, so it costs nothing while it is left alone.
    """

    face_changed = Signal()
    """Emitted when another face comes to the middle of the view."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setFormat(legacy_gl_format())
        # Glass rounds the frame's corners like its tables'
        self.setProperty('glassRoundCorners', True)  # ruff: ignore[boolean-positional-value-in-call] - Qt API
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self.yaw = 0.0
        self.pitch = 0.0
        self.zoom = 1.0
        self._mode = _INSIDE
        self._last_mouse: QPoint | None = None
        self._textures: dict[SkyFace, int] = {}
        # Images wait here for the next frame, as only then is there a context to upload them to
        self._new_images: dict[SkyFace, RgbaImage | None] = {}

    @property
    def face(self) -> SkyFace:
        """The face in the middle of the view."""
        return face_toward(self.yaw, self.pitch)

    def set_face(self, face: SkyFace, image: RgbaImage | None) -> None:
        """Show an image on a face, or nothing."""
        self._new_images[face] = image
        self.update()

    @property
    def outside(self) -> bool:
        """Whether the skybox is seen from outside."""
        return self._mode is _OUTSIDE

    def set_outside(self, outside: bool) -> None:
        """Look at the skybox from outside, or from its middle, keeping the face in view."""
        face = self.face
        self._mode = _OUTSIDE if outside else _INSIDE
        self.zoom = 1.0
        self.look_at(face)

    def look_at(self, face: SkyFace) -> None:
        """Turn to a face."""
        yaw, pitch = _FACE_ANGLES[face]
        around, up = self._mode.tilt
        # The top and bottom tilt back toward the horizon instead
        self._look(yaw + around, pitch - math.copysign(up, pitch or 1.0))

    def reset_view(self) -> None:
        """Look at the front face again, without zoom."""
        self.zoom = 1.0
        self.look_at(SkyFace.FRONT)

    def _look(self, yaw: float, pitch: float) -> None:
        before = self.face
        self.yaw = yaw % 360.0
        self.pitch = max(-90.0, min(90.0, pitch))
        self.update()
        if self.face is not before:
            self.face_changed.emit()

    # OpenGL

    @override
    def initializeGL(self) -> None:
        GL.glClearColor(0.12, 0.12, 0.15, 1.0)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_TEXTURE_2D)
        # Hides the far side of the cube from outside. An image that reads the right way around
        # has its corners in clockwise order
        GL.glEnable(GL.GL_CULL_FACE)
        GL.glFrontFace(GL.GL_CW)
        # Roblox draws its sky unlit, in the colors of the images
        GL.glTexEnvi(GL.GL_TEXTURE_ENV, GL.GL_TEXTURE_ENV_MODE, GL.GL_REPLACE)

    @override
    def resizeGL(self, width: int, height: int) -> None:
        GL.glViewport(0, 0, width, height)

    @override
    def paintGL(self) -> None:
        while self._new_images:
            self._upload(*self._new_images.popitem())

        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        field_of_view = self._mode.field_of_view * self.zoom
        set_perspective(field_of_view, self.width() / max(1, self.height()), 0.1, 10.0)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()
        if self.outside:
            # Mirrored front to back, which puts the face in view nearest to the camera and
            # undoes the mirroring its image would have from behind
            GL.glTranslatef(0.0, 0.0, -self._mode.distance)
            GL.glRotatef(-self.pitch, 1.0, 0.0, 0.0)
            GL.glRotatef(-self.yaw, 0.0, 1.0, 0.0)
            GL.glScalef(1.0, 1.0, -1.0)
        else:
            GL.glRotatef(self.pitch, 1.0, 0.0, 0.0)
            GL.glRotatef(self.yaw, 0.0, 1.0, 0.0)

        for face, name in self._textures.items():
            GL.glBindTexture(GL.GL_TEXTURE_2D, name)
            GL.glBegin(GL.GL_QUADS)
            for u, v in ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)):
                GL.glTexCoord2f(u, v)
                GL.glVertex3f(*face_point(face, u, v))
            GL.glEnd()

    def _upload(self, face: SkyFace, image: RgbaImage | None) -> None:
        """Make a face's texture from its image, in the place of any older one."""
        name = self._textures.pop(face, None)
        if name is not None:
            GL.glDeleteTextures([name])
        if image is None:
            return

        name = int(GL.glGenTextures(1))
        GL.glBindTexture(GL.GL_TEXTURE_2D, name)
        for parameter, value in (
            (GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR),
            (GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR),
            # Repeating would bleed the opposite side of the image into each edge
            (GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE),
            (GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE),
            (GL.GL_GENERATE_MIPMAP, GL.GL_TRUE),
        ):
            GL.glTexParameteri(GL.GL_TEXTURE_2D, parameter, value)

        # Kept without alpha, as there is nothing behind the sky to show through
        GL.glTexImage2D(
            GL.GL_TEXTURE_2D,
            0,
            GL.GL_RGB8,
            image.width,
            image.height,
            0,
            GL.GL_RGBA,
            GL.GL_UNSIGNED_BYTE,
            image.pixels,
        )
        self._textures[face] = name

    # Input

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._last_mouse = event.position().toPoint()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.buttons() == Qt.MouseButton.NoButton:
            self._last_mouse = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._last_mouse is None:
            return
        position = event.position().toPoint()
        moved = position - self._last_mouse
        self._last_mouse = position

        # Turn less while zoomed in, so the sky keeps its speed on the screen
        degrees = self._mode.drag_degrees * self.zoom
        self._look(self.yaw + moved.x() * degrees, self.pitch + moved.y() * degrees)

    @override
    def wheelEvent(self, event: QWheelEvent) -> None:
        low, high = _ZOOM_RANGE
        zoom = self.zoom * _ZOOM_PER_NOTCH ** (event.angleDelta().y() / 120.0)
        self.zoom = max(low, min(high, zoom))
        self.update()
        event.accept()
