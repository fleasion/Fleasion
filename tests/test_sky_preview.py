# pyright: reportPrivateUsage=false
"""The skybox preview: how its faces fit together, what it draws, and when it loads them."""

from __future__ import annotations

import io
import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from libfleasion.texture import RgbaImage, TextureError
from PIL import Image
from PySide6.QtCore import QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from fleasion.gui import modifications_tab, sky_preview
from fleasion.gui.modifications_tab import SKYBOX_FACES, ModificationsTab
from fleasion.gui.sky_preview import SkyPreviewDialog
from fleasion.localization import tr
from fleasion.modifications import manager as modifications_manager
from fleasion.modifications.dds_to_png import decode_texture
from fleasion.modifications.manager import ModificationManager
from fleasion.widgets.scene.sky import SkyFace, SkyViewport, face_point, face_toward
from tests.modification_fakes import use_config_folder
from tests.waiting import process_events_until

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.usefixtures('qapp')

_COLORS = {
    SkyFace.FRONT: (255, 0, 0),
    SkyFace.BACK: (0, 255, 0),
    SkyFace.LEFT: (0, 0, 255),
    SkyFace.RIGHT: (255, 255, 0),
    SkyFace.UP: (0, 255, 255),
    SkyFace.DOWN: (255, 0, 255),
}


def _edge(face: SkyFace, edge: str, along: float) -> tuple[float, float, float]:
    """A point on an edge of a face's image, from its left or top end."""
    u, v = {
        'top': (along, 0.0),
        'bottom': (along, 1.0),
        'left': (0.0, along),
        'right': (1.0, along),
    }[edge]
    return face_point(face, u, v)


def _image(color: tuple[int, ...], size: tuple[int, int] = (4, 4)) -> bytes:
    data = io.BytesIO()
    Image.new('RGB' if len(color) == 3 else 'RGBA', size, color).save(data, 'PNG')
    return data.getvalue()


#
# Layout
#


@pytest.mark.parametrize(
    ('face', 'edge', 'other', 'other_edge', 'reversed_'),
    [
        # Measured on Roblox's own sky512 files, whose pixels match only along these edges
        ('rt', 'right', 'ft', 'left', False),
        ('ft', 'right', 'lf', 'left', False),
        ('lf', 'right', 'bk', 'left', False),
        ('bk', 'right', 'rt', 'left', False),
        ('up', 'top', 'lf', 'top', True),
        ('up', 'bottom', 'rt', 'top', False),
        ('up', 'left', 'bk', 'top', False),
        ('up', 'right', 'ft', 'top', True),
        ('dn', 'top', 'rt', 'bottom', False),
        ('dn', 'bottom', 'lf', 'bottom', True),
        ('dn', 'left', 'bk', 'bottom', True),
        ('dn', 'right', 'ft', 'bottom', False),
    ],
)
def test_faces_meet_where_those_of_roblox_do(
    face: str, edge: str, other: str, other_edge: str, *, reversed_: bool
) -> None:
    for along in (0.0, 0.25, 1.0):
        assert _edge(SkyFace(face), edge, along) == _edge(
            SkyFace(other), other_edge, 1.0 - along if reversed_ else along
        )


@pytest.mark.parametrize('face', SkyFace)
def test_images_are_not_mirrored_from_inside(face: SkyFace) -> None:
    left, top, middle = (face_point(face, *at) for at in ((0, 0.5), (0.5, 0), (0.5, 0.5)))
    rx, ry, rz = (m - l for m, l in zip(middle, left, strict=True))
    ux, uy, uz = (t - m for t, m in zip(top, middle, strict=True))
    toward_viewer = (ry * uz - rz * uy, rz * ux - rx * uz, rx * uy - ry * ux)
    assert toward_viewer == tuple(-value for value in middle)


def test_the_face_in_view_follows_the_camera() -> None:
    around = [face_toward(yaw, 0) for yaw in (0, 90, 180, 270)]
    assert around == [SkyFace.FRONT, SkyFace.LEFT, SkyFace.BACK, SkyFace.RIGHT]
    assert face_toward(30, -80) is SkyFace.UP
    assert face_toward(30, 80) is SkyFace.DOWN


#
# Viewport
#


@pytest.fixture
def viewport(opened: list[QWidget]) -> SkyViewport:
    widget = SkyViewport()
    opened.append(widget)
    widget.resize(200, 150)
    return widget


@pytest.mark.parametrize('outside', [False, True])
def test_each_face_is_drawn_where_the_camera_finds_it(
    viewport: SkyViewport, *, outside: bool
) -> None:
    try:
        usable = viewport.makeCurrent()
    except RuntimeError:
        usable = False
    if not usable:
        pytest.skip('There is no OpenGL here')
    viewport.doneCurrent()

    for face, color in _COLORS.items():
        # An image without opacity is still a solid sky
        viewport.set_face(face, decode_texture(_image((*color, 0))))
    viewport.set_outside(outside)
    for face in SkyFace:
        viewport.look_at(face)
        assert viewport.face is face
        pixel = viewport.grab().toImage().pixelColor(100, 75)
        assert (pixel.red(), pixel.green(), pixel.blue()) == _COLORS[viewport.face]


def test_dragging_turns_the_view_and_stops_at_the_top(viewport: SkyViewport) -> None:
    seen: list[SkyFace] = []
    viewport.face_changed.connect(lambda: seen.append(viewport.face))
    viewport.show()

    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=QPoint(0, 75))
    QTest.mouseMove(viewport, QPoint(190, 75))
    assert viewport.yaw == pytest.approx(57)
    assert seen == [SkyFace.LEFT]

    for _ in range(4):
        QTest.mouseMove(viewport, QPoint(190, 140))
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=QPoint(190, 140))
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=QPoint(190, 0))
    QTest.mouseMove(viewport, QPoint(190, 149))
    viewport._look(viewport.yaw, viewport.pitch + 500)
    assert viewport.pitch == 90
    assert viewport.face is SkyFace.DOWN

    viewport.zoom = 0.5
    viewport.reset_view()
    assert (viewport.yaw, viewport.pitch, viewport.zoom) == (0, 0, 1)
    assert viewport.face is SkyFace.FRONT


def test_the_cube_follows_the_mouse_from_outside(viewport: SkyViewport) -> None:
    viewport.look_at(SkyFace.LEFT)
    viewport.set_outside(outside=True)
    assert viewport.face is SkyFace.LEFT
    yaw, pitch = viewport.yaw, viewport.pitch

    # Dragging the near side away to the right and down brings in what is left of it and above
    viewport.show()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    QTest.mouseMove(viewport, QPoint(30, 20))
    assert viewport.yaw == pytest.approx(yaw - 10)
    assert viewport.pitch == pytest.approx(pitch - 5)


def test_scrolling_zooms_within_limits(viewport: SkyViewport) -> None:
    def scroll(notches: int) -> None:
        event = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(),
            QPoint(0, 120 * notches),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,  # ruff: ignore[boolean-positional-value-in-call] - Qt API
        )
        QApplication.sendEvent(viewport, event)

    scroll(1)
    assert viewport.zoom == pytest.approx(0.9)
    scroll(100)
    assert viewport.zoom == pytest.approx(0.3)
    scroll(-100)
    assert viewport.zoom == pytest.approx(1.4)


#
# Decoding
#


def test_every_kind_of_texture_file_decodes() -> None:
    dds = io.BytesIO()
    Image.new('RGBA', (8, 4), (10, 20, 30, 255)).save(dds, 'DDS')
    for data in (dds.getvalue(), b'header' + dds.getvalue()):
        image = decode_texture(data)
        assert (image.width, image.height) == (8, 4)
        assert image.pixels[:4] == bytes((10, 20, 30, 255))
    assert decode_texture(_image((1, 2, 3))).pixels[:4] == bytes((1, 2, 3, 255))
    with pytest.raises(TextureError):
        decode_texture(b'not an image')


#
# Dialog
#


class _Manager(QObject):
    entry_status_changed = Signal(str, str, str)


class _Faces:
    """The files of a skybox, and every image a viewport was given of them."""

    def __init__(self) -> None:
        self.files: dict[SkyFace, bytes | None] = {f: _image(c) for f, c in _COLORS.items()}
        self.shown: list[tuple[SkyFace, RgbaImage | None]] = []


@pytest.fixture
def faces(monkeypatch: pytest.MonkeyPatch) -> _Faces:
    faces = _Faces()

    def set_face(_viewport: SkyViewport, face: SkyFace, image: RgbaImage | None) -> None:
        faces.shown.append((face, image))

    monkeypatch.setattr(SkyViewport, 'set_face', set_face)
    return faces


@pytest.fixture
def open_dialog(opened: list[QWidget], faces: _Faces) -> Callable[[_Manager], SkyPreviewDialog]:
    def build(manager: _Manager) -> SkyPreviewDialog:
        names = {face: face.name for face in SkyFace}
        dialog = SkyPreviewDialog(
            cast('ModificationManager', manager), names, lambda face: faces.files[face]
        )
        opened.append(dialog)
        dialog.show()
        process_events_until(lambda: not dialog._loading)
        return dialog

    return build


def _status(dialog: SkyPreviewDialog) -> str:
    return '\n'.join(label.text() for label in dialog.findChildren(QLabel))


def test_dialog_shows_every_face_and_names_the_one_in_view(
    faces: _Faces, open_dialog: Callable[[_Manager], SkyPreviewDialog]
) -> None:
    dialog = open_dialog(_Manager())
    assert {face for face, image in faces.shown if image is not None} == set(SkyFace)
    assert tr('sky_preview.looking_at', value0='FRONT') in _status(dialog)
    dialog.viewport._look(90, 0)
    assert tr('sky_preview.looking_at', value0='LEFT') in _status(dialog)


def test_dialog_buttons_choose_the_face_and_the_side(
    open_dialog: Callable[[_Manager], SkyPreviewDialog],
) -> None:
    dialog = open_dialog(_Manager())

    def click(text: str) -> None:
        next(b for b in dialog.findChildren(QPushButton) if b.text() == text).click()

    click('UP')
    assert tr('sky_preview.looking_at', value0='UP') in _status(dialog)
    click(tr('sky_preview.view_outside'))
    assert dialog.viewport.outside
    assert dialog.viewport.face is SkyFace.UP
    assert tr('sky_preview.controls_outside') in _status(dialog)
    click(tr('sky_preview.view_inside'))
    assert not dialog.viewport.outside
    assert tr('sky_preview.controls') in _status(dialog)


def test_dialog_names_faces_it_cannot_show(
    faces: _Faces, open_dialog: Callable[[_Manager], SkyPreviewDialog]
) -> None:
    faces.files[SkyFace.LEFT] = None
    faces.files[SkyFace.UP] = b'damaged'
    dialog = open_dialog(_Manager())
    assert tr('sky_preview.unreadable', value0='LEFT, UP') in _status(dialog)


def test_dialog_follows_changes_and_reloads_only_changed_faces(
    faces: _Faces, open_dialog: Callable[[_Manager], SkyPreviewDialog]
) -> None:
    manager = _Manager()
    dialog = open_dialog(manager)
    faces.shown.clear()

    faces.files[SkyFace.BACK] = _image((9, 9, 9))
    for _ in range(6):
        manager.entry_status_changed.emit('id', 'applied', '')
    process_events_until(lambda: bool(faces.shown) and not dialog._loading)
    assert [face for face, _ in faces.shown] == [SkyFace.BACK]

    dialog.close()
    manager.entry_status_changed.emit('id', 'applied', '')
    assert not dialog._reload_timer.isActive()


def test_huge_faces_are_made_smaller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sky_preview, '_MAX_FACE_SIZE', 8)
    loaded = sky_preview._load_face(lambda: _image((1, 2, 3), (32, 4)), None)
    assert loaded is not None
    _, image = loaded
    assert image is not None
    assert (image.width, image.height) == (8, 4)


def test_button_opens_one_window_over_the_installed_faces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: list[QWidget], faces: _Faces
) -> None:
    install = tmp_path / 'install'
    for _, target in SKYBOX_FACES:
        file = install.joinpath(*target.replace('\\', '/').split('/'))
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(_image(_COLORS[SkyFace(target[-6:-4])]))
    use_config_folder(monkeypatch, tmp_path)
    monkeypatch.setattr(modifications_manager, '_find_roblox_dirs', lambda: [install])
    tab = ModificationsTab(ModificationManager())
    opened.append(tab)

    button = next(
        b for b in tab.findChildren(QPushButton) if b.text() == tr('sky_preview.title')
    )
    button.click()
    (dialog,) = tab.findChildren(SkyPreviewDialog)
    dialog.showMinimized()
    button.click()
    assert tab.findChildren(SkyPreviewDialog) == [dialog]
    assert not dialog.isMinimized()
    process_events_until(lambda: not dialog._loading)
    shown = {face: image.pixels[:3] for face, image in faces.shown if image is not None}
    assert shown == {face: bytes(color) for face, color in _COLORS.items()}

    dialog.close()
    assert tab._sky_preview is None


def test_a_face_without_a_file_shows_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_config_folder(monkeypatch, tmp_path)
    monkeypatch.setattr(modifications_manager, '_find_roblox_dirs', lambda: [tmp_path])

    def original(target_path: str, _roblox_dir: Path) -> bytes:
        return target_path.encode()

    monkeypatch.setattr(modifications_tab, 'read_current_platform_original_asset', original)
    _, target = SKYBOX_FACES[0]
    data = modifications_tab._read_installed_file(ModificationManager(), target)
    assert data == target.encode()
