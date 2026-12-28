from __future__ import annotations

import gzip
import math
import struct
from typing import TYPE_CHECKING

import pytest

from fleasion.cache import conversions
from fleasion.proxy.addons.texture_stripper import meshes
from libfleasion import csg, rbx

if TYPE_CHECKING:
    from pathlib import Path

TRIANGLE = 'v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0.5 0.25\nf 1/1 2 3\n'


def test_csgmdl_v5_quantized_vectors_roundtrip_with_offset_encoding() -> None:
    vertices = [
        csg.CsgVertex((0.0, 0.0, 0.0), normal=(1.0, 0.0, 0.0), tangent=(0, 1, 0)),
        csg.CsgVertex((1.0, 0.0, 0.0), normal=(0.0, -1.0, 0.0), tangent=(0, 1, 0)),
        csg.CsgVertex((0.0, 1.0, 0.0), normal=(0.0, 0.0, 1.0), tangent=(0, 1, 0)),
    ]
    parsed = csg.CsgMesh.read(csg.CsgMesh(vertices, [0, 1, 2]).encode(5)).vertices
    assert math.isclose(parsed[0].normal[0], 1.0)
    assert math.isclose(parsed[0].normal[1], 0.0, abs_tol=1e-6)
    assert math.isclose(parsed[1].normal[1], -1.0)
    assert math.isclose(parsed[2].normal[2], 1.0)
    assert math.isclose(parsed[0].tangent[0], 0.0, abs_tol=1e-6)
    assert math.isclose(parsed[0].tangent[1], 1.0)


def test_csgmdl_v4_counted_range_list_is_used_as_submesh_boundaries() -> None:
    vertices = [
        csg.CsgVertex((0.0, 0.0, 0.0)),
        csg.CsgVertex((1.0, 0.0, 0.0)),
        csg.CsgVertex((0.0, 1.0, 0.0)),
        csg.CsgVertex((1.0, 1.0, 0.0)),
    ]
    encrypted_v2 = csg.CsgMesh(vertices, [0, 1, 2, 1, 3, 2]).encode(2)
    plain = bytearray(csg.xor_buffer(encrypted_v2))
    plain[6:10] = struct.pack('<i', 4)
    plain.extend(struct.pack('<4I', 3, 0, 3, 6))
    parsed = csg.CsgMesh.read(csg.xor_buffer(bytes(plain)))
    assert parsed.version == 4
    assert parsed.indices == [0, 1, 2, 1, 3, 2]
    assert parsed.boundaries == [0, 3, 6]


def test_solidmodel_conversions_keep_uv_orientation_and_transform_parts(tmp_path: Path) -> None:
    data = csg.obj_to_csgmdl(TRIANGLE, version=5)
    assert data == csg.CsgMesh.from_obj(TRIANGLE).encode(5)
    document = rbx.Document()
    root = document.create('PartOperationAsset')
    root.set_property('Name', 'Example')
    root.set_property('MeshData', data)
    children = rbx.Document()
    negative = children.create('NegateOperation')
    negative.set_property('MeshData', data)
    negative.set_property('CFrame', rbx.CFrame(rbx.Vector3(3.0)))
    root.set_property('ChildData', children.to_rbxm())
    output = tmp_path / 'converted.obj'
    obj = csg.visual_mesh(document).to_obj().decode()
    assert 'o Example' in obj
    assert 'vt 0.5 0.75' in obj
    assert csg.decompose_to(document, output)
    obj = output.read_text(encoding='utf-8')
    assert 'usemtl NegativePartMaterial' in obj
    assert 'v 4 0 0 ' in obj
    assert 'newmtl NegativePartMaterial' in output.with_suffix('.mtl').read_text(encoding='utf-8')
    decomposition = csg.decompose(document, mtl_name='parts.mtl')
    assert decomposition is not None
    assert decomposition.obj.startswith(b'# Exported from Roblox SolidModel CSG data')
    assert b'mtllib parts.mtl' in decomposition.obj
    assert decomposition.mtl == output.with_suffix('.mtl').read_bytes()
    assert b'mtllib converted.mtl' in output.read_bytes()


def test_obj_intermediary_undoes_texture_flip_for_binary_and_xml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(conversions, 'APP_CACHE_DIR', tmp_path / 'cache')
    document = rbx.Document()
    root = document.create('PartOperationAsset')
    root.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 5))

    # The document's contents pick the conversion, whatever the file is called
    for name, data in (('example.bin', document.to_rbxm()), ('example', document.to_rbxmx())):
        path = tmp_path / name
        path.write_bytes(data)
        cached = conversions.obj_intermediary(path)
        assert cached.parent == tmp_path / 'cache'
        assert 'vt 0.500000 0.250000' in cached.read_text(encoding='utf-8')
        assert conversions.obj_intermediary(path) == cached


def test_obj_intermediary_refuses_other_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(conversions, 'APP_CACHE_DIR', tmp_path / 'cache')
    path = tmp_path / 'notes.mesh'
    path.write_bytes(b'not a mesh')
    with pytest.raises(ValueError, match='not a mesh or SolidModel'):
        conversions.obj_intermediary(path)
    assert not (tmp_path / 'cache').exists()


def test_child_extraction_only_fills_missing_operation_surfaces() -> None:
    asset = rbx.Document()
    root = asset.create('PartOperationAsset')
    root.set_property('MeshData', b'combined')
    children = rbx.Document()
    children.create('UnionOperation')
    negative = children.create('NegateOperation')
    negative.set_property('MeshData', b'original')
    children.create('Folder')
    root.set_property('ChildData', children.to_rbxm())
    extracted = csg.child_document(asset, fill_missing=True)
    assert extracted is not None
    properties = {item.class_name: item.get_property('MeshData') for item in extracted.roots}
    union = properties['UnionOperation']
    preserved = properties['NegateOperation']
    assert union is not None and union.value == b'combined'
    assert preserved is not None and preserved.value == b'original'
    assert properties['Folder'] is None


def test_replacement_matches_original_version_and_preserves_unrelated_roots() -> None:
    doc = rbx.Document()
    union = doc.create('UnionOperation')
    union.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 5))
    union.set_property('Color', rbx.Color3uint8(1, 2, 3))
    negative = doc.create('NegateOperation')
    negative.set_property('Color3uint8', rbx.Color3uint8(4, 5, 6))
    folder = doc.create('Folder')
    assert csg.has_mesh(doc)
    assert csg.replace_mesh(doc, TRIANGLE) == csg.MeshReplacement(2, 5)
    assert csg.replace_mesh(doc, TRIANGLE, version=3) == csg.MeshReplacement(2, 3)
    for item in (union, negative):
        data = item.get_property('MeshData')
        assert data is not None and data.value == csg.obj_to_csgmdl(TRIANGLE, 3)
        # Roblox saves a part's color under this name only
        color = item.get_property('Color3uint8')
        assert color is not None and color.value == rbx.Color3uint8(255, 255, 255)
        assert item.get_property('Color') is None
    assert folder.get_property('MeshData') is None


def test_gzip_preview_shows_the_combined_surface_without_child_geometry(tmp_path: Path) -> None:
    doc = rbx.Document()
    root = doc.create('PartOperationAsset')
    root.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 4))
    source = tmp_path / 'asset.bin'
    source.write_bytes(gzip.compress(doc.to_rbxm()))
    preview = csg.visual_mesh(rbx.Document.read(source)).to_obj()
    assert b'o CSGMesh' in preview
    assert csg.decompose(doc) is None
    assert not csg.decompose_to(doc, tmp_path / 'nothing.obj')
    assert not (tmp_path / 'nothing.obj').exists()


def test_proxy_recognizes_csg_beyond_the_metadata_window(tmp_path: Path) -> None:
    doc = rbx.Document()
    root = doc.create('PartOperationAsset')
    root.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 5))
    source = tmp_path / 'replacement.bin'
    for padding in (262_138, 262_132, 262_144):
        source.write_bytes(b'RBXH' + bytes(padding) + doc.to_rbxm())
        assert meshes.is_csgmdl_bin(source)
    doc.create('Workspace')
    source.write_bytes(b'RBXH' + bytes(262_144) + doc.to_rbxm())
    assert meshes.is_csgmdl_bin(source)


def test_proxy_replaces_compressed_solidmodel_with_direct_obj(tmp_path: Path) -> None:
    doc = rbx.Document()
    root = doc.create('PartOperationAsset')
    root.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 5))
    original = gzip.compress(doc.to_rbxm())
    source = tmp_path / 'replacement.obj'
    source.write_text(TRIANGLE, encoding='utf-8')
    replaced = meshes.inject_obj_into_solidmodel(original, source, prefer_v3=True)
    surface = csg.visual_mesh(rbx.Document.read(replaced)).mesh
    assert surface.version == 3
    assert surface.indices == [0, 1, 2]


def test_visual_mesh_names_its_surface() -> None:
    doc = rbx.Document()
    root = doc.create('PartOperationAsset')
    root.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 5))
    visual = csg.visual_mesh(doc)
    assert visual.name == 'CSGMesh'
    assert visual.mesh is visual.mesh
    assert visual.mesh.indices == [0, 1, 2]
    assert repr(visual) == "<VisualMesh 'CSGMesh' with 3 vertices and 1 faces>"
    assert visual.to_obj() == visual.mesh.to_obj('CSGMesh')
