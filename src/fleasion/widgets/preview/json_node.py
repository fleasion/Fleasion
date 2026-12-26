"""How the JSON preview reads a document: summarized, without null and boilerplate fields."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, ClassVar, Final, override

from fleasion.localization import tr_count
from fleasion.widgets.json_tree_model import JsonNode, value_text

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonValue

_COMBINE_LIMIT: Final = 250
"""Most fields an object may have for equal ones to share a row, as comparing them all is slow."""

_BOILERPLATE_KEYS: Final = frozenset({'entryId', 'context', 'ingestionVersion'})

_ENCODER: Final = json.JSONEncoder(sort_keys=True)
"""Writes equal values as equal text, while keeping true and 1 apart."""

_TOOLTIP_LENGTH: Final = 60
"""Longest text that needs no tooltip."""


def stable_key(key: str) -> str:
    """Return a row's key without merged boilerplate fields, the same with Advanced on or off."""
    return '+'.join(part for part in key.split('+') if part not in _BOILERPLATE_KEYS) or key


def _field_summary(key: str, value: JsonValue) -> str:
    """Return a field on one line, without the contents of an object or array."""
    if isinstance(value, (dict, list)):
        return f'{key}: ...'
    text = ' '.join(value.split()) if isinstance(value, str) else value
    return f'{key}: {value_text(text)}'


def _object_summary(value: JsonValue) -> str:
    """Return an object's first field that is not null, or nothing for other values."""
    if not isinstance(value, dict):
        return ''
    return next(
        (_field_summary(key, field) for key, field in value.items() if field is not None), ''
    )


class PreviewNode(JsonNode):
    """A value in the JSON preview, which hides null and boilerplate fields."""

    __slots__ = ()

    _HIDDEN_KEYS: ClassVar[frozenset[str]] = _BOILERPLATE_KEYS

    @property
    @override
    def text(self) -> str:
        """The row's label, which spans several lines if its value does."""
        text = self._summary()
        return f'{self.key}: {text}' if self.key else text

    @property
    @override
    def tooltip(self) -> str | None:
        """The exact text of a long value."""
        if isinstance(self.value, str) and len(self.value) > _TOOLTIP_LENGTH:
            return self.value
        return None

    @property
    @override
    def has_children(self) -> bool:
        return any(not self._is_hidden(key, value) for key, value in super()._entries())

    @property
    @override
    def child_count(self) -> int:
        return len(self.children)

    def _summary(self) -> str:
        """Return how the value reads after its key."""
        if isinstance(self.value, dict):
            return f'{{{_object_summary(self.value)}}}'
        if isinstance(self.value, list):
            if not self.value:
                return '[]'
            count = tr_count(
                len(self.value), 'cache_json.item_count.one', 'cache_json.item_count.other'
            )
            first = _object_summary(self.value[0])
            return f'[{count}]: {{{first}}}' if first else f'[{count}]: [...]'
        if isinstance(self.value, str):
            return value_text('\n'.join(line.lstrip() for line in self.value.split('\n')))
        return value_text(self.value)

    def _is_hidden(self, key: str, value: JsonValue) -> bool:
        return value is None or key in self._HIDDEN_KEYS

    @override
    def _entries(self) -> list[tuple[str, JsonValue]]:
        """Return the fields on show, with those of equal value under their joined keys."""
        shown = [
            (key, value) for key, value in super()._entries() if not self._is_hidden(key, value)
        ]
        if not isinstance(self.value, dict) or len(self.value) > _COMBINE_LIMIT:
            return shown

        groups: dict[str, list[tuple[str, JsonValue]]] = {}
        for key, value in shown:
            groups.setdefault(_ENCODER.encode(value), []).append((key, value))
        return [
            ('+'.join(sorted(key for key, _ in fields)), fields[0][1]) for fields in groups.values()
        ]


class AdvancedPreviewNode(PreviewNode):
    """A value in the JSON preview, with its boilerplate fields."""

    __slots__ = ()

    _HIDDEN_KEYS: ClassVar[frozenset[str]] = frozenset()
