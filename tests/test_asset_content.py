"""Check what the cache decides an asset holds, and which exports it offers for that."""

from __future__ import annotations

import pytest
from libfleasion import rbx
from libfleasion.asset import AssetKind, classify

from fleasion.cache.asset_content import AssetContent, content_of, payload_override
from fleasion.cache.export_formats import (
    CONVERSIONS,
    ExportFormat,
    document_formats,
    in_menu_order,
)
from fleasion.utils.roblox.asset_types import AssetType

C = AssetContent
T = AssetType
K = AssetKind
UNKNOWN_TYPE = 999

TEXTUREPACK_XML = b"""<roblox>
  <texturepack_version>2</texturepack_version>
  <color>7547304577</color>
</roblox>"""


def _document(*classes: str) -> rbx.Document:
    document = rbx.Document()
    for class_name in classes:
        document.create(class_name)
    return document


@pytest.mark.parametrize(
    ('asset_type', 'kind', 'content'),
    [
        # Each type's own viewer
        (T.Image, K.PNG, C.IMAGE),
        (T.Decal, K.UNKNOWN, C.IMAGE),
        (T.Mesh, K.MESH, C.MESH),
        (T.Mesh, K.UNKNOWN, C.MESH),
        (T.Audio, K.UNKNOWN, C.AUDIO),
        (T.Animation, K.RBXM, C.ANIMATION),
        (T.SolidModel, K.RBXM, C.SOLID_MODEL),
        (T.TexturePack, K.TEXTURE_PACK, C.TEXTURE_PACK),
        (T.FontFace, K.TTF, C.FONT),
        (T.FontFamily, K.JSON, C.FONT_FAMILY),
        # Payloads that say more than Roblox's metadata
        (T.Mesh, K.PNG, C.IMAGE),
        (T.Image, K.MESH, C.MESH),
        (T.Decal, K.OGG, C.AUDIO),
        (T.SolidModel, K.MESH, C.MESH),
        (T.Badge, K.PNG, C.IMAGE),
        # Documents, JSON and the rest
        (T.Place, K.RBXL, C.DOCUMENT),
        (T.Model, K.RBXMX, C.DOCUMENT),
        (UNKNOWN_TYPE, K.RBXM, C.DOCUMENT),
        (UNKNOWN_TYPE, K.JSON, C.JSON),
        (T.Lua, K.JSON, C.JSON),
        (T.Lua, K.UNKNOWN, C.BINARY),
    ],
)
def test_content_comes_from_the_type_and_the_payload(
    asset_type: int, kind: AssetKind, content: AssetContent
) -> None:
    assert content_of(asset_type, kind) is content


def test_only_payloads_that_contradict_the_type_override_it() -> None:
    assert payload_override(T.Mesh, K.PNG) is C.IMAGE
    assert payload_override(T.Image, K.PNG) is None
    assert payload_override(T.Lua, K.JSON) is C.JSON
    assert payload_override(T.FontFamily, K.JSON) is None
    assert payload_override(UNKNOWN_TYPE, K.JSON) is C.JSON
    assert payload_override(UNKNOWN_TYPE, K.RBXMX) is C.DOCUMENT
    assert payload_override(T.Lua, K.RBXMX) is None
    assert {content.type_name for content in C if content.type_name} == {
        'Image',
        'Mesh',
        'Audio',
        'Json',
        'RBXM/RBXMX',
    }


def test_places_offer_place_formats_and_models_model_formats() -> None:
    # Places from Roblox hold services and no DataModel
    place = _document('Workspace', 'Lighting')
    model = _document('Folder')
    assert classify(place.to_rbxmx()) is K.RBXLX
    assert classify(model.to_rbxmx()) is K.RBXMX
    assert classify(TEXTUREPACK_XML) is K.TEXTURE_PACK

    assert document_formats(K.RBXLX) == (ExportFormat.DOCUMENT_RBXL, ExportFormat.DOCUMENT_RBXLX)
    assert document_formats(K.RBXM) == (ExportFormat.DOCUMENT_RBXM, ExportFormat.DOCUMENT_RBXMX)
    assert document_formats(K.TEXTURE_PACK) == ()
    assert ExportFormat.for_document(K.RBXLX) is ExportFormat.DOCUMENT_RBXLX
    assert ExportFormat.for_document(K.PNG) is None


def test_every_format_has_a_label_and_a_folder() -> None:
    for export_format in ExportFormat:
        assert export_format.label
        assert export_format.folder in {'converted', 'bin', 'raw'}
    assert not ExportFormat.BIN.is_conversion
    assert ExportFormat.PNG.is_conversion
    assert ExportFormat.MODIFIED_RBXMX.document_kind is K.RBXMX


def test_menus_list_formats_in_one_order() -> None:
    formats = {ExportFormat.RAW, ExportFormat.PNG, ExportFormat.DOCUMENT_RBXM}
    assert in_menu_order(formats) == [
        ExportFormat.DOCUMENT_RBXM,
        ExportFormat.PNG,
        ExportFormat.RAW,
    ]
    assert ExportFormat.FONT in CONVERSIONS[C.FONT]
    assert ExportFormat.JSON in CONVERSIONS[C.FONT_FAMILY]
