"""Check libfleasion.rbx's bindings, which replaced Fleasion's Python RBXM tools.

Before the switch, reading and writing were checked against the Python tools
on every document in a local cache, by content.
"""

from __future__ import annotations

import gzip
import math
from typing import cast

import pytest
from libfleasion import rbx

from tests.asset_corpus import AssetKind, corpus_assets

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

    def comparable(value: object) -> object:
        # NaN never equals itself, so it compares as text
        if isinstance(value, float) and math.isnan(value):
            return 'nan'
        if isinstance(value, dict):
            fields = cast('dict[str, object]', value)
            return {key: comparable(item) for key, item in fields.items()}
        if isinstance(value, list):
            return [comparable(item) for item in cast('list[object]', value)]
        return value

    def value(prop: rbx.Property) -> object:
        if prop.format == 'Ref':
            return position.get(prop.value) if isinstance(prop.value, int) else None
        if prop.format in {'String', 'BinaryString', 'Bytecode'}:
            # XML keeps bytecode, and text it cannot hold, as binary strings
            raw = prop.value
            return ('String', raw.encode() if isinstance(raw, str) else raw)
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
    part.set_property('Name', 'String', 'Brick')
    part.set_property('Size', 'Vector3', {'X': 4, 'Y': 1.5, 'Z': 2})
    part.set_property('Anchored', 'Bool', True)
    part.set_property('Target', 'Ref', model.referent)
    part.set_property('MeshData', 'BinaryString', b'\x00\xff')
    part.set_property('Color', 'Color3uint8', {'R': 255, 'G': 0, 'B': 10})
    part.set_property('CFrame', 'CFrame', {'X': 1, 'R00': 1, 'R11': 1, 'R22': 1})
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
    assert size.format == 'Vector3'
    assert size.value == {'X': 4.0, 'Y': 1.5, 'Z': 2.0}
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


def test_properties_are_checked() -> None:
    instance = rbx.Document().create('Part')
    with pytest.raises(rbx.RbxError, match='unknown property format'):
        instance.set_property('Size', 'Vector4', {})  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError):
        instance.set_property('Size', 'Vector3', 'not a dict')
    with pytest.raises(OverflowError):
        instance.set_property('Count', 'Int32', 2**40)
    instance.set_property('Name', 'String', 'x')
    assert instance.remove_property('Name')
    assert not instance.remove_property('Name')
    assert rbx.Property('Bool', True).value is True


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


def test_classification() -> None:
    model = _sample()
    assert rbx.classify(model.to_rbxm()) == 'rbxm'
    assert rbx.classify(model.to_rbxmx()) == 'rbxmx'
    place = rbx.Document()
    place.create('DataModel')
    assert rbx.classify(place.to_rbxm()) == 'rbxl'
    assert rbx.classify(b'not a document') is None
    with pytest.raises(rbx.RbxError):
        rbx.Document.read(b'not a document')


def test_corpus_documents_round_trip() -> None:
    checked = 0
    for asset in corpus_assets(AssetKind.RBXM):
        document = rbx.Document.read(asset.data)
        shape = _shape(document)
        assert _shape(rbx.Document.read(document.to_rbxm())) == shape, asset
        assert _shape(rbx.Document.read(document.to_rbxmx())) == shape, asset
        assert rbx.classify(asset.data) in {'rbxm', 'rbxl'}, asset
        checked += 1
    assert checked
