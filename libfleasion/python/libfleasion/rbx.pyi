"""Roblox documents: binary (``.rbxm``, ``.rbxl``) and XML (``.rbxmx``, ``.rbxlx``) models and places.

A `Document` owns its instances; an `Instance` is a handle into it, valid
until it or an ancestor is destroyed. Reading and writing release the GIL.

Property values are typed. Text is a ``str``, binary strings, shared strings
and bytecode are ``bytes``, booleans and numbers are ``bool``, ``int`` and
``float``, and a Ref is the referent of the instance it points at, or
``None``. Every other format has a value class, such as `Vector3` or
`CFrame`, frozen and compared by value. `Instance.set_property` infers the
format from the value's type; ``format=`` settles the cases one type stands
for several formats, such as `Format.Int64` or `Format.SharedString`.

Documents are read from the data itself or an ``os.PathLike`` such as a
``pathlib.Path``, which Rust opens and reads itself, as Roblox delivers them:
after a CDN metadata header, compressed with Zstandard or gzip, or neither.
Chunks and property types this does not know are kept, so a binary document
round-trips. Writing numbers instances from 0 in breadth-first order and
renumbers Ref values to match.
"""

from collections.abc import Sequence
from os import PathLike
from typing import ClassVar, Final, Self, final, overload

__all__ = [
    'FORMATS',
    'Axes',
    'BrickColor',
    'CFrame',
    'Color3',
    'Color3uint8',
    'ColorSequence',
    'ColorSequenceKeypoint',
    'Content',
    'CustomPhysicalProperties',
    'Document',
    'DocumentKind',
    'EnumValue',
    'Faces',
    'Font',
    'Format',
    'Instance',
    'NumberRange',
    'NumberSequence',
    'NumberSequenceKeypoint',
    'PhysicalProperties',
    'Property',
    'Ray',
    'RbxError',
    'Rect',
    'SecurityCapabilities',
    'UDim',
    'UDim2',
    'UniqueId',
    'Value',
    'Vector2',
    'Vector2int16',
    'Vector3',
    'Vector3int16',
    'classify',
]

type _Path = str | PathLike[str]
type _Source = bytes | bytearray | PathLike[str]

class RbxError(ValueError):
    """A Roblox document is malformed, or a change does not fit it."""

# Enums

@final
class DocumentKind:
    """What kind of Roblox document some data is. ``str()`` gives its usual extension, such as ``'rbxm'``."""

    RBXM: ClassVar[DocumentKind]
    """A binary model."""

    RBXMX: ClassVar[DocumentKind]
    """An XML model."""

    RBXL: ClassVar[DocumentKind]
    """A place, binary or XML: a document holding a DataModel."""

    def __eq__(self, other: object, /) -> bool: ...
    def __hash__(self) -> int: ...

@final
class Format:
    """A property value's type.

    Members keep the names of Roblox's own types, as the value classes do.
    ``str()`` gives the name.
    """

    String: ClassVar[Format]
    """Text, read as a ``str``."""

    BinaryString: ClassVar[Format]
    """Bytes that may not be text, read as ``bytes``."""

    Bool: ClassVar[Format]
    """True or false, read as a ``bool``."""

    Int32: ClassVar[Format]
    """A 32-bit integer, read as an ``int``."""

    Float32: ClassVar[Format]
    """A single-precision number, read as a ``float``."""

    Float64: ClassVar[Format]
    """A double-precision number, read as a ``float``."""

    UDim: ClassVar[Format]
    """A GUI length on one axis: `UDim`."""

    UDim2: ClassVar[Format]
    """A GUI size or position: `UDim2`."""

    Ray: ClassVar[Format]
    """A half-line: `Ray`."""

    Faces: ClassVar[Format]
    """A set of faces: `Faces`."""

    Axes: ClassVar[Format]
    """A set of axes: `Axes`."""

    BrickColor: ClassVar[Format]
    """A palette color: `BrickColor`."""

    Color3: ClassVar[Format]
    """A color with channels from 0 to 1: `Color3`."""

    Vector2: ClassVar[Format]
    """A 2D vector: `Vector2`."""

    Vector3: ClassVar[Format]
    """A 3D vector: `Vector3`."""

    Vector2int16: ClassVar[Format]
    """A 2D vector in whole numbers: `Vector2int16`."""

    CFrame: ClassVar[Format]
    """A position and rotation: `CFrame`."""

    Enum: ClassVar[Format]
    """An enum item: `EnumValue`."""

    Ref: ClassVar[Format]
    """An instance in the document, read as its referent or ``None``."""

    Vector3int16: ClassVar[Format]
    """A 3D vector in whole numbers: `Vector3int16`."""

    NumberSequence: ClassVar[Format]
    """Numbers over a lifetime: `NumberSequence`."""

    ColorSequence: ClassVar[Format]
    """Colors over a lifetime: `ColorSequence`."""

    NumberRange: ClassVar[Format]
    """A range of numbers: `NumberRange`."""

    Rect: ClassVar[Format]
    """A rectangle: `Rect`."""

    PhysicalProperties: ClassVar[Format]
    """A part's physical properties: `PhysicalProperties`."""

    Color3uint8: ClassVar[Format]
    """A color with channels from 0 to 255: `Color3uint8`."""

    Int64: ClassVar[Format]
    """A 64-bit integer, read as an ``int``."""

    SharedString: ClassVar[Format]
    """Bytes stored once in the document and shared, read as ``bytes``."""

    Bytecode: ClassVar[Format]
    """Compiled Luau bytecode, read as ``bytes``."""

    OptionalCFrame: ClassVar[Format]
    """A position and rotation, or none: `CFrame` or ``None``."""

    UniqueId: ClassVar[Format]
    """An instance's unique ID: `UniqueId`."""

    Font: ClassVar[Format]
    """A text font: `Font`."""

    SecurityCapabilities: ClassVar[Format]
    """Script permissions: `SecurityCapabilities`."""

    Content: ClassVar[Format]
    """An asset or instance a property points at: `Content`."""

    def __eq__(self, other: object, /) -> bool: ...
    def __hash__(self) -> int: ...

FORMATS: Final[list[Format]]
"""Every property format, in the order of their binary type IDs."""

# Vectors and colors

@final
class Vector2:
    """A point or direction in 2D space.

    Compares equal to another vector with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, x: float = 0.0, y: float = 0.0) -> Self: ...
    @property
    def x(self) -> float:
        """The horizontal component."""
    @property
    def y(self) -> float:
        """The vertical component."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float]: ...

@final
class Vector3:
    """A point or direction in 3D space.

    Compares equal to another vector with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> Self: ...
    @property
    def x(self) -> float:
        """The component along the X axis."""
    @property
    def y(self) -> float:
        """The component along the Y axis."""
    @property
    def z(self) -> float:
        """The component along the Z axis."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float, float]: ...

@final
class Vector2int16:
    """A point in 2D space, in whole numbers from -32768 to 32767.

    Compares equal to another vector with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, x: int = 0, y: int = 0) -> Self: ...
    @property
    def x(self) -> int:
        """The horizontal component."""
    @property
    def y(self) -> int:
        """The vertical component."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int, int]: ...

@final
class Vector3int16:
    """A point in 3D space, in whole numbers from -32768 to 32767.

    Compares equal to another vector with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, x: int = 0, y: int = 0, z: int = 0) -> Self: ...
    @property
    def x(self) -> int:
        """The component along the X axis."""
    @property
    def y(self) -> int:
        """The component along the Y axis."""
    @property
    def z(self) -> int:
        """The component along the Z axis."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int, int, int]: ...

@final
class Color3:
    """A color, with each channel from 0 to 1.

    Compares equal to another color with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, r: float = 0.0, g: float = 0.0, b: float = 0.0) -> Self: ...
    @property
    def r(self) -> float:
        """The red channel."""
    @property
    def g(self) -> float:
        """The green channel."""
    @property
    def b(self) -> float:
        """The blue channel."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float, float]: ...

@final
class Color3uint8:
    """A color, with each channel from 0 to 255.

    Compares equal to another color with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, r: int = 0, g: int = 0, b: int = 0) -> Self: ...
    @property
    def r(self) -> int:
        """The red channel."""
    @property
    def g(self) -> int:
        """The green channel."""
    @property
    def b(self) -> int:
        """The blue channel."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int, int, int]: ...

# GUI lengths, rays and rectangles

@final
class UDim:
    """A length in one dimension of a GUI: a fraction of the parent's size plus a number of pixels.

    Compares equal to another length with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, scale: float = 0.0, offset: int = 0) -> Self: ...
    @property
    def scale(self) -> float:
        """The fraction of the parent's size."""
    @property
    def offset(self) -> int:
        """The pixels added to it."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, int]: ...

@final
class UDim2:
    """A size or position in a GUI: a `UDim` on each axis.

    Compares equal to another with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, x: UDim = ..., y: UDim = ...) -> Self: ...
    @property
    def x(self) -> UDim:
        """The horizontal length."""
    @property
    def y(self) -> UDim:
        """The vertical length."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[UDim, UDim]: ...

@final
class Ray:
    """A half-line from a point in a direction.

    Compares equal to another ray with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, origin: Vector3 = ..., direction: Vector3 = ...) -> Self: ...
    @property
    def origin(self) -> Vector3:
        """Where the ray starts."""
    @property
    def direction(self) -> Vector3:
        """Where it points, and how far."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[Vector3, Vector3]: ...

@final
class Rect:
    """A rectangle in 2D space, by two opposite corners.

    Compares equal to another rectangle with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, min: Vector2 = ..., max: Vector2 = ...) -> Self: ...  # ruff: ignore[builtin-argument-shadowing] - Roblox's and Python's name for it
    @property
    def min(self) -> Vector2:
        """The top left corner."""
    @property
    def max(self) -> Vector2:
        """The bottom right corner."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[Vector2, Vector2]: ...

@final
class NumberRange:
    """A range of numbers.

    Compares equal to another range with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, min: float, max: float) -> Self: ...  # ruff: ignore[builtin-argument-shadowing] - Roblox's and Python's name for it
    @property
    def min(self) -> float:
        """The smallest number in the range."""
    @property
    def max(self) -> float:
        """The largest number in the range."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float]: ...

# Sets of faces and axes

@final
class Faces:
    """A set of a part's faces, as bits from the lowest: right, top, back, left, bottom and front.

    Compares equal to another set with the same faces. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, bits: int = 0) -> Self: ...
    @property
    def bits(self) -> int:
        """The faces in the set, one bit each."""
    @property
    def right(self) -> bool:
        """Whether the set holds the right face, bit 0."""
    @property
    def top(self) -> bool:
        """Whether the set holds the top face, bit 1."""
    @property
    def back(self) -> bool:
        """Whether the set holds the back face, bit 2."""
    @property
    def left(self) -> bool:
        """Whether the set holds the left face, bit 3."""
    @property
    def bottom(self) -> bool:
        """Whether the set holds the bottom face, bit 4."""
    @property
    def front(self) -> bool:
        """Whether the set holds the front face, bit 5."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int]: ...

@final
class Axes:
    """A set of axes, as bits from the lowest: X, Y and Z.

    Compares equal to another set with the same axes. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, bits: int = 0) -> Self: ...
    @property
    def bits(self) -> int:
        """The axes in the set, one bit each."""
    @property
    def x(self) -> bool:
        """Whether the set holds the X axis, bit 0."""
    @property
    def y(self) -> bool:
        """Whether the set holds the Y axis, bit 1."""
    @property
    def z(self) -> bool:
        """Whether the set holds the Z axis, bit 2."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int]: ...

# Numbered values

@final
class BrickColor:
    """One of Roblox's named part colors, by its number in the palette.

    Compares equal to another with the same number. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, number: int) -> Self: ...
    @property
    def number(self) -> int:
        """The color's number, such as 194 for Medium stone grey."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int]: ...

@final
class EnumValue:
    """An item of a Roblox enum, by its value. The enum it belongs to is known from the property, not stored.

    Compares equal to another with the same value. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, value: int) -> Self: ...
    @property
    def value(self) -> int:
        """The item's value in its enum."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int]: ...

@final
class SecurityCapabilities:
    """The permissions a script or instance has, as bits.

    Compares equal to another with the same bits. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, bits: int = 0) -> Self: ...
    @property
    def bits(self) -> int:
        """The capabilities granted, one bit each."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int]: ...

@final
class UniqueId:
    """An ID unique to an instance, made when it was created.

    Compares equal to another ID with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, index: int, time: int, random: int) -> Self: ...
    @property
    def index(self) -> int:
        """A counter of the IDs made in that second."""
    @property
    def time(self) -> int:
        """When the ID was made, in seconds since 2021."""
    @property
    def random(self) -> int:
        """Random bits telling apart IDs made at once on different machines."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[int, int, int]: ...

# Frames

@final
class CFrame:
    """A position and a rotation matrix, row by row.

    Compares equal to another frame with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, position: Vector3 = ..., orientation: Sequence[Sequence[float]] = ...) -> Self:
        """Create a frame. It defaults to the origin, without rotation."""
    @staticmethod
    def from_components(components: Sequence[float]) -> CFrame:
        """Create a frame from the twelve numbers `components` gives."""
    @property
    def position(self) -> Vector3:
        """Where the frame's origin is."""
    @property
    def orientation(self) -> list[list[float]]:
        """The rotation, as the rows of a 3 by 3 matrix."""
    def components(self) -> list[float]:
        """List the position, then the rotation matrix row by row.

        These are X, Y, Z, R00, R01, R02, R10, R11, R12, R20, R21 and R22, as
        Roblox's ``CFrame:GetComponents`` gives them.
        """
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[Vector3, list[list[float]]]: ...

# Sequences

@final
class NumberSequenceKeypoint:
    """A point of a `NumberSequence`.

    Compares equal to another point with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, time: float, value: float, envelope: float = 0.0) -> Self: ...
    @property
    def time(self) -> float:
        """Where the point is in the sequence, from 0 to 1."""
    @property
    def value(self) -> float:
        """The number at that point."""
    @property
    def envelope(self) -> float:
        """How far a particle's number may stray from it either way."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float, float]: ...

@final
class NumberSequence:
    """Numbers that change over a lifetime, such as a particle's size.

    Compares equal to another sequence with the same points. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, keypoints: Sequence[NumberSequenceKeypoint]) -> Self: ...
    @property
    def keypoints(self) -> list[NumberSequenceKeypoint]:
        """The points, by time."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[list[NumberSequenceKeypoint]]: ...

@final
class ColorSequenceKeypoint:
    """A point of a `ColorSequence`.

    Compares equal to another point with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, time: float, color: Color3) -> Self: ...
    @property
    def time(self) -> float:
        """Where the point is in the sequence, from 0 to 1."""
    @property
    def color(self) -> Color3:
        """The color at that point."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, Color3]: ...

@final
class ColorSequence:
    """Colors that change over a lifetime, such as a particle's color.

    Compares equal to another sequence with the same points. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, keypoints: Sequence[ColorSequenceKeypoint]) -> Self: ...
    @property
    def keypoints(self) -> list[ColorSequenceKeypoint]:
        """The points, by time."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[list[ColorSequenceKeypoint]]: ...

# Fonts

@final
class Font:
    """A text font: a family, a weight and a style.

    Compares equal to another font with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(
        cls, family: str, weight: int = 400, style: int = 0, cached_face_id: str = ''
    ) -> Self: ...
    @property
    def family(self) -> str:
        """The asset URI of the font family."""
    @property
    def weight(self) -> int:
        """How bold the text is, from 100 to 900 in steps of 100."""
    @property
    def style(self) -> int:
        """0 for upright, or 1 for italic."""
    @property
    def cached_face_id(self) -> str:
        """The asset URI of the face the family resolved to when saved."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[str, int, int, str]: ...

# Physical properties

@final
class CustomPhysicalProperties:
    """Custom physical properties, as a part's material overrides them.

    Compares equal to another with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(
        cls,
        density: float,
        friction: float,
        elasticity: float,
        friction_weight: float = 1.0,
        elasticity_weight: float = 1.0,
        acoustic_absorption: float | None = None,
    ) -> Self: ...
    @property
    def density(self) -> float:
        """Mass per unit of volume."""
    @property
    def friction(self) -> float:
        """How much the part resists sliding."""
    @property
    def elasticity(self) -> float:
        """How much the part bounces."""
    @property
    def friction_weight(self) -> float:
        """How much the part's friction counts against another's."""
    @property
    def elasticity_weight(self) -> float:
        """How much the part's elasticity counts against another's."""
    @property
    def acoustic_absorption(self) -> float | None:
        """How much sound the part absorbs, if the file stores it."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float, float, float, float, float | None]: ...

@final
class PhysicalProperties:
    """A part's physical properties: its material's own, or custom ones.

    Compares equal to another with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(
        cls, custom: CustomPhysicalProperties | None = None, *, acoustic_absorption: bool = False
    ) -> Self:
        """Use the material's own properties, or `custom` ones.

        Parameters
        ----------
        custom
            Properties that override the material's, or None for its own.
        acoustic_absorption
            For the material's own properties: keep the acoustic absorption
            bit some files set without custom properties.

        Raises
        ------
        ValueError
            If both are given, as custom properties hold their own acoustic
            absorption.
        """
    @property
    def custom(self) -> CustomPhysicalProperties | None:
        """The custom properties, or None for the material's own."""
    @property
    def acoustic_absorption(self) -> bool:
        """Whether the acoustic absorption bit is set: for custom properties, whether they hold one."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs_ex__(
        self,
    ) -> tuple[tuple[CustomPhysicalProperties | None], dict[str, bool]]: ...

# Content

@final
class Content:
    """What a Content property points at: nothing, an asset by URI, or an instance.

    Compares equal to another pointing at the same thing. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @staticmethod
    def none() -> Content:
        """Point at nothing."""
    @staticmethod
    def from_uri(uri: str) -> Content:
        """Point at an asset or file by URI."""
    @staticmethod
    def from_object(referent: int | None, *, external: bool = False) -> Content:
        """Point at an instance by referent: one in the same document, or with `external`, one outside it."""
    @property
    def source_type(self) -> int:
        """Roblox's ``ContentSourceType``: 0 for nothing, 1 for a URI and 2 for an instance.

        Other numbers are source types this does not know.
        """
    @property
    def uri(self) -> str | None:
        """The URI, if the content points at one."""
    @property
    def referent(self) -> int | None:
        """The instance's referent, if the content points at one."""
    @property
    def external(self) -> bool:
        """Whether the instance pointed at is outside the document."""
    def __eq__(self, other: object, /) -> bool: ...

type Value = (
    str
    | bytes
    | bool
    | int
    | float
    | UDim
    | UDim2
    | Ray
    | Faces
    | Axes
    | BrickColor
    | Color3
    | Color3uint8
    | Vector2
    | Vector3
    | Vector2int16
    | Vector3int16
    | CFrame
    | EnumValue
    | NumberSequence
    | ColorSequence
    | NumberRange
    | Rect
    | PhysicalProperties
    | UniqueId
    | Font
    | SecurityCapabilities
    | Content
    | None
)
"""A property value, of any format. For annotations only: it does not exist at run time."""

# Documents

@final
class Property:
    """A property's value and its format.

    Compares equal to another property with the same format and value. Not
    hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, value: Value | bytearray, *, format: Format | None = None) -> Self:  # ruff: ignore[builtin-argument-shadowing] - Roblox's and Python's name for it
        """Pair a value with its format: `format`, or the one its type reads as.

        A ``str`` reads as `Format.String`, bytes as `Format.BinaryString`, an
        ``int`` as `Format.Int32`, a ``float`` as `Format.Float32`, and a
        value class as its own format. None needs a `format`.

        Raises
        ------
        TypeError
            If the value is not of the format's type, or None has no format.
        OverflowError
            If a number does not fit the format.
        """
    @property
    def format(self) -> Format:
        """The value's format."""
    @property
    def value(self) -> Value:
        """The value, as a new object."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class Document:
    """A tree of instances, read from or written to a model or place."""

    def __new__(cls) -> Self:
        """Create an empty document."""
    @staticmethod
    def read(source: _Source) -> Document:
        """Read a binary or XML document, as Roblox delivers it.

        Parameters
        ----------
        source
            The document, as data or a path.

        Raises
        ------
        OSError
            If the path can't be read.
        RbxError
            If the data is not a Roblox document, or is damaged.
        """
    @overload
    def to_rbxm(self, *, out: None = None) -> bytes:
        """Write the document as a binary model or place.

        With `out`, the file is written there, creating missing directories,
        and None is returned.
        """
    @overload
    def to_rbxm(self, *, out: _Path) -> None: ...
    @overload
    def to_rbxmx(self, *, out: None = None) -> bytes:
        """Write the document as an XML model or place.

        With `out`, the file is written there, creating missing directories,
        and None is returned.
        """
    @overload
    def to_rbxmx(self, *, out: _Path) -> None: ...
    def __len__(self) -> int: ...
    @property
    def roots(self) -> list[Instance]:
        """The instances without a parent, in the order they were added."""
    @property
    def instances(self) -> list[Instance]:
        """Every instance, in the order they were added."""
    def get(self, referent: int) -> Instance | None:
        """Find an instance by referent."""
    @property
    def metadata(self) -> dict[str, str]:
        """The document's metadata entries, as a new dict."""
    @metadata.setter
    def metadata(self, entries: list[tuple[str, str]]) -> None: ...
    @property
    def shared_strings(self) -> list[bytes]:
        """The distinct shared strings the document's properties hold."""
    def copy_unknown_data(self, source: Document) -> None:
        """Copy the chunks and property payloads this does not decode from another document.

        A document rebuilt from another keeps them this way. A copied property
        payload is only written while its class has as many instances as it
        was read with.
        """
    def create(self, class_name: str, *, parent: Instance | None = None) -> Instance:
        """Add an instance with a new referent, under `parent` or as a root.

        Raises
        ------
        RbxError
            If `parent` belongs to another document or no longer exists.
        """

@final
class Instance:
    """An instance in a document."""

    @property
    def document(self) -> Document:
        """The document holding the instance."""
    @property
    def referent(self) -> int:
        """The instance's ID in its document, which Ref values hold."""
    @property
    def class_name(self) -> str: ...
    @class_name.setter
    def class_name(self, class_name: str) -> None: ...
    @property
    def is_service(self) -> bool: ...
    @is_service.setter
    def is_service(self, is_service: bool) -> None: ...
    @property
    def parent(self) -> Instance | None:
        """The instance's parent, or ``None`` for a root."""
    @parent.setter
    def parent(self, parent: Instance | None) -> None:
        """Move the instance under another in the same document, after its children."""
    @property
    def children(self) -> list[Instance]:
        """The instance's children, in order."""
    @property
    def properties(self) -> dict[str, Property]:
        """The instance's properties by name, as a new dict."""
    def get_property(self, name: str) -> Property | None:
        """Get one property, or ``None`` when the instance lacks it."""
    def set_property(
        self,
        name: str,
        value: Value | bytearray,
        *,
        format: Format | None = None,  # ruff: ignore[builtin-argument-shadowing] - Roblox's and Python's name for it
    ) -> None:
        """Set a property to a value: of `format`, or of the one its type reads as.

        See `Property` for the formats values read as.

        Raises
        ------
        TypeError
            If the value is not of the format's type, or None has no format.
        OverflowError
            If a number does not fit the format.
        """
    def remove_property(self, name: str) -> bool:
        """Remove a property, returning whether the instance had it."""
    def destroy(self) -> None:
        """Remove the instance and its descendants from the document."""

def classify(source: _Source) -> DocumentKind | None:
    """Tell what kind of Roblox document some data or a file is.

    Returns
    -------
    DocumentKind | None
        A binary model, an XML model, a place in either format, or None when
        the data is not a Roblox document holding an instance, or the path
        can't be read.
    """
