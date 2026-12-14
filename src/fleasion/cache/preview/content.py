"""What a preview shows of an asset: its content, decoded off the GUI thread, or text about it.

Decoders here run on jobs, so they only take bytes and return values or
raise errors with a message for the user. The preview panel picks a page for
whatever they return.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

lazy from libfleasion.asset import AssetKind, classify

from fleasion.cache.asset_content import AssetContent
from fleasion.localization import tr
from fleasion.utils import log_buffer
lazy from fleasion.cache.solidmodel import solidmodel_geometry
lazy from libfleasion import animation, compression, mesh, rbx, texture

if TYPE_CHECKING:
    from fleasion.cache.rbxm.document import PreviewDocument
    from fleasion.utils.formats.json_types import JsonValue

HEX_DUMP_BYTES: Final = 1024
"""How much of an asset a hex dump shows."""

_PAYLOAD_CONTENTS: Final = {
    'mesh': AssetContent.MESH,
    'texture_pack': AssetContent.TEXTURE_PACK,
    'json': AssetContent.JSON,
}
"""The content of a payload of each other kind, by the kind's value."""

_AUDIO_EXTENSIONS: Final = frozenset({'.ogg', '.mp3', '.wav', '.flac'})
"""The audio files the player opens by extension; anything else is tried as MP3."""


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


# Text about an asset


def format_size(size: float) -> str:
    """A size in bytes, in the largest unit under 1024 of it."""
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024.0:
            return f'{size:.1f} {unit}'
        size /= 1024.0
    return f'{size:.1f} TB'


def content_error(content: AssetContent, error: Exception) -> str:
    """Why a preview of some content failed, for the user."""
    if content is AssetContent.AUDIO:
        return tr('cache.preview.audio_error', error=error)
    if content is AssetContent.FONT:
        return tr('cache.preview.font_error', error=error)
    if content is AssetContent.TEXTURE_PACK:
        return tr('cache.preview.texturepack_error', error=error)
    return tr('cache.preview.asset_error', error=error)


def hex_dump(asset: PreviewAsset, reason: str | None = None) -> str:
    """An asset's ID, type and size, why it has no other preview, and its first bytes in hex."""
    data = asset.data
    size = min(HEX_DUMP_BYTES, len(data))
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
    return '\n'.join(lines)


# What a payload holds


def payload_content(kind: AssetKind) -> AssetContent | None:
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


# Decoders, run on jobs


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


def decode_image(data: bytes) -> texture.RgbaImage:
    """An image's pixels; a KTX texture that won't decode says so."""
    try:
        return texture.decode_image(data)
    except texture.TextureError as exc:
        if texture.strip_ktx_prefix(data) is None:
            raise
        raise ValueError(tr('cache.preview.ktx_conversion_failed')) from exc


def read_mesh(data: bytes) -> mesh.Geometry:
    """A mesh's triangles, or why they couldn't be read."""
    try:
        return mesh.Geometry.read(data)
    except mesh.MeshError as exc:
        log_buffer.log('Preview', f'Mesh conversion error: {exc}')
        raise ValueError(tr('cache.preview.mesh_conversion_failed')) from exc


def read_solid_model(data: bytes) -> mesh.Geometry:
    """A solid model's triangles."""
    return solidmodel_geometry(rbx.Document.read(data))


def document_scene(data: bytes) -> animation.Playback | mesh.Geometry:
    """An unknown document as the animation or solid model it holds."""
    try:
        return animation.Playback.read(data)
    except animation.AnimationError:
        return read_solid_model(data)


# Files for players that only open files


def audio_file(asset: PreviewAsset, owner: object) -> Path:
    """Write an audio asset to a temporary file the player can open, named for its asset.

    A fetched URL is no file name, so an asset without a numeric ID is named
    for `owner`, the preview it plays in.
    """
    kind = classify(asset.data)
    extension = kind.extension if kind.extension in _AUDIO_EXTENSIONS else '.mp3'
    directory = Path(tempfile.gettempdir()) / 'fleasion_audio'
    directory.mkdir(exist_ok=True)
    name = asset.asset_id if asset.asset_id.isdecimal() else f'preview_{id(owner)}'
    path = directory / f'{name}{extension}'
    path.write_bytes(asset.data)
    return path
