"""Check that libfleasion's readers take a path as well as data, and that its converters write files.

Every reader takes an asset as Roblox delivers it: after a CDN metadata header,
compressed with Zstandard or gzip, or neither.
"""

from __future__ import annotations

import gzip
from compression import zstd
from typing import TYPE_CHECKING

import pytest
from libfleasion import animation, asset, csg, mesh, rbx, texture

from libfleasion.animation import Rig

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

TRIANGLE = 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n'


def _wrappings(data: bytes) -> dict[str, bytes]:
    """The data as Roblox may deliver it, by how it is wrapped."""
    return {
        'plain': data,
        'gzip': gzip.compress(data),
        'zstd': zstd.compress(data),
        'metadata': b'RBXH metadata\r\n' + data,
        'metadata zstd': b'RBXH metadata\r\n' + zstd.compress(data),
    }


def _write_each(directory: Path, data: bytes) -> list[Path]:
    """Write one file per wrapping of the data."""
    paths: list[Path] = []
    for name, wrapped in _wrappings(data).items():
        path = directory / name.replace(' ', '_')
        path.write_bytes(wrapped)
        paths.append(path)
    return paths


def _solid_model() -> rbx.Document:
    document = rbx.Document()
    root = document.create('PartOperationAsset')
    root.set_property('MeshData', csg.obj_to_csgmdl(TRIANGLE, 5))
    return document


def _r6_animation() -> bytes:
    document = rbx.Document()
    sequence = document.create('KeyframeSequence')
    keyframe = document.create('Keyframe', parent=sequence)
    keyframe.set_property('Time', 0.0)
    pose = document.create('Pose', parent=keyframe)
    pose.set_property('Name', 'Torso')
    pose.set_property('CFrame', rbx.CFrame(rbx.Vector3(0.0, 1.0)))
    pose.set_property('Weight', 1.0)
    return document.to_rbxm()


def test_meshes_are_read_from_wrapped_files(tmp_path: Path) -> None:
    obj = tmp_path / 'triangle.obj'
    obj.write_text(TRIANGLE)
    assert mesh.obj_to_mesh(obj, out=tmp_path / 'nested' / 'triangle.mesh') is None
    data = (tmp_path / 'nested' / 'triangle.mesh').read_bytes()

    expected = mesh.to_obj(data)
    for path in _write_each(tmp_path, data):
        assert mesh.is_mesh(path), path.name
        assert not mesh.is_rigged(path), path.name
        assert mesh.to_obj(path) == expected, path.name
        assert mesh.Mesh.read(path).faces == [[0, 1, 2]], path.name
        assert mesh.RiggedMesh.read(path) is None, path.name

    out = tmp_path / 'converted.obj'
    assert mesh.to_obj(tmp_path / 'gzip', out=out) is None
    assert out.read_bytes() == expected


def test_documents_and_csg_meshes_are_read_from_wrapped_files(tmp_path: Path) -> None:
    obj = tmp_path / 'triangle.obj'
    obj.write_text(TRIANGLE)
    data = _solid_model().to_rbxm()

    for path in _write_each(tmp_path, data):
        assert asset.classify(path) is asset.AssetKind.RBXM, path.name
        assert csg.has_mesh(rbx.Document.read(path)), path.name

    document = rbx.Document.read(tmp_path / 'metadata_zstd')
    assert csg.replace_mesh(document, obj) == csg.MeshReplacement(1, 5)
    assert csg.mesh_intermediary(document, out=tmp_path / 'surface.obj') is None
    assert (tmp_path / 'surface.obj').read_bytes() == csg.mesh_intermediary(document)
    assert csg.decompose_to(document, tmp_path / 'parts.obj') is False

    blob = csg.obj_to_csgmdl(obj, 3)
    assert csg.version(blob) == 3
    assert document.to_rbxmx(out=tmp_path / 'model.rbxmx') is None
    assert asset.classify(tmp_path / 'model.rbxmx') is asset.AssetKind.RBXMX


def test_animations_convert_from_file_to_file(tmp_path: Path) -> None:
    paths = _write_each(tmp_path, _r6_animation())
    for path in paths:
        assert animation.detect_rig(path) == Rig.R6, path.name
        assert len(animation.keyframes(path)) == 1, path.name

    r15 = tmp_path / 'out' / 'r15.rbxmx'
    curves = tmp_path / 'out' / 'curves.rbxmx'
    assert animation.convert_rig(paths[0], Rig.R15, out=r15) is None
    assert animation.to_curves(paths[1], out=curves) is None
    assert animation.detect_rig(r15) == Rig.R15
    assert b'CurveAnimation' in curves.read_bytes()
    assert b'KeyframeSequence' in animation.to_keyframes(curves)


def test_textures_are_read_and_written_as_files(tmp_path: Path) -> None:
    image = texture.RgbaImage(2, 2, bytes(range(16)))
    ktx = tmp_path / 'image.ktx2'
    assert image.to_ktx2(out=ktx) is None

    for path in _write_each(tmp_path, ktx.read_bytes()):
        assert texture.decode_image(path) == image, path.name
        chain = texture.MipChain.read(path)
        assert chain is not None and chain.base() == image, path.name

    png = tmp_path / 'image.png'
    assert texture.ktx_to_png(tmp_path / 'gzip', out=png) is None
    assert png.read_bytes()[:4] == b'\x89PNG'
    assert image.to_png() == png.read_bytes()
    assert image.to_png(out=tmp_path / 'again.png') is None
    assert (tmp_path / 'again.png').read_bytes() == png.read_bytes()


@pytest.mark.parametrize(
    'read',
    [mesh.to_obj, mesh.Mesh.read, rbx.Document.read, animation.keyframes, texture.decode_image],
)
def test_missing_files_raise_file_not_found(
    tmp_path: Path, read: Callable[[Path], object]
) -> None:
    missing = tmp_path / 'missing.bin'
    with pytest.raises(FileNotFoundError, match='missing.bin'):
        read(missing)


def test_checks_answer_no_for_missing_files(tmp_path: Path) -> None:
    missing = tmp_path / 'missing.bin'
    assert not mesh.is_mesh(missing)
    assert not mesh.is_rigged(missing)
    assert asset.classify(missing) is asset.AssetKind.UNKNOWN
    assert animation.detect_rig(missing) == Rig.UNKNOWN


def test_a_str_is_text_never_a_path(tmp_path: Path) -> None:
    obj = tmp_path / 'triangle.obj'
    obj.write_text(TRIANGLE)
    assert mesh.obj_to_mesh(TRIANGLE) == mesh.obj_to_mesh(obj)
    with pytest.raises(TypeError, match='not str'):
        mesh.to_obj(str(obj))  # pyright: ignore[reportArgumentType]
