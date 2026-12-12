"""Facts about one asset batch entry that rule matching needs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from fleasion.utils.roblox.asset_types import ANIMATION_TYPES, AssetType

if TYPE_CHECKING:
    from fleasion.proxy.assets.texpack_slots import AssetKey
    from fleasion.utils.formats.json_types import JsonObject

SOLIDMODEL_TYPE_ID: Final = 39

_SOLIDMODEL: Final = frozenset({SOLIDMODEL_TYPE_ID})
_TEXTUREPACK: Final = frozenset({AssetType.TexturePack})


def type_id(entry: JsonObject) -> AssetKey | None:
    """The entry's asset type ID, from ``assetTypeId`` or its ``assetType`` name."""
    value = entry.get('assetTypeId')
    if isinstance(value, int | str) and not isinstance(value, bool) and value:
        return value
    return AssetType.from_name(str(entry.get('assetType', '')))


def type_keys(entry: JsonObject) -> list[AssetKey]:
    """Every key a type rule may use for this entry: its type ID, name and mapped ID."""
    keys: list[AssetKey] = []
    type_value = entry.get('assetTypeId')
    if isinstance(type_value, int | str) and not isinstance(type_value, bool):
        keys.append(type_value)
    name = entry.get('assetType')
    if isinstance(name, int | str) and not isinstance(name, bool) and name:
        keys.append(name)
        mapped = AssetType.from_name(str(name))
        if mapped is not None:
            keys.append(mapped)
    return keys


def _has_type(entry: JsonObject, type_ids: frozenset[int]) -> bool:
    """Whether the entry's type, by ID or by name, is one of ``type_ids``."""
    value = entry.get('assetTypeId')
    if isinstance(value, int) and value in type_ids:
        return True
    return AssetType.from_name(str(entry.get('assetType', ''))) in type_ids


def is_animation(entry: JsonObject) -> bool:
    return _has_type(entry, ANIMATION_TYPES)


def is_solidmodel(entry: JsonObject) -> bool:
    return _has_type(entry, _SOLIDMODEL)


def is_texturepack(entry: JsonObject) -> bool:
    return _has_type(entry, _TEXTUREPACK)
