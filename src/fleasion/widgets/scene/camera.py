"""A camera that orbits a target, or flies freely once the movement keys are pressed."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum, auto

from .movement_keys import (
    KEY_BACKWARD,
    KEY_DOWN,
    KEY_FAST,
    KEY_FORWARD,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_SLOW,
    KEY_UP,
    MovementKey,
)

type Vector = tuple[float, float, float]

# Degrees turned per pixel of mouse drag, and per second of auto-rotation
_DRAG_DEGREES = 0.5
_AUTO_ROTATE_DEGREES = 62.5

# Ticks are scaled to a 62.5 Hz step, so speeds read as units per tick
_TICK_RATE = 62.5

# Each wheel notch moves the orbit this fraction closer, and the distance
# stays within these multiples of the framing's distance
_ZOOM_PER_NOTCH = 0.9
_ZOOM_RANGE = (0.02, 10.0)


class CameraMode(Enum):
    """How the camera moves."""

    ORBIT = auto()
    """Turning around the framing's target, at a distance."""

    FLY = auto()
    """Moving freely with the movement keys, looking where the mouse drags."""


@dataclass(frozen=True, slots=True)
class Framing:
    """Where a scene's camera starts, and the floor and projection that suit its size."""

    target: Vector = (0.0, 0.0, 0.0)
    """The point the orbit turns around."""

    distance: float = 5.0
    """The orbit's starting distance from the target."""

    pitch: float = 20.0
    """The starting angle above the target, in degrees."""

    yaw: float = -30.0
    """The starting angle around the target, in degrees."""

    fov: float = 45.0
    """The vertical field of view, in degrees."""

    far: float = 100.0
    """The far clipping distance."""

    fly_speed: float = 0.05
    """How far the flying camera moves each tick."""

    grid_size: float = 2.0
    """How far the floor grid reaches from the origin along each axis."""

    grid_step: float = 0.25
    """The spacing of the floor grid's lines."""

    floor: float = -1.0
    """The height of the floor grid."""


def _forward(pitch: float, yaw: float) -> Vector:
    """The direction a camera at these angles, in radians, looks along."""
    return (
        math.cos(pitch) * math.sin(yaw),
        -math.sin(pitch),
        -math.cos(pitch) * math.cos(yaw),
    )


def _wrapped(degrees: float) -> float:
    """An angle in degrees, wrapped to -180 through 180."""
    degrees %= 360.0
    return degrees - 360.0 if degrees > 180.0 else degrees


class Camera:
    """The camera of a scene viewport, orbiting or flying."""

    def __init__(self, framing: Framing | None = None) -> None:
        self.framing = framing or Framing()
        self.mode = CameraMode.ORBIT
        self.pitch = self.framing.pitch
        self.yaw = self.framing.yaw
        self.distance = self.framing.distance
        self.position: Vector = (0.0, 0.0, 0.0)
        self.auto_rotate = False

    def reset(self) -> None:
        """Orbit from the framing's starting place."""
        self.mode = CameraMode.ORBIT
        self.pitch = self.framing.pitch
        self.yaw = self.framing.yaw
        self.distance = self.framing.distance

    def frame(self, framing: Framing) -> None:
        """Orbit a new scene, keeping the angles if it is framed the same way.

        A scene framed differently, such as an animation after a mesh, starts
        from its own angles instead.
        """
        same_kind = framing == self.framing
        self.framing = framing
        if not same_kind:
            self.reset()
            return
        self.mode = CameraMode.ORBIT
        self.distance = framing.distance

    def drag(self, dx: float, dy: float) -> None:
        """Turn the camera by a mouse drag of some pixels."""
        self.pitch += dy * _DRAG_DEGREES
        self.yaw += dx * _DRAG_DEGREES

    def scroll(self, notches: float) -> None:
        """Zoom the orbit, or fly forward, by wheel notches."""
        if self.mode is CameraMode.ORBIT:
            low, high = _ZOOM_RANGE
            distance = self.distance * _ZOOM_PER_NOTCH**notches
            base = self.framing.distance
            self.distance = max(base * low, min(base * high, distance))
            return
        forward = _forward(math.radians(self.pitch), math.radians(self.yaw))
        self._move(forward, self.framing.fly_speed * 5.0 * notches)

    def fly(self) -> None:
        """Start flying from where the orbit has the camera, looking the same way."""
        if self.mode is CameraMode.FLY:
            return
        self.mode = CameraMode.FLY
        self.auto_rotate = False
        self.pitch = _wrapped(self.pitch)
        self.yaw = _wrapped(self.yaw)
        pitch = math.radians(self.pitch)
        yaw = math.radians(self.yaw)
        tx, ty, tz = self.framing.target
        self.position = (
            tx - self.distance * math.cos(pitch) * math.sin(yaw),
            ty + self.distance * math.sin(pitch),
            tz + self.distance * math.cos(pitch) * math.cos(yaw),
        )

    def tick(self, dt: float, keys: frozenset[MovementKey], *, descend: bool) -> bool:
        """Advance auto-rotation or flight by some seconds, and tell whether the view moved.

        Parameters
        ----------
        dt
            Seconds since the last tick.
        keys
            The movement keys held down.
        descend
            Whether the down key may move the camera, which it may not while a
            modifier such as Ctrl is held.
        """
        if self.mode is CameraMode.ORBIT:
            if self.auto_rotate:
                self.yaw += _AUTO_ROTATE_DEGREES * dt
            return self.auto_rotate

        speed = self.framing.fly_speed * dt * _TICK_RATE
        if KEY_FAST in keys:
            speed *= 3.0
        if KEY_SLOW in keys:
            speed *= 0.33
        pitch = math.radians(self.pitch)
        yaw = math.radians(self.yaw)
        forward = _forward(pitch, yaw)
        right = (math.cos(yaw), 0.0, math.sin(yaw))
        up = (0.0, 1.0, 0.0)
        moves: tuple[tuple[bool, Vector, float], ...] = (
            (KEY_FORWARD in keys, forward, speed),
            (KEY_BACKWARD in keys, forward, -speed),
            (KEY_LEFT in keys, right, -speed),
            (KEY_RIGHT in keys, right, speed),
            (KEY_UP in keys, up, speed),
            (KEY_DOWN in keys and descend, up, -speed),
        )
        moved = False
        for held, direction, distance in moves:
            if held:
                self._move(direction, distance)
                moved = True
        return moved

    def _move(self, direction: Vector, distance: float) -> None:
        """Move the flying camera some distance along a direction."""
        x, y, z = self.position
        dx, dy, dz = direction
        self.position = (x + dx * distance, y + dy * distance, z + dz * distance)
