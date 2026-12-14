"""Property values as text: written for people and read back from edited text, for every format."""

from __future__ import annotations

import pytest
from libfleasion import rbx

F = rbx.Format

SAMPLES: dict[rbx.Format, rbx.Value] = {
    F.String: 'Brick &amp; <b>',
    F.BinaryString: b'\x00\x9f\x92',
    F.Bool: True,
    F.Int32: -12,
    F.Float32: 0.1,
    F.Float64: 1e-9,
    F.UDim: rbx.UDim(0.5, -10),
    F.UDim2: rbx.UDim2(rbx.UDim(1, 2), rbx.UDim(0.25, -3)),
    F.Ray: rbx.Ray(rbx.Vector3(1, 2, 3), rbx.Vector3(0, -1, 0)),
    F.Faces: rbx.Faces(0b101101),
    F.Axes: rbx.Axes(0b101),
    F.BrickColor: rbx.BrickColor(21),
    F.Color3: rbx.Color3(0.2, 0.4, 1),
    F.Vector2: rbx.Vector2(3, -4.5),
    F.Vector3: rbx.Vector3(1.5, 2, -3.25),
    F.Vector2int16: rbx.Vector2int16(-5, 7),
    F.CFrame: rbx.CFrame.from_components([1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1]),
    F.Enum: rbx.EnumValue(3),
    F.Ref: 4,
    F.Vector3int16: rbx.Vector3int16(1, -2, 3),
    F.NumberSequence: rbx.NumberSequence([rbx.NumberSequenceKeypoint(0, 1), rbx.NumberSequenceKeypoint(1, 0.5)]),
    F.ColorSequence: rbx.ColorSequence([rbx.ColorSequenceKeypoint(0, rbx.Color3(1, 0, 0.5))]),
    F.NumberRange: rbx.NumberRange(-1, 2),
    F.Rect: rbx.Rect(rbx.Vector2(0, 1), rbx.Vector2(2, 3)),
    F.PhysicalProperties: rbx.PhysicalProperties(rbx.CustomPhysicalProperties(0.7, 0.3, 0.5, 1, 1, 0.8)),
    F.Color3uint8: rbx.Color3uint8(10, 200, 30),
    F.Int64: -9_000_000_000,
    F.SharedString: b'shared',
    F.Bytecode: b'\x01\x02',
    F.OptionalCFrame: rbx.CFrame(rbx.Vector3(1, 2, 3)),
    F.UniqueId: rbx.UniqueId(7, 1_700_000_000, 0x8123_4567_89AB_CDEF),
    F.Font: rbx.Font('rbxasset://fonts/families/SourceSansPro.json', 700, 1, 'rbxasset://x.ttf'),
    F.SecurityCapabilities: rbx.SecurityCapabilities(18),
    F.Content: rbx.Content.from_uri('rbxassetid://123'),
}
"""A value of every format."""

OLD = '<old>'
"""Marks an input that keeps the value being edited."""

TARGETS = (F.String, F.Vector3, F.Int32, F.BinaryString)
"""The formats each sample is converted to."""

INPUTS = ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef']
"""Edited text, read back as every format."""

TEXT: dict[rbx.Format, str] = {
    F.String: 'Brick &amp; <b>',
    F.BinaryString: 'AJ+S',
    F.Bool: 'true',
    F.Int32: '-12',
    F.Float32: '0.1',
    F.Float64: '0',
    F.UDim: '0.5, -10',
    F.UDim2: '1, 2, 0.25, -3',
    F.Ray: '1, 2, 3, 0, -1, 0',
    F.Faces: 'Right, Back, Left, Front',
    F.Axes: 'X, Z',
    F.BrickColor: '21',
    F.Color3: '0.2, 0.4, 1',
    F.Vector2: '3, -4.5',
    F.Vector3: '1.5, 2, -3.25',
    F.Vector2int16: '-5, 7',
    F.CFrame: '1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1',
    F.Enum: '3',
    F.Ref: '4',
    F.Vector3int16: '1, -2, 3',
    F.NumberSequence: '0: 1; 1: 0.5',
    F.ColorSequence: '0: 1, 0, 0.5',
    F.NumberRange: '-1, 2',
    F.Rect: '0, 1, 2, 3',
    F.PhysicalProperties: '0.7, 0.3, 0.5, 1, 1, 0.8',
    F.Color3uint8: '10, 200, 30',
    F.Int64: '-9000000000',
    F.SharedString: 'shared',
    F.Bytecode: 'AQI=',
    F.OptionalCFrame: '1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1',
    F.UniqueId: '02468acf13579bdf6553f10000000007',
    F.Font: 'rbxasset://fonts/families/SourceSansPro.json, 700, 1, rbxasset://x.ttf',
    F.SecurityCapabilities: '18',
    F.Content: 'rbxassetid://123',
}
"""Each sample's text."""

EDITED: dict[rbx.Format, list[str]] = {
    F.String: ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
    F.BinaryString: ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
    F.Bool: ['false', 'false', 'false', 'false', 'false', 'false', 'false', '<old>', 'false', 'false', 'false', 'false'],
    F.Int32: ['0', '7', '0', '1', '-350', '0', '0', '0', '16', '300', '5', '1234567'],
    F.Float32: ['0', '7', '0', '1', '-350', '0', '0', '0', '0', '300', '5', '1234567'],
    F.Float64: ['0', '7', '0', '1', '-350', '0', '0', '0', '0', '300', '5', '1234567'],
    F.UDim: ['0, 0', '7, 0', '0, 0', '1, 2', '-350, 0', '0, 0', '0, 0', '0, 0', '0, 10', '300, -70000', '5, 0', '1234567, -89'],
    F.UDim2: ['0, 0, 0, 0', '7, 0, 0, 0', '0, 0, 0, 0', '1, 2, 3, 4', '-350, 0, 0, 0', '0, 0, 0, 0', '0, 0, 0, 0', '0, 0, 0, 0', '0, 10, 0, 0', '300, -70000, 2, 0', '5, 0, 0, 0', '1234567, -89, -1234567, -89'],
    F.Ray: ['0, 0, 0, 0, 0, 0', '7, 0, 0, 0, 0, 0', '0, 0, 0, 0, 0, 0', '1, 2, 3, 4, 5, 6', '-350, 0, 0, 0, 0, 0', '0, 0, 0, 0, 0, 0', '0, 0, 0, 0, 0, 0', '0, 0, 0, 0, 0, 0', '0, 10, 0, 0, 0, 0', '300, -70000, 2, 0, 0, 0', '5, 0, 0, 0, 0, 0', '1234567, -89, -1234567, -89, 0, 0'],
    F.Faces: ['', 'Right, Top, Back', '', '', '', '', 'Top, Front', '', '', '', '', ''],
    F.Axes: ['', 'X, Y, Z', '', '', '', '', '', '', '', '', '', ''],
    F.BrickColor: ['0', '7', '0', '1', '0', '0', '0', '0', '16', '300', '5', '1234567'],
    F.Color3: ['0, 0, 0', '7, 0, 0', '0, 0, 0', '1, 2, 3', '-350, 0, 0', '0, 0, 0', '0, 0, 0', '0, 0, 0', '0, 10, 0', '300, -70000, 2', '5, 0, 0', '1234567, -89, -1234567'],
    F.Vector2: ['0, 0', '7, 0', '0, 0', '1, 2', '-350, 0', '0, 0', '0, 0', '0, 0', '0, 10', '300, -70000', '5, 0', '1234567, -89'],
    F.Vector3: ['0, 0, 0', '7, 0, 0', '0, 0, 0', '1, 2, 3', '-350, 0, 0', '0, 0, 0', '0, 0, 0', '0, 0, 0', '0, 10, 0', '300, -70000, 2', '5, 0, 0', '1234567, -89, -1234567'],
    F.Vector2int16: ['0, 0', '7, 0', '0, 0', '1, 2', '-350, 0', '0, 0', '0, 0', '0, 0', '0, 10', '300, -32768', '5, 0', '32767, -89'],
    F.CFrame: ['<old>', '<old>', '<old>', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12', '<old>', '<old>', '<old>', '<old>', '<old>', '300, -70000, 2, 0, 1, 0, -1, 0, 0, 0, 0, 1', '<old>', '1234567, -89, -1234567, 0, 1, 0, -1, 0, 0, 0, 0, 1'],
    F.Enum: ['0', '7', '0', '1', '0', '0', '0', '0', '16', '300', '5', '1234567'],
    F.Ref: ['', '7', '0', '1', '-350', '', '0', '0', '16', '300', '5', '1234567'],
    F.Vector3int16: ['0, 0, 0', '7, 0, 0', '0, 0, 0', '1, 2, 3', '-350, 0, 0', '0, 0, 0', '0, 0, 0', '0, 0, 0', '0, 10, 0', '300, -32768, 2', '5, 0, 0', '32767, -89, -32768'],
    F.NumberSequence: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>'],
    F.ColorSequence: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>'],
    F.NumberRange: ['0, 0', '7, 7', '0, 0', '1, 2', '-350, -350', '0, 0', '0, 0', '0, 0', '0, 10', '300, -70000', '5, 5', '1234567, -89'],
    F.Rect: ['0, 0, 0, 0', '7, 0, 0, 0', '0, 0, 0, 0', '1, 2, 3, 4', '-350, 0, 0, 0', '0, 0, 0, 0', '0, 0, 0, 0', '0, 0, 0, 0', '0, 10, 0, 0', '300, -70000, 2, 0', '5, 0, 0, 0', '1234567, -89, -1234567, -89'],
    F.PhysicalProperties: ['Default', 'Default', 'Default', '1, 2, 3, 4, 5, 6', 'Default', 'Default', 'Default', 'Default', 'Default', 'Default', 'Default', 'Default'],
    F.Color3uint8: ['0, 0, 0', '7, 0, 0', '0, 0, 0', '1, 2, 3', '0, 0, 0', '0, 0, 0', '0, 0, 0', '0, 0, 0', '0, 10, 0', '255, 0, 2', '5, 0, 0', '255, 0, 0'],
    F.Int64: ['0', '7', '0', '1', '-350', '0', '0', '0', '16', '300', '5', '1234567'],
    F.SharedString: ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
    F.Bytecode: ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
    F.OptionalCFrame: ['', '<old>', '<old>', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12', '<old>', '', '<old>', '<old>', '<old>', '300, -70000, 2, 1, 0, 0, 0, 1, 0, 0, 0, 1', '<old>', '1234567, -89, -1234567, 1, 0, 0, 0, 1, 0, 0, 0, 1'],
    F.UniqueId: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '0123456789abcdef0123456789abcdef'],
    F.Font: [', 400, 0, ', '7, 400, 0, ', 'junk, 400, 0, ', '1, 2, 3, 4', '-3.5e2, 400, 0, ', 'none, 400, 0, ', 'Top, 0, 0, ', 'true, 400, 0, ', '0x10, 400, 0, ', '300, 0, 2, ', 'external 5, 400, 0, ', '01234567-89abcdef-01234567-89abcdef, 400, 0, '],
    F.SecurityCapabilities: ['0', '7', '0', '1', '18446744073709551266', '0', '0', '0', '16', '300', '5', '1234567'],
    F.Content: ['', '7', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
}
"""What each input reads back as, for each format, or OLD when the value is kept."""

CONVERTED: dict[rbx.Format, list[str]] = {
    F.String: ['Brick &amp; <b>', '0, 0, 0', '0', 'Brick &amp; <b>'],
    F.BinaryString: ['\x00��', '0, 0, 0', '0', 'AJ+S'],
    F.Bool: ['true', '0, 0, 0', '0', 'true'],
    F.Int32: ['-12', '-12, 0, 0', '-12', '-12'],
    F.Float32: ['0.1', '0.1, 0, 0', '0', '0.1'],
    F.Float64: ['0', '0, 0, 0', '0', '0'],
    F.UDim: ['0.5, -10', '0.5, -10, 0', '1', '0.5, -10'],
    F.UDim2: ['1, 2, 0.25, -3', '1, 2, 0.25', '1', '1, 2, 0.25, -3'],
    F.Ray: ['1, 2, 3, 0, -1, 0', '1, 2, 3', '1', '1, 2, 3, 0, -1, 0'],
    F.Faces: ['Right, Back, Left, Front', '0, 0, 0', '0', 'Right, Back, Left, Front'],
    F.Axes: ['X, Z', '0, 0, 0', '0', 'X, Z'],
    F.BrickColor: ['21', '21, 0, 0', '21', '21'],
    F.Color3: ['0.2, 0.4, 1', '0.2, 0.4, 1', '0', '0.2, 0.4, 1'],
    F.Vector2: ['3, -4.5', '3, -4.5, 0', '3', '3, -4.5'],
    F.Vector3: ['1.5, 2, -3.25', '1.5, 2, -3.25', '2', '1.5, 2, -3.25'],
    F.Vector2int16: ['-5, 7', '-5, 7, 0', '-5', '-5, 7'],
    F.CFrame: ['1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1', '1, 2, 3', '1', '1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1'],
    F.Enum: ['3', '3, 0, 0', '3', '3'],
    F.Ref: ['4', '4, 0, 0', '4', '4'],
    F.Vector3int16: ['1, -2, 3', '1, -2, 3', '1', '1, -2, 3'],
    F.NumberSequence: ['0: 1; 1: 0.5', '0, 1, 1', '0', '0: 1; 1: 0.5'],
    F.ColorSequence: ['0: 1, 0, 0.5', '0, 1, 0', '0', '0: 1, 0, 0.5'],
    F.NumberRange: ['-1, 2', '-1, 2, 0', '-1', '-1, 2'],
    F.Rect: ['0, 1, 2, 3', '0, 1, 2', '0', '0, 1, 2, 3'],
    F.PhysicalProperties: ['0.7, 0.3, 0.5, 1, 1, 0.8', '0.7, 0.3, 0.5', '1', '0.7, 0.3, 0.5, 1, 1, 0.8'],
    F.Color3uint8: ['10, 200, 30', '10, 200, 30', '10', '10, 200, 30'],
    F.Int64: ['-9000000000', '-8999999488, 0, 0', '-2147483648', '-9000000000'],
    F.SharedString: ['shared', '0, 0, 0', '0', 'shared'],
    F.Bytecode: ['\x01\x02', '0, 0, 0', '0', 'AQI='],
    F.OptionalCFrame: ['1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1', '1, 2, 3', '1', '1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1'],
    F.UniqueId: ['02468acf13579bdf6553f10000000007', '2468, 13579, 6553', '2468', '02468acf13579bdf6553f10000000007'],
    F.Font: ['rbxasset://fonts/families/SourceSansPro.json, 700, 1, rbxasset://x.ttf', '700, 1, 0', '700', 'rbxasset://fonts/families/SourceSansPro.json, 700, 1, rbxasset://x.ttf'],
    F.SecurityCapabilities: ['18', '18, 0, 0', '18', '18'],
    F.Content: ['rbxassetid://123', '123, 0, 0', '123', 'rbxassetid://123'],
}
"""Each sample carried over to each of TARGETS, as text."""


def _property(fmt: rbx.Format) -> rbx.Property:
    return rbx.Property(SAMPLES[fmt], format=fmt)


def test_every_format_has_a_sample() -> None:
    assert set(rbx.Format) == set(SAMPLES)


@pytest.mark.parametrize('fmt', list(rbx.Format), ids=str)
def test_values_are_written_as_text(fmt: rbx.Format) -> None:
    assert _property(fmt).to_text() == TEXT[fmt]


@pytest.mark.parametrize('fmt', list(rbx.Format), ids=str)
def test_edited_text_reads_back(fmt: rbx.Format) -> None:
    prop = _property(fmt)
    read = [prop.edited(text) for text in INPUTS]
    assert [OLD if value == prop else value.to_text() for value in read] == EDITED[fmt]
    assert all(value.format is fmt for value in read)


@pytest.mark.parametrize('fmt', list(rbx.Format), ids=str)
def test_values_convert_to_other_formats(fmt: rbx.Format) -> None:
    converted = [_property(fmt).convert(target) for target in TARGETS]
    assert [value.to_text() for value in converted] == CONVERTED[fmt]
    assert [value.format for value in converted] == list(TARGETS)


def test_sequences_read_back_their_own_text() -> None:
    numbers = rbx.Property(
        rbx.NumberSequence([rbx.NumberSequenceKeypoint(0, 1, 0.25), rbx.NumberSequenceKeypoint(1, 0)])
    )
    assert numbers.to_text() == '0: 1, 0.25; 1: 0'
    assert numbers.edited(numbers.to_text()) == numbers
    assert numbers.edited('1: 5; 0: 2').to_text() == '0: 2; 1: 5'
    assert numbers.edited('7') == numbers

    colors = rbx.Property(
        rbx.ColorSequence(
            [rbx.ColorSequenceKeypoint(0, rbx.Color3(1, 0, 0)), rbx.ColorSequenceKeypoint(1, rbx.Color3(0, 0, 1))]
        )
    )
    assert colors.edited(colors.to_text()) == colors
