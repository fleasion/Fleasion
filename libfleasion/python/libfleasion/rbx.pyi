"""Roblox documents: binary (``.rbxm``, ``.rbxl``) and XML (``.rbxmx``, ``.rbxlx``) models and places.

A `Document` owns its instances; an `Instance` is a handle into it, valid
until it or an ancestor is destroyed. Property values are plain Python
values in the shapes Fleasion has always used: numbers, strings, bytes,
``None``, and dicts and lists of them, such as ``{'X': 1.0, 'Y': 2.0,
'Z': 3.0}`` for a Vector3. A Ref value is the referent of the instance it
points at, or ``None``. Reading and writing release the GIL.

Chunks and property types this does not know are kept, so a binary document
round-trips. Writing numbers instances from 0 in breadth-first order and
renumbers Ref values to match.
"""

from typing import Final, Literal, Self, final

__all__ = ['FORMATS', 'Document', 'Format', 'Instance', 'Property', 'RbxError', 'classify']

type Format = Literal[
    'String',
    'BinaryString',
    'Bool',
    'Int32',
    'Float32',
    'Float64',
    'UDim',
    'UDim2',
    'Ray',
    'Faces',
    'Axes',
    'BrickColor',
    'Color3',
    'Vector2',
    'Vector3',
    'Vector2int16',
    'CFrame',
    'Enum',
    'Ref',
    'Vector3int16',
    'NumberSequence',
    'ColorSequence',
    'NumberRange',
    'Rect',
    'PhysicalProperties',
    'Color3uint8',
    'Int64',
    'SharedString',
    'Bytecode',
    'OptionalCFrame',
    'UniqueId',
    'Font',
    'SecurityCapabilities',
    'Content',
]
"""A property format's name. For annotations only: it does not exist at run time."""

FORMATS: Final[list[Format]]
"""Every property format's name."""

class RbxError(ValueError):
    """A Roblox document is malformed, or a change does not fit it."""

@final
class Property:
    """A property's value and its format."""

    def __new__(cls, format_name: Format, value: object) -> Self:
        """Pair a value with its format.

        Raises
        ------
        RbxError
            If the format is unknown.
        TypeError
            If the value does not have the format's shape.
        """
    @property
    def format(self) -> Format:
        """The value's format."""
    @property
    def value(self) -> object:
        """The value, in its plain Python shape."""

@final
class Document:
    """A tree of instances, read from or written to a model or place."""

    def __new__(cls) -> Self:
        """Create an empty document."""
    @staticmethod
    def read(data: bytes) -> Document:
        """Read a binary or XML document, gzip-wrapped or not.

        Raises
        ------
        RbxError
            If the data is not a Roblox document, or is damaged.
        """
    def to_rbxm(self) -> bytes:
        """Write the document as a binary model or place."""
    def to_rbxmx(self) -> bytes:
        """Write the document as an XML model or place."""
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
    def set_property(self, name: str, format_name: Format, value: object) -> None:
        """Set a property to a value of a format.

        Raises
        ------
        TypeError
            If the value does not have the format's shape.
        """
    def remove_property(self, name: str) -> bool:
        """Remove a property, returning whether the instance had it."""
    def destroy(self) -> None:
        """Remove the instance and its descendants from the document."""

def classify(data: bytes) -> Literal['rbxm', 'rbxmx', 'rbxl'] | None:
    """Tell what kind of Roblox document some data is, unwrapping gzip first.

    Returns
    -------
    {'rbxm', 'rbxmx', 'rbxl'} or None
        A binary model, an XML model, a place in either format, or ``None``
        when the data is not a Roblox document holding an instance.
    """
