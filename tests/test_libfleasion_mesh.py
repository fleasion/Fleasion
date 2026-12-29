"""Native FileMesh and CSGMDL bindings and optional real cache checks."""

from __future__ import annotations

import gzip

import pytest

from libfleasion import csg, mesh, rbx
from tests.asset_corpus import AssetKind, corpus_assets

OBJ = """v 0 0 0 1 0 0
v 1 0 0
v 0 1 0
vt 0.25 0.75
vn 0 0 1
f 1/1/1 2 3
"""


def test_obj_to_filemesh_and_back() -> None:
    source = mesh.Mesh.from_obj(OBJ)
    assert source.vertices[0].uv == [0.25, 0.75, 0.0]
    assert source.vertices[0].color == bytes([255, 0, 0, 255])
    assert source.faces == [[0, 1, 2]]

    data = source.to_v2()
    assert data == mesh.obj_to_mesh(OBJ)
    assert mesh.Mesh.read(data).vertices == source.vertices
    assert mesh.to_obj(gzip.compress(data)) == mesh.to_obj(data) == source.to_obj()
    assert b'vt 0.250000 0.750000' in mesh.to_obj(data)
    assert not mesh.is_rigged(data)
    assert mesh.RiggedMesh.read(data) is None


def test_invalid_mesh_is_a_value_error() -> None:
    with pytest.raises(mesh.MeshError, match='Draco size'):
        mesh.to_obj(b'version 7.00\nCOREMESH\x02\0\0\0\x04\0\0\0\x01\0\0\0')
    with pytest.raises(mesh.MeshError, match='line 2'):
        mesh.obj_to_mesh('v 0 1 2\nf 1 2 3')
    with pytest.raises(mesh.MeshError):
        mesh.export_glb(mesh.obj_to_mesh(OBJ))


@pytest.mark.parametrize('version', [2, 3, 4, 5])
def test_csg_attributes_and_intermediary(version: int) -> None:
    data = csg.obj_to_csgmdl(OBJ, version)
    assert csg.version(data) == version
    assert csg.CsgMesh.from_obj(OBJ).encode(version) == data
    decoded = csg.CsgMesh.read(data)
    assert decoded.version == version
    assert decoded.vertex_count == 3
    assert decoded.face_count == 1
    assert decoded.vertices[0].uv == [0.25, 0.25]
    assert decoded.indices == [0, 1, 2]
    assert b'vt 0.25 0.25' in decoded.to_obj('Model')
    assert b'vt 0.250000 0.750000' in decoded.intermediary()
    assert csg.CsgMesh(decoded.vertices, decoded.indices).encode(version) == data
    with pytest.raises(mesh.MeshError):
        csg.CsgMesh.read(data[:24])


def test_csg_v5_matches_the_original_writer_and_names_the_side() -> None:
    # Captured from the Python serializer for OBJ above, apart from the sides the
    # vertices face, 3, 2 and 2, which it always gave as 1
    expected = bytes.fromhex(
        '157d2915756c3504346903000000000000000000000000000000803f000000000000000000000000'
        '0000803f00000000030012000000ff7fff7ffeffff7ffeffff7fff7ffeffff7f0300ff0000ffffff'
        'ffffffffffff030003020203000000803e0000803e000000000000803f000000000000803f030012'
        '000000feffff7fff7ffeffff7fff7ffeffff7fff7f03000000030000000001010200000000030000'
        '00'
    )
    assert csg.obj_to_csgmdl(OBJ, 5) == expected
    assert csg.CsgMesh.read(expected).indices == [0, 1, 2]


def test_csg_visual_only_drops_physics_submeshes() -> None:
    source = csg.CsgMesh.from_obj(OBJ)
    parts = csg.CsgMesh(source.vertices, [0, 1, 2, 2, 1, 0], [0, 3, 6])
    assert csg.CsgMesh.read(parts.encode(4)).boundaries == [0, 3, 6]
    visual = csg.CsgMesh.read(parts.encode(4), visual_only=True)
    assert visual.indices == [0, 1, 2]
    assert visual.boundaries == []


def test_cached_meshes() -> None:
    for asset in corpus_assets(AssetKind.MESH):
        assert mesh.is_mesh(asset.data), asset
        obj = mesh.to_obj(asset.data)
        assert b'# Vertices:' in obj, asset
        if mesh.is_rigged(asset.data):
            assert mesh.export_glb(asset.data).startswith(b'glTF'), asset


def test_cached_csg_geometry() -> None:
    for asset in corpus_assets(AssetKind.RBXM):
        for instance in rbx.Document.read(asset.data).instances:
            prop = instance.get_property('MeshData')
            if prop and isinstance(prop.value, bytes) and csg.version(prop.value):
                original = csg.CsgMesh.read(prop.value)
                decoded = csg.CsgMesh.read(original.encode(original.version))
                assert decoded.indices == original.indices, asset
                assert decoded.boundaries == original.boundaries, asset
                assert decoded.vertices == original.vertices, asset


def test_geometry_lays_out_triangle_corners_for_opengl() -> None:
    import numpy as np

    data = mesh.obj_to_mesh(OBJ)
    geometry = mesh.Geometry.read(gzip.compress(data))
    assert geometry == mesh.Mesh.read(data).geometry()
    assert (geometry.triangle_count, geometry.vertex_count) == (1, 3)

    # A FileMesh stores up for corners without a normal, while OBJ corners
    # take their triangle's
    from_obj = np.frombuffer(mesh.Geometry.from_obj(OBJ).normals, dtype=np.float32)
    assert from_obj.reshape(-1, 3)[1].tolist() == [0, 0, 1]

    positions = np.frombuffer(geometry.positions, dtype=np.float32).reshape(-1, 3)
    normals = np.frombuffer(geometry.normals, dtype=np.float32).reshape(-1, 3)
    colors = np.frombuffer(geometry.colors, dtype=np.float32).reshape(-1, 3)
    assert positions.tolist() == [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    assert normals[0].tolist() == [0, 0, 1]
    assert colors[0].tolist() == [1, 0, 0]

    framed = np.frombuffer(geometry.normalized().positions, dtype=np.float32)
    assert np.abs(framed).max() == pytest.approx(1.0)

    cuboid = mesh.Geometry.cuboid(rbx.Vector3(1.0, 2.0, 3.0))
    assert cuboid.triangle_count == 12
    with pytest.raises(mesh.MeshError):
        mesh.Geometry.read(b'not a mesh')


def test_csg_geometry_drops_repeated_corners() -> None:
    blob = csg.obj_to_csgmdl(OBJ, 5)
    surface = csg.CsgMesh.read(blob)
    geometry = surface.geometry()
    assert geometry.triangle_count == 1
    assert geometry.vertex_count == len(surface.vertices)


@pytest.mark.parametrize('kind', [mesh.Mesh, csg.CsgMesh], ids=lambda kind: kind.__name__)
def test_both_meshes_satisfy_the_shared_contract(kind: type[mesh.Mesh | csg.CsgMesh]) -> None:
    source: mesh.TriangleMesh = kind.from_obj(OBJ)
    assert isinstance(source, mesh.TriangleMesh)
    assert all(isinstance(vertex, mesh.MeshVertex) for vertex in source.vertices)
    assert (source.vertex_count, source.face_count) == (3, 1)
    assert [list(face) for face in source.faces] == [[0, 1, 2]]
    assert source.geometry().triangle_count == 1
    assert source.to_obj().startswith(b'# ')
    assert not isinstance(b'', mesh.TriangleMesh)


def test_geometry_takes_one_color_for_every_corner() -> None:
    import numpy as np

    white = mesh.Geometry.cuboid(rbx.Vector3(1.0, 2.0, 3.0))
    teal = white.with_color(rbx.Color3(0.0, 0.5, 0.5))
    assert teal.positions == white.positions
    assert teal.normals == white.normals
    colors = np.frombuffer(teal.colors, dtype=np.float32).reshape(-1, 3)
    assert len(colors) == teal.triangle_count * 3
    assert (colors == [0.0, 0.5, 0.5]).all()
