"""A 3D viewport that draws a scene of triangle meshes, each placed by a matrix.

The viewport owns everything a scene has in common: the camera and its mouse
and keyboard controls, lights, background, floor grid, axis indicator and
display lists. A scene only says where to put which meshes, so one viewport
shows a mesh, then an animation, without being rebuilt.
"""

from __future__ import annotations

import time
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, override

import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QFocusEvent,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QShowEvent,
    QWheelEvent,
)

from fleasion.utils.logging import log_buffer

from .camera import Camera, CameraMode, Framing
from .gl import GL, OpenGLError
from .gl_format import legacy_gl_format, multisampled_readback_skip_reason, set_perspective
from .movement_keys import VERTICAL_MOVEMENT_KEYS, WASD_MOVEMENT_KEYS, movement_key_from_event
from .offscreen_gl import OffscreenOpenGLWidget

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from PySide6.QtWidgets import QWidget

    from libfleasion import mesh

    from .movement_keys import MovementKey

type Color = tuple[float, float, float, float]

# Ticks longer than this are a stall: the camera moves one frame, and playback this long
_MAX_TICK_SECONDS = 0.1
_STALLED_TICK_SECONDS = 0.016

_AXIS_INDICATOR_RECT = (10, 10, 80, 80)
"""Where the axis indicator goes, from the bottom left: its x, y, width and height."""

# Modifiers that turn the down key into a shortcut instead of a descent
_SHORTCUT_MODIFIERS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)


@dataclass(frozen=True, slots=True, eq=False)
class SceneMesh:
    """Triangles the viewport compiles once and draws whenever a scene asks.

    Meshes are compared by identity: a scene that hands the viewport the same
    mesh again reuses its display list.
    """

    geometry: mesh.Geometry
    """The triangles, in the mesh's own space."""

    vertex_colors: bool = True
    """Whether to color the triangles with the geometry's colors rather than a draw's color."""

    keep: bool = False
    """Whether to keep the display list after the viewport moves on to another scene."""


@dataclass(frozen=True, slots=True)
class Draw:
    """One mesh drawn once in a frame."""

    mesh: SceneMesh
    """The mesh to draw."""

    matrix: bytes | None = None
    """Sixteen native-endian ``float32`` values placing the mesh, in OpenGL's column-major order, or None to leave it in place."""

    color: Color | None = None
    """The RGBA color to draw a mesh without vertex colors in; below full alpha, it is drawn see-through."""


class Scene(Protocol):
    """What a viewport shows: the meshes it needs, and where to draw them each frame."""

    @property
    def framing(self) -> Framing:
        """Where the camera starts, and the floor and projection that suit the scene."""
        ...

    @property
    def meshes(self) -> Sequence[SceneMesh]:
        """Every mesh the scene draws."""
        ...

    def draws(self) -> Iterable[Draw]:
        """The meshes to draw in the current frame, and where."""
        ...


def _gl_error_text(error: int) -> str:
    return 'GL_NO_ERROR' if error == GL.GL_NO_ERROR else f'0x{int(error):04X}'


def _refresh_interval_ms(widget: QWidget) -> int:
    """A tick interval matching the refresh rate of the widget's screen, or 60 Hz."""
    try:
        screen = widget.screen() or QGuiApplication.primaryScreen()
        refresh = float(screen.refreshRate())
    except RuntimeError, TypeError, ValueError:
        refresh = 60.0
    if refresh <= 0:
        refresh = 60.0
    return max(1, round(1000.0 / refresh))


class SceneViewport(OffscreenOpenGLWidget):
    """An offscreen OpenGL viewport showing a scene, with orbit and fly camera controls."""

    ticked = Signal(float)
    """Emitted on every tick while the viewport is shown, with the seconds since the last."""

    flight_started = Signal()
    """Emitted when the camera leaves its orbit, which also ends auto-rotation."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFormat(legacy_gl_format())
        # Glass rounds the frame's corners like its tables'
        self.setProperty('glassRoundCorners', True)  # ruff: ignore[boolean-positional-value-in-call] - Qt API
        self.camera = Camera()
        self.show_grid = True
        self.show_wireframe = False

        self._scene: Scene | None = None
        self._display_lists: dict[SceneMesh, int] = {}
        self._stale_lists: list[int] = []
        self._grid_lists: dict[Framing, int] = {}
        self._keys_pressed: set[MovementKey] = set()
        self._last_mouse: QPoint | None = None

        # One tick drives camera motion and any animation, only while shown
        self._last_tick = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

        # First-frame diagnostics, logged once each
        self._logged: set[str] = set()
        self.frame_presented.connect(self._on_frame_presented)

    # Scene

    @property
    def scene(self) -> Scene | None:
        """The scene on show, or None for an empty floor."""
        return self._scene

    def set_scene(self, scene: Scene | None) -> None:
        """Show another scene in place of the current one, keeping the viewport and camera angles."""
        self._scene = scene
        if scene is not None:
            self.camera.frame(scene.framing)
        needed: set[SceneMesh] = set(scene.meshes) if scene is not None else set()
        for scene_mesh in list(self._display_lists):
            if scene_mesh not in needed and not scene_mesh.keep:
                self._stale_lists.append(self._display_lists.pop(scene_mesh))
        self.update()

    def reset_view(self) -> None:
        """Orbit from the scene's starting place."""
        self.camera.reset()
        self.update()

    def set_auto_rotate(self, enabled: bool) -> None:
        """Turn slowly around the target, leaving flight first."""
        if enabled and self.camera.mode is CameraMode.FLY:
            self.camera.reset()
        self.camera.auto_rotate = enabled
        self.update()

    def set_grid(self, enabled: bool) -> None:
        """Show or hide the floor grid."""
        self.show_grid = enabled
        self.update()

    def set_wireframe(self, enabled: bool) -> None:
        """Draw the triangles' edges over them, or not."""
        self.show_wireframe = enabled
        self.update()

    def release_display_lists(self) -> None:
        """Delete every display list while the viewport's context is current."""
        lists = [*self._display_lists.values(), *self._stale_lists, *self._grid_lists.values()]
        self._display_lists.clear()
        self._stale_lists.clear()
        self._grid_lists.clear()
        if not lists or self.context() is None:
            return
        made_current = False
        try:
            made_current = self.makeCurrent()
            for display_list in lists:
                GL.glDeleteLists(display_list, 1)
        except (OpenGLError, RuntimeError) as exc:
            log_buffer.log('OpenGL', f'Could not delete display lists: {exc}')
        finally:
            if made_current:
                with suppress(OpenGLError, RuntimeError):
                    self.doneCurrent()

    # OpenGL

    @override
    def initializeGL(self) -> None:
        self._log_context()
        QTimer.singleShot(2000, self._log_presentation_watchdog)
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_COLOR_MATERIAL)
        GL.glEnable(GL.GL_NORMALIZE)
        GL.glColorMaterial(GL.GL_FRONT_AND_BACK, GL.GL_AMBIENT_AND_DIFFUSE)
        GL.glLightModeli(GL.GL_LIGHT_MODEL_TWO_SIDE, GL.GL_TRUE)

        # A warm key light, a cool fill light and a rim light behind
        lights = (
            (GL.GL_LIGHT0, [1.0, 1.0, 1.0, 0.0], [0.85, 0.8, 0.75, 1.0], [0.6, 0.6, 0.6, 1.0]),
            (GL.GL_LIGHT1, [-1.0, 0.5, -1.0, 0.0], [0.2, 0.25, 0.35, 1.0], [0.1, 0.1, 0.1, 1.0]),
            (GL.GL_LIGHT2, [0.0, 1.0, -2.0, 0.0], [0.4, 0.4, 0.5, 1.0], [0.5, 0.5, 0.5, 1.0]),
        )
        for light, position, diffuse, specular in lights:
            GL.glEnable(light)
            GL.glLightfv(light, GL.GL_POSITION, position)
            GL.glLightfv(light, GL.GL_DIFFUSE, diffuse)
            GL.glLightfv(light, GL.GL_SPECULAR, specular)
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_AMBIENT, [0.15, 0.15, 0.15, 1.0])

        # Some shine, so surfaces look less chalky
        GL.glMaterialfv(GL.GL_FRONT_AND_BACK, GL.GL_SPECULAR, [0.6, 0.6, 0.6, 1.0])
        GL.glMaterialf(GL.GL_FRONT_AND_BACK, GL.GL_SHININESS, 64.0)

        GL.glClearColor(0.12, 0.12, 0.15, 1.0)
        GL.glShadeModel(GL.GL_SMOOTH)
        log_buffer.log(
            'OpenGL',
            f'Scene viewer initializeGL complete; gl_error={_gl_error_text(GL.glGetError())}; '
            f'{self._surface_state()}',
        )

    @override
    def resizeGL(self, width: int, height: int) -> None:
        GL.glViewport(0, 0, width, height)
        self._log_once('resize', f'first resizeGL {width}x{height}')

    @override
    def paintGL(self) -> None:
        first_paint = 'paint_started' not in self._logged
        self._log_once('paint_started', 'first paintGL started')
        try:
            self._paint_scene()
            if first_paint:
                self._log_first_paint()
        except (OpenGLError, RuntimeError, TypeError, ValueError, KeyError, IndexError) as exc:
            self._log_once('paint_failed', f'paint failed: {type(exc).__name__}: {exc}')
            with suppress(OpenGLError, RuntimeError):
                GL.glClearColor(0.08, 0.08, 0.10, 1.0)
                GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)

    def _log_first_paint(self) -> None:
        """Log how the first frame rendered, and one of its pixels."""
        render_error = _gl_error_text(GL.glGetError())
        center_pixel = self._sample_center_pixel()
        readback_error = _gl_error_text(GL.glGetError())
        self._log_once(
            'paint_completed',
            f'first paintGL complete; render_gl_error={render_error}; '
            f'center_pixel={center_pixel}; readback_gl_error={readback_error}',
        )

    def _paint_scene(self) -> None:
        for display_list in self._stale_lists:
            GL.glDeleteLists(display_list, 1)
        self._stale_lists.clear()

        framing = self.camera.framing
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        set_perspective(framing.fov, self.width() / max(1, self.height()), 0.1, framing.far)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glColorMask(GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)

        # The frame is read back as premultiplied ARGB, so blending must leave
        # its alpha opaque, or see-through colors come out inverted
        GL.glColorMask(GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE, GL.GL_FALSE)
        GL.glLoadIdentity()
        self._draw_background()
        self._apply_camera()

        if self._scene is not None:
            # See-through meshes go last, over everything opaque
            draws = sorted(self._scene.draws(), key=lambda draw: _alpha(draw) < 1.0)

            # Faces sit a little behind their edges, so the edges never flicker
            if self.show_wireframe:
                GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
                GL.glPolygonOffset(1.0, 1.0)
            for draw in draws:
                self._draw(draw, wireframe=False)
            if self.show_wireframe:
                GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
                self._draw_wireframe(draws)

        if self.show_grid:
            self._draw_grid()
        self._draw_axis_indicator()

    def _apply_camera(self) -> None:
        camera = self.camera
        if camera.mode is CameraMode.ORBIT:
            GL.glTranslatef(0.0, 0.0, -camera.distance)
            GL.glRotatef(camera.pitch, 1.0, 0.0, 0.0)
            GL.glRotatef(camera.yaw, 0.0, 1.0, 0.0)
            tx, ty, tz = camera.framing.target
            GL.glTranslatef(-tx, -ty, -tz)
        else:
            GL.glRotatef(camera.pitch, 1.0, 0.0, 0.0)
            GL.glRotatef(camera.yaw, 0.0, 1.0, 0.0)
            x, y, z = camera.position
            GL.glTranslatef(-x, -y, -z)

    def _draw(self, draw: Draw, *, wireframe: bool) -> None:
        """Draw one mesh where the scene puts it."""
        GL.glPushMatrix()
        if draw.matrix is not None:
            GL.glMultMatrixf(np.frombuffer(draw.matrix, dtype=np.float32))
        translucent = _alpha(draw) < 1.0
        if draw.color is not None:
            GL.glColor4f(*draw.color)
        if translucent and not wireframe:
            GL.glEnable(GL.GL_BLEND)
            GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
            GL.glDepthMask(GL.GL_FALSE)
        GL.glCallList(self._display_list(draw.mesh))
        if translucent and not wireframe:
            GL.glDepthMask(GL.GL_TRUE)
            GL.glDisable(GL.GL_BLEND)
        GL.glPopMatrix()

    def _draw_wireframe(self, draws: Sequence[Draw]) -> None:
        """Draw every mesh's edges again over its faces, faintly."""
        GL.glPushAttrib(GL.GL_ENABLE_BIT | GL.GL_COLOR_BUFFER_BIT | GL.GL_LINE_BIT)
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_LINE)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendColor(1.0, 1.0, 1.0, 0.75)
        GL.glBlendFunc(GL.GL_CONSTANT_ALPHA, GL.GL_ONE_MINUS_CONSTANT_ALPHA)
        with suppress(OpenGLError):
            # Some drivers refuse lines thinner than a pixel
            GL.glLineWidth(0.5 * self.devicePixelRatioF())
        for draw in draws:
            self._draw(draw, wireframe=True)
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
        GL.glPopAttrib()

    def _display_list(self, scene_mesh: SceneMesh) -> int:
        """A mesh's display list, compiled on first use."""
        display_list = self._display_lists.get(scene_mesh)
        if display_list is not None:
            return display_list

        # Client arrays are read once, while the list compiles
        geometry = scene_mesh.geometry
        display_list = GL.glGenLists(1)
        GL.glNewList(display_list, GL.GL_COMPILE)
        GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
        GL.glEnableClientState(GL.GL_NORMAL_ARRAY)
        GL.glVertexPointer(3, GL.GL_FLOAT, 0, np.frombuffer(geometry.positions, dtype=np.float32))
        GL.glNormalPointer(GL.GL_FLOAT, 0, np.frombuffer(geometry.normals, dtype=np.float32))
        if scene_mesh.vertex_colors:
            GL.glEnableClientState(GL.GL_COLOR_ARRAY)
            GL.glColorPointer(3, GL.GL_FLOAT, 0, np.frombuffer(geometry.colors, dtype=np.float32))
        GL.glDrawArrays(GL.GL_TRIANGLES, 0, geometry.triangle_count * 3)
        if scene_mesh.vertex_colors:
            GL.glDisableClientState(GL.GL_COLOR_ARRAY)
        GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)
        GL.glEndList()
        self._display_lists[scene_mesh] = display_list
        return display_list

    def _draw_background(self) -> None:
        """Fill the view with a gradient, lighter toward the floor."""
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPushMatrix()
        GL.glLoadIdentity()
        GL.glOrtho(-1, 1, -1, 1, -1, 1)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glPushMatrix()
        GL.glLoadIdentity()
        GL.glPushAttrib(GL.GL_ENABLE_BIT | GL.GL_DEPTH_BUFFER_BIT)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glDepthMask(GL.GL_FALSE)

        GL.glBegin(GL.GL_QUADS)
        GL.glColor3f(0.12, 0.12, 0.15)
        GL.glVertex3f(-1.0, 1.0, 0.0)
        GL.glVertex3f(1.0, 1.0, 0.0)
        GL.glColor3f(0.25, 0.25, 0.30)
        GL.glVertex3f(1.0, -1.0, 0.0)
        GL.glVertex3f(-1.0, -1.0, 0.0)
        GL.glEnd()

        GL.glPopAttrib()
        GL.glPopMatrix()
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPopMatrix()
        GL.glMatrixMode(GL.GL_MODELVIEW)

    def _draw_grid(self) -> None:
        """Draw a faint floor grid, with the X and Z axes tinted, from its display list."""
        framing = self.camera.framing
        grid = self._grid_lists.get(framing)
        if grid is None:
            grid = GL.glGenLists(1)
            GL.glNewList(grid, GL.GL_COMPILE)
            self._compile_grid(framing)
            GL.glEndList()
            self._grid_lists[framing] = grid
        GL.glPushAttrib(GL.GL_ALL_ATTRIB_BITS)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glLineWidth(self.devicePixelRatioF())
        GL.glCallList(grid)
        GL.glPopAttrib()

    @staticmethod
    def _compile_grid(framing: Framing) -> None:
        """The grid's lines, for a display list."""
        size, step, floor = framing.grid_size, framing.grid_step, framing.floor
        GL.glBegin(GL.GL_LINES)
        for index in range(round(2 * size / step) + 1):
            value = -size + index * step
            on_axis = abs(value) < step / 10

            # A line along Z, which at x = 0 is the Z axis, blue like the indicator's
            if on_axis:
                GL.glColor4f(0.2, 0.4, 1.0, 0.15)
            else:
                GL.glColor4f(1.0, 1.0, 1.0, 0.08)
            GL.glVertex3f(value, floor, -size)
            GL.glVertex3f(value, floor, size)

            # A line along X, which at z = 0 is the red X axis
            if on_axis:
                GL.glColor4f(1.0, 0.2, 0.2, 0.15)
            GL.glVertex3f(-size, floor, value)
            GL.glVertex3f(size, floor, value)
        GL.glEnd()

    def _draw_axis_indicator(self) -> None:
        """Draw the X, Y and Z axes in the bottom left corner, turned with the camera."""
        GL.glPushAttrib(GL.GL_ALL_ATTRIB_BITS)
        GL.glPushMatrix()

        # The true framebuffer viewport, so high-DPI screens restore correctly
        viewport = GL.glGetIntegerv(GL.GL_VIEWPORT)
        ratio = self.devicePixelRatioF()
        GL.glViewport(*(round(value * ratio) for value in _AXIS_INDICATOR_RECT))
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPushMatrix()
        GL.glLoadIdentity()
        GL.glOrtho(-2, 2, -2, 2, -10, 10)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()
        GL.glRotatef(self.camera.pitch, 1.0, 0.0, 0.0)
        GL.glRotatef(self.camera.yaw, 0.0, 1.0, 0.0)

        GL.glDisable(GL.GL_LIGHTING)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glLineWidth(2.0 * ratio)
        GL.glBegin(GL.GL_LINES)
        for color, end in (
            ((1.0, 0.2, 0.2), (1.5, 0.0, 0.0)),
            ((0.2, 1.0, 0.2), (0.0, 1.5, 0.0)),
            ((0.2, 0.4, 1.0), (0.0, 0.0, 1.5)),
        ):
            GL.glColor3f(*color)
            GL.glVertex3f(0.0, 0.0, 0.0)
            GL.glVertex3f(*end)
        GL.glEnd()

        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPopMatrix()
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glPopMatrix()
        GL.glPopAttrib()
        GL.glViewport(viewport[0], viewport[1], viewport[2], viewport[3])

    # Input

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._last_mouse = event.pos()

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._last_mouse is None:
            return
        if event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.pos() - self._last_mouse
            self.camera.drag(delta.x(), delta.y())
            self.update()
        self._last_mouse = event.pos()

    @override
    def wheelEvent(self, event: QWheelEvent) -> None:
        self.camera.scroll(event.angleDelta().y() / 120.0)
        self.update()

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        # WASD starts flying; the vertical keys mean nothing while orbiting
        movement_key = movement_key_from_event(event)
        if self.camera.mode is CameraMode.ORBIT:
            if movement_key in WASD_MOVEMENT_KEYS:
                self.camera.fly()
                self.flight_started.emit()
            elif movement_key in VERTICAL_MOVEMENT_KEYS:
                return
        if movement_key is not None:
            self._keys_pressed.add(movement_key)
        super().keyPressEvent(event)

    @override
    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        movement_key = movement_key_from_event(event)
        if movement_key is not None:
            self._keys_pressed.discard(movement_key)
        super().keyReleaseEvent(event)

    @override
    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._keys_pressed.clear()
        super().focusOutEvent(event)

    # Ticks

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._last_tick = time.perf_counter()
        self._timer.start(_refresh_interval_ms(self))
        self.update()

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        self._timer.stop()
        self._keys_pressed.clear()
        super().hideEvent(event)

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        self._timer.stop()
        self.release_display_lists()
        super().closeEvent(event)

    def _tick(self) -> None:
        now = time.perf_counter()
        elapsed = now - self._last_tick
        self._last_tick = now

        # After a stall the camera moves a frame's worth, not a jump, while
        # playback keeps up to the longest tick, as it keeps time
        dt = _STALLED_TICK_SECONDS if elapsed > _MAX_TICK_SECONDS else elapsed
        descend = not QGuiApplication.keyboardModifiers() & _SHORTCUT_MODIFIERS
        if self.camera.tick(dt, frozenset(self._keys_pressed), descend=descend):
            self.update()
        self.ticked.emit(min(elapsed, _MAX_TICK_SECONDS))

    # Diagnostics

    def _log_once(self, stage: str, message: str) -> None:
        if stage in self._logged:
            return
        self._logged.add(stage)
        log_buffer.log('OpenGL', f'Scene viewer {message}; {self._surface_state()}')

    def _log_context(self) -> None:
        context = self.context()
        if context is None:
            return
        try:
            fmt = context.format()
            strings = {
                name: (value.decode(errors='replace') if value else 'unknown')
                for name, value in (
                    ('version', GL.glGetString(GL.GL_VERSION)),
                    ('renderer', GL.glGetString(GL.GL_RENDERER)),
                    ('vendor', GL.glGetString(GL.GL_VENDOR)),
                )
            }
        except (OpenGLError, RuntimeError) as exc:
            log_buffer.log('OpenGL', f'Could not read scene viewer context details: {exc}')
            return
        log_buffer.log(
            'OpenGL',
            'Scene viewer context: '
            f'{fmt.majorVersion()}.{fmt.minorVersion()} '
            f'profile={fmt.profile().name} renderable={fmt.renderableType().name} '
            f'samples={fmt.samples()} depth={fmt.depthBufferSize()} '
            f'stencil={fmt.stencilBufferSize()} alpha={fmt.alphaBufferSize()} '
            f'swap={fmt.swapBehavior().name} swap_interval={fmt.swapInterval()} '
            f'context_valid={context.isValid()} '
            + ' '.join(f'{name}={value}' for name, value in strings.items()),
        )

    def _log_presentation_watchdog(self) -> None:
        log_buffer.log(
            'OpenGL',
            'Scene viewer presentation after 2000 ms: '
            f'paint_started={"paint_started" in self._logged} '
            f'paint_completed={"paint_completed" in self._logged} '
            f'frame_presented={"frame_presented" in self._logged} '
            f'{self._surface_state()}',
        )

    def _on_frame_presented(self) -> None:
        self._log_once('frame_presented', 'first raster frame presented')

    def _surface_state(self) -> str:
        try:
            context = self.context()
            return (
                f'size={self.width()}x{self.height()} '
                f'dpr={self.devicePixelRatio():.2f} '
                f'visible={self.isVisible()} exposed={self.isExposed()} '
                f'context_valid={bool(context and context.isValid())} '
                f'fbo={self.defaultFramebufferObject()}'
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            return f'state_unavailable={type(exc).__name__}: {exc}'

    def _sample_center_pixel(self) -> str:
        """Sample one rendered pixel so logs can separate rendering from presentation."""
        try:
            skip_reason = multisampled_readback_skip_reason()
            if skip_reason is not None:
                return skip_reason
            pixel = GL.glReadPixels(
                self._gl_render_size[0] // 2,
                self._gl_render_size[1] // 2,
                1,
                1,
                GL.GL_RGBA,
                GL.GL_UNSIGNED_BYTE,
            )
            values = np.asarray(
                np.frombuffer(pixel, dtype=np.uint8) if isinstance(pixel, bytes) else pixel,
                dtype=np.uint8,
            ).reshape(-1)
        except (OpenGLError, RuntimeError, TypeError, ValueError) as exc:
            return f'readback_failed={type(exc).__name__}: {exc}'
        if values.size < 4:
            return f'unexpected_readback_size={values.size}'
        return f'rgba=({values[0]},{values[1]},{values[2]},{values[3]})'


def _alpha(draw: Draw) -> float:
    return draw.color[3] if draw.color is not None else 1.0
