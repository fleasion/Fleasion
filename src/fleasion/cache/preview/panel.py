"""The asset preview panel the cache viewer and the JSON viewer share.

The panel shows one asset at a time on a stack of pages: an image, the 3D
scene, audio, a font, a texture pack, JSON, a document's structure, or text.
Decoding runs on jobs, and the page on show stays until the next asset is
ready, so switching between assets of the same kind never empties the
panel. A loading message covers it only when a job takes long enough to
notice.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast, override

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QImage, QKeyEvent, QPalette, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
lazy from libfleasion.asset import AssetKind, classify

from fleasion.cache.asset_content import AssetContent
from fleasion.localization import tr
from fleasion.utils import log_buffer
from fleasion.widgets.image_preview import ImagePreviewLabel
from fleasion.widgets.spacing import GAP
from fleasion.widgets.text import style_text
lazy from fleasion.cache.solidmodel import solidmodel_geometry
lazy from fleasion.widgets.audio_player import AudioPlayerWidget
lazy from fleasion.widgets.font_viewer import FontViewerWidget
lazy from libfleasion import animation, compression, mesh, rbx, texture

from .jobs import JOB_ERRORS, Jobs
from .texture_pack import TexturePackPage
lazy from .json_tree import JsonTreeWidget
lazy from .rbxm_preview import RbxmPreviewWidget
lazy from .scene import ScenePreview

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.utils.formats.json_types import JsonValue

    from .rbxm_preview import PreviewDocument
    from .texture_pack import TextureSource

LOADING_DELAY_MS: Final = 150
"""How long a job runs before the loading message covers the page, so quick loads never flash it."""

_HEX_DUMP_BYTES = 1024
"""How much of an asset a hex dump shows."""

_PAYLOAD_CONTENTS: Final = {
    'mesh': AssetContent.MESH,
    'texture_pack': AssetContent.TEXTURE_PACK,
    'json': AssetContent.JSON,
}
"""The content of a payload of each other kind, by the kind's value."""

_AUDIO_EXTENSIONS = frozenset({'.ogg', '.mp3', '.wav', '.flac'})
"""The audio files the player opens by extension; anything else is tried as MP3."""


class PreviewSettings(Protocol):
    """The settings previews remember: the scene's display options and the audio volume."""

    @property
    def settings(self) -> dict[str, JsonValue]: ...

    def save(self) -> None: ...

    @property
    def audio_volume(self) -> int: ...

    @audio_volume.setter
    def audio_volume(self, value: int) -> None: ...


@dataclass(frozen=True, slots=True)
class PreviewAsset:
    """An asset to preview: its bytes, what they hold, and how to name it."""

    data: bytes
    """The asset, as Roblox delivers it."""

    content: AssetContent | None
    """What the asset holds, or None to judge from its bytes alone, as for an asset of unknown type."""

    asset_id: str = ''
    """The asset's ID, for hex dumps and texture pack slots."""

    type_label: str = ''
    """The name of the asset's type, for hex dumps and structure titles."""

    draft: PreviewDocument | None = None
    """An edited document to show in place of the asset's own structure."""


def format_size(size: float) -> str:
    """A size in bytes, in the largest unit under 1024 of it."""
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024.0:
            return f'{size:.1f} {unit}'
        size /= 1024.0
    return f'{size:.1f} TB'


def parse_json(data: bytes) -> JsonValue | None:
    """Parse a JSON asset, as Roblox delivers it, or None if it is not JSON."""
    try:
        data = compression.unwrap(data)
    except compression.DecompressionError:
        return None

    # UTF-8 is the most common, then UTF-16 with or without a byte order mark
    for encoding in ('utf-8', 'utf-16', 'utf-16-le', 'utf-16-be'):
        try:
            return cast('JsonValue', json.loads(data.decode(encoding)))
        except UnicodeDecodeError, json.JSONDecodeError:
            continue
    return None


def _payload_content(kind: AssetKind) -> AssetContent | None:
    """What a payload of unknown type holds, from its kind; None for a document, which may be anything."""
    if kind.is_document:
        return None
    if kind.is_image:
        return AssetContent.IMAGE
    if kind.is_audio:
        return AssetContent.AUDIO
    if kind.is_font:
        return AssetContent.FONT
    return _PAYLOAD_CONTENTS.get(kind.value, AssetContent.BINARY)


def _centered(widget: QWidget) -> QWidget:
    """A page holding a widget centered vertically."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addStretch(1)
    layout.addWidget(widget)
    layout.addStretch(1)
    return page


def _content_error(content: AssetContent, error: Exception) -> str:
    """Why a preview of some content failed, for the user."""
    if content is AssetContent.AUDIO:
        return tr('cache.preview.audio_error', error=error)
    if content is AssetContent.FONT:
        return tr('cache.preview.font_error', error=error)
    if content is AssetContent.TEXTURE_PACK:
        return tr('cache.preview.texturepack_error', error=error)
    return tr('cache.preview.asset_error', error=error)


def _decode_image(data: bytes) -> texture.RgbaImage:
    """An image's pixels; a KTX texture that won't decode says so."""
    try:
        return texture.decode_image(data)
    except texture.TextureError as exc:
        if texture.strip_ktx_prefix(data) is None:
            raise
        raise ValueError(tr('cache.preview.ktx_conversion_failed')) from exc


def _read_mesh(data: bytes) -> mesh.Geometry:
    """A mesh's triangles, or why they couldn't be read."""
    try:
        return mesh.Geometry.read(data)
    except mesh.MeshError as exc:
        log_buffer.log('Preview', f'Mesh conversion error: {exc}')
        raise ValueError(tr('cache.preview.mesh_conversion_failed')) from exc


def _document_scene(data: bytes) -> animation.Playback | mesh.Geometry:
    """An unknown document as the animation or solid model it holds."""
    try:
        return animation.Playback.read(data)
    except animation.AnimationError:
        return solidmodel_geometry(rbx.Document.read(data))


class PreviewPanel(QWidget):
    """A preview of one asset at a time, on whichever page shows its content."""

    shown = Signal()
    """Emitted when the panel starts showing an asset, a message or the loading state."""

    structure_available = Signal(bool)
    """Whether the asset on show is a document whose structure `show_structure` can show instead."""

    export_slots_requested = Signal(str)
    """Asks to export a texture pack's captured per-slot KTX2 files, with the pack's asset ID."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        placeholder: str,
        settings: PreviewSettings | None = None,
        texture_source: TextureSource | None = None,
        export_slots: bool = False,
        show_title: bool = False,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._placeholder = placeholder
        self._texture_source = texture_source
        self._jobs = Jobs(self)
        self._asset: PreviewAsset | None = None
        self._audio_filter_installed = False

        # The title naming the previewed asset is opt-in
        self.title_label = QLabel(tr('ui.cache.cache_viewer.preview'))
        self.title_label.setVisible(show_title)

        # The image page doubles as the placeholder
        self.image_label = ImagePreviewLabel(placeholder, copyable=True)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setBackgroundRole(QPalette.ColorRole.Base)
        self.image_label.setAutoFillBackground(True)
        style_text(self.image_label, tone='muted')

        self.text_view = QTextEdit()
        self.text_view.setReadOnly(True)
        self._text_font = self.text_view.font()

        # The audio player and font viewer are made for each asset
        self._audio_holder = QVBoxLayout()
        self._audio_holder.setContentsMargins(0, 0, 0, 0)
        audio_box = QWidget()
        audio_box.setLayout(self._audio_holder)
        self._audio_page = _centered(audio_box)
        self._audio_player: AudioPlayerWidget | None = None
        self._font_page = QScrollArea()
        self._font_page.setWidgetResizable(True)

        self.texture_pack = TexturePackPage(self._jobs)
        self.texture_pack.can_export_slots = export_slots
        self.texture_pack.export_slots_requested.connect(self.export_slots_requested)

        # The 3D scene and the JSON and structure viewers are made on first use
        self._scene: ScenePreview | None = None
        self._json: JsonTreeWidget | None = None
        self._rbxm: RbxmPreviewWidget | None = None

        self.stack = QStackedWidget()
        for page in (
            self.image_label,
            self.text_view,
            self._audio_page,
            self._font_page,
            self.texture_pack,
        ):
            self.stack.addWidget(page)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(self.title_label)
        layout.addWidget(self.stack, stretch=1)

        # The loading message covers the stack, but only once a job is slow
        self.loading_label = QLabel(tr('ui.cache.cache_viewer.loading'), self)
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_label.setStyleSheet(
            'QLabel { background-color: palette(base); color: #888; font-size: 14px; padding: 20px; }'
        )
        self.loading_label.hide()
        self._loading_timer = QTimer(self)
        self._loading_timer.setSingleShot(True)
        self._loading_timer.setInterval(LOADING_DELAY_MS)
        self._loading_timer.timeout.connect(self._show_loading_label)

    # Showing assets

    @property
    def asset(self) -> PreviewAsset | None:
        """The asset on show, or None."""
        return self._asset

    def show_asset(self, asset: PreviewAsset) -> None:
        """Preview an asset, keeping the page on show until the new one is ready."""
        self._begin()
        self._asset = asset
        self.shown.emit()
        kind = classify(asset.data)
        content = asset.content if asset.content is not None else _payload_content(kind)

        # An animation or solid model can also show the document holding it
        scene_content = content in {None, AssetContent.ANIMATION, AssetContent.SOLID_MODEL}
        self._set_structure_available(available=scene_content and kind.is_document)
        if content is None:
            self._load(lambda: _document_scene(asset.data), self._show_scene_result)
            return
        try:
            self._show_content(asset, content)
        except JOB_ERRORS as exc:
            self._show_text(_content_error(content, exc))

    def load(self, fetch: Callable[[], PreviewAsset]) -> None:
        """Fetch an asset on a job, then preview it; a fetch that fails shows its error."""
        self._begin()
        self._asset = None
        self.shown.emit()
        self._set_structure_available(available=False)
        self._load(fetch, self.show_asset)

    def show_text(self, text: str) -> None:
        """Show a message, or any text, in place of the asset on show and any still loading."""
        self._begin()
        self._asset = None
        self._set_structure_available(available=False)
        self._show_text(text)

    def _show_text(self, text: str) -> None:
        """Show some text for the asset on show."""
        self._finish_loading()
        self.text_view.setFont(self._text_font)
        self.text_view.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.text_view.setPlainText(text)
        self._show_page(self.text_view)

    def show_structure(self) -> None:
        """Show the structure of the document on show, in place of its animation or solid model."""
        asset = self._asset
        if asset is None:
            return
        self._jobs.advance()
        self._set_structure_available(available=False)
        title = {
            AssetContent.ANIMATION: tr('cache.preview.animation_structure'),
            AssetContent.SOLID_MODEL: tr('cache.preview.solidmodel_structure'),
        }.get(asset.content or AssetContent.DOCUMENT)
        self._show_rbxm(asset, title)

    def clear(self) -> None:
        """Stop any preview, and show the placeholder."""
        self._begin()
        self._asset = None
        self._set_structure_available(available=False)
        self.image_label.setText(self._placeholder)
        self._show_page(self.image_label)
        self.title_label.setText(tr('ui.cache.cache_viewer.preview'))

    def shutdown(self) -> None:
        """Stop playback and wait for running jobs, before the panel goes away."""
        self._begin()
        self._jobs.wait()
        if self._scene is not None:
            self._scene.viewport.release_display_lists()

    def _set_structure_available(self, *, available: bool) -> None:
        self.structure_available.emit(available)

    # Edited documents

    @property
    def rbxm_viewer(self) -> RbxmPreviewWidget:
        """The structure viewer, made on first use."""
        if self._rbxm is None:
            self._rbxm = RbxmPreviewWidget()
            self.stack.addWidget(self._rbxm)
        return self._rbxm

    def modified_document(self) -> PreviewDocument | None:
        """The document the structure viewer has, if it was edited, else None."""
        viewer = self._rbxm
        if viewer is None or viewer.document is None or not viewer.is_modified():
            return None
        return viewer.document

    # Pages

    def _begin(self) -> None:
        """Drop the jobs and playback of whatever was on show before."""
        self._jobs.advance()
        self._finish_loading()
        if self._scene is not None:
            self._scene.stop()
        self._remove_audio()

    def _finish_loading(self) -> None:
        self._loading_timer.stop()
        self.loading_label.hide()

    def _show_loading_label(self) -> None:
        self.loading_label.setGeometry(self.stack.geometry())
        self.loading_label.raise_()
        self.loading_label.show()

    def _show_page(self, page: QWidget) -> None:
        """Show a page, and let go of the pages made for one asset."""
        self._finish_loading()
        if page is not self.texture_pack:
            self.texture_pack.clear()
        if page is not self._audio_page:
            self._remove_audio()
        if page is not self._font_page:
            old = cast('QWidget | None', self._font_page.takeWidget())
            if old is not None:
                old.deleteLater()
        if self._scene is not None and page is not self._scene:
            self._scene.clear()
        self.stack.setCurrentWidget(page)

    def _load[T](self, work: Callable[[], T], done: Callable[[T], None]) -> None:
        """Run a decode on a job, with the loading message if it is slow."""
        self._loading_timer.start()
        self._jobs.run(work, done, self._on_job_failed)

    def _on_job_failed(self, error: str) -> None:
        # An animation or solid model that won't play still has a structure
        asset = self._asset
        scene_content = asset is not None and asset.content in {
            None,
            AssetContent.ANIMATION,
            AssetContent.SOLID_MODEL,
        }
        if asset is not None and scene_content and classify(asset.data).is_document:
            self.show_structure()
            return
        if asset is not None and asset.content is AssetContent.ANIMATION:
            self._show_hex(asset, tr('cache.preview.animation_unsupported_format'))
            return
        messages: dict[AssetContent | None, Callable[[], str]] = {
            AssetContent.IMAGE: lambda: tr('cache.preview.image_error', error=error),
            AssetContent.MESH: lambda: tr('cache.preview.mesh_error', error=error),
            AssetContent.SOLID_MODEL: lambda: tr('cache.preview.solidmodel_error', error=error),
        }
        message = messages.get(asset.content if asset is not None else None)
        self._show_text(message() if message is not None else error)

    def _show_content(self, asset: PreviewAsset, content: AssetContent) -> None:
        if content is AssetContent.IMAGE:
            self._load(lambda: _decode_image(asset.data), self._show_image)
        elif content is AssetContent.MESH:
            self._load(lambda: _read_mesh(asset.data), self._show_geometry)
        elif content is AssetContent.SOLID_MODEL:
            self._load(
                lambda: solidmodel_geometry(rbx.Document.read(asset.data)), self._show_geometry
            )
        elif content is AssetContent.ANIMATION:
            self._load(lambda: animation.Playback.read(asset.data), self._show_playback)
        elif content is AssetContent.AUDIO:
            self._show_audio(asset)
        elif content is AssetContent.FONT:
            self._show_font(asset)
        elif content is AssetContent.TEXTURE_PACK:
            self._show_texture_pack(asset)
        elif content is AssetContent.DOCUMENT:
            self._show_rbxm(asset, None)
        elif content is AssetContent.FONT_FAMILY:
            if classify(asset.data) is AssetKind.JSON:
                self._show_json(asset)
            else:
                self._show_text(tr('cache.preview.fontfamily_json_parse_failed'))
        elif content is AssetContent.JSON:
            self._show_json(asset)
        else:
            self._show_hex(asset)

    def _show_image(self, image: texture.RgbaImage) -> None:
        qimage = QImage(image.pixels, image.width, image.height, QImage.Format.Format_RGBA8888)
        self.image_label.set_image(QPixmap.fromImage(qimage.copy()))
        self._show_page(self.image_label)

    def _scene_page(self) -> ScenePreview:
        if self._scene is None:
            log_buffer.log('OpenGL', 'Creating the scene preview on demand')
            self._scene = ScenePreview(settings=self._settings)
            self.stack.addWidget(self._scene)
        return self._scene

    def _show_geometry(self, geometry: mesh.Geometry) -> None:
        if not geometry.triangle_count:
            asset = self._asset
            solid = asset is None or asset.content is not AssetContent.MESH
            self._on_job_failed(
                tr('cache.preview.solidmodel_conversion_failed')
                if solid
                else tr('cache.preview.mesh_conversion_failed')
            )
            return
        scene = self._scene_page()
        scene.show_geometry(geometry)
        self._show_page(scene)

    def _show_playback(self, playback: animation.Playback) -> None:
        scene = self._scene_page()
        self._show_page(scene)
        scene.show_playback(playback)

    def _show_scene_result(self, result: animation.Playback | mesh.Geometry) -> None:
        if isinstance(result, animation.Playback):
            self._show_playback(result)
        else:
            self._show_geometry(result)

    def _show_audio(self, asset: PreviewAsset) -> None:
        kind = classify(asset.data)
        extension = kind.extension if kind.extension in _AUDIO_EXTENSIONS else '.mp3'
        directory = Path(tempfile.gettempdir()) / 'fleasion_audio'
        directory.mkdir(exist_ok=True)

        # A fetched URL is no file name, so only an asset ID names the file
        name = asset.asset_id if asset.asset_id.isdecimal() else f'preview_{id(self)}'
        path = directory / f'{name}{extension}'
        path.write_bytes(asset.data)
        self._show_page(self._audio_page)
        player = AudioPlayerWidget(str(path), self, self._settings)
        self._audio_holder.addWidget(player)
        self._audio_player = player

        # Space plays and pauses while the player is on show
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._audio_filter_installed = True

    def _remove_audio(self) -> None:
        if self._audio_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._audio_filter_installed = False
        player = self._audio_player
        self._audio_player = None
        if player is not None:
            player.stop()
            player.deleteLater()

    def _show_font(self, asset: PreviewAsset) -> None:
        log_buffer.log('Preview', f'Loading font ({len(asset.data)} bytes)')
        viewer = FontViewerWidget(asset.data, self)
        self._show_page(self._font_page)
        self._font_page.setWidget(_centered(viewer))

    def _show_texture_pack(self, asset: PreviewAsset) -> None:
        source = self._texture_source
        if source is None:
            self._show_hex(asset)
            return
        self._show_page(self.texture_pack)
        if not self.texture_pack.show_pack(asset.data, asset.asset_id, source):
            self._show_text(tr('cache.preview.texturepack_no_maps', asset_id=asset.asset_id))

    def _show_json(self, asset: PreviewAsset) -> None:
        parsed = parse_json(asset.data)
        if parsed is None:
            self._show_hex(asset)
            return
        if self._json is None:
            self._json = JsonTreeWidget()
            self.stack.addWidget(self._json)
        self._json.load_json(parsed)
        self._show_page(self._json)

    def _show_rbxm(self, asset: PreviewAsset, title: str | None) -> None:
        viewer = self.rbxm_viewer
        label = f'{asset.type_label or tr("ui.cache.cache_viewer.rbxm_rbxmx")} {asset.asset_id}'
        try:
            if asset.draft is not None:
                viewer.load_document(asset.draft, asset_label=label.strip(), dirty=True)
            else:
                viewer.load_bytes(asset.data, asset_label=label.strip())
        except JOB_ERRORS as exc:
            self._show_hex(asset, tr('cache.preview.rbxm_parse_failed', error=exc))
            return
        self._show_page(viewer)
        self.title_label.setText(title or tr('cache.preview.rbxm_structure'))

    def _show_hex(self, asset: PreviewAsset, reason: str | None = None) -> None:
        data = asset.data
        size = min(_HEX_DUMP_BYTES, len(data))
        lines: list[str] = []
        if asset.asset_id:
            lines.append(tr('cache.preview.hex.asset_id', asset_id=asset.asset_id))
        if asset.type_label:
            lines.append(tr('cache.preview.hex.type', type_name=asset.type_label))
        lines.append(tr('cache.preview.hex.size', size=format_size(len(data))))
        if reason:
            lines.append(tr('cache.preview.hex.reason', reason=reason))
        lines.append(tr('cache.preview.hex.first_bytes', count=size))
        for offset in range(0, size, 16):
            row = data[offset : offset + 16]
            hex_part = ' '.join(f'{byte:02x}' for byte in row)
            ascii_part = ''.join(chr(byte) if 32 <= byte < 127 else '.' for byte in row)
            lines.append(f'{offset:08x}  {hex_part:<48}  {ascii_part}')
        if len(data) > size:
            lines.append(tr('cache.preview.hex.more_bytes', count=len(data) - size))
        self._show_text('\n'.join(lines))
        self.text_view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.text_view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)

    # Events

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Play or pause the audio on show with Space, unless a text field has focus."""
        player = self._audio_player
        if (
            player is not None
            and player.isVisible()
            and event.type() == QEvent.Type.KeyPress
            and cast('QKeyEvent', event).key() == Qt.Key.Key_Space
            and not isinstance(QApplication.focusWidget(), QLineEdit | QTextEdit | QPlainTextEdit)
        ):
            player.toggle_play_pause()
            return True
        return super().eventFilter(watched, event)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.loading_label.isVisible():
            self.loading_label.setGeometry(self.stack.geometry())
