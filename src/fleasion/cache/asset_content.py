"""What a cached asset holds, decided once from its Roblox asset type and its payload's kind.

Roblox's metadata gets some types wrong: a Mesh may deliver a PNG, an Image
may deliver a mesh. The payload's kind, from `libfleasion.asset.classify`,
wins where it says more, and the cache viewer previews, copies and exports
an asset by the `AssetContent` this gives.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Final

from libfleasion.asset import AssetKind

from fleasion.utils.roblox.asset_types import AssetType

if TYPE_CHECKING:
    from collections.abc import Mapping


class AssetContent(Enum):
    """What a cached asset holds, as the cache viewer shows it.

    Each value is stable, as the cache index stores the contents that
    `payload_override` gives.
    """

    IMAGE = 'image'
    """A picture or a KTX texture."""

    MESH = 'mesh'
    """A FileMesh."""

    AUDIO = 'audio'
    """A sound."""

    ANIMATION = 'animation'
    """An animation, as a KeyframeSequence or CurveAnimation document."""

    SOLID_MODEL = 'solid_model'
    """A union or negated part, as a document holding its CSG mesh."""

    TEXTURE_PACK = 'texture_pack'
    """A TexturePack, naming a material's maps."""

    FONT = 'font'
    """A FontFace's font file."""

    FONT_FAMILY = 'font_family'
    """A FontFamily's JSON description."""

    DOCUMENT = 'document'
    """Any other Roblox model or place."""

    JSON = 'json'
    """Any other JSON."""

    BINARY = 'binary'
    """Anything else, shown as hex."""

    @property
    def type_name(self) -> str | None:
        """The name the cache lists an asset under when its payload overrides its type, or None."""
        return _TYPE_NAMES.get(self)


_TYPE_NAMES: Final[Mapping[AssetContent, str]] = {
    AssetContent.IMAGE: AssetType.Image.name,
    AssetContent.MESH: AssetType.Mesh.name,
    AssetContent.AUDIO: AssetType.Audio.name,
    AssetContent.JSON: 'Json',
    AssetContent.DOCUMENT: 'RBXM/RBXMX',
}
"""The names `AssetContent.type_name` gives, also the type filter's names for them."""

_BY_TYPE: Final[Mapping[int, AssetContent]] = {
    AssetType.Image: AssetContent.IMAGE,
    AssetType.Decal: AssetContent.IMAGE,
    AssetType.Mesh: AssetContent.MESH,
    AssetType.Audio: AssetContent.AUDIO,
    AssetType.Animation: AssetContent.ANIMATION,
    AssetType.SolidModel: AssetContent.SOLID_MODEL,
    AssetType.FontFace: AssetContent.FONT,
    AssetType.FontFamily: AssetContent.FONT_FAMILY,
}
"""The content each asset type has a viewer for, when the payload does not override it."""

_OWN_DOCUMENTS: Final = frozenset({AssetType.Animation, AssetType.SolidModel})
"""The types whose documents open in their own viewer rather than as a plain document."""


def payload_override(asset_type: int, kind: AssetKind) -> AssetContent | None:
    """The content an asset's payload shows it holds in place of its declared type, or None.

    An image, mesh or sound overrides any type that is not one already. JSON
    overrides any type without a viewer of its own, and a Roblox document
    any type this does not know.
    """
    if kind.is_image and asset_type not in {AssetType.Image, AssetType.Decal}:
        return AssetContent.IMAGE
    if kind is AssetKind.MESH and asset_type != AssetType.Mesh:
        return AssetContent.MESH
    if kind.is_audio and asset_type != AssetType.Audio:
        return AssetContent.AUDIO
    if kind is AssetKind.JSON and asset_type not in _BY_TYPE:
        return AssetContent.JSON
    if kind.is_document and asset_type not in AssetType:
        return AssetContent.DOCUMENT
    return None


def document_kind(asset_type: int, kind: AssetKind) -> AssetKind:
    """Use a declared place as a fallback when its document has no recognizable services."""
    if asset_type == AssetType.Place:
        if kind is AssetKind.RBXM:
            return AssetKind.RBXL
        if kind is AssetKind.RBXMX:
            return AssetKind.RBXLX
    return kind


def content_of(asset_type: int, kind: AssetKind) -> AssetContent:
    """What an asset holds, from its Roblox asset type and its payload's kind."""
    override = payload_override(asset_type, kind)
    if override is not None:
        return override
    if asset_type == AssetType.TexturePack:
        return AssetContent.TEXTURE_PACK
    if kind.is_document and asset_type not in _OWN_DOCUMENTS:
        return AssetContent.DOCUMENT
    content = _BY_TYPE.get(asset_type)
    if content is not None:
        return content
    return AssetContent.JSON if kind is AssetKind.JSON else AssetContent.BINARY
