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
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast, override

import numpy as np
from defusedxml import ElementTree as DefusedElementTree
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
lazy from libfleasion import animation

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
    import xml.etree.ElementTree as ET
    from collections.abc import Callable

    from numpy.typing import NDArray

    from fleasion.config.types import SettingsSource


type PartRef = str
type FloatArray = NDArray[np.float32] | NDArray[np.float64]
type Rotation3 = list[list[float]]
type Quaternion = tuple[float, float, float, float]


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


class MeshFace(TypedDict):
    v: list[int]
    n: list[int] | None


class MeshData(TypedDict):
    vertices: FloatArray
    normals: FloatArray | None
    faces: list[MeshFace]


def _optional_screen(value: QScreen) -> QScreen | None:
    return value


# Math helpers


def lerp(a: float, b: float, t: float) -> float:
    """Linear interpolation."""
    return a + (b - a) * t


def quat_from_rot3(r: Rotation3) -> Quaternion:
    """Convert 3x3 rotation matrix to quaternion (w, x, y, z)."""
    trace = r[0][0] + r[1][1] + r[2][2]
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        w = 0.25 * s
        x = (r[2][1] - r[1][2]) / s
        y = (r[0][2] - r[2][0]) / s
        z = (r[1][0] - r[0][1]) / s
    elif (r[0][0] > r[1][1]) and (r[0][0] > r[2][2]):
        s = math.sqrt(1.0 + r[0][0] - r[1][1] - r[2][2]) * 2.0
        w = (r[2][1] - r[1][2]) / s
        x = 0.25 * s
        y = (r[0][1] + r[1][0]) / s
        z = (r[0][2] + r[2][0]) / s
    elif r[1][1] > r[2][2]:
        s = math.sqrt(1.0 + r[1][1] - r[0][0] - r[2][2]) * 2.0
        w = (r[0][2] - r[2][0]) / s
        x = (r[0][1] + r[1][0]) / s
        y = 0.25 * s
        z = (r[1][2] + r[2][1]) / s
    else:
        s = math.sqrt(1.0 + r[2][2] - r[0][0] - r[1][1]) * 2.0
        w = (r[1][0] - r[0][1]) / s
        x = (r[0][2] + r[2][0]) / s
        y = (r[1][2] + r[2][1]) / s
        z = 0.25 * s
    n = math.sqrt(w * w + x * x + y * y + z * z) or 1.0
    return (w / n, x / n, y / n, z / n)


def rot3_from_quat(q: Quaternion) -> Rotation3:
    """Convert quaternion to 3x3 rotation matrix."""
    w, x, y, z = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return [
        [1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy)],
        [2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx)],
        [2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy)],
    ]


def quat_slerp(
    q0: Quaternion,
    q1: Quaternion,
    t: float,
) -> Quaternion:
    """Spherical linear interpolation between quaternions."""
    w0, x0, y0, z0 = q0
    w1, x1, y1, z1 = q1
    dot = w0 * w1 + x0 * x1 + y0 * y1 + z0 * z1
    if dot < 0.0:
        dot = -dot
        w1, x1, y1, z1 = -w1, -x1, -y1, -z1
    if dot > 0.9995:
        w = w0 + (w1 - w0) * t
        x = x0 + (x1 - x0) * t
        y = y0 + (y1 - y0) * t
        z = z0 + (z1 - z0) * t
        n = math.sqrt(w * w + x * x + y * y + z * z) or 1.0
        return (w / n, x / n, y / n, z / n)
    theta_0 = math.acos(max(-1.0, min(1.0, dot)))
    sin_0 = math.sin(theta_0) or 1e-8
    theta = theta_0 * t
    s0 = math.sin(theta_0 - theta) / sin_0
    s1 = math.sin(theta) / sin_0
    return (w0 * s0 + w1 * s1, x0 * s0 + x1 * s1, y0 * s0 + y1 * s1, z0 * s0 + z1 * s1)


# Matrix operations using numpy


def mat_identity() -> FloatArray:
    """Create identity 4x4 matrix."""
    return np.eye(4, dtype=np.float32)


def mat_from_cframe(pos: tuple[float, float, float], r: list[float]) -> FloatArray:
    """Create 4x4 matrix from CFrame position and rotation values."""
    m = np.eye(4, dtype=np.float32)
    m[0, 0:3] = r[0:3]
    m[1, 0:3] = r[3:6]
    m[2, 0:3] = r[6:9]
    m[0, 3] = pos[0]
    m[1, 3] = pos[1]
    m[2, 3] = pos[2]
    return m


def mat_mul(a: FloatArray, b: FloatArray) -> FloatArray:
    """Multiply two 4x4 matrices."""
    return np.matmul(a, b)


def mat_inv(a: FloatArray) -> FloatArray:
    """Invert 4x4 matrix."""
    return np.linalg.inv(a)


def mat_get_translation(m: FloatArray) -> tuple[float, float, float]:
    """Get translation from 4x4 matrix."""
    return (float(m[0, 3]), float(m[1, 3]), float(m[2, 3]))


def mat_set_translation(m: FloatArray, t: tuple[float, float, float]) -> None:
    """Set translation in 4x4 matrix."""
    m[0, 3] = t[0]
    m[1, 3] = t[1]
    m[2, 3] = t[2]


def mat_get_rot3(m: FloatArray) -> Rotation3:
    """Get 3x3 rotation from 4x4 matrix."""
    return [
        [float(m[0, 0]), float(m[0, 1]), float(m[0, 2])],
        [float(m[1, 0]), float(m[1, 1]), float(m[1, 2])],
        [float(m[2, 0]), float(m[2, 1]), float(m[2, 2])],
    ]


def mat_set_rot3(m: FloatArray, r: Rotation3) -> None:
    """Set 3x3 rotation in 4x4 matrix."""
    m[0, 0:3] = r[0]
    m[1, 0:3] = r[1]
    m[2, 0:3] = r[2]


def matrix_trs_lerp(m0: FloatArray, m1: FloatArray, t: float) -> FloatArray:
    """Interpolate between two matrices using TRS decomposition and slerp."""
    t0 = mat_get_translation(m0)
    t1 = mat_get_translation(m1)
    tt = (lerp(t0[0], t1[0], t), lerp(t0[1], t1[1], t), lerp(t0[2], t1[2], t))

    q0 = quat_from_rot3(mat_get_rot3(m0))
    q1 = quat_from_rot3(mat_get_rot3(m1))
    qt = quat_slerp(q0, q1, t)
    rt = rot3_from_quat(qt)

    out = mat_identity()
    mat_set_rot3(out, rt)
    mat_set_translation(out, tt)
    return out


# Data structures


@dataclass
class Part:
    """Rig part."""

    referent: str
    name: str
    size: tuple[float, float, float]
    cframe: FloatArray
    mesh_data: MeshData | None = None


@dataclass
class Motor6D:
    """Motor joint connecting two parts."""

    name: str
    part0_ref: str
    part1_ref: str
    c0: FloatArray
    c1: FloatArray
    c1_inv: FloatArray = field(init=False)  # Cached inverse of c1

    def __post_init__(self) -> None:
        """Cache the inverse of c1 for performance."""
        self.c1_inv = mat_inv(self.c1)


@dataclass
class Keyframe:
    """Animation keyframe."""

    time: float
    pose_by_part_name: dict[str, FloatArray]


# XML parsing helpers


def _text(elem: ET.Element | None, default: str = '') -> str:
    """Get text from XML element."""
    return elem.text if elem is not None and elem.text is not None else default


def find_prop(props: ET.Element, tag: str, names: list[str]) -> ET.Element | None:
    """Find property element by tag and name."""
    for n in names:
        e = props.find(f"{tag}[@name='{n}']")
        if e is not None:
            return e
    for child in props:
        if child.tag != tag:
            continue
        nm = child.attrib.get('name', '')
        for n in names:
            if nm.lower() == n.lower():
                return child
    return None


def parse_vector3(elem: ET.Element) -> tuple[float, float, float]:
    """Parse Vector3 from XML."""
    return (
        float(_text(elem.find('X'), '0')),
        float(_text(elem.find('Y'), '0')),
        float(_text(elem.find('Z'), '0')),
    )


def parse_cframe(elem: ET.Element) -> tuple[tuple[float, float, float], list[float]]:
    """Parse CFrame from XML."""
    x = float(_text(elem.find('X'), '0'))
    y = float(_text(elem.find('Y'), '0'))
    z = float(_text(elem.find('Z'), '0'))
    r: list[float] = []
    for k in ('R00', 'R01', 'R02', 'R10', 'R11', 'R12', 'R20', 'R21', 'R22'):
        if k in {'R00', 'R11', 'R22'}:
            r.append(float(_text(elem.find(k), '1')))
        else:
            r.append(float(_text(elem.find(k), '0')))
    return (x, y, z), r


# Rig and animation loading


def load_rig(rig_path: str) -> tuple[dict[str, Part], list[Motor6D]]:
    """Load rig from XML file."""
    tree = DefusedElementTree.parse(rig_path)
    root = cast('ET.Element', tree.getroot())

    parts: dict[str, Part] = {}
    motors: list[Motor6D] = []

    for item in root.iter('Item'):
        cls = item.attrib.get('class', '')
        ref = item.attrib.get('referent', '')
        props = item.find('Properties')
        if props is None:
            continue

        size_elem = find_prop(props, 'Vector3', ['size', 'Size', 'InitialSize'])
        cf_elem = find_prop(props, 'CoordinateFrame', ['CFrame']) or find_prop(
            props, 'CFrame', ['CFrame']
        )

        if size_elem is not None and cf_elem is not None:
            name = _text(find_prop(props, 'string', ['Name']), cls)
            size = parse_vector3(size_elem)
            pos, r = parse_cframe(cf_elem)
            parts[ref] = Part(ref, name, size, mat_from_cframe(pos, r))

        if cls == 'Motor6D':
            name = _text(find_prop(props, 'string', ['Name']))
            p0 = find_prop(props, 'Ref', ['Part0'])
            p1 = find_prop(props, 'Ref', ['Part1'])
            c0e = find_prop(props, 'CoordinateFrame', ['C0']) or find_prop(props, 'CFrame', ['C0'])
            c1e = find_prop(props, 'CoordinateFrame', ['C1']) or find_prop(props, 'CFrame', ['C1'])
            if p0 is None or p1 is None or c0e is None or c1e is None:
                continue

            pos0, r0 = parse_cframe(c0e)
            pos1, r1 = parse_cframe(c1e)

            motors.append(
                Motor6D(
                    name=name,
                    part0_ref=_text(p0),
                    part1_ref=_text(p1),
                    c0=mat_from_cframe(pos0, r0),
                    c1=mat_from_cframe(pos1, r1),
                )
            )

    return parts, motors


def load_animation_data(anim_data: bytes) -> list[Keyframe]:
    """Read an animation's keyframes, with each pose as a transform matrix."""
    return [
        Keyframe(
            keyframe.time,
            {
                name: mat_from_cframe(
                    (frame.position.x, frame.position.y, frame.position.z),
                    frame.components()[3:],
                )
                for name, frame in keyframe.poses.items()
            },
        )
        for keyframe in animation.keyframes(anim_data)
    ]


def sample_keyframes(keys: list[Keyframe], t: float) -> tuple[Keyframe, Keyframe, float]:
    """Sample animation at time t, returning interpolation data."""
    if not keys:
        return Keyframe(0, {}), Keyframe(0, {}), 0.0
    if t <= keys[0].time:
        return keys[0], keys[0], 0.0
    if t >= keys[-1].time:
        return keys[-1], keys[-1], 0.0
    for i in range(len(keys) - 1):
        a, b = keys[i], keys[i + 1]
        if a.time <= t <= b.time:
            span = (b.time - a.time) or 1e-6
            return a, b, (t - a.time) / span
    return keys[-1], keys[-1], 0.0


def pick_root_ref(parts: dict[str, Part]) -> str:
    """Pick the root part reference."""
    preferred = ('HumanoidRootPart', 'LowerTorso', 'Torso', 'UpperTorso', 'Head')
    for want in preferred:
        for ref, p in parts.items():
            if p.name == want:
                return ref
    return next(iter(parts.keys()))


def detect_rig_type(parts: dict[str, Part]) -> str:
    """Detect if rig is R6 or R15."""
    names = {p.name for p in parts.values()}
    if 'Torso' in names and 'UpperTorso' not in names:
        return 'R6'
    return 'R15'


# Mesh loading


def _parse_obj_mesh(path: Path) -> MeshData:
    vertices: list[list[float]] = []
    normals: list[list[float]] = []
    faces: list[MeshFace] = []

    with path.open(encoding='utf-8') as f:
        for line in f:
            parts = line.strip().split()
            if not parts:
                continue
            if parts[0] == 'v':
                vertices.append([float(parts[1]), float(parts[2]), float(parts[3])])
            elif parts[0] == 'vn':
                normals.append([float(parts[1]), float(parts[2]), float(parts[3])])
            elif parts[0] == 'f':
                face_verts: list[int] = []
                face_norms: list[int] = []
                for vertex_str in parts[1:]:
                    indices = vertex_str.split('/')
                    face_verts.append(int(indices[0]) - 1)
                    if len(indices) >= 3 and indices[2]:
                        face_norms.append(int(indices[2]) - 1)
                faces.append({'v': face_verts, 'n': face_norms or None})

    return {
        'vertices': np.array(vertices, dtype=np.float32),
        'normals': np.array(normals, dtype=np.float32) if normals else None,
        'faces': faces,
    }


def load_obj_mesh(mesh_path: str | Path) -> MeshData | None:
    """Load OBJ mesh file."""
    path = Path(mesh_path)
    if not path.exists():
        return None
    try:
        mesh = _parse_obj_mesh(path)
    except (OSError, UnicodeError, ValueError, IndexError) as e:
        log_buffer.log('AnimationViewer', f'Error loading mesh {path}: {e}')
        return None
    else:
        return mesh


def create_cube_mesh(sx: float, sy: float, sz: float) -> MeshData:
    """Create a simple cube mesh."""
    hx, hy, hz = sx / 2, sy / 2, sz / 2
    vertices = np.array(
        [
            [-hx, -hy, -hz],
            [hx, -hy, -hz],
            [hx, hy, -hz],
            [-hx, hy, -hz],
            [-hx, -hy, hz],
            [hx, -hy, hz],
            [hx, hy, hz],
            [-hx, hy, hz],
        ],
        dtype=np.float32,
    )

    # Face normals
    normals = np.array(
        [[0, 0, -1], [0, 0, 1], [0, -1, 0], [0, 1, 0], [-1, 0, 0], [1, 0, 0]],
        dtype=np.float32,
    )

    faces: list[MeshFace] = [
        {'v': [0, 1, 2, 3], 'n': [0, 0, 0, 0]},  # Front
        {'v': [5, 4, 7, 6], 'n': [1, 1, 1, 1]},  # Back
        {'v': [0, 1, 5, 4], 'n': [2, 2, 2, 2]},  # Bottom
        {'v': [3, 2, 6, 7], 'n': [3, 3, 3, 3]},  # Top
        {'v': [0, 3, 7, 4], 'n': [4, 4, 4, 4]},  # Left
        {'v': [1, 2, 6, 5], 'n': [5, 5, 5, 5]},  # Right
    ]
    return {'vertices': vertices, 'normals': normals, 'faces': faces}


def get_animpreview_dir() -> Path:
    """Get the animpreview tools directory."""
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
    return base / 'tools' / 'animpreview'


def get_mesh_dir() -> Path:
    """Get the mesh parts directory."""
    return get_animpreview_dir() / 'R15AndR6Parts'


def get_rig_path(rig_type: str) -> Path:
    """Get the rig file path."""
    return get_animpreview_dir() / f'{rig_type}RIG.rbxmx'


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
        self.parts: dict[str, Part] = {}
        self.motors: list[Motor6D] = []
        self.keyframes: list[Keyframe] = []
        self.current_time = 0.0
        self.duration = 0.0

        # Root tracking
        self.root_ref: PartRef | None = None
        self.root_name: str = ''
        self.base_root_world: FloatArray | None = None

        # World transforms for each part
        self.world_transforms: dict[PartRef, FloatArray] = {}

        # Camera
        self.rotation_x = 20
        self.rotation_y = 205
        self.zoom = 20
        self.camera_target = (0, 2, 0)
        self.last_pos: QPoint | None = None

        # Rig type
        self.rig_type = 'R15'

        # Display lists for mesh caching (major performance boost)
        self.display_lists: dict[PartRef, int] = {}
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

    def _create_placeholder_rig(
        self, pose_names: set[str]
    ) -> tuple[dict[str, Part], list[Motor6D]]:
        """Create placeholder rig with simple cubes for unsupported animation types."""
        parts: dict[str, Part] = {}
        motors: list[Motor6D] = []

        # Create a cube for each unique part in the animation
        for idx, part_name in enumerate(sorted(pose_names)):
            # Create part with a small cube
            part = Part(
                referent=str(idx),
                name=part_name,
                size=(0.5, 0.5, 0.5),
                cframe=np.eye(4, dtype=np.float32),
            )
            # Create a simple cube mesh
            part.mesh_data = create_cube_mesh(0.5, 0.5, 0.5)
            parts[str(idx)] = part

            # Position blocks in a grid
            grid_x = idx % 5
            grid_z = idx // 5
            part.cframe[0, 3] = grid_x * 1.5 - 3.0  # x offset
            part.cframe[2, 3] = grid_z * 1.5  # z offset

        return parts, motors

    def load_animation_data(self, anim_data: bytes) -> bool:
        """Load animation from raw bytes and setup rig."""
        return _animation_boundary(
            lambda: self._load_animation_data_impl(anim_data),
            message='Error loading animation',
            fallback=False,
            include_traceback=True,
        )

    def _load_animation_data_impl(self, anim_data: bytes) -> bool:
        """Parse animation data and configure the matching rig."""
        # Parse animation (handles both XML and binary RBXM)
        self.keyframes = load_animation_data(anim_data)
        if not self.keyframes:
            log_buffer.log('AnimationViewer', 'No keyframes found in animation data')
            return False

        # Retain angles between meshes, but cleanly exit FPS mode & reset distance
        if self.camera_mode == 'fps':
            self.camera_mode = 'orbit'
            self.rotation_x = self.cam_pitch
            self.rotation_y = self.cam_yaw
        self.zoom = 20.0

        self.duration = max(kf.time for kf in self.keyframes) if self.keyframes else 0

        # Detect rig type from animation pose names
        all_pose_names: set[str] = set()
        for kf in self.keyframes:
            all_pose_names.update(kf.pose_by_part_name.keys())

        # R6 uses Torso, R15 uses UpperTorso/LowerTorso
        if 'Torso' in all_pose_names and 'UpperTorso' not in all_pose_names:
            self.rig_type = 'R6'
        elif 'UpperTorso' in all_pose_names or 'LowerTorso' in all_pose_names:
            self.rig_type = 'R15'
        else:
            # Unsupported rig type - use placeholder blocks
            log_buffer.log(
                'AnimationViewer',
                'Unsupported animation rig type, using placeholder blocks',
            )
            self.rig_type = 'PLACEHOLDER'
            placeholder_parts, placeholder_motors = self._create_placeholder_rig(all_pose_names)
            self.parts = placeholder_parts
            self.motors = placeholder_motors
            self.duration = max(kf.time for kf in self.keyframes) if self.keyframes else 0
            self.root_ref = next(iter(placeholder_parts), '0')
            self.root_name = placeholder_parts[self.root_ref].name if placeholder_parts else 'Root'
            self.base_root_world = (
                placeholder_parts[self.root_ref].cframe.copy() if placeholder_parts else np.eye(4)
            )
            self.current_time = 0
            self.update()
            return True

        # Load rig
        rig_path = get_rig_path(self.rig_type)
        if not rig_path.exists():
            log_buffer.log('AnimationViewer', f'Rig file not found: {rig_path}')
            return False

        rig_parts, rig_motors = load_rig(str(rig_path))
        self.parts = rig_parts
        self.motors = rig_motors
        if not rig_parts:
            log_buffer.log('AnimationViewer', 'No parts found in rig')
            return False

        # Load meshes
        mesh_dir = get_mesh_dir()
        for part in rig_parts.values():
            # Try exact name first
            mesh_path = mesh_dir / f'{self.rig_type}{part.name}.obj'
            mesh = load_obj_mesh(str(mesh_path))
            if mesh is None:
                # R6 parts have spaces (e.g., "Left Arm" -> "R6Left Arm.obj")
                mesh_path = mesh_dir / f'{self.rig_type}{part.name.replace("_", " ")}.obj'
                mesh = load_obj_mesh(str(mesh_path))
            if mesh is None:
                # Try without any prefix manipulation
                for file in mesh_dir.glob(f'{self.rig_type}*.obj'):
                    if part.name.lower().replace(' ', '') in file.stem.lower().replace(' ', ''):
                        mesh = load_obj_mesh(str(file))
                        if mesh:
                            break
            if mesh is None:
                mesh = create_cube_mesh(*part.size)
            part.mesh_data = mesh

        # Setup root
        self.root_ref = pick_root_ref(rig_parts)
        self.root_name = rig_parts[self.root_ref].name
        self.base_root_world = rig_parts[self.root_ref].cframe.copy()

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

        # Update world transforms
        self._update_world_transforms()

        # Render parts using cached display lists
        for ref, part in self.parts.items():
            if not part.mesh_data:
                continue

            world_mat = self.world_transforms.get(ref)
            if world_mat is None:
                world_mat = part.cframe

            GL.glPushMatrix()

            # Apply world transform (transpose for OpenGL column-major)
            gl_mat = world_mat.T.flatten().tolist()
            GL.glMultMatrixf(gl_mat)

            # Color based on part
            if part.name.lower() == 'humanoidrootpart':
                GL.glColor4f(1.0, 0.2, 0.2, 0.5)
                GL.glEnable(GL.GL_BLEND)
                GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
            else:
                GL.glColor3f(0.82, 0.82, 0.84)
                GL.glDisable(GL.GL_BLEND)

            # Use display list for fast rendering
            dl = self._get_or_compile_display_list(ref, part.mesh_data)
            GL.glCallList(dl)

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

    def _update_world_transforms(self) -> None:
        """Update world transforms for all parts based on current animation frame."""
        if not self.keyframes or self.root_ref is None:
            return

        # Handle placeholder rigs (no hierarchy, just animate blocks independently)
        if self.rig_type == 'PLACEHOLDER':
            kf_a, kf_b, alpha = sample_keyframes(self.keyframes, self.current_time)

            # Interpolate poses
            pose: dict[str, FloatArray] = {}
            all_names = set(kf_a.pose_by_part_name.keys()) | set(kf_b.pose_by_part_name.keys())
            ident = mat_identity()

            for name in all_names:
                a = kf_a.pose_by_part_name.get(name)
                b = kf_b.pose_by_part_name.get(name)
                if a is None:
                    pose[name] = b if b is not None else ident
                elif b is None:
                    pose[name] = a
                else:
                    pose[name] = matrix_trs_lerp(a, b, alpha)

            # Apply pose to each part independently (no hierarchy)
            world: dict[PartRef, FloatArray] = {}
            for ref, part in self.parts.items():
                part_pose = pose.get(part.name, ident)
                world[ref] = mat_mul(part.cframe, part_pose)

            self.world_transforms = world
            return

        # Sample keyframes
        kf_a, kf_b, alpha = sample_keyframes(self.keyframes, self.current_time)

        # Interpolate poses
        pose: dict[str, FloatArray] = {}
        all_names = set(kf_a.pose_by_part_name.keys()) | set(kf_b.pose_by_part_name.keys())
        ident = mat_identity()

        for name in all_names:
            a = kf_a.pose_by_part_name.get(name)
            b = kf_b.pose_by_part_name.get(name)
            if a is None:
                pose[name] = b if b is not None else ident
            elif b is None:
                pose[name] = a
            else:
                pose[name] = matrix_trs_lerp(a, b, alpha)

        # Start with root
        root_pose = pose.get(self.root_name, ident)
        world: dict[PartRef, FloatArray] = {}
        if self.base_root_world is not None:
            world[self.root_ref] = mat_mul(self.base_root_world, root_pose)
        else:
            world[self.root_ref] = root_pose

        # Propagate through motor hierarchy (limited passes)
        rig_parts = self.parts
        motors = self.motors
        num_motors = len(motors)
        max_passes = min(num_motors + 2, 15)  # Limit iterations

        for _ in range(max_passes):
            changed = False
            for motor in motors:
                if motor.part0_ref not in world:
                    continue
                if motor.part1_ref in world:
                    continue  # Already computed
                child = rig_parts.get(motor.part1_ref)
                if child is None:
                    continue

                # Get child pose transform
                transform = pose.get(child.name, ident)

                # Calculate world transform: parent_world * C0 * pose * inv(C1)
                # Use cached c1_inv for performance
                part1_world = mat_mul(
                    mat_mul(mat_mul(world[motor.part0_ref], motor.c0), transform),
                    motor.c1_inv,
                )

                world[motor.part1_ref] = part1_world
                changed = True

            if not changed:
                break

        self.world_transforms = world

    def _compile_mesh_display_list(self, _part_ref: PartRef, mesh_data: MeshData) -> int:
        """Compile mesh into a display list for fast rendering."""
        dl = GL.glGenLists(1)
        GL.glNewList(dl, GL.GL_COMPILE)

        vertices = mesh_data['vertices']
        normals = mesh_data.get('normals')
        faces = mesh_data['faces']

        for face in faces:
            v_indices = face['v']
            n_indices = face.get('n')

            GL.glBegin(GL.GL_POLYGON)
            for i, v_idx in enumerate(v_indices):
                if 0 <= v_idx < len(vertices):
                    if normals is not None and n_indices and i < len(n_indices):
                        n_idx = n_indices[i]
                        if 0 <= n_idx < len(normals):
                            n = normals[n_idx]
                            GL.glNormal3f(n[0], n[1], n[2])
                    v = vertices[v_idx]
                    GL.glVertex3f(v[0], v[1], v[2])
            GL.glEnd()

        GL.glEndList()
        return dl

    def _get_or_compile_display_list(self, part_ref: PartRef, mesh_data: MeshData) -> int:
        """Get cached display list or compile a new one."""
        if part_ref not in self.display_lists:
            self.display_lists[part_ref] = self._compile_mesh_display_list(part_ref, mesh_data)
        return self.display_lists[part_ref]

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
        self.gl_widget.parts = {}
        self.gl_widget.motors = []
        self.gl_widget.keyframes = []
        self.gl_widget.current_time = 0
        self.gl_widget.duration = 0
        self.gl_widget.world_transforms = {}
        self.gl_widget.release_display_lists()
        self.gl_widget.update()

    def stop(self) -> None:
        """Stop playback."""
        self.is_playing = False
        self.timer.stop()
        self.play_pause_btn.setText(tr('ui.cache.animation_viewer.play'))
