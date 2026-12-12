from __future__ import annotations

import gzip
import math
import struct
from typing import TYPE_CHECKING

from fleasion.cache.tools.solidmodel_converter import converter, mesh_intermediary
from fleasion.proxy.addons.texture_stripper import meshes
from libfleasion import csg, rbx

if TYPE_CHECKING:
    from pathlib import Path

TRIANGLE = 'v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0.5 0.25\nf 1/1 2 3\n'


def test_csgmdl_v5_quantized_vectors_roundtrip_with_offset_encoding() -> None:
    vertices = [
        csg.Vertex((0.0, 0.0, 0.0), normal=(1.0, 0.0, 0.0), tangent=(0, 1, 0)),
        csg.Vertex((1.0, 0.0, 0.0), normal=(0.0, -1.0, 0.0), tangent=(0, 1, 0)),
        csg.Vertex((0.0, 1.0, 0.0), normal=(0.0, 0.0, 1.0), tangent=(0, 1, 0)),
    ]
    parsed = csg.Mesh.read(csg.Mesh(vertices, [0, 1, 2]).encode(5)).vertices
    assert math.isclose(parsed[0].normal[0], 1.0)
    assert math.isclose(parsed[0].normal[1], 0.0, abs_tol=1e-6)
    assert math.isclose(parsed[1].normal[1], -1.0)
    assert math.isclose(parsed[2].normal[2], 1.0)
    assert math.isclose(parsed[0].tangent[0], 0.0, abs_tol=1e-6)
    assert math.isclose(parsed[0].tangent[1], 1.0)


def test_csgmdl_v4_counted_range_list_is_used_as_submesh_boundaries() -> None:
    vertices = [
        csg.Vertex((0.0, 0.0, 0.0)),
        csg.Vertex((1.0, 0.0, 0.0)),
        csg.Vertex((0.0, 1.0, 0.0)),
        csg.Vertex((1.0, 1.0, 0.0)),
    ]
    encrypted_v2 = csg.Mesh(vertices, [0, 1, 2, 1, 3, 2]).encode(2)
    plain = bytearray(csg.xor_buffer(encrypted_v2))
    plain[6:10] = struct.pack('<i', 4)
    plain.extend(struct.pack('<4I', 3, 0, 3, 6))
    parsed = csg.Mesh.read(csg.xor_buffer(bytes(plain)))
    assert parsed.version == 4
    assert parsed.indices == [0, 1, 2, 1, 3, 2]
    assert parsed.boundaries == [0, 3, 6]


def test_solidmodel_conversions_keep_uv_orientation_and_transform_parts(tmp_path: Path) -> None:
    data = csg.from_obj(TRIANGLE, version=5)
    assert data == csg.Mesh.from_obj(TRIANGLE).encode(5)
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
    converter.export_obj_from_doc(document, output)
    obj = output.read_text(encoding='utf-8')
    assert 'o Example' in obj
    assert 'vt 0.5 0.75' in obj
    converter.export_obj_from_doc(document, output, decompose=True)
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


def test_cached_obj_undoes_texture_flip_for_binary_and_xml(tmp_path: Path) -> None:
    document = rbx.Document()
    root = document.create('PartOperationAsset')
    root.set_property('MeshData', csg.from_obj(TRIANGLE, 5))
    path = tmp_path / 'example.bin'
    path.write_bytes(document.to_rbxm())
    cached = mesh_intermediary.cached_obj(path, 'bin')
    assert 'vt 0.500000 0.250000' in cached.read_text(encoding='utf-8')
    path = path.with_suffix('.rbxmx')
    path.write_bytes(document.to_rbxmx())
    assert 'vt 0.500000 0.250000' in mesh_intermediary.cached_obj(path, 'rbxmx').read_text(
        encoding='utf-8'
    )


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
    union.set_property('MeshData', csg.from_obj(TRIANGLE, 5))
    negative = doc.create('NegateOperation')
    folder = doc.create('Folder')
    assert csg.has_mesh(doc)
    assert csg.replace_mesh(doc, TRIANGLE) == (2, 5)
    assert csg.replace_mesh(doc, TRIANGLE, version=3) == (2, 3)
    for item in (union, negative):
        data = item.get_property('MeshData')
        assert data is not None and data.value == csg.from_obj(TRIANGLE, 3)
        color = item.get_property('Color')
        assert color is not None and color.value == rbx.Color3uint8(255, 255, 255)
    assert folder.get_property('MeshData') is None


def test_gzip_preview_and_decomposed_export_fall_back_to_combined_surface(tmp_path: Path) -> None:
    doc = rbx.Document()
    root = doc.create('PartOperationAsset')
    root.set_property('MeshData', csg.from_obj(TRIANGLE, 4))
    source = tmp_path / 'asset.bin'
    source.write_bytes(gzip.compress(doc.to_rbxm()))
    preview = converter.solidmodel_obj(rbx.Document.read(source.read_bytes()))
    output = tmp_path / 'model.obj'
    converter.convert_file(source, output, decompose=True)
    assert b'o CSGMesh' in preview
    assert output.read_bytes() == preview
    assert not output.with_suffix('.mtl').exists()
    assert csg.decompose(doc) is None
    assert not csg.decompose_to(doc, tmp_path / 'nothing.obj')
    assert not (tmp_path / 'nothing.obj').exists()


def test_proxy_replaces_compressed_solidmodel_with_direct_obj(tmp_path: Path) -> None:
    doc = rbx.Document()
    root = doc.create('PartOperationAsset')
    root.set_property('MeshData', csg.from_obj(TRIANGLE, 5))
    original = gzip.compress(doc.to_rbxm())
    source = tmp_path / 'replacement.obj'
    source.write_text(TRIANGLE, encoding='utf-8')
    replaced = meshes.inject_obj_into_solidmodel(original, source, prefer_v3=True)
    _, surface = csg.visual_mesh(rbx.Document.read(replaced))
    assert surface.version == 3
    assert surface.indices == [0, 1, 2]
