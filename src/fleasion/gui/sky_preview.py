"""The skybox as it looks in Roblox, or as a cube from outside, built from the six faces on disk."""

from __future__ import annotations

import hashlib
from functools import partial
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from fleasion.localization import tr
from fleasion.modifications.dds_to_png import decode_texture
from fleasion.utils.qt.jobs import Jobs
from fleasion.widgets.scene.sky import SkyFace, SkyViewport

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from libfleasion.texture import RgbaImage
    from PySide6.QtWidgets import QWidget

    from fleasion.modifications.manager import ModificationManager

    type _Loaded = tuple[bytes, RgbaImage | None]

_MAX_FACE_SIZE = 2048
"""The most pixels kept along a side of a face, which is more than a screen shows of one."""

_RELOAD_DELAY_MS = 100

_BUTTON_ROWS: Final = (
    (SkyFace.FRONT, SkyFace.BACK, SkyFace.LEFT),
    (SkyFace.RIGHT, SkyFace.UP, SkyFace.DOWN),
)


def _load_face(read: Callable[[], bytes | None], known_digest: bytes | None) -> _Loaded | None:
    """Read and decode a face, or return None when it is the one already known."""
    data = read()
    digest = hashlib.sha256(data or b'').digest()
    if digest == known_digest:
        return None
    if data is None:
        return digest, None
    image = decode_texture(data)
    width, height = min(image.width, _MAX_FACE_SIZE), min(image.height, _MAX_FACE_SIZE)
    if (width, height) != (image.width, image.height):
        image = image.resize(width, height)
    return digest, image


class SkyPreviewDialog(QDialog):
    """A window to look around in the skybox or turn it as a cube, which follows changes made to its faces.

    Parameters
    ----------
    manager
        The modifications, whose changes to files are shown as they happen.
    names
        What to call each face.
    read
        Reads the current file of a face, or returns None without one. It runs on a thread.
    parent
        The window to stay above.
    """

    def __init__(
        self,
        manager: ModificationManager,
        names: Mapping[SkyFace, str],
        read: Callable[[SkyFace], bytes | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._names = names
        self._read = read
        self._jobs = Jobs(self)
        self._digests: dict[SkyFace, bytes] = {}
        self._loading: set[SkyFace] = set()
        self._unreadable: set[SkyFace] = set()
        self.setWindowTitle(tr('sky_preview.title'))
        self.resize(800, 640)

        self.viewport = SkyViewport()
        self.viewport.face_changed.connect(self._show_status)
        self._status = QLabel()
        self._status.setWordWrap(True)
        reset_button = QPushButton(tr('ui.cache.scene.reset_view'), autoDefault=False)
        reset_button.clicked.connect(self.viewport.reset_view)
        self._outside_button = QPushButton(tr('sky_preview.view_outside'), autoDefault=False)
        self._outside_button.clicked.connect(self._toggle_outside)
        bar = QHBoxLayout()
        bar.addWidget(self._status, 1)
        bar.addWidget(self._outside_button)
        bar.addWidget(reset_button)
        face_buttons = QGridLayout()
        for row, row_faces in enumerate(_BUTTON_ROWS):
            for column, face in enumerate(row_faces):
                button = QPushButton(names[face], autoDefault=False)
                button.clicked.connect(partial(self._look_at, face))
                face_buttons.addWidget(button, row, column)
        layout = QVBoxLayout(self)
        layout.addWidget(self.viewport, 1)
        layout.addLayout(face_buttons)
        layout.addLayout(bar)

        # Applying one image to every face reports six changes in a row
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(_RELOAD_DELAY_MS)
        self._reload_timer.timeout.connect(self.reload)
        manager.entry_status_changed.connect(self._on_entry_changed)
        self.reload()

    def reload(self) -> None:
        """Read every face again, and show those that changed."""
        self._jobs.advance()
        self._loading = set(SkyFace)
        for face in SkyFace:
            self._jobs.run(
                partial(_load_face, partial(self._read, face), self._digests.get(face)),
                partial(self._on_loaded, face),
                partial(self._on_failed, face),
            )
        self._show_status()

    @override
    def done(self, arg__1: int) -> None:
        """Drop the faces still loading as the window closes."""
        self._reload_timer.stop()
        self._jobs.advance()
        super().done(arg__1)

    def _look_at(self, face: SkyFace, _checked: bool = False) -> None:
        self.viewport.look_at(face)

    def _toggle_outside(self) -> None:
        outside = not self.viewport.outside
        self.viewport.set_outside(outside)
        self._outside_button.setText(
            tr('sky_preview.view_inside') if outside else tr('sky_preview.view_outside')
        )
        self._show_status()

    def _on_entry_changed(self, _entry_id: str, _status: str, _error: str) -> None:
        # Hidden once closed, until Qt deletes it
        if self.isVisible():
            self._reload_timer.start()

    def _on_loaded(self, face: SkyFace, loaded: _Loaded | None) -> None:
        if loaded is not None:
            self._digests[face], image = loaded
            self._show_face(face, image)
        self._finish(face)

    def _on_failed(self, face: SkyFace, _error: str) -> None:
        self._digests.pop(face, None)
        self._show_face(face, None)
        self._finish(face)

    def _show_face(self, face: SkyFace, image: RgbaImage | None) -> None:
        self.viewport.set_face(face, image)
        if image is None:
            self._unreadable.add(face)
        else:
            self._unreadable.discard(face)

    def _finish(self, face: SkyFace) -> None:
        self._loading.discard(face)
        self._show_status()

    def _show_status(self) -> None:
        lines = [
            tr('sky_preview.looking_at', value0=self._names[self.viewport.face]),
            tr('sky_preview.controls_outside')
            if self.viewport.outside
            else tr('sky_preview.controls'),
        ]
        if self._loading:
            lines[0] = tr('ui.cache.cache_viewer.loading')
        elif self._unreadable:
            names = ', '.join(self._names[face] for face in SkyFace if face in self._unreadable)
            lines.append(tr('sky_preview.unreadable', value0=names))
        self._status.setText('\n'.join(lines))
