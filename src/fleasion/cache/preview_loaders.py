"""Background threads that turn cached asset bytes into something a preview can show."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from fleasion.localization import tr
from fleasion.utils import log_buffer
lazy from libfleasion import mesh, rbx, texture

lazy from .solidmodel import solidmodel_geometry


class ImageLoaderThread(QThread):
    """Worker thread for loading and processing image bytes."""

    image_ready = Signal(bytes, int, int)
    error = Signal(str)

    def __init__(self, data: bytes) -> None:
        super().__init__()
        self.data = data
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def _load_rgba(self) -> tuple[bytes, int, int] | None:
        log_buffer.log('Preview', f'Loading image ({len(self.data)} bytes)')
        try:
            return texture.decode_image(self.data)
        except texture.TextureError:
            # A KTX texture gets its own message, anything else the decoder's
            if texture.strip_ktx_prefix(self.data) is None:
                raise
            if not self._stop_requested:
                self.error.emit(tr('cache.preview.ktx_conversion_failed'))
            return None

    def run(self) -> None:
        try:
            result = self._load_rgba()
        except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            if not self._stop_requested:
                log_buffer.log('Preview', f'Image load error: {exc}')
                self.error.emit(str(exc))
            return
        if result is not None and not self._stop_requested:
            rgba, width, height = result
            log_buffer.log('Preview', f'Image loaded: {width}x{height}')
            self.image_ready.emit(rgba, width, height)


class MeshLoaderThread(QThread):
    """Worker thread for loading and converting meshes."""

    mesh_ready = Signal(object)
    """Emits the mesh's `libfleasion.mesh.Geometry`."""

    error = Signal(str)

    def __init__(self, data: bytes, asset_id: str = '') -> None:
        super().__init__()
        self.data = data
        self.asset_id = asset_id
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        log_buffer.log('Preview', f'Loading mesh {self.asset_id} ({len(self.data)} bytes)')
        try:
            geometry = mesh.Geometry.read(self.data)
        except mesh.MeshError as exc:
            if not self._stop_requested:
                log_buffer.log('Preview', f'Mesh conversion error: {exc}')
                self.error.emit(tr('cache.preview.mesh_conversion_failed'))
            return

        if not self._stop_requested:
            log_buffer.log('Preview', 'Mesh converted successfully')
            self.mesh_ready.emit(geometry)


class SolidModelLoaderThread(QThread):
    """Worker thread for loading and converting solid models (CSG)."""

    mesh_ready = Signal(object)
    """Emits the combined surface's `libfleasion.mesh.Geometry`."""

    error = Signal(str)

    def __init__(self, data: bytes, asset_id: str = '') -> None:
        super().__init__()
        self.data = data
        self.asset_id = asset_id
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def _convert_solid_model(self) -> mesh.Geometry | None:
        log_buffer.log(
            'Preview',
            f'Loading SolidModel {self.asset_id} ({len(self.data)} bytes)',
        )
        if self._stop_requested:
            return None
        return solidmodel_geometry(rbx.Document.read(self.data))

    def run(self) -> None:
        try:
            geometry = self._convert_solid_model()
        except (EOFError, ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            if not self._stop_requested:
                log_buffer.log('Preview', f'SolidModel conversion error: {exc}')
                self.error.emit(str(exc))
            return
        if self._stop_requested:
            return
        if geometry is not None and geometry.triangle_count:
            log_buffer.log('Preview', 'SolidModel converted successfully')
            self.mesh_ready.emit(geometry)
        else:
            self.error.emit(tr('cache.preview.solidmodel_conversion_failed'))
