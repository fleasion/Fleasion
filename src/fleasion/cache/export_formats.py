"""The ways the cache viewer exports an asset, and which it offers for what an asset holds."""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Final

from libfleasion.asset import AssetKind

from fleasion.localization import tr
from libfleasion import rbx

from .asset_content import AssetContent, content_of, document_kind

if TYPE_CHECKING:
    from collections.abc import Mapping


class ExportFormat(Enum):
    """A way to export an asset, in the order the export menu lists them."""

    MODIFIED_RBXM = 'modified_rbxm'
    """The document as edited in the RBXM preview, binary."""

    MODIFIED_RBXMX = 'modified_rbxmx'
    """The document as edited in the RBXM preview, XML."""

    DOCUMENT_RBXL = 'document_rbxl'
    """A place, binary."""

    DOCUMENT_RBXLX = 'document_rbxlx'
    """A place, XML."""

    DOCUMENT_RBXM = 'document_rbxm'
    """A model, binary."""

    DOCUMENT_RBXMX = 'document_rbxmx'
    """A model, XML."""

    SLOT_KTX2 = 'slot_ktx2'
    """A TexturePack's maps as the KTX2 files Roblox delivers."""

    RIGGED_GLB = 'rigged_glb'
    """A skinned mesh as glTF, with its bones."""

    OBJ = 'obj'
    """A mesh or a SolidModel's geometry as OBJ."""

    SOLID_MODEL_RBXMX = 'solid_model_rbxmx'
    """A SolidModel's parts as an XML model."""

    KEYFRAMES_RBXMX = 'keyframes_rbxmx'
    """An animation as a KeyframeSequence."""

    CURVES_RBXMX = 'curves_rbxmx'
    """An animation as a CurveAnimation."""

    PNG = 'png'
    """An image as PNG."""

    AUDIO = 'audio'
    """A sound, with its format's extension."""

    TEXTURE_PACK_XML = 'texture_pack_xml'
    """A TexturePack's XML."""

    TEXTURE_PACK_IMAGES = 'texture_pack_images'
    """A TexturePack's maps as images."""

    JSON = 'json'
    """A FontFamily's JSON."""

    FONT = 'font'
    """A FontFace's font file."""

    BIN = 'bin'
    """The payload, decompressed."""

    RAW = 'raw'
    """The cached file as it is."""

    @property
    def label(self) -> str:
        """The format's name in the export menu."""
        return _labels()[self]

    @property
    def folder(self) -> str:
        """The folder under the export directory the format writes into."""
        return _FOLDERS.get(self, 'converted')

    @property
    def is_conversion(self) -> bool:
        """Whether the format converts the asset, rather than writing its bytes."""
        return self not in {ExportFormat.BIN, ExportFormat.RAW, ExportFormat.SLOT_KTX2}

    @property
    def document_kind(self) -> AssetKind | None:
        """The document kind the format writes, or None if it writes no Roblox document."""
        return _DOCUMENT_KINDS.get(self)

    @staticmethod
    def for_document(kind: AssetKind) -> ExportFormat | None:
        """The format that writes a document in its own kind, or None if it is no document."""
        return _BY_DOCUMENT_KIND.get(kind)


def _labels() -> dict[ExportFormat, str]:
    # Built on each call, as labels follow the language
    return {
        ExportFormat.MODIFIED_RBXM: tr('cache.export_format.modified_rbxm'),
        ExportFormat.MODIFIED_RBXMX: tr('cache.export_format.modified_rbxmx'),
        ExportFormat.DOCUMENT_RBXL: tr('cache.export_format.roblox_place_rbxl'),
        ExportFormat.DOCUMENT_RBXLX: tr('cache.export_format.roblox_place_rbxlx'),
        ExportFormat.DOCUMENT_RBXM: tr('cache.export_format.roblox_document_rbxm'),
        ExportFormat.DOCUMENT_RBXMX: tr('cache.export_format.roblox_document_rbxmx'),
        ExportFormat.SLOT_KTX2: tr('cache.export_format.slot_ktx2_files'),
        ExportFormat.RIGGED_GLB: tr('cache.export_format.rigged_mesh_glb'),
        ExportFormat.OBJ: tr('cache.export_format.converted_obj'),
        ExportFormat.SOLID_MODEL_RBXMX: tr('cache.export_format.converted_rbxmx'),
        ExportFormat.KEYFRAMES_RBXMX: tr('cache.export_format.keyframe_sequence_rbxmx'),
        ExportFormat.CURVES_RBXMX: tr('cache.export_format.curve_animation_rbxmx'),
        ExportFormat.PNG: tr('cache.export_format.converted_png'),
        ExportFormat.AUDIO: tr('cache.export_format.converted_audio'),
        ExportFormat.TEXTURE_PACK_XML: tr('cache.export_format.converted_xml'),
        ExportFormat.TEXTURE_PACK_IMAGES: tr('cache.export_format.converted_images'),
        ExportFormat.JSON: tr('cache.export_format.converted_json'),
        ExportFormat.FONT: tr('cache.export_format.converted_font'),
        ExportFormat.BIN: tr('cache.export_format.binary_decompressed'),
        ExportFormat.RAW: tr('cache.export_format.raw_original_cache'),
    }


_FOLDERS: Final[Mapping[ExportFormat, str]] = {
    ExportFormat.BIN: 'bin',
    ExportFormat.RAW: 'raw',
    ExportFormat.SLOT_KTX2: 'raw',
}
"""The folders of the formats that don't write into ``converted``."""

_DOCUMENT_KINDS: Final[Mapping[ExportFormat, AssetKind]] = {
    ExportFormat.MODIFIED_RBXM: AssetKind.RBXM,
    ExportFormat.MODIFIED_RBXMX: AssetKind.RBXMX,
    ExportFormat.DOCUMENT_RBXL: AssetKind.RBXL,
    ExportFormat.DOCUMENT_RBXLX: AssetKind.RBXLX,
    ExportFormat.DOCUMENT_RBXM: AssetKind.RBXM,
    ExportFormat.DOCUMENT_RBXMX: AssetKind.RBXMX,
}
"""The document kind each document format writes."""

_BY_DOCUMENT_KIND: Final[Mapping[AssetKind, ExportFormat]] = {
    kind: export_format
    for export_format, kind in _DOCUMENT_KINDS.items()
    if export_format.name.startswith('DOCUMENT_')
}

CONVERSIONS: Final[Mapping[AssetContent, tuple[ExportFormat, ...]]] = {
    AssetContent.IMAGE: (ExportFormat.PNG,),
    AssetContent.MESH: (ExportFormat.OBJ,),
    AssetContent.AUDIO: (ExportFormat.AUDIO,),
    AssetContent.ANIMATION: (ExportFormat.KEYFRAMES_RBXMX, ExportFormat.CURVES_RBXMX),
    AssetContent.SOLID_MODEL: (ExportFormat.OBJ, ExportFormat.SOLID_MODEL_RBXMX),
    AssetContent.TEXTURE_PACK: (
        ExportFormat.TEXTURE_PACK_XML,
        ExportFormat.TEXTURE_PACK_IMAGES,
        ExportFormat.SLOT_KTX2,
    ),
    AssetContent.FONT: (ExportFormat.FONT,),
    AssetContent.FONT_FAMILY: (ExportFormat.JSON,),
}
"""The conversions offered for what an asset holds, besides its bytes and any document kinds."""


COPY_FORMATS: Final[Mapping[AssetContent, ExportFormat]] = {
    AssetContent.IMAGE: ExportFormat.PNG,
    AssetContent.MESH: ExportFormat.OBJ,
    AssetContent.SOLID_MODEL: ExportFormat.OBJ,
    AssetContent.AUDIO: ExportFormat.AUDIO,
    AssetContent.ANIMATION: ExportFormat.KEYFRAMES_RBXMX,
    AssetContent.TEXTURE_PACK: ExportFormat.TEXTURE_PACK_XML,
    AssetContent.FONT: ExportFormat.FONT,
    AssetContent.FONT_FAMILY: ExportFormat.JSON,
}
"""The format each content is copied to the clipboard as, the one other apps open."""


def copy_format(asset_type: int, kind: AssetKind) -> ExportFormat | None:
    """The format an asset is copied as: a place as binary, a model as XML, or by its content.

    None for an asset with nothing to copy, such as JSON or unknown bytes.
    """
    content = content_of(asset_type, kind)
    if content is AssetContent.DOCUMENT:
        place = document_kind(asset_type, kind).is_place
        return ExportFormat.DOCUMENT_RBXL if place else ExportFormat.DOCUMENT_RBXMX
    return COPY_FORMATS.get(content)


def convert_document(data: bytes, asset_type: int, kind: AssetKind, target: AssetKind) -> bytes:
    """Convert within the document's family, honoring place metadata for ambiguous payloads."""
    effective = document_kind(asset_type, kind)
    if effective.is_place and not target.is_place:
        msg = 'A place cannot be exported as a model'
        raise ValueError(msg)
    if effective is not kind:
        # Models and places use the same encodings. Rust checks the payload alone
        target = AssetKind.RBXM if target is AssetKind.RBXL else AssetKind.RBXMX
    return rbx.convert(data, target)


def document_formats(kind: AssetKind) -> tuple[ExportFormat, ...]:
    """The document formats a document of a kind can be exported as: a place's or a model's."""
    if kind.is_place:
        return (ExportFormat.DOCUMENT_RBXL, ExportFormat.DOCUMENT_RBXLX)
    if kind.is_document:
        return (ExportFormat.DOCUMENT_RBXM, ExportFormat.DOCUMENT_RBXMX)
    return ()


def in_menu_order(formats: set[ExportFormat]) -> list[ExportFormat]:
    """The formats in the order the export menu lists them."""
    return [export_format for export_format in ExportFormat if export_format in formats]
