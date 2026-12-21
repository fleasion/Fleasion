"""The texture pack preview: each of a pack's maps, loaded one by one."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QScrollArea, QVBoxLayout, QWidget

from fleasion.cache.preview.texture_pack import read_pack
from fleasion.localization import tr
from fleasion.utils.qt.clipboard import copy_pixmap_to_clipboard
from fleasion.utils.qt.jobs import Jobs
from fleasion.widgets.preview.image_preview import ImagePreviewLabel
from fleasion.widgets.text import style_text
lazy from libfleasion import texture

if TYPE_CHECKING:
    from fleasion.cache.preview.texture_pack import PackMap, TextureSource

# Small maps are scaled up, unfiltered, to at least this on their shorter side
_MIN_MAP_SIZE = 512

# Enough for a whole pack to load at once beside one just left, while clicking
# through many packs never piles up threads
_MAX_DOWNLOADS = 12


@dataclass(slots=True)
class _MapSlot:
    """One map of the pack on show, its label, and what the context menu copies of it."""

    map: PackMap
    label: ImagePreviewLabel
    pixmap: QPixmap | None = None
    hash: str = ''


def _load_map(source: TextureSource, map_id: str) -> tuple[QImage, str]:
    """Fetch and decode a map, off the GUI thread: its image, and the cache's hash of it."""
    fetched = source(map_id)
    return _scaled_image(fetched.data), fetched.hash


def _scaled_image(data: bytes) -> QImage:
    """A map's image, scaled up without filtering when it is small."""
    # QImage reads the pixels in place, so what is returned is always a copy
    image = texture.decode_image(data)
    qimage = QImage(image.pixels, image.width, image.height, QImage.Format.Format_RGBA8888)
    if image.width < _MIN_MAP_SIZE or image.height < _MIN_MAP_SIZE:
        scale = max(_MIN_MAP_SIZE / image.width, _MIN_MAP_SIZE / image.height)
        return qimage.scaled(
            int(image.width * scale),
            int(image.height * scale),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
    return qimage.copy()


class TexturePackPage(QScrollArea):
    """Each map of a texture pack under a header naming it and the slot it replaces."""

    export_slots_requested = Signal(str)
    """Asks to export the pack's captured per-slot KTX2 files, with the pack's asset ID."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)

        # The maps scale with the width, so a scroll bar that comes and goes can
        # make them just short enough to need none, then too tall again, forever
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)

        self._jobs = Jobs(self, limit=_MAX_DOWNLOADS)
        self._slots: list[_MapSlot] = []
        self._xml = ''
        self.can_export_slots = False

    def show_pack(self, data: bytes, asset_id: str, source: TextureSource) -> bool:
        """Show a pack's maps and start fetching them; False if it names no maps."""
        self.cancel()
        contents = read_pack(data, asset_id)
        self._xml = contents.xml

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self._slots = []
        for pack_map in contents.maps:
            # The header names the slot, which is what replace_ids takes
            header = QLabel(
                tr(
                    'ui.cache.cache_viewer.value_value_value',
                    value0=pack_map.name,
                    value1=asset_id,
                    value2=pack_map.slot,
                )
            )
            style_text(header, tone='muted', bold=True)
            header.setContentsMargins(5, 5, 5, 5)
            header.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(header)

            label = ImagePreviewLabel(tr('ui.cache.cache_viewer.loading'), fit_height=False)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(
                'background-color: palette(base); padding: 10px; min-height: 100px;'
            )
            label.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            map_slot = _MapSlot(pack_map, label)
            label.customContextMenuRequested.connect(
                partial(self._show_context_menu, map_slot=map_slot)
            )
            layout.addWidget(label)
            self._slots.append(map_slot)
        layout.addStretch()
        self.setWidget(content)
        if not self._slots:
            return False

        for map_slot in self._slots:
            map_id = map_slot.map.map_id
            self._jobs.run(
                lambda map_id=map_id: _load_map(source, map_id),
                lambda loaded, map_slot=map_slot: self._on_loaded(map_slot, *loaded),
                lambda error, map_slot=map_slot: self._on_failed(map_slot, error),
            )
        return True

    def cancel(self) -> None:
        """Stop loading the pack on show, keeping what has loaded."""
        self._jobs.advance()

    def wait(self) -> None:
        """Stop loading, and wait for the downloads under way, as on shutdown."""
        self._jobs.wait()

    def clear(self) -> None:
        """Forget the pack on show."""
        self.cancel()
        self._slots = []
        self._xml = ''
        old = cast('QWidget | None', self.takeWidget())
        if old is not None:
            old.deleteLater()

    @staticmethod
    def _on_loaded(map_slot: _MapSlot, image: QImage, image_hash: str) -> None:
        pixmap = QPixmap.fromImage(image)
        map_slot.pixmap = pixmap
        map_slot.hash = image_hash
        map_slot.label.setStyleSheet('')
        map_slot.label.set_image(pixmap)

    @staticmethod
    def _on_failed(map_slot: _MapSlot, error: str) -> None:
        map_slot.label.setText(tr('ui.cache.cache_viewer.error_value', value0=error))
        map_slot.label.setStyleSheet('color: #ff6b6b; padding: 10px;')

    def _show_context_menu(self, pos: QPoint, map_slot: _MapSlot) -> None:
        menu = QMenu(self)
        clipboard = QApplication.clipboard()
        copy_image = menu.addAction(tr('ui.cache.cache_viewer.copy_image'))
        copy_image.setEnabled(map_slot.pixmap is not None)
        copy_image.triggered.connect(
            lambda: map_slot.pixmap is not None and copy_pixmap_to_clipboard(map_slot.pixmap)
        )
        menu.addSeparator()

        # Copy ID gives the slot key, the value replace_ids takes per slot
        texts = [
            (
                tr('ui.cache.cache_viewer.copy_name_value', value0=map_slot.map.name),
                map_slot.map.name,
            ),
            (
                tr(
                    'ui.cache.cache_viewer.copy_id_value_use_this_for_replacer',
                    value0=map_slot.map.slot_key,
                ),
                map_slot.map.slot_key,
            ),
            (
                tr(
                    'ui.cache.cache_viewer.copy_sub_asset_id_value_cannot_be',
                    value0=map_slot.map.map_id,
                ),
                map_slot.map.map_id,
            ),
        ]
        if map_slot.hash:
            texts.append(
                (
                    tr('ui.cache.cache_viewer.copy_hash_value', value0=map_slot.hash[:16]),
                    map_slot.hash,
                )
            )
        for text, value in texts:
            menu.addAction(text).triggered.connect(
                lambda _=False, value=value: clipboard.setText(value)
            )
        menu.addSeparator()
        menu.addAction(tr('ui.cache.cache_viewer.copy_texturepack_xml')).triggered.connect(
            lambda: clipboard.setText(self._xml)
        )

        if self.can_export_slots:
            menu.addSeparator()
            asset_id = map_slot.map.slot_key.split(':', 1)[0]
            menu.addAction(tr('ui.cache.cache_viewer.export_slot_ktx2_files')).triggered.connect(
                lambda: self.export_slots_requested.emit(asset_id)
            )
        menu.exec(map_slot.label.mapToGlobal(pos))

        # Its actions hold the slot's pixmap, which goes with the pack
        menu.deleteLater()
