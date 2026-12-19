"""What the custom FastFlag hotkey controllers need from the proxy, and binding helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, cast


class HotkeyProxy(Protocol):
    def refresh_custom_fflag_interception(self) -> None: ...


def binding_mapping(value: object) -> Mapping[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    mapping = cast('Mapping[object, object]', value)
    if not all(isinstance(key, str) for key in mapping):
        return None
    return cast('Mapping[str, object]', mapping)
