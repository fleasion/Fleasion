"""Animation viewer widget using OpenGL for Python 3.14 compatibility.

This implementation properly handles motor joint hierarchies and quaternion
interpolation, matching the Reference pyvista/vtk implementation.
"""

from __future__ import annotations

import math
import sys
import time
import traceback
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, override

import numpy as np
from libfleasion.animation import Rig
from OpenGL import GL
from OpenGL.error import Error as OpenGLError
from OpenGL.GL import glDeleteLists
from PySide6.QtCore import QPoint, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import (
    QCloseEvent,
    QFocusEvent,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QScreen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from fleasion.config.values import bool_value
from fleasion.localization import tr
from fleasion.utils import log_buffer
from fleasion.widgets.text import style_text
lazy from libfleasion import animation, mesh

from .fps_controls import (
    KEY_BACKWARD,
    KEY_DOWN,
    KEY_FAST,
    KEY_FORWARD,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_SLOW,
    KEY_UP,
    VERTICAL_MOVEMENT_KEYS,
    WASD_MOVEMENT_KEYS,
    MovementKey,
    movement_key_from_event,
)
from .gl_format import legacy_gl_format, multisampled_readback_skip_reason, set_perspective
from .offscreen_gl_widget import OffscreenOpenGLWidget

if TYPE_CHECKING:
    from collections.abc import Callable

    from numpy.typing import NDArray

    from fleasion.config.types import SettingsSource


def _animation_boundary[T](
    action: Callable[[], T],
    *,
    message: str,
    fallback: T,
    include_traceback: bool = False,
) -> T:
    try:
        return action()
    except Exception as exc:  # ruff: ignore[blind-except]
        log_buffer.log('AnimationViewer', f'{message}: {exc}')
        if include_traceback:
            log_buffer.log('AnimationViewer', traceback.format_exc())
        return fallback


def _optional_screen(value: QScreen) -> QScreen | None:
    return value


# Rig assets


def get_animpreview_dir() -> Path:
    """Get the animpreview tools directory."""
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
    return base / 'tools' / 'animpreview'


def get_mesh_dir() -> Path:
    """Get the mesh parts directory."""
    return get_animpreview_dir() / 'R15AndR6Parts'


def get_rig_path(rig: Rig) -> Path:
    """Get the rig file path."""
    return get_animpreview_dir() / f'{rig}RIG.rbxmx'


def find_part_mesh(rig: Rig, part_name: str) -> Path | None:
    """Find the OBJ the rig assets hold for a part, if there is one.

    R6 files keep the spaces in part names, so ``Left Arm`` is
    ``R6Left Arm.obj``; otherwise the first file whose name contains the part's
    name, ignoring case and spaces, is used.
    """
    mesh_dir = get_mesh_dir()
    for name in (part_name, part_name.replace('_', ' ')):
        path = mesh_dir / f'{rig}{name}.obj'
        if path.exists():
            return path
    wanted = part_name.lower().replace(' ', '')
    for path in mesh_dir.glob(f'{rig}*.obj'):
        if wanted in path.stem.lower().replace(' ', ''):
            return path
    return None


def part_geometry(rig: Rig, part: animation.RigPart) -> mesh.Geometry:
    """Load a part's mesh from the rig assets, or a box of its size without one."""
    path = find_part_mesh(rig, part.name) if rig != Rig.UNKNOWN else None
    if path is not None:
        try:
            return mesh.Geometry.from_obj(path)
        except (OSError, mesh.MeshError) as exc:
            log_buffer.log('AnimationViewer', f'Error loading mesh {path}: {exc}')
    size = part.size
    return mesh.Geometry.cuboid((size[0], size[1], size[2]))


def _delete_display_list_ids(display_lists: tuple[int, ...]) -> None:
    """Delete non-zero OpenGL display list identifiers."""
    for display_list in display_lists:
        if display_list:
            glDeleteLists(display_list, 1)


# OpenGL viewer widget


class AnimationGLWidget(OffscreenOpenGLWidget):
    """Offscreen OpenGL renderer presented through a normal QWidget."""

    def __init__(self, parent: QWidget | None = None) -> None:
        # Keep the animation renderer on the same offscreen-raster path as OBJ
        # previews so Windows never has to present a native OpenGL child surface.
        super().__init__(parent)
        # The animation on its rig, and each part's mesh in the same order
        self.playback: animation.Playback | None = None
        self.part_geometries: list[mesh.Geometry] = []
        self.current_time = 0.0

        # Camera
        self.rotation_x = 20
        self.rotation_y = 205
        self.zoom = 20
        self.camera_target = (0, 2, 0)
        self.last_pos: QPoint | None = None

        # Display lists for mesh caching, by part index (major performance boost)
        self.display_lists: dict[int, int] = {}
        self.grid_display_list: int = 0
        self._gl_context_logged = False
        self._paint_error_logged = False
        self._first_resize_logged = False
        self._first_paint_started_logged = False
        self._first_paint_completed_logged = False
        self._first_frame_presented_logged = False
        self._presentation_watchdog_scheduled = False
        self.frame_presented.connect(self._on_frame_presented)

        self.setFormat(legacy_gl_format())

        # Camera state
        self.camera_mode = 'orbit'
        self.cam_pos = np.array([0.0, 0.0, 0.0], dtype=float)
        self.cam_yaw = 0.0
        self.cam_pitch = 0.0
        self.base_speed = 0.1

        self.auto_rotate = False
        self.keys_pressed: set[MovementKey] = set()
        self.last_tick_time = time.time()
        self.show_grid = True

        # Main update tick: use monitor refresh rate where possible
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_tick)
        try:
            screen = _optional_screen(self.screen() or QGuiApplication.primaryScreen())
            refresh = float(screen.refreshRate()) if screen is not None else 60.0
            if not refresh or refresh <= 0:
                refresh = 60.0
        except RuntimeError, TypeError, ValueError:
            refresh = 60.0
        interval_ms = max(1, round(1000.0 / refresh))
        self.timer.start(interval_ms)

    def get_refresh_interval_ms(self) -> int:
        """Return a safe refresh interval (ms) based on the current screen or primary screen."""
        try:
            screen = _optional_screen(self.screen() or QGuiApplication.primaryScreen())
            refresh = float(screen.refreshRate()) if screen is not None else 60.0
            if not refresh or refresh <= 0:
                refresh = 60.0
        except RuntimeError, TypeError, ValueError:
            refresh = 60.0
        return max(1, round(1000.0 / refresh))

    @property
    def duration(self) -> float:
        """The animation's length in seconds, or 0 without one."""
        return self.playback.duration if self.playback is not None else 0.0

    def clear_animation(self) -> None:
        """Forget the animation and its rig."""
        self.playback = None
        self.part_geometries = []
        self.current_time = 0.0

    def load_animation_data(self, anim_data: bytes) -> bool:
        """Load animation from raw bytes and setup rig."""
        return _animation_boundary(
            lambda: self._load_animation_data_impl(anim_data),
            message='Error loading animation',
            fallback=False,
            include_traceback=True,
        )

    def _load_animation_data_impl(self, anim_data: bytes) -> bool:
        """Pose the animation on the rig it moves, or on loose blocks for any other."""
        rigs = {rig: path for rig in (Rig.R6, Rig.R15) if (path := get_rig_path(rig)).exists()}
        try:
            playback = animation.Playback.read(anim_data, rigs=rigs)
        except animation.AnimationError as exc:
            log_buffer.log('AnimationViewer', f'Could not play animation: {exc}')
            return False
        if playback.rig == Rig.UNKNOWN:
            log_buffer.log(
                'AnimationViewer', 'Unsupported animation rig type, using placeholder blocks'
            )

        # Retain angles between meshes, but cleanly exit FPS mode & reset distance
        if self.camera_mode == 'fps':
            self.camera_mode = 'orbit'
            self.rotation_x = self.cam_pitch
            self.rotation_y = self.cam_yaw
        self.zoom = 20.0

        self.playback = playback
        self.part_geometries = [part_geometry(playback.rig, part) for part in playback.parts]
        self.current_time = 0
        self.update()
        return True

    @staticmethod
    def _gl_error_text(error: int) -> str:
        return 'GL_NO_ERROR' if error == GL.GL_NO_ERROR else f'0x{int(error):04X}'

    def _surface_state(self) -> str:
        try:
            size = self.size()
            context = self.context()
            context_valid = bool(context and context.isValid())
            return (
                f'size={size.width()}x{size.height()} '
                f'dpr={self.devicePixelRatio():.2f} '
                f'visible={self.isVisible()} exposed={self.isExposed()} '
                f'context_valid={context_valid} fbo={self.defaultFramebufferObject()}'
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            return f'state_unavailable={type(exc).__name__}: {exc}'

    def _read_center_pixel_values(self) -> NDArray[np.uint8]:
        size = self.size()
        x = max(0, size.width() // 2)
        y = max(0, size.height() // 2)
        pixel = GL.glReadPixels(x, y, 1, 1, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
        return np.frombuffer(pixel, dtype=np.uint8)

    def _sample_center_pixel(self) -> str:
        """Sample one rendered pixel so logs can separate rendering from presentation."""
        try:
            skip_reason = multisampled_readback_skip_reason()
            if skip_reason is not None:
                return skip_reason
            values = self._read_center_pixel_values()
        except (OpenGLError, RuntimeError, TypeError, ValueError) as exc:
            return f'readback_failed={type(exc).__name__}: {exc}'
        if values.size < 4:
            return f'unexpected_readback_size={values.size}'
        return f'rgba=({values[0]},{values[1]},{values[2]},{values[3]})'

    def _gl_context_description(self) -> str | None:
        context = self.context()
        if context is None:
            return None
        fmt = context.format()
        version = GL.glGetString(GL.GL_VERSION)
        renderer = GL.glGetString(GL.GL_RENDERER)
        vendor = GL.glGetString(GL.GL_VENDOR)
        return (
            'Animation viewer context: '
            f'{fmt.majorVersion()}.{fmt.minorVersion()} '
            f'profile={fmt.profile().name} '
            f'renderable={fmt.renderableType().name} '
            f'samples={fmt.samples()} '
            f'depth={fmt.depthBufferSize()} stencil={fmt.stencilBufferSize()} '
            f'alpha={fmt.alphaBufferSize()} swap={fmt.swapBehavior().name} '
            f'swap_interval={fmt.swapInterval()} context_valid={context.isValid()} '
            f'version={version.decode(errors="replace") if version else "unknown"} '
            f'renderer={renderer.decode(errors="replace") if renderer else "unknown"} '
            f'vendor={vendor.decode(errors="replace") if vendor else "unknown"}'
        )

    def _log_gl_context_once(self) -> None:
        if self._gl_context_logged:
            return
        self._gl_context_logged = True
        try:
            description = self._gl_context_description()
        except (OpenGLError, RuntimeError) as exc:
            log_buffer.log('OpenGL', f'Could not read animation viewer context details: {exc}')
            return
        if description is not None:
            log_buffer.log('OpenGL', description)

    def _schedule_presentation_watchdog(self) -> None:
        if self._presentation_watchdog_scheduled:
            return
        self._presentation_watchdog_scheduled = True
        QTimer.singleShot(2000, self._log_presentation_watchdog)

    def _log_presentation_watchdog(self) -> None:
        log_buffer.log(
            'OpenGL',
            (
                'Animation viewer presentation after 2000 ms: '
                f'paint_started={self._first_paint_started_logged} '
                f'paint_completed={self._first_paint_completed_logged} '
                f'frame_presented={self._first_frame_presented_logged} '
                f'{self._surface_state()}'
            ),
        )

    def _on_frame_presented(self) -> None:
        if self._first_frame_presented_logged:
            return
        self._first_frame_presented_logged = True
        log_buffer.log(
            'OpenGL', f'Animation viewer first raster frame presented; {self._surface_state()}'
        )

    @override
    def initializeGL(self) -> None:
        """Initialize OpenGL settings."""
        self._log_gl_context_once()
        self._schedule_presentation_watchdog()
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_LIGHT0)
        GL.glEnable(GL.GL_LIGHT1)
        GL.glEnable(GL.GL_COLOR_MATERIAL)
        GL.glEnable(GL.GL_NORMALIZE)
        GL.glColorMaterial(GL.GL_FRONT_AND_BACK, GL.GL_AMBIENT_AND_DIFFUSE)

        # Main light
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_POSITION, [1, 1, 1, 0])
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_AMBIENT, [0.3, 0.3, 0.3, 1])
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_DIFFUSE, [0.8, 0.8, 0.8, 1])
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_SPECULAR, [0.2, 0.2, 0.2, 1])

        # Fill light
        GL.glLightfv(GL.GL_LIGHT1, GL.GL_POSITION, [-1, 0.5, -1, 0])
        GL.glLightfv(GL.GL_LIGHT1, GL.GL_DIFFUSE, [0.3, 0.3, 0.3, 1])

        GL.glClearColor(0.15, 0.15, 0.18, 1.0)
        error = GL.glGetError()
        log_buffer.log(
            'OpenGL',
            f'Animation viewer initializeGL complete; gl_error={self._gl_error_text(error)}; '
            f'{self._surface_state()}',
        )

    @override
    def resizeGL(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, w: int, h: int
    ) -> None:
        """Handle resize."""
        GL.glViewport(0, 0, w, h)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        aspect = w / h if h > 0 else 1
        set_perspective(30, aspect, 0.1, 500.0)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        if not self._first_resize_logged:
            self._first_resize_logged = True
            error = GL.glGetError()
            log_buffer.log(
                'OpenGL',
                f'Animation viewer first resizeGL {w}x{h}; '
                f'gl_error={self._gl_error_text(error)}; {self._surface_state()}',
            )

    def _paint_scene(self) -> None:
        """Render the animation frame."""
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        GL.glLoadIdentity()

        # Camera Transform setup
        if self.camera_mode == 'orbit':
            GL.glTranslatef(0.0, 0.0, -self.zoom)  # Invert zoom to match obj_viewer math
            GL.glRotatef(self.rotation_x, 1.0, 0.0, 0.0)
            GL.glRotatef(self.rotation_y, 0.0, 1.0, 0.0)
            GL.glTranslatef(-self.camera_target[0], -self.camera_target[1], -self.camera_target[2])
        else:
            # FPS Look & Move transform
            GL.glRotatef(self.cam_pitch, 1.0, 0.0, 0.0)
            GL.glRotatef(self.cam_yaw, 0.0, 1.0, 0.0)
            GL.glTranslatef(-self.cam_pos[0], -self.cam_pos[1], -self.cam_pos[2])

        # Place every part at the current moment, then draw its cached mesh
        if self.playback is not None:
            transforms = np.frombuffer(
                self.playback.transforms(self.current_time), dtype=np.float32
            ).reshape(-1, 16)
            for index, part in enumerate(self.playback.parts):
                GL.glPushMatrix()
                GL.glMultMatrixf(transforms[index])

                # The root part is drawn as a translucent red marker
                if part.name.lower() == 'humanoidrootpart':
                    GL.glColor4f(1.0, 0.2, 0.2, 0.5)
                    GL.glEnable(GL.GL_BLEND)
                    GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
                else:
                    GL.glColor3f(0.82, 0.82, 0.84)
                    GL.glDisable(GL.GL_BLEND)

                GL.glCallList(self._display_list(index))
                GL.glPopMatrix()

        if self.show_grid:
            self._draw_grid()

        # Draw XYZ axis indicator
        self._draw_axis_indicator()

    def _log_first_paint_completion(self) -> None:
        render_error = GL.glGetError()
        center_pixel = self._sample_center_pixel()
        readback_error = GL.glGetError()
        self._first_paint_completed_logged = True
        log_buffer.log(
            'OpenGL',
            f'Animation viewer first paintGL complete; '
            f'render_gl_error={self._gl_error_text(render_error)}; '
            f'center_pixel={center_pixel}; '
            f'readback_gl_error={self._gl_error_text(readback_error)}; '
            f'{self._surface_state()}',
        )

    @override
    def paintGL(self) -> None:
        """Render an animation frame and log the first presentation lifecycle."""
        first_paint = not self._first_paint_started_logged
        if first_paint:
            self._first_paint_started_logged = True
            log_buffer.log(
                'OpenGL', f'Animation viewer first paintGL started; {self._surface_state()}'
            )
        try:
            self._paint_scene()
            if first_paint:
                self._log_first_paint_completion()
        except (OpenGLError, RuntimeError, TypeError, ValueError, KeyError, IndexError) as exc:
            if not self._paint_error_logged:
                self._paint_error_logged = True
                log_buffer.log(
                    'OpenGL',
                    f'Animation viewer paint failed: {type(exc).__name__}: {exc}',
                )
            with suppress(OpenGLError, RuntimeError):
                GL.glClearColor(0.08, 0.08, 0.10, 1.0)
                GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)

    def _display_list(self, index: int) -> int:
        """Get a part's cached display list, compiling it on first use."""
        if index not in self.display_lists:
            display_list = GL.glGenLists(1)
            GL.glNewList(display_list, GL.GL_COMPILE)

            # Client arrays are read once, while the list compiles. Parts take
            # the color set before the list is called, not their vertex colors
            geometry = self.part_geometries[index]
            positions = np.frombuffer(geometry.positions, dtype=np.float32)
            normals = np.frombuffer(geometry.normals, dtype=np.float32)
            GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
            GL.glEnableClientState(GL.GL_NORMAL_ARRAY)
            GL.glVertexPointer(3, GL.GL_FLOAT, 0, positions)
            GL.glNormalPointer(GL.GL_FLOAT, 0, normals)
            GL.glDrawArrays(GL.GL_TRIANGLES, 0, geometry.triangle_count * 3)
            GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
            GL.glDisableClientState(GL.GL_VERTEX_ARRAY)

            GL.glEndList()
            self.display_lists[index] = display_list
        return self.display_lists[index]

    def release_display_lists(self, make_current: bool = True) -> None:
        """Delete cached mesh display lists while their OpenGL context is current."""
        display_lists = tuple(self.display_lists.values())
        self.display_lists.clear()
        self.grid_display_list = 0
        if not display_lists:
            return

        made_current = False
        try:
            if make_current:
                if self.context() is None:
                    return
                self.makeCurrent()
                made_current = True
            _delete_display_list_ids(display_lists)
        except (OpenGLError, RuntimeError) as exc:
            log_buffer.log('AnimationViewer', f'Could not delete display lists: {exc}')
        finally:
            if made_current:
                with suppress(OpenGLError, RuntimeError):
                    self.doneCurrent()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Release GPU resources before Qt destroys this widget's context."""
        self.timer.stop()
        self.release_display_lists()
        super().closeEvent(event)

    def _draw_grid(self) -> None:
        """Draw a subtle floor grid to provide spatial context."""
        GL.glPushAttrib(GL.GL_ALL_ATTRIB_BITS)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)

        GL.glColor4f(1.0, 1.0, 1.0, 0.08)  # Very subtle white lines
        GL.glLineWidth(1.0)

        grid_size = 10.0
        grid_step = 0.5

        bottom_y = 0.0

        GL.glBegin(GL.GL_LINES)
        val = -grid_size
        while val <= grid_size + 0.001:
            if abs(val) < 0.01:
                GL.glColor4f(1.0, 0.2, 0.2, 0.15)  # X axis highlight
            else:
                GL.glColor4f(1.0, 1.0, 1.0, 0.08)
            GL.glVertex3f(val, bottom_y, -grid_size)
            GL.glVertex3f(val, bottom_y, grid_size)

            if abs(val) < 0.01:
                GL.glColor4f(0.2, 0.4, 1.0, 0.15)  # Z axis highlight
            else:
                GL.glColor4f(1.0, 1.0, 1.0, 0.08)
            GL.glVertex3f(-grid_size, bottom_y, val)
            GL.glVertex3f(grid_size, bottom_y, val)

            val += grid_step
        GL.glEnd()

        GL.glPopAttrib()

    def _draw_axis_indicator(self) -> None:
        """Draw XYZ axis indicator in bottom left corner."""
        # Save current state
        GL.glPushAttrib(GL.GL_ALL_ATTRIB_BITS)
        GL.glPushMatrix()

        # Setup viewport for axis indicator (bottom left corner)
        w, h = self.width(), self.height()
        indicator_size = 80  # pixels
        margin = 10

        GL.glViewport(margin, margin, indicator_size, indicator_size)

        # Setup orthographic projection for indicator
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPushMatrix()
        GL.glLoadIdentity()
        GL.glOrtho(-2, 2, -2, 2, -10, 10)

        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()

        # Apply same rotation as main model
        GL.glRotatef(self.rotation_x, 1.0, 0.0, 0.0)
        GL.glRotatef(self.rotation_y, 0.0, 1.0, 0.0)

        # Disable lighting for axes
        GL.glDisable(GL.GL_LIGHTING)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glLineWidth(2.0)

        axis_length = 1.5

        # Draw X axis (red)
        GL.glColor3f(1.0, 0.2, 0.2)
        GL.glBegin(GL.GL_LINES)
        GL.glVertex3f(0, 0, 0)
        GL.glVertex3f(axis_length, 0, 0)
        GL.glEnd()

        # Draw Y axis (green)
        GL.glColor3f(0.2, 1.0, 0.2)
        GL.glBegin(GL.GL_LINES)
        GL.glVertex3f(0, 0, 0)
        GL.glVertex3f(0, axis_length, 0)
        GL.glEnd()

        # Draw Z axis (blue)
        GL.glColor3f(0.2, 0.4, 1.0)
        GL.glBegin(GL.GL_LINES)
        GL.glVertex3f(0, 0, 0)
        GL.glVertex3f(0, 0, axis_length)
        GL.glEnd()

        # Restore projection matrix
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPopMatrix()

        # Restore modelview and attributes
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glPopMatrix()
        GL.glPopAttrib()

        # Restore viewport
        GL.glViewport(0, 0, w, h)

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Handle mouse press."""
        self.last_pos = event.pos()

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Handle mouse drag."""
        if self.last_pos is None:
            return

        dx = event.pos().x() - self.last_pos.x()
        dy = event.pos().y() - self.last_pos.y()

        if event.buttons() & Qt.MouseButton.LeftButton:
            if self.camera_mode == 'orbit':
                self.rotation_x += dy * 0.5
                self.rotation_y += dx * 0.5
            else:
                self.cam_pitch += dy * 0.5
                self.cam_yaw += dx * 0.5
            self.update()

        self.last_pos = event.pos()

    @override
    def wheelEvent(self, event: QWheelEvent) -> None:
        """Handle mouse wheel."""
        delta = event.angleDelta().y()
        if self.camera_mode == 'orbit':
            self.zoom -= delta * 0.01
            self.zoom = max(2, min(200, self.zoom))
        else:
            speed = self.base_speed * 5.0 * (delta / 120.0)
            yaw = math.radians(self.cam_yaw)
            pitch = math.radians(self.cam_pitch)

            forward = np.array(
                [
                    math.cos(pitch) * math.sin(yaw),
                    -math.sin(pitch),
                    -math.cos(pitch) * math.cos(yaw),
                ]
            )
            self.cam_pos += forward * speed

        self.update()

    def set_time(self, time: float) -> None:
        """Set animation time."""
        self.current_time = max(0, min(time, self.duration))
        self.update()

    def _is_movement_pressed(self, movement_key: MovementKey) -> bool:
        return movement_key in self.keys_pressed

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        movement_key = movement_key_from_event(event)
        if self.camera_mode == 'orbit':
            if movement_key in WASD_MOVEMENT_KEYS:
                self._transition_to_fps()
            elif movement_key in VERTICAL_MOVEMENT_KEYS:
                return
        if movement_key is not None:
            self.keys_pressed.add(movement_key)
        super().keyPressEvent(event)

    @override
    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        movement_key = movement_key_from_event(event)
        if movement_key is not None:
            self.keys_pressed.discard(movement_key)
        super().keyReleaseEvent(event)

    @override
    def focusOutEvent(self, event: QFocusEvent) -> None:
        self.keys_pressed.clear()
        super().focusOutEvent(event)

    def set_auto_rotate(self, enabled: bool) -> None:
        self.auto_rotate = enabled
        if enabled and self.camera_mode == 'fps':
            self.reset_view()

    def _transition_to_fps(self) -> None:
        if self.camera_mode == 'fps':
            return
        self.camera_mode = 'fps'
        self.auto_rotate = False

        pitch = self.rotation_x % 360.0
        if pitch > 180.0:
            pitch -= 360.0
        yaw = self.rotation_y % 360.0
        if yaw > 180.0:
            yaw -= 360.0

        self.cam_pitch = pitch
        self.cam_yaw = yaw

        rx = math.radians(pitch)
        ry = math.radians(yaw)

        px = -self.zoom * math.cos(rx) * math.sin(ry) + self.camera_target[0]
        py = self.zoom * math.sin(rx) + self.camera_target[1]
        pz = self.zoom * math.cos(rx) * math.cos(ry) + self.camera_target[2]

        self.cam_pos = np.array([px, py, pz], dtype=float)

    def _update_tick(self) -> None:
        needs_update = False
        current_time = time.time()
        dt = current_time - self.last_tick_time
        self.last_tick_time = current_time
        if dt > 0.1:
            dt = 0.016

        if self.camera_mode == 'orbit':
            if self.auto_rotate:
                self.rotation_y += 62.5 * dt
                needs_update = True

        elif self.camera_mode == 'fps':
            speed = self.base_speed * (dt * 62.5)

            if self._is_movement_pressed(KEY_FAST):
                speed *= 3.0
            if self._is_movement_pressed(KEY_SLOW):
                speed *= 0.33

            moved = False
            yaw = math.radians(self.cam_yaw)
            pitch = math.radians(self.cam_pitch)

            forward = np.array(
                [
                    math.cos(pitch) * math.sin(yaw),
                    -math.sin(pitch),
                    -math.cos(pitch) * math.cos(yaw),
                ]
            )
            right = np.array([math.cos(yaw), 0.0, math.sin(yaw)])
            up = np.array([0.0, 1.0, 0.0])

            if self._is_movement_pressed(KEY_FORWARD):
                self.cam_pos += forward * speed
                moved = True
            if self._is_movement_pressed(KEY_BACKWARD):
                self.cam_pos -= forward * speed
                moved = True
            if self._is_movement_pressed(KEY_LEFT):
                self.cam_pos -= right * speed
                moved = True
            if self._is_movement_pressed(KEY_RIGHT):
                self.cam_pos += right * speed
                moved = True
            if self._is_movement_pressed(KEY_UP):
                self.cam_pos += up * speed
                moved = True
            if self._is_movement_pressed(KEY_DOWN):
                mods = QGuiApplication.keyboardModifiers()
                if not (
                    mods
                    & (
                        Qt.KeyboardModifier.ControlModifier
                        | Qt.KeyboardModifier.AltModifier
                        | Qt.KeyboardModifier.MetaModifier
                    )
                ):
                    self.cam_pos -= up * speed
                    moved = True

            if moved:
                needs_update = True

        if needs_update:
            self.update()

    def reset_view(self) -> None:
        self.camera_mode = 'orbit'
        self.rotation_x = 20.0
        self.rotation_y = 205.0
        self.zoom = 20.0
        self.update()

    def toggle_grid(self, enabled: bool) -> None:
        self.show_grid = enabled
        self.update()


# Full animation viewer widget with controls


class AnimationViewerPanel(QWidget):
    """Animation viewer with playback controls."""

    def __init__(
        self, parent: QWidget | None = None, config_manager: SettingsSource | None = None
    ) -> None:
        super().__init__(parent)
        self.config_manager = config_manager
        self.gl_widget = AnimationGLWidget()

        if self.config_manager:
            updated = False
            if 'obj_show_grid' not in self.config_manager.settings:
                self.config_manager.settings['obj_show_grid'] = True
                updated = True
            if updated:
                self.config_manager.save()
            self.gl_widget.show_grid = bool_value(
                self.config_manager.settings.get('obj_show_grid', True), default=True
            )

        self.is_playing = False
        self.is_loaded = False
        self.timescale = 1.0

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)

        # OpenGL renders offscreen; the QWidget itself presents the raster frame.
        layout.addWidget(self.gl_widget, stretch=1)

        # Controls
        controls_layout = QHBoxLayout()

        self.play_pause_btn = QPushButton(tr('ui.cache.animation_viewer.play'))
        self.play_pause_btn.clicked.connect(self._toggle_play_pause)
        self.play_pause_btn.setFixedWidth(80)
        self.play_pause_btn.setEnabled(False)
        controls_layout.addWidget(self.play_pause_btn)

        self.time_slider = QSlider(Qt.Orientation.Horizontal)
        self.time_slider.setRange(0, 1000)
        self.time_slider.setValue(0)
        self.time_slider.sliderPressed.connect(self._on_slider_press)
        self.time_slider.sliderReleased.connect(self._on_slider_release)
        self.time_slider.valueChanged.connect(self._on_slider_changed)
        self.time_slider.setEnabled(False)
        controls_layout.addWidget(self.time_slider)

        self.time_label = QLabel(tr('ui.cache.animation_viewer.0_00s_0_00s'))
        controls_layout.addWidget(self.time_label)

        controls_layout.addStretch()

        self.options_btn = QPushButton(tr('ui.cache.animation_viewer.options'))
        self.options_menu = QMenu(self)

        self.action_auto_rotate = self.options_menu.addAction(
            tr('ui.cache.animation_viewer.auto_rotate')
        )
        self.action_auto_rotate.setCheckable(True)
        self.action_auto_rotate.toggled.connect(self.gl_widget.set_auto_rotate)

        self.action_grid = self.options_menu.addAction(tr('ui.cache.animation_viewer.grid'))
        self.action_grid.setCheckable(True)
        self.action_grid.setChecked(self.gl_widget.show_grid)
        self.action_grid.toggled.connect(self._toggle_grid_and_save)

        # Timescale Slider in Menu
        self.options_menu.addSeparator()

        ts_container = QWidget()
        ts_layout = QVBoxLayout(ts_container)
        ts_layout.setContentsMargins(10, 2, 10, 2)
        ts_layout.setSpacing(0)  # Tighten gap

        self.ts_label = QLabel(tr('ui.cache.animation_viewer.timescale_1_0x'))
        style_text(self.ts_label, bold=False)
        ts_layout.addWidget(self.ts_label)

        ts_slider = QSlider(Qt.Orientation.Horizontal)
        ts_slider.setRange(1, 80)  # 0.1 to 8.0
        ts_slider.setValue(10)
        ts_slider.setFixedWidth(120)
        ts_slider.valueChanged.connect(self._on_timescale_changed)
        ts_layout.addWidget(ts_slider)

        ts_action = QWidgetAction(self)
        ts_action.setDefaultWidget(ts_container)
        self.options_menu.addAction(ts_action)

        self.options_btn.setMenu(self.options_menu)
        controls_layout.addWidget(self.options_btn)

        self.help_btn = QPushButton(tr('ui.cache.animation_viewer.text'))
        self.help_btn.setMaximumWidth(30)
        self.help_btn.setToolTip(tr('ui.cache.animation_viewer.view_camera_controls'))
        self.help_btn.clicked.connect(self.show_help)
        controls_layout.addWidget(self.help_btn)

        layout.addLayout(controls_layout)

        self.setLayout(layout)

        # Playback timer with elapsed time tracking
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_playback)
        self.slider_pressed = False
        self.last_tick_time: float | None = None

    def _toggle_grid_and_save(self, enabled: bool) -> None:
        self.gl_widget.toggle_grid(enabled)
        if self.config_manager:
            self.config_manager.settings['obj_show_grid'] = enabled
            self.config_manager.save()

    def show_help(self) -> None:
        msg = QMessageBox(self)
        msg.setWindowTitle(tr('ui.cache.animation_viewer.camera_controls'))
        msg.setText(tr('ui.cache.animation_viewer.h3_orbit_mode_default_h3_ul_li'))
        msg.exec()

    def load_animation(self, anim_data: bytes) -> bool:
        """Load animation from raw bytes."""
        # Release the old rig's GPU display lists before loading a new one.
        self.gl_widget.release_display_lists()

        success = self.gl_widget.load_animation_data(anim_data)
        self.is_loaded = success

        if success:
            self.play_pause_btn.setEnabled(True)
            self.time_slider.setEnabled(True)
            self._update_time_label()
            if not self.is_playing:
                self._toggle_play_pause()
        else:
            self.play_pause_btn.setEnabled(False)
            self.time_slider.setEnabled(False)

        return success

    def _toggle_play_pause(self) -> None:
        """Toggle playback."""
        if self.is_playing:
            self.is_playing = False
            self.play_pause_btn.setText(tr('ui.cache.animation_viewer.play'))
            self.timer.stop()
            self.last_tick_time = None
        else:
            self.is_playing = True
            self.play_pause_btn.setText(tr('ui.cache.animation_viewer.pause'))
            self.last_tick_time = None
            # Start playback timer at monitor refresh rate for smooth sync
            try:
                interval = self.gl_widget.get_refresh_interval_ms()
            except RuntimeError, TypeError, ValueError:
                interval = 33
            self.timer.start(interval)

    def _update_playback(self) -> None:
        """Update playback position using actual elapsed time."""
        if not self.slider_pressed and self.is_loaded:
            current_tick = time.perf_counter()

            if self.last_tick_time is not None:
                # Use actual elapsed time for accurate playback speed
                delta = current_tick - self.last_tick_time
                # Clamp delta to prevent huge jumps
                delta = min(delta, 0.1)
            else:
                delta = 0.033  # Default ~30fps

            self.last_tick_time = current_tick

            new_time = self.gl_widget.current_time + (delta * self.timescale)
            if new_time >= self.gl_widget.duration:
                new_time = 0  # Loop
                self.last_tick_time = None  # Reset on loop
            self.gl_widget.set_time(new_time)

            # Update slider
            if self.gl_widget.duration > 0:
                slider_val = int((new_time / self.gl_widget.duration) * 1000)
                with QSignalBlocker(self.time_slider):
                    self.time_slider.setValue(slider_val)

            self._update_time_label()

    def _on_slider_press(self) -> None:
        """Handle slider press."""
        self.slider_pressed = True

    def _on_slider_release(self) -> None:
        """Handle slider release."""
        self.slider_pressed = False

    def _on_slider_changed(self, value: int) -> None:
        """Handle slider change."""
        if self.gl_widget.duration > 0:
            new_time = (value / 1000.0) * self.gl_widget.duration
            self.gl_widget.set_time(new_time)
            self._update_time_label()

    def _update_time_label(self) -> None:
        """Update time display."""
        current = self.gl_widget.current_time
        duration = self.gl_widget.duration
        self.time_label.setText(
            tr('ui.cache.animation_viewer.value_s_value_s', value0=current, value1=duration)
        )

    def _on_timescale_changed(self, value: int) -> None:
        self.timescale = value / 10.0
        if hasattr(self, 'ts_label'):
            self.ts_label.setText(
                tr('ui.cache.animation_viewer.timescale_value_x', value0=self.timescale)
            )

    def clear(self) -> None:
        """Clear animation data."""
        self.is_playing = False
        self.is_loaded = False
        self.timer.stop()
        self.last_tick_time = None
        self.play_pause_btn.setText(tr('ui.cache.animation_viewer.play'))
        self.play_pause_btn.setEnabled(False)
        self.time_slider.setEnabled(False)
        self.time_slider.setValue(0)
        self.gl_widget.clear_animation()
        self.gl_widget.release_display_lists()
        self.gl_widget.update()

    def stop(self) -> None:
        """Stop playback."""
        self.is_playing = False
        self.timer.stop()
        self.play_pause_btn.setText(tr('ui.cache.animation_viewer.play'))
