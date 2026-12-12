"""Roblox property values as the RBXM preview shows and edits them: text to show, to copy, and to read back."""

from __future__ import annotations

import base64
import html
import re

from libfleasion import rbx

FORMAT_NAMES: dict[str, rbx.Format] = {
    **{str(fmt).lower(): fmt for fmt in rbx.FORMATS},
    'protectedstring': rbx.Format.String,
    'int': rbx.Format.Int32,
    'float': rbx.Format.Float32,
    'double': rbx.Format.Float64,
    'brick_color': rbx.Format.BrickColor,
    'cframe_matrix': rbx.Format.CFrame,
    'cframe_quat': rbx.Format.CFrame,
    'coordinateframe': rbx.Format.CFrame,
    'token': rbx.Format.Enum,
    'number_sequence': rbx.Format.NumberSequence,
    'color_sequence': rbx.Format.ColorSequence,
    'number_range': rbx.Format.NumberRange,
    'rect2d': rbx.Format.Rect,
    'physical_properties': rbx.Format.PhysicalProperties,
    'shared_string': rbx.Format.SharedString,
    'optional_cframe': rbx.Format.OptionalCFrame,
    'optionalcoordinateframe': rbx.Format.OptionalCFrame,
    'unique_id': rbx.Format.UniqueId,
    'security_capabilities': rbx.Format.SecurityCapabilities,
}
"""The format each type name the preview accepts stands for, lowercased: rbx's own names, the old Python names and the XML tag names."""

UNEDITABLE_FORMATS = frozenset(
    {
        rbx.Format.BinaryString,
        rbx.Format.SharedString,
        rbx.Format.Bytecode,
        rbx.Format.NumberSequence,
        rbx.Format.ColorSequence,
    }
)
"""Formats whose values can't be edited as text."""

_BYTES_FORMATS = frozenset({rbx.Format.BinaryString, rbx.Format.SharedString, rbx.Format.Bytecode})
"""Formats whose values are bytes."""

_FACE_NAMES = ('Right', 'Top', 'Back', 'Left', 'Bottom', 'Front')
_AXIS_NAMES = ('X', 'Y', 'Z')
_EMPTY_WORDS = frozenset({'', 'none', 'null', '-1'})
_NUMBER = re.compile(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?')
_U64 = (1 << 64) - 1


def format_for_type_name(type_name: str) -> rbx.Format | None:
    """Find the format a type name stands for, in any case, or None if it names none."""
    return FORMAT_NAMES.get(type_name.strip().lower())


def default_value(fmt: rbx.Format) -> rbx.Value:  # ruff: ignore[too-many-return-statements] - one case per format
    """Make the value a new property of a format starts with."""
    match fmt:
        case rbx.Format.String:
            return ''
        case rbx.Format.BinaryString | rbx.Format.SharedString | rbx.Format.Bytecode:
            return b''
        case rbx.Format.Bool:
            return False
        case rbx.Format.Int32 | rbx.Format.Int64:
            return 0
        case rbx.Format.Float32 | rbx.Format.Float64:
            return 0.0
        case rbx.Format.Ref | rbx.Format.OptionalCFrame:
            return None
        case rbx.Format.UDim:
            return rbx.UDim()
        case rbx.Format.UDim2:
            return rbx.UDim2()
        case rbx.Format.Ray:
            return rbx.Ray()
        case rbx.Format.Faces:
            return rbx.Faces()
        case rbx.Format.Axes:
            return rbx.Axes()
        case rbx.Format.BrickColor:
            return rbx.BrickColor(194)
        case rbx.Format.Color3:
            return rbx.Color3()
        case rbx.Format.Color3uint8:
            return rbx.Color3uint8()
        case rbx.Format.Vector2:
            return rbx.Vector2()
        case rbx.Format.Vector3:
            return rbx.Vector3()
        case rbx.Format.Vector2int16:
            return rbx.Vector2int16()
        case rbx.Format.Vector3int16:
            return rbx.Vector3int16()
        case rbx.Format.CFrame:
            return rbx.CFrame()
        case rbx.Format.Enum:
            return rbx.EnumValue(0)
        case rbx.Format.NumberSequence:
            return rbx.NumberSequence([])
        case rbx.Format.ColorSequence:
            return rbx.ColorSequence([])
        case rbx.Format.NumberRange:
            return rbx.NumberRange(0.0, 1.0)
        case rbx.Format.Rect:
            return rbx.Rect()
        case rbx.Format.PhysicalProperties:
            return rbx.PhysicalProperties()
        case rbx.Format.UniqueId:
            return rbx.UniqueId(0, 0, 0)
        case rbx.Format.Font:
            return rbx.Font('')
        case rbx.Format.SecurityCapabilities:
            return rbx.SecurityCapabilities()
        case rbx.Format.Content:
            return rbx.Content.none()
        case _:
            return ''


# Text to show


def compact(text: str, limit: int) -> str:
    """Unescape text and fold its whitespace, cut to `limit` characters with an ellipsis."""
    text = html.unescape(text)
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + '...'


def _number(value: float) -> str:
    if isinstance(value, int):
        return str(value)
    if abs(value) < 1e-8:
        value = 0.0
    if value.is_integer():
        return str(int(value))
    return f'{value:.6g}'


def _numbers(*values: float) -> str:
    return ', '.join(_number(value) for value in values)


def _bits_names(bits: int, names: tuple[str, ...]) -> str:
    return ', '.join(name for index, name in enumerate(names) if bits & (1 << index))


def _unique_id_hex(unique_id: rbx.UniqueId) -> str:
    # XML stores the random bits rotated left by one
    random = ((unique_id.random << 1) | (unique_id.random >> 63)) & _U64
    return f'{random:016x}{unique_id.time:08x}{unique_id.index:08x}'


def bytes_text(value: bytes) -> tuple[str, str]:
    """Describe bytes by size, any text they hold and their start in base64, with a hex tooltip."""
    if not value:
        return '<empty>', ''
    text_preview = ''
    try:
        decoded = value.decode('utf-8')
        if decoded and all(ch.isprintable() or ch.isspace() for ch in decoded[:200]):
            text_preview = ' | text: ' + compact(decoded, 120)
    except UnicodeDecodeError:
        pass
    b64 = base64.b64encode(value[:48]).decode('ascii')
    return f'<{len(value)} bytes>{text_preview} | base64: {b64}', f'hex: {value[:32].hex(" ")}'


def value_text(value: rbx.Value) -> str:  # ruff: ignore[too-many-return-statements] - one case per value class
    """Write a value as the text the preview shows and edits."""
    match value:
        case None:
            return ''
        case bool():
            return 'True' if value else 'False'
        case int() | float():
            return _number(value)
        case str():
            return value
        case bytes():
            return bytes_text(value)[0]
        case rbx.Vector2() | rbx.Vector2int16():
            return _numbers(value.x, value.y)
        case rbx.Vector3() | rbx.Vector3int16():
            return _numbers(value.x, value.y, value.z)
        case rbx.Color3() | rbx.Color3uint8():
            return _numbers(value.r, value.g, value.b)
        case rbx.UDim():
            return _numbers(value.scale, value.offset)
        case rbx.UDim2():
            return _numbers(value.x.scale, value.x.offset, value.y.scale, value.y.offset)
        case rbx.Ray():
            origin, direction = value.origin, value.direction
            return _numbers(origin.x, origin.y, origin.z, direction.x, direction.y, direction.z)
        case rbx.Rect():
            return _numbers(value.min.x, value.min.y, value.max.x, value.max.y)
        case rbx.NumberRange():
            return _numbers(value.min, value.max)
        case rbx.CFrame():
            return _numbers(*value.components())
        case rbx.Faces():
            return _bits_names(value.bits, _FACE_NAMES)
        case rbx.Axes():
            return _bits_names(value.bits, _AXIS_NAMES)
        case rbx.BrickColor():
            return str(value.number)
        case rbx.EnumValue():
            return str(value.value)
        case rbx.SecurityCapabilities():
            return str(value.bits)
        case rbx.UniqueId():
            return _unique_id_hex(value)
        case rbx.Font():
            return f'{value.family}, {value.weight}, {value.style}, {value.cached_face_id}'
        case rbx.PhysicalProperties():
            custom = value.custom
            if custom is None:
                return 'Default'
            numbers = [
                custom.density,
                custom.friction,
                custom.elasticity,
                custom.friction_weight,
                custom.elasticity_weight,
            ]
            if custom.acoustic_absorption is not None:
                numbers.append(custom.acoustic_absorption)
            return _numbers(*numbers)
        case rbx.Content():
            if value.uri is not None:
                return value.uri
            if value.source_type == 2:
                prefix = 'external ' if value.external else ''
                return f'{prefix}{"None" if value.referent is None else value.referent}'
            return ''
        case rbx.NumberSequence():
            return ', '.join(
                f'{_number(key.time)}: {_number(key.value)}' for key in value.keypoints
            )
        case rbx.ColorSequence():
            return ', '.join(
                f'{_number(key.time)}: ({_numbers(key.color.r, key.color.g, key.color.b)})'
                for key in value.keypoints
            )
    return str(value)


def copy_text(value: rbx.Value) -> str:
    """Write a value as the text Copy puts on the clipboard: bytes as their text, or else as base64."""
    if isinstance(value, bytes):
        try:
            decoded = value.decode('utf-8')
        except UnicodeDecodeError:
            decoded = ''
        if decoded and all(ch.isprintable() or ch.isspace() for ch in decoded):
            return html.unescape(decoded)
        return base64.b64encode(value).decode('ascii')
    return html.unescape(value_text(value))


# Text to read back


def _floats(text: str, count: int) -> list[float]:
    numbers = [float(match.group(0)) for match in _NUMBER.finditer(text)]
    return (numbers + [0.0] * count)[:count]


def _ints(text: str, count: int, low: int, high: int) -> list[int]:
    return [min(max(round(number), low), high) for number in _floats(text, count)]


def _integer(text: str) -> int:
    try:
        return int(text.strip(), 0)
    except ValueError:
        numbers = _floats(text, 1)
        return round(numbers[0])


def _bits(text: str, names: tuple[str, ...]) -> int:
    words = [word.strip().lower() for word in re.split(r'[,;|\s]+', text) if word.strip()]
    if len(words) == 1 and words[0].isdigit():
        return int(words[0])
    lowered = [name.lower() for name in names]
    return sum(1 << lowered.index(word) for word in set(words) if word in lowered)


def _referent(text: str) -> int | None:
    text = text.split('->', 1)[0].strip()
    if text.lower() in _EMPTY_WORDS:
        return None
    return _integer(text)


def _cframe(text: str, old: rbx.Value) -> rbx.CFrame:
    base = old if isinstance(old, rbx.CFrame) else rbx.CFrame()
    numbers = [float(match.group(0)) for match in _NUMBER.finditer(text)]
    if len(numbers) >= 12:
        return rbx.CFrame.from_components(numbers[:12])
    if len(numbers) >= 3:
        return rbx.CFrame(rbx.Vector3(*numbers[:3]), base.orientation)
    return base


def _unique_id(text: str, old: rbx.Value) -> rbx.Value:
    digits = text.strip().replace('-', '')
    try:
        xml_random = int(digits[:16], 16)
        time, index = int(digits[16:24], 16), int(digits[24:32], 16)
    except ValueError:
        return old
    if len(digits) != 32:
        return old
    random = (xml_random >> 1) | ((xml_random & 1) << 63)
    return rbx.UniqueId(index, time, random)


def _font(text: str) -> rbx.Font:
    parts = [part.strip() for part in text.split(',')]
    parts += [''] * (4 - len(parts))
    weight = _integer(parts[1]) if parts[1] else 400
    style = _integer(parts[2]) if parts[2] else 0
    return rbx.Font(parts[0], weight, style, parts[3])


def _physical_properties(text: str) -> rbx.PhysicalProperties:
    numbers = [float(match.group(0)) for match in _NUMBER.finditer(text)]
    if len(numbers) < 5:
        return rbx.PhysicalProperties()
    density, friction, elasticity, friction_weight, elasticity_weight = numbers[:5]
    custom = rbx.CustomPhysicalProperties(
        density,
        friction,
        elasticity,
        friction_weight,
        elasticity_weight,
        numbers[5] if len(numbers) > 5 else None,
    )
    return rbx.PhysicalProperties(custom)


def _content(text: str, old: rbx.Value) -> rbx.Content:
    text = text.strip()
    if not text:
        return rbx.Content.none()
    external = text.lower().startswith('external ')
    target = text.removeprefix('external ').strip() if external else text
    was_object = isinstance(old, rbx.Content) and old.source_type == 2
    if was_object and (target.lower() in _EMPTY_WORDS or target.lstrip('-').isdigit()):
        return rbx.Content.from_object(_referent(target), external=external)
    return rbx.Content.from_uri(text)


def parse_value(text: str, fmt: rbx.Format, old: rbx.Value) -> rbx.Value:  # ruff: ignore[too-many-return-statements] - one case per format
    """Read edited text back as a value of a format, keeping `old` where the text can't say more."""
    if fmt in UNEDITABLE_FORMATS:
        return old
    match fmt:
        case rbx.Format.String:
            return text
        case rbx.Format.Bool:
            return text.strip().lower() in {'1', 'true', 'yes', 'on'}
        case rbx.Format.Int32:
            return min(max(_integer(text), -(1 << 31)), (1 << 31) - 1)
        case rbx.Format.Int64:
            return min(max(_integer(text), -(1 << 63)), (1 << 63) - 1)
        case rbx.Format.Float32 | rbx.Format.Float64:
            return _floats(text, 1)[0]
        case rbx.Format.Ref:
            return _referent(text)
        case rbx.Format.Enum:
            return rbx.EnumValue(max(_integer(text), 0))
        case rbx.Format.BrickColor:
            return rbx.BrickColor(max(_integer(text), 0))
        case rbx.Format.SecurityCapabilities:
            return rbx.SecurityCapabilities(_integer(text) & _U64)
        case rbx.Format.Vector2:
            return rbx.Vector2(*_floats(text, 2))
        case rbx.Format.Vector3:
            return rbx.Vector3(*_floats(text, 3))
        case rbx.Format.Vector2int16:
            return rbx.Vector2int16(*_ints(text, 2, -(1 << 15), (1 << 15) - 1))
        case rbx.Format.Vector3int16:
            return rbx.Vector3int16(*_ints(text, 3, -(1 << 15), (1 << 15) - 1))
        case rbx.Format.Color3:
            return rbx.Color3(*_floats(text, 3))
        case rbx.Format.Color3uint8:
            return rbx.Color3uint8(*_ints(text, 3, 0, 255))
        case rbx.Format.UDim:
            scale, offset = _floats(text, 2)
            return rbx.UDim(scale, round(offset))
        case rbx.Format.UDim2:
            x_scale, x_offset, y_scale, y_offset = _floats(text, 4)
            return rbx.UDim2(rbx.UDim(x_scale, round(x_offset)), rbx.UDim(y_scale, round(y_offset)))
        case rbx.Format.Ray:
            values = _floats(text, 6)
            return rbx.Ray(rbx.Vector3(*values[:3]), rbx.Vector3(*values[3:]))
        case rbx.Format.Rect:
            values = _floats(text, 4)
            return rbx.Rect(rbx.Vector2(*values[:2]), rbx.Vector2(*values[2:]))
        case rbx.Format.NumberRange:
            found = [float(match.group(0)) for match in _NUMBER.finditer(text)]
            low = found[0] if found else 0.0
            return rbx.NumberRange(low, found[1] if len(found) > 1 else low)
        case rbx.Format.CFrame:
            return _cframe(text, old)
        case rbx.Format.OptionalCFrame:
            return None if text.strip().lower() in _EMPTY_WORDS else _cframe(text, old)
        case rbx.Format.Faces:
            return rbx.Faces(_bits(text, _FACE_NAMES) & 0x3F)
        case rbx.Format.Axes:
            return rbx.Axes(_bits(text, _AXIS_NAMES) & 0x7)
        case rbx.Format.UniqueId:
            return _unique_id(text, old)
        case rbx.Format.Font:
            return _font(text)
        case rbx.Format.PhysicalProperties:
            return _physical_properties(text)
        case rbx.Format.Content:
            return _content(text, old)
        case _:
            return old


def convert_value(value: rbx.Value, fmt: rbx.Format) -> rbx.Value:
    """Carry a value over to another format: through its text, or between text and bytes as UTF-8."""
    if fmt in _BYTES_FORMATS:
        if isinstance(value, bytes):
            return value
        return value.encode() if isinstance(value, str) else default_value(fmt)
    if fmt == rbx.Format.String and isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    return parse_value(copy_text(value), fmt, default_value(fmt))
