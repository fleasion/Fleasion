"""Roblox property values as the RBXM preview shows and edits them.

Each format has one `ValueCodec` in `CODECS`, which writes its values as the
text to show and to copy, and reads edited text back. Codecs read text
leniently: numbers are found wherever they are, missing ones count as zero,
and text that can't say more keeps the old value.
"""

from __future__ import annotations

import base64
import html
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Final, override

from libfleasion import rbx

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

_FACE_NAMES = ('Right', 'Top', 'Back', 'Left', 'Bottom', 'Front')
_AXIS_NAMES = ('X', 'Y', 'Z')
_EMPTY_WORDS = frozenset({'', 'none', 'null', '-1'})
_TRUE_WORDS = frozenset({'1', 'true', 'yes', 'on'})
_NUMBER = re.compile(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?')
_WORD_SEPARATORS = re.compile(r'[,;|\s]+')

_INT16 = (-(1 << 15), (1 << 15) - 1)
_INT32 = (-(1 << 31), (1 << 31) - 1)
_INT64 = (-(1 << 63), (1 << 63) - 1)
_U8 = (0, 255)
_U16 = (0, (1 << 16) - 1)
_U64_MASK = (1 << 64) - 1

_SHOWN_LIMIT = 500
"""How many characters of a value the properties table shows."""


@dataclass(frozen=True, slots=True)
class ValueText:
    """A value as the properties table shows it."""

    shown: str
    """The text in the cell, cut short when long."""

    tooltip: str
    """More of the value, or empty when the cell shows all of it."""

    copied: str
    """The text Copy puts on the clipboard."""


# Text helpers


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


def _numbers(values: Iterable[float]) -> str:
    return ', '.join(_number(value) for value in values)


def _found(text: str) -> list[float]:
    """Every number in the text, in order."""
    return [float(match.group(0)) for match in _NUMBER.finditer(text)]


def _floats(text: str, count: int) -> list[float]:
    """The first `count` numbers in the text, with zeros for the missing ones."""
    return (_found(text) + [0.0] * count)[:count]


def _clamp(number: int, bounds: tuple[int, int]) -> int:
    low, high = bounds
    return min(max(number, low), high)


def _rounded(numbers: Iterable[float], bounds: tuple[int, int]) -> list[int]:
    return [_clamp(round(number), bounds) for number in numbers]


def _integer(text: str) -> int:
    """The text as an integer in any base Python writes, or its first number rounded."""
    try:
        return int(text.strip(), 0)
    except ValueError:
        return round(_floats(text, 1)[0])


def _referent(text: str) -> int | None:
    text = text.split('->', 1)[0].strip()
    if text.lower() in _EMPTY_WORDS:
        return None
    return _integer(text)


def _printable(data: bytes, limit: int | None = None) -> str | None:
    """The bytes as text, if they are UTF-8 and printable up to `limit` characters."""
    try:
        decoded = data.decode('utf-8')
    except UnicodeDecodeError:
        return None
    head = decoded if limit is None else decoded[:limit]
    if decoded and all(ch.isprintable() or ch.isspace() for ch in head):
        return decoded
    return None


# Codecs


class ValueCodec(ABC):
    """How one format's values are shown, copied and read back from edited text."""

    editable: ClassVar[bool] = True
    """Whether values of the format can be edited as text."""

    @abstractmethod
    def show(self, value: rbx.Value) -> str:
        """Write a value as the text the preview shows and edits."""

    def parse(self, text: str, old: rbx.Value) -> rbx.Value:  # ruff: ignore[unused-method-argument] - `text` is read by every editable codec
        """Read edited text back as a value, keeping `old` where the text can't say more."""
        return old

    def copy(self, value: rbx.Value) -> str:
        """Write a value as the text Copy puts on the clipboard."""
        return html.unescape(self.show(value))

    def describe(self, value: rbx.Value) -> ValueText:
        """Show a value in the properties table, cut short with the rest in a tooltip."""
        text = self.show(value)
        shown = compact(text, _SHOWN_LIMIT)
        tooltip = text if len(text) > len(shown) else ''
        return ValueText(shown, tooltip, self.copy(value))


class _Text(ValueCodec):
    """Text, shown and edited as it is."""

    @override
    def show(self, value: rbx.Value) -> str:
        return value if isinstance(value, str) else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return text


class _Bytes(ValueCodec):
    """Bytes, shown by size, any text they hold and their start in base64, with a hex tooltip."""

    editable = False

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, bytes):
            return str(value)
        if not value:
            return '<empty>'
        text = _printable(value, 200)
        text_preview = '' if text is None else ' | text: ' + compact(text, 120)
        b64 = base64.b64encode(value[:48]).decode('ascii')
        return f'<{len(value)} bytes>{text_preview} | base64: {b64}'

    @override
    def copy(self, value: rbx.Value) -> str:
        """The text the bytes hold, or else the bytes in base64."""
        if not isinstance(value, bytes):
            return str(value)
        text = _printable(value)
        if text is not None:
            return html.unescape(text)
        return base64.b64encode(value).decode('ascii')

    @override
    def describe(self, value: rbx.Value) -> ValueText:
        tooltip = f'hex: {value[:32].hex(" ")}' if isinstance(value, bytes) and value else ''
        return ValueText(self.show(value), tooltip, self.copy(value))


class _Bool(ValueCodec):
    @override
    def show(self, value: rbx.Value) -> str:
        return 'True' if value else 'False'

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return text.strip().lower() in _TRUE_WORDS


class _Float(ValueCodec):
    @override
    def show(self, value: rbx.Value) -> str:
        return _number(value) if isinstance(value, int | float) else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return _floats(text, 1)[0]


class _Integer[V](ValueCodec):
    """A value that is one integer, such as an Int32 or a BrickColor's number."""

    def __init__(self, kind: type[V], read: Callable[[V], int], build: Callable[[int], V]) -> None:
        self._kind = kind
        self._read = read
        self._build = build

    @override
    def show(self, value: rbx.Value) -> str:
        return str(self._read(value)) if isinstance(value, self._kind) else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return self._build(_integer(text))  # pyright: ignore[reportReturnType] - every V is a value class


class _Components[V](ValueCodec):
    """A value written as a list of numbers, such as a vector, a color or a UDim2."""

    def __init__(
        self,
        kind: type[V],
        count: int,
        read: Callable[[V], Sequence[float]],
        build: Callable[[list[float]], V],
    ) -> None:
        self._kind = kind
        self._count = count
        self._read = read
        self._build = build

    @override
    def show(self, value: rbx.Value) -> str:
        return _numbers(self._read(value)) if isinstance(value, self._kind) else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return self._build(_floats(text, self._count))  # pyright: ignore[reportReturnType] - every V is a value class


class _Bits[V](ValueCodec):
    """A set of named flags, such as Faces or Axes, written as their names."""

    def __init__(
        self,
        kind: type[V],
        names: tuple[str, ...],
        read: Callable[[V], int],
        build: Callable[[int], V],
    ) -> None:
        self._kind = kind
        self._names = names
        self._read = read
        self._build = build

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, self._kind):
            return str(value)
        bits = self._read(value)
        return ', '.join(name for index, name in enumerate(self._names) if bits & (1 << index))

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        words = [word.lower() for word in _WORD_SEPARATORS.split(text) if word]
        if len(words) == 1 and words[0].isdigit():
            bits = int(words[0])
        else:
            lowered = [name.lower() for name in self._names]
            bits = sum(1 << lowered.index(word) for word in set(words) if word in lowered)
        return self._build(bits & ((1 << len(self._names)) - 1))  # pyright: ignore[reportReturnType] - every V is a value class


class _Ref(ValueCodec):
    @override
    def show(self, value: rbx.Value) -> str:
        return '' if value is None else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return _referent(text)


class _CFrame(ValueCodec):
    """A CFrame as its twelve components, or with `optional`, an OptionalCFrame that may be none."""

    def __init__(self, *, optional: bool) -> None:
        self._optional = optional

    @override
    def show(self, value: rbx.Value) -> str:
        if value is None:
            return ''
        return _numbers(value.components()) if isinstance(value, rbx.CFrame) else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        if self._optional and text.strip().lower() in _EMPTY_WORDS:
            return None

        # Three numbers move the frame and keep its rotation
        base = old if isinstance(old, rbx.CFrame) else rbx.CFrame()
        numbers = _found(text)
        if len(numbers) >= 12:
            return rbx.CFrame.from_components(numbers[:12])
        if len(numbers) >= 3:
            return rbx.CFrame(rbx.Vector3(*numbers[:3]), base.orientation)
        return base


class _NumberRange(ValueCodec):
    @override
    def show(self, value: rbx.Value) -> str:
        return (
            _numbers((value.min, value.max)) if isinstance(value, rbx.NumberRange) else str(value)
        )

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        # One number is a range of just that number
        found = _found(text)
        low = found[0] if found else 0.0
        return rbx.NumberRange(low, found[1] if len(found) > 1 else low)


class _NumberSequence(ValueCodec):
    editable = False

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, rbx.NumberSequence):
            return str(value)
        return ', '.join(f'{_number(key.time)}: {_number(key.value)}' for key in value.keypoints)


class _ColorSequence(ValueCodec):
    editable = False

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, rbx.ColorSequence):
            return str(value)
        return ', '.join(
            f'{_number(key.time)}: ({_numbers((key.color.r, key.color.g, key.color.b))})'
            for key in value.keypoints
        )


class _PhysicalProperties(ValueCodec):
    """Default, or the five custom numbers and an optional acoustic absorption."""

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, rbx.PhysicalProperties):
            return str(value)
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
        return _numbers(numbers)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        numbers = _found(text)
        if len(numbers) < 5:
            return rbx.PhysicalProperties()
        density, friction, elasticity, friction_weight, elasticity_weight = numbers[:5]
        acoustic_absorption = numbers[5] if len(numbers) > 5 else None
        return rbx.PhysicalProperties(
            rbx.CustomPhysicalProperties(
                density,
                friction,
                elasticity,
                friction_weight,
                elasticity_weight,
                acoustic_absorption,
            )
        )


class _UniqueId(ValueCodec):
    """A UniqueId as the 32 hexadecimal digits XML documents write."""

    @override
    def show(self, value: rbx.Value) -> str:
        return value.to_hex() if isinstance(value, rbx.UniqueId) else str(value)

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        return rbx.UniqueId.from_hex(text) or old


class _Font(ValueCodec):
    """A Font as its family, weight, style and cached face, separated by commas."""

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, rbx.Font):
            return str(value)
        return f'{value.family}, {value.weight}, {value.style}, {value.cached_face_id}'

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        family, weight, style, cached_face_id = (
            [part.strip() for part in text.split(',')] + [''] * 4
        )[:4]
        return rbx.Font(
            family,
            _clamp(_integer(weight), _U16) if weight else 400,
            _clamp(_integer(style), _U8) if style else 0,
            cached_face_id,
        )


class _Content(ValueCodec):
    """A Content as its URI, or as the referent of the instance it points at."""

    @override
    def show(self, value: rbx.Value) -> str:
        if not isinstance(value, rbx.Content):
            return str(value)
        if value.uri is not None:
            return value.uri
        if value.is_object:
            prefix = 'external ' if value.external else ''
            return f'{prefix}{"None" if value.referent is None else value.referent}'
        return ''

    @override
    def parse(self, text: str, old: rbx.Value) -> rbx.Value:
        text = text.strip()
        if not text:
            return rbx.Content.none()

        # Content pointing at an instance stays so while the text is a referent
        external = text.lower().startswith('external ')
        target = text.removeprefix('external ').strip() if external else text
        was_object = isinstance(old, rbx.Content) and old.is_object
        if was_object and (target.lower() in _EMPTY_WORDS or target.lstrip('-').isdigit()):
            return rbx.Content.from_object(_referent(target), external=external)
        return rbx.Content.from_uri(text)


_F = rbx.Format

CODECS: Final[Mapping[rbx.Format, ValueCodec]] = {
    # Text, bytes and scalars
    _F.String: _Text(),
    _F.BinaryString: _Bytes(),
    _F.SharedString: _Bytes(),
    _F.Bytecode: _Bytes(),
    _F.Bool: _Bool(),
    _F.Int32: _Integer(int, int, lambda n: _clamp(n, _INT32)),
    _F.Int64: _Integer(int, int, lambda n: _clamp(n, _INT64)),
    _F.Float32: _Float(),
    _F.Float64: _Float(),
    _F.Ref: _Ref(),
    _F.Enum: _Integer(rbx.EnumValue, lambda v: v.value, lambda n: rbx.EnumValue(max(n, 0))),
    _F.BrickColor: _Integer(
        rbx.BrickColor, lambda v: v.number, lambda n: rbx.BrickColor(max(n, 0))
    ),
    _F.SecurityCapabilities: _Integer(
        rbx.SecurityCapabilities,
        lambda v: v.bits,
        lambda n: rbx.SecurityCapabilities(n & _U64_MASK),
    ),
    # Vectors and colors
    _F.Vector2: _Components(rbx.Vector2, 2, lambda v: (v.x, v.y), lambda n: rbx.Vector2(*n)),
    _F.Vector3: _Components(rbx.Vector3, 3, lambda v: (v.x, v.y, v.z), lambda n: rbx.Vector3(*n)),
    _F.Vector2int16: _Components(
        rbx.Vector2int16, 2, lambda v: (v.x, v.y), lambda n: rbx.Vector2int16(*_rounded(n, _INT16))
    ),
    _F.Vector3int16: _Components(
        rbx.Vector3int16,
        3,
        lambda v: (v.x, v.y, v.z),
        lambda n: rbx.Vector3int16(*_rounded(n, _INT16)),
    ),
    _F.Color3: _Components(rbx.Color3, 3, lambda v: (v.r, v.g, v.b), lambda n: rbx.Color3(*n)),
    _F.Color3uint8: _Components(
        rbx.Color3uint8, 3, lambda v: (v.r, v.g, v.b), lambda n: rbx.Color3uint8(*_rounded(n, _U8))
    ),
    # GUI lengths, rays and rectangles
    _F.UDim: _Components(
        rbx.UDim, 2, lambda v: (v.scale, v.offset), lambda n: rbx.UDim(n[0], round(n[1]))
    ),
    _F.UDim2: _Components(
        rbx.UDim2,
        4,
        lambda v: (v.x.scale, v.x.offset, v.y.scale, v.y.offset),
        lambda n: rbx.UDim2(rbx.UDim(n[0], round(n[1])), rbx.UDim(n[2], round(n[3]))),
    ),
    _F.Ray: _Components(
        rbx.Ray,
        6,
        lambda v: (v.origin.x, v.origin.y, v.origin.z, v.direction.x, v.direction.y, v.direction.z),
        lambda n: rbx.Ray(rbx.Vector3(*n[:3]), rbx.Vector3(*n[3:])),
    ),
    _F.Rect: _Components(
        rbx.Rect,
        4,
        lambda v: (v.min.x, v.min.y, v.max.x, v.max.y),
        lambda n: rbx.Rect(rbx.Vector2(*n[:2]), rbx.Vector2(*n[2:])),
    ),
    _F.NumberRange: _NumberRange(),
    # Frames, flags and sequences
    _F.CFrame: _CFrame(optional=False),
    _F.OptionalCFrame: _CFrame(optional=True),
    _F.Faces: _Bits(rbx.Faces, _FACE_NAMES, lambda v: v.bits, rbx.Faces),
    _F.Axes: _Bits(rbx.Axes, _AXIS_NAMES, lambda v: v.bits, rbx.Axes),
    _F.NumberSequence: _NumberSequence(),
    _F.ColorSequence: _ColorSequence(),
    # Everything else
    _F.PhysicalProperties: _PhysicalProperties(),
    _F.UniqueId: _UniqueId(),
    _F.Font: _Font(),
    _F.Content: _Content(),
}
"""The codec of every format."""


def convert(value: rbx.Value, source: rbx.Format, target: rbx.Format) -> rbx.Value:
    """Carry a value over to another format: through its copied text, or between text and bytes as UTF-8."""
    if isinstance(CODECS[target], _Bytes):
        if isinstance(value, bytes):
            return value
        return value.encode() if isinstance(value, str) else target.default
    if target is rbx.Format.String and isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    return CODECS[target].parse(CODECS[source].copy(value), target.default)
