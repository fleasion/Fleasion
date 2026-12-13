"""The texture pack preview: each of a pack's maps, loaded one by one."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QScrollArea, QVBoxLayout, QWidget

from fleasion.localization import tr
from fleasion.utils.qt.clipboard import copy_pixmap_to_clipboard
from fleasion.widgets.image_preview import ImagePreviewLabel
from fleasion.widgets.text import style_text
lazy from libfleasion import compression, texture

if TYPE_CHECKING:
    from collections.abc import Callable

    from .jobs import Jobs

# Small maps are scaled up, unfiltered, to at least this on their shorter side
_MIN_MAP_SIZE = 512


@dataclass(frozen=True, slots=True)
class FetchedTexture:
    """A texture map's image, as a texture source delivers it."""

    data: bytes
    """The image, as Roblox delivers it."""

    hash: str = ''
    """The cache's hash of the image, or empty when it came from the network."""


type TextureSource = Callable[[str], FetchedTexture]
"""Fetches a texture map by its asset ID. Runs on a job's thread, and raises when the map can't be had."""


def _map_names() -> dict[str, str]:
    """The name to show for each map tag a texture pack can have."""
    return {
        'color': tr('cache.texture_map.color'),
        'albedo': tr('cache.texture_map.albedo'),
        'diffuse': tr('cache.texture_map.diffuse'),
        'basecolor': tr('cache.texture_map.basecolor'),
        'normal': tr('cache.texture_map.normal'),
        'normalmap': tr('cache.texture_map.normalmap'),
        'bumpmap': tr('cache.texture_map.bumpmap'),
        'metalness': tr('cache.texture_map.metalness'),
        'orm': tr('cache.texture_map.orm'),
        'roughness': tr('cache.texture_map.roughness'),
        'emissive': tr('cache.texture_map.emissive'),
        'emissivemap': tr('cache.texture_map.emissivemap'),
        'height': tr('cache.texture_map.height'),
        'heightmap': tr('cache.texture_map.heightmap'),
        'displacement': tr('cache.texture_map.displacement'),
    }


@dataclass(slots=True)
class _MapSlot:
    """One map of the pack on show, and what the context menu copies of it."""

    name: str
    map_id: str
    slot_key: str
    label: ImagePreviewLabel
    pixmap: QPixmap | None = None
    hash: str = ''


def _scaled_pixmap(data: bytes) -> QPixmap:
    """A map's image, scaled up without filtering when it is small."""
    # QImage reads the pixels in place, so they stay bound while it lives
    image = texture.decode_image(data)
    qimage = QImage(image.pixels, image.width, image.height, QImage.Format.Format_RGBA8888)
    if image.width < _MIN_MAP_SIZE or image.height < _MIN_MAP_SIZE:
        scale = max(_MIN_MAP_SIZE / image.width, _MIN_MAP_SIZE / image.height)
        qimage = qimage.scaled(
            int(image.width * scale),
            int(image.height * scale),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
    return QPixmap.fromImage(qimage)


class TexturePackPage(QScrollArea):
    """Each map of a texture pack under a header naming it and the slot it replaces."""

    export_slots_requested = Signal(str)
    """Asks to export the pack's captured per-slot KTX2 files, with the pack's asset ID."""

    def __init__(self, jobs: Jobs, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self._jobs = jobs
        self._slots: list[_MapSlot] = []
        self._xml = ''
        self.can_export_slots = False

    def show_pack(self, data: bytes, asset_id: str, source: TextureSource) -> bool:
        """Show a pack's maps and start fetching them; False if it names no maps."""
        pack = texture.TexturePack.read(data)
        self._xml = compression.unwrap(data).decode('utf-8', errors='replace')
        names = _map_names()

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self._slots = []
        for entry in pack.entries:
            if entry.asset_id is None:
                continue

            # The header names the slot, which is what replace_ids takes
            name = names[entry.tag]
            slot = entry.map.index
            header = QLabel(
                tr(
                    'ui.cache.cache_viewer.value_value_value',
                    value0=name,
                    value1=asset_id,
                    value2=slot,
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
            map_slot = _MapSlot(name, str(entry.asset_id), f'{asset_id}:{slot}', label)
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
            map_id = map_slot.map_id
            self._jobs.run(
                lambda map_id=map_id: source(map_id),
                lambda fetched, map_slot=map_slot: self._on_fetched(map_slot, fetched),
                lambda error, map_slot=map_slot: self._on_failed(map_slot, error),
            )
        return True

    def clear(self) -> None:
        """Forget the pack on show."""
        self._slots = []
        self._xml = ''
        old = cast('QWidget | None', self.takeWidget())
        if old is not None:
            old.deleteLater()

    def _on_fetched(self, map_slot: _MapSlot, fetched: FetchedTexture) -> None:
        try:
            pixmap = _scaled_pixmap(fetched.data)
        except (texture.TextureError, ValueError) as exc:
            self._on_failed(map_slot, str(exc))
            return
        map_slot.pixmap = pixmap
        map_slot.hash = fetched.hash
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
            (tr('ui.cache.cache_viewer.copy_name_value', value0=map_slot.name), map_slot.name),
            (
                tr(
                    'ui.cache.cache_viewer.copy_id_value_use_this_for_replacer',
                    value0=map_slot.slot_key,
                ),
                map_slot.slot_key,
            ),
            (
                tr(
                    'ui.cache.cache_viewer.copy_sub_asset_id_value_cannot_be',
                    value0=map_slot.map_id,
                ),
                map_slot.map_id,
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
            asset_id = map_slot.slot_key.split(':', 1)[0]
            menu.addAction(tr('ui.cache.cache_viewer.export_slot_ktx2_files')).triggered.connect(
                lambda: self.export_slots_requested.emit(asset_id)
            )
        menu.exec(map_slot.label.mapToGlobal(pos))

        # Its actions hold the slot's pixmap, which goes with the pack
        menu.deleteLater()
