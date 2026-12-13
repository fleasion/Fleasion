"""Converting a cached asset to a file for the clipboard, in the format its export would have."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtWidgets import QApplication
lazy from libfleasion.asset import AssetKind, classify

from fleasion.cache.asset_content import AssetContent, content_of, document_kind
from fleasion.cache.export_formats import convert_document
from fleasion.localization import tr
lazy from fleasion.cache.solidmodel import solidmodel_obj
lazy from libfleasion import compression, mesh, rbx, texture

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.cache.cache_manager import CacheManager

# Errors any conversion can raise for bad data; libfleasion's are ValueErrors
_CONVERSION_ERRORS = (EOFError, ImportError, OSError, RuntimeError, TypeError, ValueError)


class CopyError(Exception):
    """An asset could not be converted for copying; the message says why, for the user."""


def image_file_data(data: bytes) -> bytes:
    """An image as a file holds it: a KTX texture as PNG, anything else as it is."""
    if data[:12] not in {texture.KTX1_MAGIC, texture.KTX2_MAGIC}:
        return data
    try:
        return texture.ktx_to_png(data)
    except texture.TextureError:
        return data


type _Writer = Callable[[bytes, Path], object]
type _Message = Callable[[Exception], str]


def _raw(data: bytes, path: Path) -> None:
    path.write_bytes(data)


def _image(data: bytes, path: Path) -> None:
    path.write_bytes(image_file_data(data))


def _mesh(data: bytes, path: Path) -> None:
    try:
        mesh.to_obj(data, out=path)
    except mesh.MeshError as exc:
        raise CopyError(tr('ui.cache.cache_viewer.failed_to_convert_mesh_to_obj')) from exc


def _solid_model(data: bytes, path: Path) -> None:
    path.write_bytes(solidmodel_obj(rbx.Document.read(data)))


def _animation(data: bytes, path: Path) -> None:
    compression.unwrap(data, out=path)


def converted_file(
    cache_manager: CacheManager, data: bytes, asset_type: int, directory: Path, base: str
) -> Path | None:
    """Write an asset converted for copying, named `base` in `directory`.

    Returns
    -------
    Path | None
        The file, or None if the asset holds nothing to copy, such as JSON.

    Raises
    ------
    CopyError
        If the conversion fails.
    """
    kind = classify(data)
    content = content_of(asset_type, kind)
    if content is AssetContent.DOCUMENT:
        # A place copies as binary, a model as XML
        target = AssetKind.RBXL if document_kind(asset_type, kind).is_place else AssetKind.RBXMX
        path = directory / f'{base}{target.extension}'
        try:
            path.write_bytes(convert_document(data, asset_type, kind, target))
        except _CONVERSION_ERRORS as exc:
            message = tr('ui.cache.cache_viewer.roblox_document_save_error_value', value0=exc)
            raise CopyError(message) from exc
        return path
    if content in {AssetContent.FONT, AssetContent.FONT_FAMILY}:
        path = directory / f'{base}{cache_manager.detect_extension(data, asset_type)}'
        path.write_bytes(data)
        return path

    audio_suffix = '.mp3' if data.startswith((b'ID3', b'\xff\xfb')) else '.ogg'
    copiers: dict[AssetContent, tuple[str, _Writer, _Message]] = {
        AssetContent.MESH: (
            '.obj',
            _mesh,
            lambda exc: tr('ui.cache.cache_viewer.mesh_conversion_error_value', value0=exc),
        ),
        AssetContent.IMAGE: (
            '.png',
            _image,
            lambda exc: tr('ui.cache.cache_viewer.image_save_error_value', value0=exc),
        ),
        AssetContent.AUDIO: (
            audio_suffix,
            _raw,
            lambda exc: tr('ui.cache.cache_viewer.audio_save_error_value', value0=exc),
        ),
        AssetContent.ANIMATION: (
            '.rbxmx',
            _animation,
            lambda exc: tr('ui.cache.cache_viewer.animation_save_error_value', value0=exc),
        ),
        AssetContent.TEXTURE_PACK: (
            '_texturepack.xml',
            _raw,
            lambda exc: tr('ui.cache.cache_viewer.texturepack_save_error_value', value0=exc),
        ),
        AssetContent.SOLID_MODEL: (
            '.obj',
            _solid_model,
            lambda exc: tr('ui.cache.cache_viewer.solidmodel_conversion_error_value', value0=exc),
        ),
    }
    copier = copiers.get(content)
    if copier is None:
        return None
    suffix, write, message = copier
    path = directory / f'{base}{suffix}'
    try:
        write(data, path)
    except CopyError:
        raise
    except _CONVERSION_ERRORS as exc:
        raise CopyError(message(exc)) from exc
    return path


def copy_file(path: Path) -> None:
    """Put a file on the clipboard, for pasting into a file manager."""
    mime_data = QMimeData()
    mime_data.setUrls([QUrl.fromLocalFile(str(path))])
    QApplication.clipboard().setMimeData(mime_data)
