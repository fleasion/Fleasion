"""Validate values read from persisted settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from fleasion.utils.formats.json_types import JsonObject, JsonValue


def bool_value(value: object, *, default: bool = False) -> bool:
    return value if isinstance(value, bool) else default


def int_value(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def str_value(value: object, default: str = '') -> str:
    return value if isinstance(value, str) else default


def string_list(value: JsonValue, default: tuple[str, ...] = ()) -> list[str]:
    if not isinstance(value, list):
        return list(default)
    return [item for item in value if isinstance(item, str)]


def parse_int(value: object, default: int = 0) -> int:
    if not isinstance(value, str | int | float):
        return default
    try:
        return int(value)
    except ValueError, OverflowError:
        return default


def json_object(value: Mapping[str, JsonValue]) -> JsonObject:
    """Copy a narrowly typed mapping into a JSON object for storage."""
    return dict(value)


def json_list(values: Iterable[JsonValue]) -> list[JsonValue]:
    """Copy narrowly typed values into a JSON list for storage."""
    return list(values)


def clamp(value: int, minimum: int, maximum: int | None = None) -> int:
    """Limit ``value`` to ``minimum`` and, when given, ``maximum``."""
    value = max(minimum, value)
    return value if maximum is None else min(maximum, value)


def flag_value(value: object, *, default: bool = False) -> bool:
    """A stored boolean, also accepting the strings hand-edited files use."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on'}
    return default
