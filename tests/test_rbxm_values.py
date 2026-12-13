"""Check the RBXM preview's value text against what it showed and read before its codec table.

The tables were written by the match statements the codecs replaced, run on
the same samples and inputs.
"""

from __future__ import annotations

import pytest
from libfleasion import rbx

from fleasion.cache.preview.rbxm_values import CODECS, compact, convert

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
"""Marks an input that keeps the old value."""

TARGETS = (F.String, F.Vector3, F.Int32, F.BinaryString)
"""The formats each sample is converted to."""

INPUTS = ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef']
"""Edited text, read back as every format."""

SHOWN: dict[rbx.Format, tuple[str, str]] = {
    F.String: ('Brick &amp; <b>', 'Brick & <b>'),
    F.BinaryString: ('<3 bytes> | base64: AJ+S', 'AJ+S'),
    F.Bool: ('True', 'True'),
    F.Int32: ('-12', '-12'),
    F.Float32: ('0.1', '0.1'),
    F.Float64: ('0', '0'),
    F.UDim: ('0.5, -10', '0.5, -10'),
    F.UDim2: ('1, 2, 0.25, -3', '1, 2, 0.25, -3'),
    F.Ray: ('1, 2, 3, 0, -1, 0', '1, 2, 3, 0, -1, 0'),
    F.Faces: ('Right, Back, Left, Front', 'Right, Back, Left, Front'),
    F.Axes: ('X, Z', 'X, Z'),
    F.BrickColor: ('21', '21'),
    F.Color3: ('0.2, 0.4, 1', '0.2, 0.4, 1'),
    F.Vector2: ('3, -4.5', '3, -4.5'),
    F.Vector3: ('1.5, 2, -3.25', '1.5, 2, -3.25'),
    F.Vector2int16: ('-5, 7', '-5, 7'),
    F.CFrame: ('1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1', '1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1'),
    F.Enum: ('3', '3'),
    F.Ref: ('4', '4'),
    F.Vector3int16: ('1, -2, 3', '1, -2, 3'),
    F.NumberSequence: ('0: 1, 1: 0.5', '0: 1, 1: 0.5'),
    F.ColorSequence: ('0: (1, 0, 0.5)', '0: (1, 0, 0.5)'),
    F.NumberRange: ('-1, 2', '-1, 2'),
    F.Rect: ('0, 1, 2, 3', '0, 1, 2, 3'),
    F.PhysicalProperties: ('0.7, 0.3, 0.5, 1, 1, 0.8', '0.7, 0.3, 0.5, 1, 1, 0.8'),
    F.Color3uint8: ('10, 200, 30', '10, 200, 30'),
    F.Int64: ('-9000000000', '-9000000000'),
    F.SharedString: ('<6 bytes> | text: shared | base64: c2hhcmVk', 'shared'),
    F.Bytecode: ('<2 bytes> | base64: AQI=', 'AQI='),
    F.OptionalCFrame: ('1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1', '1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1'),
    F.UniqueId: ('02468acf13579bdf6553f10000000007', '02468acf13579bdf6553f10000000007'),
    F.Font: ('rbxasset://fonts/families/SourceSansPro.json, 700, 1, rbxasset://x.ttf', 'rbxasset://fonts/families/SourceSansPro.json, 700, 1, rbxasset://x.ttf'),
    F.SecurityCapabilities: ('18', '18'),
    F.Content: ('rbxassetid://123', 'rbxassetid://123'),
}
"""Each sample's shown and copied text."""

PARSED: dict[rbx.Format, list[str]] = {
    F.String: ['', '  7 ', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
    F.BinaryString: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>'],
    F.Bool: ['False', 'False', 'False', 'False', 'False', 'False', 'False', '<old>', 'False', 'False', 'False', 'False'],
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
    F.SharedString: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>'],
    F.Bytecode: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>'],
    F.OptionalCFrame: ['', '<old>', '<old>', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12', '<old>', '', '<old>', '<old>', '<old>', '300, -70000, 2, 1, 0, 0, 0, 1, 0, 0, 0, 1', '<old>', '1234567, -89, -1234567, 1, 0, 0, 0, 1, 0, 0, 0, 1'],
    F.UniqueId: ['<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '<old>', '0123456789abcdef0123456789abcdef'],
    F.Font: [', 400, 0, ', '7, 400, 0, ', 'junk, 400, 0, ', '1, 2, 3, 4', '-3.5e2, 400, 0, ', 'none, 400, 0, ', 'Top, 0, 0, ', 'true, 400, 0, ', '0x10, 400, 0, ', '300, 0, 2, ', 'external 5, 400, 0, ', '01234567-89abcdef-01234567-89abcdef, 400, 0, '],
    F.SecurityCapabilities: ['0', '7', '0', '1', '18446744073709551266', '0', '0', '0', '16', '300', '5', '1234567'],
    F.Content: ['', '7', 'junk', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13', '-3.5e2', 'none', 'Top, Front', 'true', '0x10', '300, -70000, 2', 'external 5', '01234567-89abcdef-01234567-89abcdef'],
}
"""What each input reads back as, for each format, or OLD when the old value is kept."""

CONVERTED: dict[rbx.Format, list[str]] = {
    F.String: ['Brick & <b>', '0, 0, 0', '0', '<15 bytes> | text: Brick & <b> | base64: QnJpY2sgJmFtcDsgPGI+'],
    F.BinaryString: ['\x00��', '0, 0, 0', '0', '<3 bytes> | base64: AJ+S'],
    F.Bool: ['True', '0, 0, 0', '0', '<empty>'],
    F.Int32: ['-12', '-12, 0, 0', '-12', '<empty>'],
    F.Float32: ['0.1', '0.1, 0, 0', '0', '<empty>'],
    F.Float64: ['0', '0, 0, 0', '0', '<empty>'],
    F.UDim: ['0.5, -10', '0.5, -10, 0', '0', '<empty>'],
    F.UDim2: ['1, 2, 0.25, -3', '1, 2, 0.25', '1', '<empty>'],
    F.Ray: ['1, 2, 3, 0, -1, 0', '1, 2, 3', '1', '<empty>'],
    F.Faces: ['Right, Back, Left, Front', '0, 0, 0', '0', '<empty>'],
    F.Axes: ['X, Z', '0, 0, 0', '0', '<empty>'],
    F.BrickColor: ['21', '21, 0, 0', '21', '<empty>'],
    F.Color3: ['0.2, 0.4, 1', '0.2, 0.4, 1', '0', '<empty>'],
    F.Vector2: ['3, -4.5', '3, -4.5, 0', '3', '<empty>'],
    F.Vector3: ['1.5, 2, -3.25', '1.5, 2, -3.25', '2', '<empty>'],
    F.Vector2int16: ['-5, 7', '-5, 7, 0', '-5', '<empty>'],
    F.CFrame: ['1, 2, 3, 0, 1, 0, -1, 0, 0, 0, 0, 1', '1, 2, 3', '1', '<empty>'],
    F.Enum: ['3', '3, 0, 0', '3', '<empty>'],
    F.Ref: ['4', '4, 0, 0', '4', '<empty>'],
    F.Vector3int16: ['1, -2, 3', '1, -2, 3', '1', '<empty>'],
    F.NumberSequence: ['0: 1, 1: 0.5', '0, 1, 1', '0', '<empty>'],
    F.ColorSequence: ['0: (1, 0, 0.5)', '0, 1, 0', '0', '<empty>'],
    F.NumberRange: ['-1, 2', '-1, 2, 0', '-1', '<empty>'],
    F.Rect: ['0, 1, 2, 3', '0, 1, 2', '0', '<empty>'],
    F.PhysicalProperties: ['0.7, 0.3, 0.5, 1, 1, 0.8', '0.7, 0.3, 0.5', '1', '<empty>'],
    F.Color3uint8: ['10, 200, 30', '10, 200, 30', '10', '<empty>'],
    F.Int64: ['-9000000000', '-8999999488, 0, 0', '-2147483648', '<empty>'],
    F.SharedString: ['shared', '0, 0, 0', '0', '<6 bytes> | text: shared | base64: c2hhcmVk'],
    F.Bytecode: ['\x01\x02', '0, 0, 0', '0', '<2 bytes> | base64: AQI='],
    F.OptionalCFrame: ['1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1', '1, 2, 3', '1', '<empty>'],
    F.UniqueId: ['02468acf13579bdf6553f10000000007', '2468, 13579, 6553', '2468', '<empty>'],
    F.Font: ['rbxasset://fonts/families/SourceSansPro.json, 700, 1, rbxasset://x.ttf', '700, 1, 0', '700', '<empty>'],
    F.SecurityCapabilities: ['18', '18, 0, 0', '18', '<empty>'],
    F.Content: ['rbxassetid://123', '123, 0, 0', '123', '<empty>'],
}
"""Each sample carried over to each of TARGETS, as shown."""



def test_every_format_has_a_codec_and_a_sample() -> None:
    assert set(CODECS) == set(rbx.Format) == set(SAMPLES)


@pytest.mark.parametrize('fmt', list(rbx.Format), ids=str)
def test_values_show_and_copy_as_before(fmt: rbx.Format) -> None:
    codec = CODECS[fmt]
    assert (codec.show(SAMPLES[fmt]), codec.copy(SAMPLES[fmt])) == SHOWN[fmt]


@pytest.mark.parametrize('fmt', list(rbx.Format), ids=str)
def test_text_reads_back_as_before(fmt: rbx.Format) -> None:
    codec = CODECS[fmt]
    old = SAMPLES[fmt]
    read = [codec.parse(text, old) for text in INPUTS]
    assert [OLD if value is old else codec.show(value) for value in read] == PARSED[fmt]


@pytest.mark.parametrize('fmt', list(rbx.Format), ids=str)
def test_values_convert_as_before(fmt: rbx.Format) -> None:
    converted = [CODECS[target].show(convert(SAMPLES[fmt], fmt, target)) for target in TARGETS]
    assert converted == CONVERTED[fmt]


def test_shown_text_is_cut_short_with_the_rest_in_a_tooltip() -> None:
    assert compact('a  &amp;\n b' * 3, 10) == 'a & ba ...'
    long = CODECS[F.String].describe('x' * 600)
    assert len(long.shown) == 500
    assert long.tooltip == 'x' * 600
    assert CODECS[F.String].describe('short').tooltip == ''

    data = CODECS[F.BinaryString].describe(b'hello world')
    assert data.shown == '<11 bytes> | text: hello world | base64: aGVsbG8gd29ybGQ='
    assert data.tooltip == 'hex: 68 65 6c 6c 6f 20 77 6f 72 6c 64'
    assert data.copied == 'hello world'
    assert CODECS[F.BinaryString].describe(b'').shown == '<empty>'


def test_only_bytes_and_sequences_are_uneditable() -> None:
    uneditable = {fmt for fmt, codec in CODECS.items() if not codec.editable}
    assert uneditable == {
        F.BinaryString,
        F.SharedString,
        F.Bytecode,
        F.NumberSequence,
        F.ColorSequence,
    }
