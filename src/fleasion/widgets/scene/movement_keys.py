"""Keyboard helpers for OpenGL FPS camera controls."""

import sys
from typing import TYPE_CHECKING, Final, Literal

from PySide6.QtCore import Qt

if TYPE_CHECKING:
    from PySide6.QtGui import QKeyEvent

MovementKey = Literal[
    'forward',
    'left',
    'backward',
    'right',
    'slow',
    'fast',
    'up',
    'down',
]

KEY_FORWARD: MovementKey = 'forward'
KEY_LEFT: MovementKey = 'left'
KEY_BACKWARD: MovementKey = 'backward'
KEY_RIGHT: MovementKey = 'right'
KEY_SLOW: MovementKey = 'slow'
KEY_FAST: MovementKey = 'fast'
KEY_UP: MovementKey = 'up'
KEY_DOWN: MovementKey = 'down'

WASD_MOVEMENT_KEYS = frozenset(
    (KEY_FORWARD, KEY_LEFT, KEY_BACKWARD, KEY_RIGHT),
)
VERTICAL_MOVEMENT_KEYS = frozenset((KEY_UP, KEY_DOWN))

# Scan codes name a key's place, so the controls stay put on any keyboard layout.
# Each platform numbers them its own way, and the numbers mean other keys elsewhere
_WINDOWS_SCAN_CODES: Final[dict[int, MovementKey]] = {
    0x11: KEY_FORWARD,
    0x1E: KEY_LEFT,
    0x1F: KEY_BACKWARD,
    0x20: KEY_RIGHT,
    0x10: KEY_SLOW,
    0x12: KEY_FAST,
    0x39: KEY_UP,
    0x2A: KEY_DOWN,
    0x36: KEY_DOWN,
}

_XKB_SCAN_CODES: Final[dict[int, MovementKey]] = {
    25: KEY_FORWARD,
    38: KEY_LEFT,
    39: KEY_BACKWARD,
    40: KEY_RIGHT,
    24: KEY_SLOW,
    26: KEY_FAST,
    65: KEY_UP,
    50: KEY_DOWN,
    62: KEY_DOWN,
}

_MOVEMENT_KEY_BY_SCAN_CODE: Final[dict[str, dict[int, MovementKey]]] = {
    'win32': _WINDOWS_SCAN_CODES,
    'linux': _XKB_SCAN_CODES,
}
"""The scan codes of each platform that has them. macOS reports none, so its keys go by name."""

_MOVEMENT_KEY_BY_QT_KEY: dict[int, MovementKey] = {
    int(Qt.Key.Key_W): KEY_FORWARD,
    int(Qt.Key.Key_A): KEY_LEFT,
    int(Qt.Key.Key_S): KEY_BACKWARD,
    int(Qt.Key.Key_D): KEY_RIGHT,
    int(Qt.Key.Key_Q): KEY_SLOW,
    int(Qt.Key.Key_E): KEY_FAST,
    int(Qt.Key.Key_Space): KEY_UP,
    int(Qt.Key.Key_Shift): KEY_DOWN,
}


def movement_key_from_scan_and_qt_key(
    scan_code: int,
    qt_key: int,
) -> MovementKey | None:
    """Return the normalized FPS movement key for a Qt key event."""
    scan_codes = _MOVEMENT_KEY_BY_SCAN_CODE.get(sys.platform)

    # A key's name differs between layouts, so it only counts when its place is unknown,
    # as for a synthetic key press
    if scan_codes is None or not scan_code:
        return _MOVEMENT_KEY_BY_QT_KEY.get(qt_key)
    return scan_codes.get(scan_code)


def movement_key_from_event(event: QKeyEvent) -> MovementKey | None:
    """Return the normalized FPS movement key for a Qt key event."""
    return movement_key_from_scan_and_qt_key(
        event.nativeScanCode(),
        event.key(),
    )
