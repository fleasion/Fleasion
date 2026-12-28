"""Check libfleasion.rbx's bindings, which replaced Fleasion's Python RBXM tools.

Before the switch, reading and writing were checked against the Python tools
on every document in a local cache, by content.
"""

from __future__ import annotations

import gzip
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from libfleasion import rbx
from libfleasion.asset import AssetKind as Kind, classify

from tests.asset_corpus import AssetKind, corpus_assets

if TYPE_CHECKING:
    from pathlib import Path

type Shape = list[tuple[str, dict[str, object]]]


def _shape(document: rbx.Document) -> Shape:
    """Each instance's class and properties, breadth first, with Refs as positions."""
    order: list[rbx.Instance] = []
    queue = list(document.roots)
    while queue:
        instance = queue.pop(0)
        order.append(instance)
        queue.extend(instance.children)
    position = {instance.referent: index for index, instance in enumerate(order)}

    def comparable(value: rbx.Value) -> object:
        # NaN never equals itself, so it compares as text, as value classes do by repr
        if isinstance(value, float) and math.isnan(value):
            return 'nan'
        if value is None or isinstance(value, (str, bytes, bool, int, float)):
            return value
        return repr(value)

    def value(prop: rbx.Property) -> object:
        if prop.format == rbx.Format.Ref:
            return position.get(prop.value) if isinstance(prop.value, int) else None
        if prop.format in {rbx.Format.String, rbx.Format.BinaryString, rbx.Format.Bytecode}:
            # XML keeps bytecode, and text it cannot hold, as binary strings
            raw = prop.value
            return (rbx.Format.String, raw.encode() if isinstance(raw, str) else raw)
        return (prop.format, comparable(prop.value))

    return [
        (instance.class_name, {name: value(prop) for name, prop in instance.properties.items()})
        for instance in order
    ]


def _sample() -> rbx.Document:
    document = rbx.Document()
    document.metadata = [('ExplicitAutoJoints', 'true')]
    model = document.create('Model')
    part = document.create('Part', parent=model)
    part.set_property('Name', 'Brick')
    part.set_property('Size', rbx.Vector3(4, 1.5, 2))
    part.set_property('Anchored', True)
    part.set_property('Target', model.referent, format=rbx.Format.Ref)
    part.set_property('MeshData', b'\x00\xff')
    part.set_property('Color', rbx.Color3uint8(255, 0, 10))
    part.set_property('CFrame', rbx.CFrame(rbx.Vector3(1.0)))
    return document


def test_round_trips_both_formats() -> None:
    document = _sample()
    for data in (document.to_rbxm(), document.to_rbxmx(), gzip.compress(document.to_rbxm())):
        read = rbx.Document.read(data)
        assert _shape(read) == _shape(document)
        assert read.metadata == {'ExplicitAutoJoints': 'true'}


def test_values_keep_their_shapes() -> None:
    part = rbx.Document.read(_sample().to_rbxm()).roots[0].children[0]
    assert part.get_property('Size') is not None
    size = part.get_property('Size')
    assert size is not None
    assert size.format == rbx.Format.Vector3
    assert size.value == rbx.Vector3(4.0, 1.5, 2.0)
    target = part.get_property('Target')
    assert target is not None
    assert target.value == 0
    assert part.get_property('Missing') is None


def test_tree_editing() -> None:
    document = rbx.Document()
    first = document.create('Folder')
    second = document.create('Folder', parent=first)
    assert second.parent == first
    assert first.children == [second]
    with pytest.raises(rbx.RbxError):
        first.parent = second
    second.parent = None
    assert len(document.roots) == 2
    first.destroy()
    assert len(document) == 1
    with pytest.raises(rbx.RbxError, match='no longer'):
        _ = first.class_name


def test_formats_are_inferred_from_values() -> None:
    cases: list[tuple[rbx.Value, rbx.Format]] = [
        ('x', rbx.Format.String),
        (b'x', rbx.Format.BinaryString),
        (True, rbx.Format.Bool),
        (1, rbx.Format.Int32),
        (1.5, rbx.Format.Float32),
        (rbx.UDim2(rbx.UDim(0.5, 2)), rbx.Format.UDim2),
        (rbx.EnumValue(3), rbx.Format.Enum),
        (rbx.Faces(0b101), rbx.Format.Faces),
        (rbx.NumberSequence([rbx.NumberSequenceKeypoint(0, 1)]), rbx.Format.NumberSequence),
        (rbx.PhysicalProperties(), rbx.Format.PhysicalProperties),
        (rbx.Content.from_uri('rbxassetid://1'), rbx.Format.Content),
    ]
    for value, fmt in cases:
        prop = rbx.Property(value)
        assert prop.format == fmt, value
        assert prop.value == value
    assert rbx.Property(5, format=rbx.Format.Int64).format == rbx.Format.Int64
    assert rbx.Property(b'x', format=rbx.Format.SharedString).value == b'x'
    assert rbx.Property(None, format=rbx.Format.OptionalCFrame).value is None


def test_values_round_trip_through_both_formats() -> None:
    document = rbx.Document()
    part = document.create('Part')
    values: dict[str, rbx.Value] = {
        'Offset': rbx.UDim2(rbx.UDim(0.25, -3), rbx.UDim(1.0, 2)),
        'Ray': rbx.Ray(rbx.Vector3(1, 2, 3), rbx.Vector3(0, -1, 0)),
        'Faces': rbx.Faces(0b101101),
        'Axes': rbx.Axes(0b101),
        'BrickColor': rbx.BrickColor(194),
        'Grid': rbx.Vector2int16(-5, 7),
        'Cell': rbx.Vector3int16(1, -2, 3),
        'Material': rbx.EnumValue(256),
        'Size': rbx.NumberSequence([
            rbx.NumberSequenceKeypoint(0, 1),
            rbx.NumberSequenceKeypoint(1, 0.5, 0.25),
        ]),
        'Tint': rbx.ColorSequence([rbx.ColorSequenceKeypoint(0, rbx.Color3(1, 0, 0.5))]),
        'Range': rbx.NumberRange(-1, 2),
        'Slice': rbx.Rect(rbx.Vector2(0, 1), rbx.Vector2(2, 3)),
        'Physics': rbx.PhysicalProperties(
            rbx.CustomPhysicalProperties(0.7, 0.25, 0.5, 1, 1, 0.75)
        ),
        'Id': rbx.UniqueId(7, 1_700_000_000, 0x8123_4567_89AB_CDEF),
        'Font': rbx.Font('rbxasset://fonts/families/SourceSansPro.json', 700, 1),
        'Capabilities': rbx.SecurityCapabilities(12),
        'Image': rbx.Content.from_uri('rbxassetid://123'),
    }
    for name, value in values.items():
        part.set_property(name, value)
    for data in (document.to_rbxm(), document.to_rbxmx()):
        read = rbx.Document.read(data).roots[0]
        for name, value in values.items():
            prop = read.get_property(name)
            assert prop is not None and prop.value == value, name


def test_value_classes() -> None:
    frame = rbx.CFrame.from_components([1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1])
    assert frame.position == rbx.Vector3(1, 2, 3)
    assert frame.orientation == [[0, 1, 0], [-1, 0, 0], [0, 0, 1]]
    assert frame.components() == [1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1]
    assert rbx.CFrame() == rbx.CFrame.from_components([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    faces = rbx.Faces(0b100001)
    assert (faces.right, faces.top, faces.front) == (True, False, True)
    assert rbx.Axes(0b110).y
    assert rbx.PhysicalProperties(acoustic_absorption=True).acoustic_absorption
    with pytest.raises(ValueError, match='own acoustic absorption'):
        rbx.PhysicalProperties(rbx.CustomPhysicalProperties(1, 1, 1), acoustic_absorption=True)
    content = rbx.Content.from_object(4, external=True)
    assert (content.source_type, content.referent, content.external) == (2, 4, True)
    assert content.is_object and not rbx.Content.from_uri('rbxassetid://1').is_object
    assert repr(rbx.Vector3(1, 2, 3)) == 'Vector3(x=1.0, y=2.0, z=3.0)'
    assert str(rbx.Format.CFrame) == 'CFrame'
    assert len(rbx.Format) == 34


def test_properties_are_checked() -> None:
    instance = rbx.Document().create('Part')
    with pytest.raises(TypeError, match='not a property value'):
        instance.set_property('Size', {'X': 1.0})  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match='needs a format'):
        instance.set_property('Target', None)
    with pytest.raises(TypeError):
        instance.set_property('Size', 'not a vector', format=rbx.Format.Vector3)
    with pytest.raises(TypeError):
        instance.set_property('Size', rbx.Vector3(), format='Vector3')  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError):
        instance.set_property('Data', 'text', format=rbx.Format.BinaryString)
    with pytest.raises(OverflowError):
        instance.set_property('Count', 2**40)
    instance.set_property('Name', 'x')
    assert instance.remove_property('Name')
    assert not instance.remove_property('Name')
    assert rbx.Property(True).value is True


def test_documents_do_not_mix() -> None:
    first = rbx.Document()
    other = rbx.Document().create('Folder')
    with pytest.raises(rbx.RbxError, match='another document'):
        first.create('Part', parent=other)


def test_unknown_data_can_be_kept() -> None:
    source = rbx.Document.read(_sample().to_rbxm())
    copy = rbx.Document()
    copy.copy_unknown_data(source)
    copy.copy_unknown_data(copy)
    assert len(copy) == 0


def test_places_are_told_from_models() -> None:
    model = _sample()
    assert classify(model.to_rbxm()) is Kind.RBXM
    assert classify(model.to_rbxmx()) is Kind.RBXMX
    assert not model.is_place

    # Places read from Roblox hold services, not a DataModel
    place = rbx.Document()
    place.create('AssetService').is_service = True
    assert place.is_place
    assert classify(place.to_rbxm()) is Kind.RBXL
    workspace = rbx.Document()
    workspace.create('Workspace')
    assert classify(workspace.to_rbxmx()) is Kind.RBXLX
    assert classify(b'not a document') is Kind.UNKNOWN
    with pytest.raises(rbx.RbxError):
        rbx.Document.read(b'not a document')


def test_conversion_keeps_models_and_places_apart(tmp_path: Path) -> None:
    model = _sample().to_rbxm()
    assert rbx.convert(model, Kind.RBXM) == model
    assert classify(rbx.convert(model, Kind.RBXMX)) is Kind.RBXMX
    assert rbx.convert(gzip.compress(model), Kind.RBXMX, out=tmp_path / 'm.rbxmx') is None
    assert classify(tmp_path / 'm.rbxmx') is Kind.RBXMX
    with pytest.raises(rbx.RbxError, match='as a place'):
        rbx.convert(model, Kind.RBXL)
    with pytest.raises(rbx.RbxError, match='not a Roblox document kind'):
        rbx.convert(model, Kind.PNG)

    workspace = rbx.Document()
    workspace.create('Workspace')
    place = workspace.to_rbxmx()
    assert classify(rbx.convert(place, Kind.RBXL)) is Kind.RBXL
    with pytest.raises(rbx.RbxError, match='as a model'):
        rbx.convert(place, Kind.RBXM)


def test_formats_know_their_names_and_defaults() -> None:
    assert rbx.Format.from_name(' vector3 ') is rbx.Format.Vector3
    assert rbx.Format.from_name('CoordinateFrame') is rbx.Format.CFrame
    assert rbx.Format.from_name('token') is rbx.Format.Enum
    assert rbx.Format.from_name('nothing') is None
    assert rbx.Format.Int32.default == 0
    assert rbx.Format.Vector3.default == rbx.Vector3()
    assert rbx.Format.Ref.default is None
    assert rbx.Format.NumberRange.default == rbx.NumberRange(0.0, 1.0)
    unique = rbx.UniqueId(7, 1_700_000_000, 0x8123_4567_89AB_CDEF)
    assert rbx.UniqueId.from_hex(unique.to_hex()) == unique
    assert rbx.UniqueId.from_hex('not hex') is None



def test_corpus_documents_round_trip() -> None:
    checked = 0
    for asset in corpus_assets(AssetKind.RBXM):
        document = rbx.Document.read(asset.data)
        shape = _shape(document)
        assert _shape(rbx.Document.read(document.to_rbxm())) == shape, asset
        assert _shape(rbx.Document.read(document.to_rbxmx())) == shape, asset
        assert classify(asset.data).is_document, asset
        checked += 1
    assert checked


def test_place_identity_survives_xml_conversion() -> None:
    place = rbx.Document()
    place.create('Workspace').is_service = True
    xml = rbx.convert(place.to_rbxm(), Kind.RBXLX)
    assert classify(xml) is Kind.RBXLX
    assert rbx.Document.read(rbx.convert(xml, Kind.RBXL)).is_place

    # An escaped class name still names a place's class
    escaped = b'<roblox><Item class="DataMod&#101;l"/></roblox>'
    assert classify(escaped) is Kind.RBXLX
    with pytest.raises(rbx.RbxError):
        rbx.convert(escaped, Kind.RBXMX)


def test_xml_conversion_marks_every_top_level_instance_of_a_place() -> None:
    place = rbx.Document()
    for class_name in ('Workspace', 'AvatarSettings'):
        place.create(class_name).is_service = True
    xml = rbx.convert(place.to_rbxm(), Kind.RBXLX)
    read = rbx.Document.read(rbx.convert(xml, Kind.RBXL))
    assert all(root.is_service for root in read.roots)


def test_shared_strings_are_listed_once_each() -> None:
    document = rbx.Document()
    for data in (b'one', b'two', b'one'):
        union = document.create('UnionOperation')
        union.set_property('MeshData2', data, format=rbx.Format.SharedString)
    assert document.shared_strings == [b'one', b'two']
    assert rbx.Document.read(document.to_rbxm()).shared_strings == [b'one', b'two']


@pytest.mark.parametrize('payload', [b'<html/>', b'<roblox><color>1</color></roblox>', b'<roblox><Item/>'])
def test_xml_passthrough_requires_a_document(payload: bytes) -> None:
    with pytest.raises(rbx.RbxError):
        rbx.convert(payload, Kind.RBXMX)


def test_strip_prefix_drops_headers_before_a_document() -> None:
    model = rbx.Document()
    model.create('Model')
    for document in (model.to_rbxm(), model.to_rbxmx()):
        assert rbx.strip_prefix(b'metadata\n\n' + document) == document
        assert rbx.strip_prefix(document) == document
    assert rbx.strip_prefix(b'not a document') == b'not a document'


def test_properties_set_their_own_values() -> None:
    document = rbx.Document()
    part = document.create('Part')
    size = rbx.Property(rbx.Vector3(1, 2, 3))
    part.set_property('Size', size.edited('4, 5, 6'))
    assert part.get_property('Size') == rbx.Property(rbx.Vector3(4, 5, 6))
    part.set_property('Size', size, format=rbx.Format.Vector3)
    with pytest.raises(TypeError, match='Vector3, not a Color3'):
        part.set_property('Size', size, format=rbx.Format.Color3)
    assert rbx.Property(size) == size


def test_a_document_can_be_edited_while_another_thread_writes_it() -> None:
    document = rbx.Document()
    for index in range(20_000):
        document.create('StringValue').set_property('Value', f'{index}' * 40)
    instance = document.roots[0]

    started = threading.Event()

    def write() -> None:
        started.set()
        for _ in range(3):
            document.to_rbxmx()

    with ThreadPoolExecutor(1) as pool:
        written = pool.submit(write)
        started.wait()
        edits = 0
        while not written.done():
            instance.set_property('Value', f'edit {edits}')
            assert instance.properties['Value'].value == f'edit {edits}'
            edits += 1
            time.sleep(0.001)
        written.result()
    assert edits
