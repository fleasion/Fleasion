"""FileMesh layouts read by `libfleasion.mesh`, from v1 text to v7 Draco."""

from __future__ import annotations

import gzip
import struct

import pytest

from libfleasion import mesh

EARLY_MESH = b'version 1.00\n1\n[0,0,0][0,1,0][0,0,0][1,0,0][0,1,0][1,0,0][0,1,0][0,1,0][0,1,0]'


def test_mesh_data_detection_accepts_early_meshes_and_gzip_wrappers() -> None:
    assert mesh.is_mesh(EARLY_MESH)
    assert mesh.is_mesh(gzip.compress(EARLY_MESH))


def test_early_mesh_converts_to_obj() -> None:
    obj = mesh.to_obj(EARLY_MESH)

    assert b'v 0.0 0.0 0.0' in obj
    assert b'v 0.5 0.0 0.0' in obj
    assert b'f 1/1/1 2/2/2 3/3/3' in obj


def _chunk(name: str, version: int, payload: bytes) -> bytes:
    return (
        name.encode('ascii').ljust(8, b'\0') + struct.pack('<II', version, len(payload)) + payload
    )


def _vertex(
    position: tuple[float, float, float],
    uv: tuple[float, float],
    color: tuple[int, int, int, int],
) -> bytes:
    return struct.pack(
        '<8f4b4B',
        *position,
        0.0,
        0.0,
        1.0,
        *uv,
        0,
        0,
        0,
        0,
        *color,
    )


def _v6_mesh() -> bytes:
    vertices = b''.join(
        (
            _vertex((0.0, 0.0, 0.0), (0.0, 0.0), (255, 0, 0, 255)),
            _vertex((1.0, 0.0, 0.0), (1.0, 0.0), (0, 255, 0, 255)),
            _vertex((0.0, 1.0, 0.0), (0.0, 1.0), (0, 0, 255, 255)),
            _vertex((1.0, 1.0, 0.0), (1.0, 1.0), (255, 255, 255, 255)),
        )
    )
    coremesh = (
        struct.pack('<I', 4)
        + vertices
        + struct.pack('<I', 2)
        + struct.pack('<III', 0, 1, 2)
        + struct.pack('<III', 1, 3, 2)
    )
    lods = struct.pack('<HBI3I', 0, 1, 3, 0, 1, 2)
    unknown_v2_chunk = _chunk('UNKNOWN', 2, b'abcd')
    return (
        b'version 6.00\n'
        + unknown_v2_chunk
        + _chunk('COREMESH', 1, coremesh)
        + _chunk('LODS', 1, lods)
    )


def test_v6_raw_coremesh_converts_without_draco() -> None:
    obj = mesh.to_obj(_v6_mesh())

    assert b'# Vertices: 4, Faces: 1' in obj
    assert b'v 0.000000 0.000000 0.000000 1.000000 0.000000 0.000000' in obj
    assert b'vn 0.000000 0.000000 1.000000' in obj
    assert b'vt 0.000000 1.000000 0.0' in obj
    assert b'f 1/1/1 2/2/2 3/3/3' in obj
    assert b'f 2/2/2 4/4/4 3/3/3' not in obj


def test_chunked_mesh_rejects_a_chunk_that_exceeds_the_file() -> None:
    malformed = b'version 6.00\n' + b'COREMESH' + struct.pack('<II', 1, 100) + b'\0'

    with pytest.raises(mesh.MeshError, match='truncated'):
        mesh.to_obj(malformed)


def test_v7_draco_length_is_part_of_coremesh_payload() -> None:
    # A single triangle encoded with DracoPy in point order
    bitstream = bytes.fromhex(
        '445241434f0202010000000103010001020101000903000002000101000303ad2a551503a07a8188'
        '0100000000ff3f00000000000000000000000000000000803f0e'
    )
    coremesh = struct.pack('<I', len(bitstream)) + bitstream
    data = b'version 7.00\n' + _chunk('COREMESH', 2, coremesh)

    obj = mesh.to_obj(data)

    assert b'# Vertices: 3, Faces: 1' in obj
    assert b'v 1.000000 0.000000 0.000000' in obj
    assert b'f 1/1/1 2/2/2 3/3/3' in obj


def test_v7_rejects_a_mismatched_draco_length() -> None:
    coremesh = struct.pack('<I', 100) + b'too short'
    data = b'version 7.00\n' + _chunk('COREMESH', 2, coremesh)

    with pytest.raises(mesh.MeshError, match='Draco size'):
        mesh.to_obj(data)


def test_v7_can_also_contain_raw_coremesh() -> None:
    raw = _v6_mesh()
    assert mesh.to_obj(raw.replace(b'6.00', b'7.00')) == mesh.to_obj(raw)
