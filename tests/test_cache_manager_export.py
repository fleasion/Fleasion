from __future__ import annotations

from typing import TYPE_CHECKING, Never, cast

import pytest
from libfleasion.asset import AssetKind, classify

from fleasion.cache import cache_manager as cache_manager_module
from fleasion.cache.asset_content import AssetContent
from fleasion.cache.cache_manager import CacheManager, entry_content
from fleasion.cache.export_formats import ExportFormat, copy_format, in_menu_order
from libfleasion import mesh, rbx

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.cache.types import AssetEntry

MODEL_XML = b"""<roblox version="4">
<Item class="Folder" referent="RBX0">
  <Properties>
    <string name="Name">Folder</string>
  </Properties>
</Item>
</roblox>"""

MESH_PAYLOAD = b'version 1.00\n0\n[0,0,0][0,1,0][0,0,0][1,0,0][0,1,0][1,0,0][0,1,0][0,1,0][0,1,0]'

AUDIO_PAYLOAD = b'OggS\x00\x02' + (b'\x00' * 32)

IMAGE_PAYLOADS = [
    pytest.param(b'\x89PNG\r\n\x1a\n' + (b'\x00' * 24), '.png', id='png'),
    pytest.param(b'\xff\xd8\xff\xe0' + (b'\x00' * 28), '.jpg', id='jpeg'),
    pytest.param(b'RIFF\x18\x00\x00\x00WEBP' + (b'\x00' * 20), '.webp', id='webp'),
    pytest.param(b'\xabKTX 11\xbb\r\n\x1a\n' + (b'\x00' * 20), '.ktx', id='ktx1'),
    pytest.param(b'\xabKTX 20\xbb\r\n\x1a\n' + (b'\x00' * 20), '.ktx2', id='ktx2'),
]


def _asset_info(manager: CacheManager, asset_id: str, asset_type: int) -> AssetEntry:
    info = manager.get_asset_info(asset_id, asset_type)
    assert info is not None
    return info


def _content(info: AssetEntry) -> AssetContent:
    content = entry_content(info)
    assert content is not None
    return content


def _place() -> bytes:
    # Places from Roblox hold services and no DataModel
    document = rbx.Document()
    document.create('Workspace')
    document.create('Lighting')
    return document.to_rbxm()


def _detect_extension(manager: CacheManager, data: bytes, asset_type: int) -> str:
    callback = cast(
        'Callable[[bytes, int], str]',
        getattr(manager, '_detect_extension'),
    )
    return callback(data, asset_type)


def _asset_cache(manager: CacheManager) -> dict[str, bytes]:
    return cast('dict[str, bytes]', manager.__dict__['_asset_cache'])


def _has_embedded_rig(source: bytes | Path) -> bool:
    data = source if isinstance(source, bytes) else source.read_bytes()
    return data == b'rigged mesh'


def _export_glb(_data: bytes, *, out: Path) -> None:
    out.write_bytes(b'glTF rig data')


class _Config:
    export_naming = ['id']


def test_copy_converted_uses_the_export_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager(app_config=_Config())
    for index, (data, type_id, suffix) in enumerate((
        (MODEL_XML, 9, '.rbxl'),
        (_place(), 10, '.rbxl'),
        (MODEL_XML, 10, '.rbxmx'),
        (b'{"family":"Example"}', 73, '.json'),
        (b'OTTO' + bytes(32), 74, '.otf'),
    )):
        assert manager.store_asset(str(index), type_id, data)
        export_format = copy_format(type_id, classify(data))
        assert export_format is not None
        result = manager.convert_asset(str(index), type_id, export_format, tmp_path, 'example')
        assert result is not None and result.suffix == suffix
        if suffix == '.rbxl':
            assert result.read_bytes().startswith(b'<roblox!')
        else:
            assert result.read_bytes() == data


def test_declared_place_without_services_keeps_place_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager(app_config=_Config())
    assert manager.store_asset('1', 9, MODEL_XML)
    assert manager.get_available_export_formats_for_asset('1', 9) == {
        ExportFormat.DOCUMENT_RBXL,
        ExportFormat.DOCUMENT_RBXLX,
        ExportFormat.BIN,
        ExportFormat.RAW,
    }
    result = manager.export_asset('1', 9, ExportFormat.DOCUMENT_RBXL)
    assert result is not None and result.suffix == '.rbxl'
    assert result.read_bytes().startswith(b'<roblox!')
    assert manager.export_asset('1', 9, export_format=ExportFormat.DOCUMENT_RBXMX) is None
    xml = manager.export_asset('1', 9, export_format=ExportFormat.DOCUMENT_RBXLX)
    assert xml is not None and xml.read_bytes() == MODEL_XML
    assert _detect_extension(manager, MODEL_XML, 9) == '.rbxlx'
    assert _detect_extension(manager, result.read_bytes(), 9) == '.rbxl'


def test_json_lists_as_json_unless_its_type_has_a_viewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager(app_config=_Config())
    for type_id in (7, 73):
        assert manager.store_asset(str(type_id), type_id, b'{"a":1}')

    # A FontFamily is JSON too, but has a viewer of its own
    assert [entry['type'] for entry in manager.list_assets({'Json'})] == [7]
    assert manager.list_assets({73})[0]['type_name'] == 'FontFamily'


def test_places_export_only_as_places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())

    assert manager.store_asset('123', 9, _place())
    formats = manager.get_available_export_formats_for_asset('123', 9)

    assert ExportFormat.DOCUMENT_RBXL in formats
    assert ExportFormat.DOCUMENT_RBXLX in formats
    assert ExportFormat.DOCUMENT_RBXM not in formats
    assert ExportFormat.DOCUMENT_RBXMX not in formats

    exported = manager.export_asset('123', 9, export_format=ExportFormat.DOCUMENT_RBXLX)
    assert exported is not None
    assert exported.suffix == '.rbxlx'
    assert classify(exported) is AssetKind.RBXLX

    # Without a format, a document is written in its own kind
    exported = manager.export_asset('123', 9, ExportFormat.DOCUMENT_RBXL)
    assert exported is not None
    assert exported.suffix == '.rbxl'


def test_models_export_as_either_model_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())

    assert manager.store_asset('124', 10, MODEL_XML)
    formats = in_menu_order(manager.get_available_export_formats_for_asset('124', 10))
    assert formats[:2] == [ExportFormat.DOCUMENT_RBXM, ExportFormat.DOCUMENT_RBXMX]
    assert formats[-2:] == [ExportFormat.BIN, ExportFormat.RAW]

    exported = manager.export_asset('124', 10, export_format=ExportFormat.DOCUMENT_RBXM)
    assert exported is not None
    assert classify(exported) is AssetKind.RBXM


def test_image_typed_mesh_payload_is_displayed_as_mesh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())

    assert manager.store_asset('456', 1, MESH_PAYLOAD)

    assert manager.get_type_name_for_asset('456', 1) == 'Mesh'
    info = _asset_info(manager, '456', 1)
    assert _content(info) is AssetContent.MESH
    assert info['type_name'] == 'Mesh'

    formats = manager.get_available_export_formats_for_asset('456', 1)
    assert ExportFormat.OBJ in formats
    assert ExportFormat.PNG not in formats


def test_old_image_typed_mesh_payload_is_healed_lazily(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    assert manager.store_asset('789', 1, MESH_PAYLOAD)

    info = _asset_info(manager, '789', 1)
    info.pop('content', None)
    info['type_name'] = 'Image'

    assert manager.get_type_name_for_asset('789', 1) == 'Mesh'
    assert _content(info) is AssetContent.MESH
    assert info['type_name'] == 'Mesh'


def test_old_image_typed_mesh_payload_uses_only_a_header_for_type_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    assert manager.store_asset('790', 1, MESH_PAYLOAD + (b'x' * 20_000))

    info = _asset_info(manager, '790', 1)
    info.pop('content', None)
    info['type_name'] = 'Image'

    def fail_full_asset_read(*_args: object, **_kwargs: object) -> Never:
        msg = 'type detection must not read the full payload'
        raise AssertionError(msg)

    manager.get_asset = fail_full_asset_read

    assert manager.get_type_name_for_asset('790', 1) == 'Mesh'
    assert _content(info) is AssetContent.MESH


def test_image_typed_audio_payload_is_displayed_as_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())

    assert manager.store_asset('101', 1, AUDIO_PAYLOAD)

    assert manager.get_type_name_for_asset('101', 1) == 'Audio'
    info = _asset_info(manager, '101', 1)
    assert _content(info) is AssetContent.AUDIO
    assert info['type_name'] == 'Audio'
    assert _detect_extension(manager, AUDIO_PAYLOAD, 3) == '.ogg'


@pytest.mark.parametrize(('payload', 'expected_extension'), IMAGE_PAYLOADS)
def test_mesh_typed_image_payload_is_displayed_and_exported_as_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    expected_extension: str,
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())

    assert manager.store_asset('81504106', 4, payload)

    assert manager.get_type_name_for_asset('81504106', 4) == 'Image'
    info = _asset_info(manager, '81504106', 4)
    assert _content(info) is AssetContent.IMAGE
    assert info['type_name'] == 'Image'

    formats = manager.get_available_export_formats_for_asset('81504106', 4)
    assert ExportFormat.PNG in formats
    assert ExportFormat.OBJ not in formats
    assert _detect_extension(manager, payload, 4) == expected_extension


def test_old_mesh_typed_image_payload_is_healed_lazily_from_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    payload = b'\x89PNG\r\n\x1a\n' + (b'x' * 20_000)
    assert manager.store_asset('81504106', 4, payload)

    info = _asset_info(manager, '81504106', 4)
    info.pop('content', None)
    info['type_name'] = 'Mesh'

    def fail_full_asset_read(*_args: object, **_kwargs: object) -> Never:
        msg = 'type detection must not read the full payload'
        raise AssertionError(msg)

    manager.get_asset = fail_full_asset_read

    assert manager.get_type_name_for_asset('81504106', 4) == 'Image'
    assert _content(info) is AssetContent.IMAGE
    assert info['type_name'] == 'Image'


def test_clear_memory_cache_evicts_loaded_asset_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    assert manager.store_asset('102', 9, MODEL_XML)
    assert manager.get_asset('102', 9) == MODEL_XML
    assert _asset_cache(manager)

    assert manager.clear_memory_cache() == 1
    assert _asset_cache(manager) == {}


def test_rigged_glb_is_only_offered_for_payloads_with_embedded_skinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    assert manager.store_asset('rigged', 4, b'rigged mesh')
    assert manager.store_asset('static', 4, b'static mesh')
    monkeypatch.setattr(mesh, 'is_rigged', _has_embedded_rig)

    rigged = manager.get_available_export_formats_for_asset('rigged', 4)
    assert ExportFormat.RIGGED_GLB in rigged
    assert ExportFormat.RIGGED_GLB not in manager.get_available_export_formats_for_asset('static', 4)


def test_rigged_glb_exports_as_a_separate_converted_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    assert manager.store_asset('123', 4, b'rigged mesh')
    monkeypatch.setattr(mesh, 'export_glb', _export_glb)

    exported = manager.export_asset('123', 4, export_format=ExportFormat.RIGGED_GLB)

    assert exported is not None
    assert exported.suffix == '.glb'
    assert exported.read_bytes() == b'glTF rig data'


def test_texturepack_slot_paths_live_in_persistent_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())

    slot_path = manager.get_texturepack_slot_path('9920600052', 1)

    assert (
        slot_path
        == tmp_path / 'ScraperCache' / 'TexturePack' / 'slots' / '9920600052_slot1.ktx2'
    )
    assert slot_path.parent.is_dir()


def test_deleting_texturepack_removes_persistent_raw_and_slot_archives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    asset_id = '9920600052'

    assert manager.store_asset(asset_id, 63, b'<TexturePack/>')
    assert manager.store_raw_asset(asset_id, 63, b'raw-sidecar')
    canonical = manager.get_texturepack_slot_path(asset_id, 0)
    canonical.write_bytes(b'canonical')
    archived = manager.get_texturepack_slot_pack_path(
        asset_id,
        0,
        3,
        0,
        1024,
        1024,
        1,
        'a' * 64,
    )
    archived.write_bytes(b'archive')

    assert manager.delete_asset(asset_id, 63)
    assert not manager.get_raw_asset_path(asset_id, 63).exists()
    assert not canonical.exists()
    assert not archived.exists()


def test_old_indexes_keep_their_detected_types_as_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = cache_manager_module.CacheManager(app_config=_Config())
    assert manager.store_asset('555', 1, MESH_PAYLOAD)
    assert manager.store_asset('556', 777, b'{"a": 1}')
    index = manager.index_file
    manager.save_index()
    text = index.read_text(encoding='utf-8')
    text = text.replace('"content": "mesh"', '"detected_type": "Mesh"')
    text = text.replace('"content": "json"', '"detected_type": "Json"')
    assert '"detected_type"' in text
    index.write_text(text, encoding='utf-8')

    reloaded = cache_manager_module.CacheManager(app_config=_Config())
    assert reloaded.get_content('555', 1) is AssetContent.MESH
    assert reloaded.get_content('556', 777) is AssetContent.JSON
    assert 'detected_type' not in _asset_info(reloaded, '555', 1)
    assert [asset['id'] for asset in reloaded.list_assets({'Json'})] == ['556']


def _png(size: int) -> bytes:
    """A PNG of random pixels, so it compresses poorly and stays large."""
    import io
    import os

    from PIL import Image

    buffer = io.BytesIO()
    Image.frombytes('RGB', (size, size), os.urandom(size * size * 3)).save(buffer, 'PNG')
    return buffer.getvalue()


def test_conversions_read_the_payload_not_the_twice_wrapped_cache_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gzip

    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager(app_config=_Config())

    # Roblox delivered the PNG gzipped, and the cache gzips it again on disk
    png = _png(96)
    assert manager.store_asset('1', 1, gzip.compress(png))
    exported = manager.export_asset('1', 1, export_format=ExportFormat.PNG)
    assert exported is not None and exported.read_bytes() == png
    copied = manager.convert_asset('1', 1, ExportFormat.PNG, tmp_path, 'copy')
    assert copied is not None and copied.read_bytes() == png


def test_copies_keep_animations_and_refuse_broken_meshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager(app_config=_Config())

    # A CurveAnimation copies as itself, not as keyframes
    document = rbx.Document()
    document.create('CurveAnimation').set_property('Name', 'Wave')
    assert manager.store_asset('2', 24, document.to_rbxm())
    export_format = copy_format(24, classify(document.to_rbxm()))
    assert export_format is ExportFormat.DOCUMENT_RBXMX
    copied = manager.convert_asset('2', 24, export_format, tmp_path, 'animation')
    assert copied is not None
    assert [item.class_name for item in rbx.Document.read(copied).roots] == ['CurveAnimation']

    # A mesh that won't convert is an error for a copy, and kept as it is by an export
    assert manager.store_asset('3', 4, b'version 4.00\n')
    with pytest.raises(mesh.MeshError):
        manager.convert_asset('3', 4, ExportFormat.OBJ, tmp_path, 'mesh')
    exported = manager.export_asset('3', 4, export_format=ExportFormat.OBJ)
    assert exported is not None and exported.suffix == '.mesh'


def test_empty_solid_model_operations_export_as_an_empty_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager(app_config=_Config())
    document = rbx.Document()
    union = document.create('PartOperationAsset')
    union.set_property('ChildData', rbx.Document().to_rbxm())
    assert manager.store_asset('4', 39, document.to_rbxm())
    exported = manager.export_asset('4', 39, export_format=ExportFormat.SOLID_MODEL_RBXMX)
    assert exported is not None
    assert len(rbx.Document.read(exported)) == 0
