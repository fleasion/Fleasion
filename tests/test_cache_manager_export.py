from collections.abc import Callable
from pathlib import Path
from typing import Never, cast

import pytest

from fleasion.cache import cache_manager as cache_manager_module
from libfleasion import mesh, rbx
from libfleasion.asset import AssetKind, classify
from fleasion.cache.asset_content import AssetContent
from fleasion.cache.cache_manager import CacheManager, entry_content
from fleasion.cache.export_formats import ExportFormat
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


def _has_embedded_rig(path: Path) -> bool:
    return path.stem == 'rigged'


def _export_glb(_path: Path, *, out: Path) -> None:
    out.write_bytes(b'glTF rig data')


class _Config:
    export_naming = ['id']


def test_places_export_only_as_places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())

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
    exported = manager.export_asset('123', 9)
    assert exported is not None
    assert exported.suffix == '.rbxl'


def test_models_export_as_either_model_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())

    assert manager.store_asset('124', 10, MODEL_XML)
    formats = manager.get_available_export_formats_for_asset('124', 10)
    assert formats[:2] == [ExportFormat.DOCUMENT_RBXM, ExportFormat.DOCUMENT_RBXMX]
    assert formats[-2:] == [ExportFormat.BIN, ExportFormat.RAW]

    exported = manager.export_asset('124', 10, export_format=ExportFormat.DOCUMENT_RBXM)
    assert exported is not None
    assert classify(exported) is AssetKind.RBXM


def test_image_typed_mesh_payload_is_displayed_as_mesh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())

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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())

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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())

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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
    assert manager.store_asset('102', 9, MODEL_XML)
    assert manager.get_asset('102', 9) == MODEL_XML
    assert _asset_cache(manager)

    assert manager.clear_memory_cache() == 1
    assert _asset_cache(manager) == {}


def test_rigged_glb_is_only_offered_for_payloads_with_embedded_skinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
    assert manager.store_asset('rigged', 4, b'rigged mesh')
    assert manager.store_asset('static', 4, b'static mesh')
    monkeypatch.setattr(mesh, 'is_rigged', _has_embedded_rig)

    rigged = manager.get_available_export_formats_for_asset('rigged', 4)
    assert ExportFormat.RIGGED_GLB in rigged
    assert ExportFormat.RIGGED_GLB not in manager.get_available_export_formats_for_asset('static', 4)


def test_rigged_glb_exports_as_a_separate_converted_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
    assert manager.store_asset('123', 4, b'rigged mesh')
    monkeypatch.setattr(mesh, 'export_glb', _export_glb)

    exported = manager.export_asset('123', 4, export_format=ExportFormat.RIGGED_GLB)

    assert exported is not None
    assert exported.suffix == '.glb'
    assert exported.read_bytes() == b'glTF rig data'


def test_texturepack_slot_paths_live_in_persistent_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())

    slot_path = manager.get_texturepack_slot_path('9920600052', 1)

    assert (
        slot_path
        == tmp_path / 'FleasionNT' / 'Cache' / 'TexturePack' / 'slots' / '9920600052_slot1.ktx2'
    )
    assert slot_path.parent.is_dir()


def test_deleting_texturepack_removes_persistent_raw_and_slot_archives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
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
    monkeypatch.setattr(cache_manager_module, 'CONFIG_DIR', tmp_path)
    manager = cache_manager_module.CacheManager(config_manager=_Config())
    assert manager.store_asset('555', 1, MESH_PAYLOAD)
    assert manager.store_asset('556', 777, b'{"a": 1}')
    index = manager.index_file
    manager.save_index()
    text = index.read_text(encoding='utf-8')
    text = text.replace('"content": "mesh"', '"detected_type": "Mesh"')
    text = text.replace('"content": "json"', '"detected_type": "Json"')
    assert '"detected_type"' in text
    index.write_text(text, encoding='utf-8')

    reloaded = cache_manager_module.CacheManager(config_manager=_Config())
    assert reloaded.get_content('555', 1) is AssetContent.MESH
    assert reloaded.get_content('556', 777) is AssetContent.JSON
    assert 'detected_type' not in _asset_info(reloaded, '555', 1)
    assert [asset['id'] for asset in reloaded.list_assets({'Json'})] == ['556']
