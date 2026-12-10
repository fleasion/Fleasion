"""Compact JSON encoding and decoding backed by orjson."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import orjson

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonValue


def loads(data: bytes | str) -> JsonValue:
    """Decode a JSON document.

    Raises
    ------
    ValueError
        The data is not valid JSON.
    """
    # The decoder produces only JSON-compatible builtins
    return cast('JsonValue', orjson.loads(data))


def dumps(value: JsonValue) -> bytes:
    """Encode a JSON value without whitespace."""
    return orjson.dumps(value)
