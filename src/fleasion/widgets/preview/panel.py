"""The asset preview panel the cache viewer and the JSON viewer share.

The panel shows one asset at a time on a stack of pages: an image, the 3D
scene, audio, a font, a texture pack, JSON, a document's structure, or text.
Decoding runs on jobs, and the page on show stays until the next asset is
ready, so switching between assets of the same kind never empties the
panel. A loading message covers it only when a job takes long enough to
notice, except over the 3D scene: a scene that will show the next asset
stays live and says it is loading in its own bar.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Protocol, cast, override

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QImage, QKeyEvent, QPalette, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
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
from fleasion.cache.preview.content import (
    PreviewAsset,
    content_error,
    hex_dump,
    parse_json,
    payload_content,
)
from fleasion.localization import tr
from fleasion.utils import log_buffer
from fleasion.utils.qt.jobs import JOB_ERRORS, Jobs
from fleasion.widgets.preview.image_preview import ImagePreviewLabel
from fleasion.widgets.preview.texture_pack import TexturePackPage
from fleasion.widgets.scene.settings import SceneSettings
from fleasion.widgets.spacing import GAP
from fleasion.widgets.text import style_text
lazy from fleasion.utils.audio.clip import AudioClip
lazy from fleasion.widgets.preview.audio_player import AudioPlayerWidget
lazy from fleasion.widgets.preview.font_viewer import FontViewerWidget
lazy from fleasion.widgets.preview.json_tree import JsonTreeWidget
lazy from fleasion.widgets.preview.rbxm_tree import RbxmPreviewWidget
lazy from fleasion.widgets.preview.scene import ScenePreview
lazy from libfleasion import animation, csg, mesh, rbx, texture

if TYPE_CHECKING:
    from collections.abc import Callable

    from libfleasion.rbx import Document

    from fleasion.cache.preview.texture_pack import TextureSource

LOADING_DELAY_MS: Final = 150
"""How long a job runs before the loading message covers the page, so quick loads never flash it."""


class PreviewSettings(SceneSettings, Protocol):
    """The settings previews remember: the scene's display options and the audio volume."""

    @property
    def audio_volume(self) -> int: ...
    @audio_volume.setter
    def audio_volume(self, value: int) -> None: ...


def _solid_model_geometry(data: bytes) -> mesh.Geometry:
    """The triangles of a SolidModel's visible surface."""
    return csg.visual_mesh(rbx.Document.read(data)).mesh.geometry()


def _document_scene(data: bytes) -> animation.Playback | mesh.Geometry:
    """A document of unknown type as the animation it holds, or else as a SolidModel."""
    try:
        return animation.Playback.read(data)
    except animation.AnimationError:
        return _solid_model_geometry(data)


def _centered(widget: QWidget) -> QWidget:
    """A page holding a widget centered vertically."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addStretch(1)
    layout.addWidget(widget)
    layout.addStretch(1)
    return page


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

        # The font viewer's group boxes are its frames, so its page draws none
        self._font_page = QScrollArea()
        self._font_page.setFrameShape(QFrame.Shape.NoFrame)
        self._font_page.setWidgetResizable(True)
        self._font_viewer: FontViewerWidget | None = None

        self.texture_pack = TexturePackPage()
        self.texture_pack.can_export_slots = export_slots
        self.texture_pack.export_slots_requested.connect(self.export_slots_requested)

        # The 3D scene and the JSON and structure viewers are made on first use
        self._scene: ScenePreview | None = None
        self._json: JsonTreeWidget | None = None
        self._rbxm: RbxmPreviewWidget | None = None
        self._rbxm_asset: PreviewAsset | None = None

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

        # Whether the running job's result goes to the scene, which loads in place
        self._loading_scene = False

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
        content = asset.content if asset.content is not None else payload_content(kind)

        # An animation or solid model can also show the document holding it
        scene_content = content in {None, AssetContent.ANIMATION, AssetContent.SOLID_MODEL}
        self._set_structure_available(available=scene_content and kind.is_document)
        if content is None:
            self._load(lambda: _document_scene(asset.data), self._show_scene_result, scene=True)
            return
        try:
            self._show_content(asset, content)
        except JOB_ERRORS as exc:
            self._show_text(content_error(content, exc))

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
        """Stop playback and drop running jobs, before the panel goes away.

        A download under way isn't waited for, as a slow network would freeze the app.
        """
        self._begin()
        self._remove_audio()
        self._remove_font()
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

    def modified_document(self) -> Document | None:
        """The asset's document as the structure viewer has it, if it was edited, else None.

        The viewer keeps the last document it showed, so one shown for an
        earlier asset is not this asset's.
        """
        viewer = self._rbxm
        if viewer is None or self._rbxm_asset is None or self._rbxm_asset is not self._asset:
            return None
        if viewer.document is None or not viewer.is_modified():
            return None
        return viewer.document

    # Pages

    def _begin(self) -> None:
        """Drop the jobs and stop the playback of whatever was on show before."""
        self._jobs.advance()
        self.texture_pack.cancel()
        self._finish_loading()
        if self._scene is not None:
            self._scene.stop()
        if self._audio_player is not None:
            self._audio_player.stop()

    @property
    def _is_loading(self) -> bool:
        """Whether a job runs whose result will replace the page on show."""
        return self._loading_timer.isActive() or self.loading_label.isVisible()

    def _finish_loading(self) -> None:
        self._loading_timer.stop()
        self.loading_label.hide()

    def _show_loading_label(self) -> None:
        # The scene on show stays until the next one replaces it
        scene = self._scene
        if self._loading_scene and scene is not None and self.stack.currentWidget() is scene:
            scene.show_loading()
            return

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
            self._remove_font()
        if self._scene is not None and page is not self._scene:
            self._scene.clear()
        self.stack.setCurrentWidget(page)

    def _load[T](
        self, work: Callable[[], T], done: Callable[[T], None], *, scene: bool = False
    ) -> None:
        """Run a decode on a job, with the loading message if it is slow.

        A decode for the scene, a mesh, solid model or animation, leaves a
        scene on show live and lets it say it is loading instead.
        """
        self._loading_scene = scene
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
            AssetContent.AUDIO: lambda: tr('cache.preview.audio_error', error=error),
            AssetContent.MESH: lambda: tr('cache.preview.mesh_error', error=error),
            AssetContent.SOLID_MODEL: lambda: tr('cache.preview.solidmodel_error', error=error),
        }
        message = messages.get(asset.content if asset is not None else None)
        self._show_text(message() if message is not None else error)

    def _show_content(self, asset: PreviewAsset, content: AssetContent) -> None:
        if content is AssetContent.IMAGE:
            self._load(lambda: texture.decode_image(asset.data), self._show_image)
        elif content is AssetContent.MESH:
            self._load(lambda: mesh.Geometry.read(asset.data), self._show_geometry, scene=True)
        elif content is AssetContent.SOLID_MODEL:
            self._load(lambda: _solid_model_geometry(asset.data), self._show_geometry, scene=True)
        elif content is AssetContent.ANIMATION:
            self._load(lambda: animation.Playback.read(asset.data), self._show_playback, scene=True)
        elif content is AssetContent.AUDIO:
            self._load(lambda: AudioClip.decode(asset.data), self._show_audio)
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

    def _show_audio(self, clip: AudioClip) -> None:
        # The player of the last asset stays until this one takes its place
        self._remove_audio()
        player = AudioPlayerWidget(clip, self, self._settings)
        self._audio_holder.addWidget(player)
        self._audio_player = player
        self._show_page(self._audio_page)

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
            self._audio_holder.removeWidget(player)
            player.hide()
            player.deleteLater()

    def _show_font(self, asset: PreviewAsset) -> None:
        log_buffer.log('Preview', f'Loading font ({len(asset.data)} bytes)')

        # Unloaded first, as Qt finds fonts by family and can pick an old one of the same name
        self._remove_font()
        viewer = FontViewerWidget(asset.data, self)
        self._show_page(self._font_page)
        self._font_page.setWidget(_centered(viewer))
        self._font_viewer = viewer

    def _remove_font(self) -> None:
        viewer = self._font_viewer
        self._font_viewer = None
        if viewer is not None:
            viewer.unload()
        page = cast('QWidget | None', self._font_page.takeWidget())
        if page is not None:
            page.deleteLater()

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
        self._rbxm_asset = asset
        self._show_page(viewer)
        self.title_label.setText(title or tr('cache.preview.rbxm_structure'))

    def _show_hex(self, asset: PreviewAsset, reason: str | None = None) -> None:
        self._show_text(hex_dump(asset, reason))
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
            # The last sound's player is still on show while the next one loads
            if not self._is_loading:
                player.toggle_play_pause()
            return True
        return super().eventFilter(watched, event)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.loading_label.isVisible():
            self.loading_label.setGeometry(self.stack.geometry())
