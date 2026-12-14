"""A Roblox document as the structure viewer edits it: instances holding plain property values.

The viewer edits these in place. Reading keeps the source document, so
writing back keeps whatever data the editor never decodes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from libfleasion import asset, rbx

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass
class PreviewProperty:
    """One property of an instance."""

    name: str
    """The property's name."""

    format: rbx.Format
    """The property's type, which the value is stored as."""

    value: rbx.Value
    """The property's value."""


def _new_preview_children() -> list[PreviewInstance]:
    return []


@dataclass
class PreviewInstance:
    """One instance, with its properties and children."""

    class_name: str
    """The instance's class."""

    referent: str
    """The instance's referent, unique in its document."""

    name: str = ''
    """The instance's Name property, or empty without one."""

    properties: list[PreviewProperty] = field(default_factory=list[PreviewProperty])
    """The instance's properties, in the document's order."""

    children: list[PreviewInstance] = field(default_factory=_new_preview_children)
    """The instances parented to this one."""

    is_service: bool = False
    """Whether the instance is a service, as in a place file."""

    def label(self) -> str:
        """The instance's name, or its class without one."""
        if self.name:
            return self.name
        return self.class_name

    def set_name(self, name: str) -> None:
        """Set the Name property, adding it as a string if the instance has none."""
        for prop in self.properties:
            if prop.name == 'Name':
                prop.format = rbx.Format.String
                prop.value = name
                return
        self.properties.append(PreviewProperty('Name', rbx.Format.String, name))


@dataclass
class PreviewDocument:
    """A document's instances, and what it keeps for writing back."""

    roots: list[PreviewInstance]
    """The instances with no parent."""

    instances: dict[str, PreviewInstance]
    """Every instance, by referent."""

    metadata: dict[str, str] = field(default_factory=dict[str, str])
    """The document's metadata entries."""

    shared_strings: list[bytes] = field(default_factory=list[bytes])
    """The document's shared strings."""

    source: rbx.Document | None = None
    """The document this was read from, whose undecoded data an export keeps."""

    # Reading

    @classmethod
    def read(cls, data: bytes) -> PreviewDocument:
        """Read an RBXM or RBXMX document. Raises ValueError for anything else."""
        if not asset.classify(data).is_document:
            msg = 'Data is not an RBXM/RBXMX document'
            raise ValueError(msg)
        raw_doc = rbx.Document.read(data)
        instances: dict[str, PreviewInstance] = {}

        def convert(inst: rbx.Instance) -> PreviewInstance:
            ref = str(inst.referent)
            existing = instances.get(ref)
            if existing is not None:
                return existing
            props: list[PreviewProperty] = []
            name = ''
            for prop_name, prop in inst.properties.items():
                props.append(PreviewProperty(prop_name, prop.format, prop.value))
                if prop_name == 'Name' and isinstance(prop.value, str):
                    name = prop.value
            preview = PreviewInstance(inst.class_name, ref, name, props, is_service=inst.is_service)
            instances[ref] = preview
            preview.children = [convert(child) for child in inst.children]
            return preview

        roots = [convert(root) for root in raw_doc.roots]
        return cls(
            roots=roots,
            instances=instances,
            metadata=raw_doc.metadata,
            shared_strings=raw_doc.shared_strings,
            source=raw_doc,
        )

    # Editing

    def next_referent(self) -> int:
        """The lowest number above every numeric referent, for a new instance."""
        values: list[int] = []
        for ref in self.instances:
            try:
                values.append(int(ref))
            except ValueError:
                continue
        return (max(values) + 1) if values else 1

    def forget(self, inst: PreviewInstance) -> None:
        """Drop an instance and its descendants from the referent index."""
        self.instances.pop(inst.referent, None)
        for child in inst.children:
            self.forget(child)

    # Writing

    def to_rbx(self) -> rbx.Document:
        """The document to write. Raises ValueError for a property its type can't hold."""
        doc = rbx.Document()
        doc.metadata = list(self.metadata.items())
        if self.source is not None:
            doc.copy_unknown_data(self.source)

        # Every instance exists before any property, so Refs can find theirs
        created: dict[str, rbx.Instance] = {}
        pairs: list[tuple[PreviewInstance, rbx.Instance]] = []

        def create(inst: PreviewInstance, parent: rbx.Instance | None) -> None:
            instance = doc.create(inst.class_name or 'Folder', parent=parent)
            instance.is_service = inst.is_service
            created[inst.referent] = instance
            pairs.append((inst, instance))
            for child in inst.children:
                create(child, instance)

        for root in self.roots:
            create(root, None)

        def mapped(referent: int | None) -> int | None:
            # A Ref to an instance outside the document is written empty
            target = created.get(str(referent)) if referent is not None else None
            return target.referent if target is not None else None

        for inst, instance in pairs:
            for prop in inst.properties:
                value = _exported_value(prop, mapped)
                try:
                    instance.set_property(prop.name, value, format=prop.format)
                except (TypeError, OverflowError, ValueError) as exc:
                    msg = f'Property {prop.name} cannot be saved as {prop.format}: {exc}'
                    raise ValueError(msg) from exc
        return doc

    def to_rbxm(self) -> bytes:
        """The document as binary RBXM."""
        return self.to_rbx().to_rbxm()

    def to_rbxmx(self) -> bytes:
        """The document as RBXMX XML."""
        return self.to_rbx().to_rbxmx()


def _exported_value(prop: PreviewProperty, mapped: Callable[[int | None], int | None]) -> rbx.Value:
    """The value to write, with the referents it holds renumbered for the new document."""
    value = prop.value
    if prop.format == rbx.Format.Ref and (value is None or isinstance(value, int)):
        return mapped(value)
    if isinstance(value, rbx.Content) and value.is_object and not value.external:
        return rbx.Content.from_object(mapped(value.referent))
    return value
