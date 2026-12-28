"""The 3D preview's keys, options and resolution."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from fleasion.widgets.scene import movement_keys
from fleasion.widgets.scene.movement_keys import (
    KEY_BACKWARD,
    KEY_DOWN,
    KEY_FAST,
    KEY_FORWARD,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_SLOW,
    KEY_UP,
    movement_key_from_scan_and_qt_key,
)
from fleasion.widgets.scene.view import SceneView

if TYPE_CHECKING:
    from fleasion.widgets.scene.movement_keys import MovementKey

_MOVES: tuple[MovementKey, ...] = (
    KEY_FORWARD,
    KEY_LEFT,
    KEY_BACKWARD,
    KEY_RIGHT,
    KEY_SLOW,
    KEY_FAST,
    KEY_UP,
    KEY_DOWN,
)


@pytest.fixture(autouse=True)
def _app() -> QApplication:
    return cast('QApplication', QApplication.instance() or QApplication([]))


#
# Keys
#


@pytest.mark.parametrize(
    ('platform', 'scan_codes', 'right_shift', 'other_keys'),
    [
        (
            'win32',
            (0x11, 0x1E, 0x1F, 0x20, 0x10, 0x12, 0x39, 0x2A),
            0x36,
            {
                0x2C: Qt.Key.Key_W,
                0x19: Qt.Key.Key_P,
                0x26: Qt.Key.Key_L,
                0x32: Qt.Key.Key_M,
                0x18: Qt.Key.Key_O,
            },
        ),
        (
            'linux',
            (25, 38, 39, 40, 24, 26, 65, 50),
            62,
            {
                52: Qt.Key.Key_W,
                17: Qt.Key.Key_8,
                30: Qt.Key.Key_U,
                31: Qt.Key.Key_I,
                57: Qt.Key.Key_N,
            },
        ),
    ],
)
def test_only_the_movement_keys_move_the_camera(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    scan_codes: tuple[int, ...],
    right_shift: int,
    other_keys: dict[int, Qt.Key],
) -> None:
    monkeypatch.setattr(movement_keys.sys, 'platform', platform)

    # The key's place decides, whatever letter the layout puts there
    unknown = int(Qt.Key.Key_unknown)
    assert tuple(movement_key_from_scan_and_qt_key(code, unknown) for code in scan_codes) == _MOVES
    assert movement_key_from_scan_and_qt_key(right_shift, int(Qt.Key.Key_Shift)) == KEY_DOWN
    for code, key in other_keys.items():
        assert movement_key_from_scan_and_qt_key(code, int(key)) is None

    # A synthetic key press has no place
    assert movement_key_from_scan_and_qt_key(0, int(Qt.Key.Key_W)) == KEY_FORWARD


def test_keys_go_by_name_where_there_are_no_scan_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(movement_keys.sys, 'platform', 'darwin')

    assert movement_key_from_scan_and_qt_key(1, int(Qt.Key.Key_W)) == KEY_FORWARD
    assert movement_key_from_scan_and_qt_key(1, int(Qt.Key.Key_P)) is None


def test_flying_unticks_auto_rotate() -> None:
    view = SceneView()
    (auto_rotate, *_others) = view.options_menu.actions()
    auto_rotate.trigger()
    assert view.viewport.camera.auto_rotate

    press = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_W, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(view.viewport, press)
    assert not auto_rotate.isChecked()

    # One click turns it back on
    auto_rotate.trigger()
    assert view.viewport.camera.auto_rotate
    view.deleteLater()


#
# Scaled screens
#


def test_the_scene_renders_at_the_screen_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    view = SceneView()
    viewport = view.viewport
    viewport.resize(200, 150)
    sizes: list[tuple[int, int]] = []

    class _Context:
        def makeCurrent(self, _surface: object) -> bool:
            return True

        def doneCurrent(self) -> None: ...

    def ensure_fbo(width: int, height: int) -> None:
        sizes.append((width, height))

    monkeypatch.setattr(viewport, '_ensure_context', lambda: True)
    monkeypatch.setattr(viewport, '_gl_context', _Context())
    monkeypatch.setattr(viewport, '_gl_surface', object())
    monkeypatch.setattr(viewport, '_ensure_fbo', ensure_fbo)
    monkeypatch.setattr(viewport, 'devicePixelRatioF', lambda: 1.5)

    with pytest.raises(RuntimeError, match='framebuffer was not initialized'):
        viewport._render_to_image()  # pyright: ignore[reportPrivateUsage]

    assert sizes == [(300, 225)]
    monkeypatch.undo()
    view.deleteLater()


_DRAW_ON_A_SCALED_SCREEN = """
import sys
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication
from fleasion.widgets.preview.image_preview import ImagePreviewLabel

app = QApplication([])
stripes = QImage(400, 400, QImage.Format.Format_RGB32)
for x in range(400):
    for y in range(400):
        stripes.setPixelColor(x, y, QColor('white' if x % 2 else 'black'))
label = ImagePreviewLabel(fit_height=sys.argv[1] == 'True')
label.resize(200, 200)
label.show()
label.set_image(QPixmap.fromImage(stripes))
shown = label.grab().toImage()
print(shown.width(), label.height(), *(shown.pixelColor(x, 200).red() for x in range(200, 204)))
"""


@pytest.mark.parametrize('fit_height', [True, False])
def test_images_are_scaled_to_the_screen_resolution(*, fit_height: bool) -> None:
    """Stripes a pixel wide blur into gray unless the image is drawn at full resolution."""
    result = subprocess.run(
        [sys.executable, '-c', _DRAW_ON_A_SCALED_SCREEN, str(fit_height)],
        env={**os.environ, 'QT_SCALE_FACTOR': '2'},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    assert result.stdout.split() == ['400', '200', '0', '255', '0', '255']
