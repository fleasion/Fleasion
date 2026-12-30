"""Work out which TexturePack map an asset batch entry asks for.

A TexturePack is fetched as several batch entries for the same asset ID, one
per map. Roblox names the map in a requested build type, or encodes it in the
fidelity bytes of a content representation. Byte 0 bits 5-6 hold the
slot and byte 1 bits 6-7 the quality, so ``0040`` is Color, ``2040`` Normal
and ``4040`` ORM.

Roblox slots (fidelity values)::

    0 = Color / Albedo
    1 = Normal
    2 = ORM (Metalness, Roughness, Emissive and Height packed together)

Fleasion rule keys use fixed global indices instead, so one ``pack:N`` key
means the same map in every pack::

    0 = Color       (slot 0)
    1 = Normal      (slot 1)
    2 = Metalness   (slot 2, ORM red)
    3 = Roughness   (slot 2, ORM green)
    4 = Emissive    (slot 2, ORM blue)
    5 = Height      (slot 2, ORM alpha)
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Final

from fleasion.utils.formats import fast_json
from fleasion.utils.formats.json_types import as_json_array, as_json_object, as_object_dict
from fleasion.utils.roblox.asset_types import AssetType

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from fleasion.utils.formats.json_types import JsonArray, JsonObject

type BuildType = int | str
type AssetKey = int | str
type Entry = Mapping[str, object]

SLOT_NAMES: Final[Mapping[int, str]] = {0: 'Color', 1: 'Normal', 2: 'ORM'}

# Request fields that can name the map, most specific first
_BUILD_TYPE_FIELDS: Final = (
    'requestedBuildType',
    'buildType',
    'textureType',
    'textureMap',
    'mapType',
    'contentType',
)

# Representation fields that can repeat the requested build type
_REPRESENTATION_FIELDS: Final = (
    'requestedBuildType',
    'buildType',
    'contentType',
    'type',
    'format',
    'name',
    'representationType',
)

_COLOR_TOKENS: Final = ('color', 'albedo', 'diffuse', 'basecolor')
_NORMAL_TOKENS: Final = ('normal', 'bump')
_ORM_TOKENS: Final = ('metal', 'rough', 'emiss', 'height', 'displace')


#
# Values
#


def slot_label(slot: int | None) -> str:
    """Name a slot for logs, such as ``1:Normal``."""
    if slot is None:
        return 'unknown'
    return f'{slot}:{SLOT_NAMES.get(slot, "unknown")}'


def normalize_asset_id(asset_id: object) -> AssetKey | None:
    """Turn a JSON numeric-string asset ID into an int so it matches config keys."""
    if isinstance(asset_id, bool):
        return None
    if isinstance(asset_id, int):
        return asset_id
    if isinstance(asset_id, str) and asset_id.isdigit():
        try:
            return int(asset_id)
        except ValueError:
            return asset_id
    return asset_id if isinstance(asset_id, str) else None


def is_texturepack_entry(entry: Entry) -> bool:
    """Whether a batch entry names the TexturePack asset type."""
    if entry.get('assetTypeId') == AssetType.TexturePack:
        return True
    return AssetType.from_name(str(entry.get('assetType', ''))) is AssetType.TexturePack


def _b64decode_padded(value: object) -> bytes:
    raw = str(value).encode('ascii', errors='ignore')
    raw += b'=' * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(raw)
    except ValueError as exc:
        msg = 'invalid base64 payload'
        raise ValueError(msg) from exc


def _normalized_build_type(value: object) -> BuildType | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return int(text)
        except ValueError:
            pass
    return ''.join(ch for ch in text.lower() if ch.isalnum())


#
# Slot decoding
#


def _slot_from_build_type(value: object) -> int | None:
    normalized = _normalized_build_type(value)
    if isinstance(normalized, int):
        return normalized if 0 <= normalized <= 2 else None
    if not normalized:
        return None
    if any(token in normalized for token in _COLOR_TOKENS):
        return 0
    if any(token in normalized for token in _NORMAL_TOKENS):
        return 1
    if normalized == 'orm' or any(token in normalized for token in _ORM_TOKENS):
        return 2
    return None


def _slot_from_request(entry: Entry) -> int | None:
    for field in _BUILD_TYPE_FIELDS:
        slot = _slot_from_build_type(entry.get(field))
        if slot is not None:
            return slot
    return None


def build_key(entry: Entry) -> BuildType | None:
    """Return the first build type the entry names, used to tell its maps apart."""
    for field in _BUILD_TYPE_FIELDS:
        value = _normalized_build_type(entry.get(field))
        if value is not None:
            return value
    return None


def _matches_requested(representation: JsonObject, requested: BuildType) -> bool:
    return any(
        _normalized_build_type(representation.get(field)) == requested
        for field in _REPRESENTATION_FIELDS
    )


def _requested_representation(decoded: JsonArray, requested: BuildType) -> JsonObject | None:
    for representation in decoded:
        if isinstance(representation, dict) and _matches_requested(representation, requested):
            return representation
    if isinstance(requested, int) and 0 <= requested < len(decoded):
        representation = decoded[requested]
        if isinstance(representation, dict):
            return representation
    return None


def _priority_list(entry: Entry) -> JsonArray | None:
    """The representations an entry accepts, which V3 batches nest and send without base64."""
    nested = as_json_object(entry.get('representation'))
    if nested is not None and 'priorityList' in nested:
        return as_json_array(nested['priorityList'])

    encoded = entry.get('contentRepresentationPriorityList')
    if not encoded:
        return None
    try:
        return as_json_array(fast_json.loads(_b64decode_padded(encoded)))
    except TypeError, ValueError:
        return None


def _select_representation(entry: Entry) -> JsonObject | None:
    """Pick the representation Roblox will deliver from the entry's priority list."""
    decoded = _priority_list(entry)
    if not decoded:
        return None
    requested = _normalized_build_type(entry.get('requestedBuildType'))
    if requested is not None:
        selected = _requested_representation(decoded, requested)
        if selected is not None:
            return selected
    first = decoded[0]
    return first if isinstance(first, dict) else None


def decode_fidelity(fidelity_b64: object | None) -> tuple[int, int] | None:
    """Return ``(slot, quality)`` from base64 fidelity bytes."""
    if not fidelity_b64:
        return None
    try:
        fidelity = _b64decode_padded(fidelity_b64)
    except TypeError, ValueError:
        return None
    if len(fidelity) < 2:
        return None
    slot = (fidelity[0] & 0x60) >> 5
    if slot > 2:
        return None
    quality = (fidelity[1] & 0xC0) >> 6
    return slot, quality


def decode_slot_quality(entry: Entry) -> tuple[int, int] | None:
    """Return ``(slot, quality)`` for a batch request entry."""
    request_slot = _slot_from_request(entry)
    if request_slot is not None:
        return request_slot, 0
    representation = _select_representation(entry)
    if not representation:
        return None
    return decode_fidelity(representation.get('fidelity'))


def decode_slot(entry: Entry) -> int | None:
    """Return the raw Roblox slot (0, 1 or 2) for a batch request entry."""
    slot_quality = decode_slot_quality(entry)
    return slot_quality[0] if slot_quality is not None else None


def decode_selected_slot_quality(entry: Entry) -> tuple[int, int] | None:
    """Return ``(slot, quality)`` for the representation a batch response selected."""
    representation = as_object_dict(entry.get('contentRepresentationSpecifier'))
    if representation is None:
        return None
    return decode_fidelity(representation.get('fidelity'))


#
# Request slot map
#


def request_slot_map(
    entries: Sequence[object],
    slot_target_ids: set[int] | None = None,
    *,
    infer_repeated_assets: bool = False,
) -> dict[int, int]:
    """Map batch entry indices to the TexturePack slot each one requests.

    The fidelity byte is not reliable for every batch shape: some requests
    report slot 0 for several distinct TexturePack maps. Slots therefore come
    from request-side build metadata first and, when Roblox only sends opaque
    build values, from a stable per-pack request order.

    Parameters
    ----------
    entries
        The decoded batch request.
    slot_target_ids
        Asset IDs that rules target by slot, treated as TexturePacks.
    infer_repeated_assets
        Also treat an asset requested several times with build metadata as a
        TexturePack, for batches that omit the asset type.
    """
    texpack_ids = set(slot_target_ids or ())
    asset_counts: dict[int, int] = {}
    for value in entries:
        entry = as_object_dict(value)
        if entry is None:
            continue
        asset_id = normalize_asset_id(entry.get('assetId'))
        if not isinstance(asset_id, int):
            continue
        asset_counts[asset_id] = asset_counts.get(asset_id, 0) + 1
        if is_texturepack_entry(entry):
            texpack_ids.add(asset_id)

    if infer_repeated_assets:
        texpack_ids |= _repeated_texturepacks(entries, asset_counts, texpack_ids)
    if not texpack_ids:
        return {}

    return _assign_slots(entries, asset_counts, texpack_ids)


def _repeated_texturepacks(
    entries: Sequence[object], asset_counts: dict[int, int], known: set[int]
) -> set[int]:
    found: set[int] = set()
    for value in entries:
        entry = as_object_dict(value)
        if entry is None:
            continue
        asset_id = normalize_asset_id(entry.get('assetId'))
        if not isinstance(asset_id, int) or asset_id in known:
            continue
        has_build_metadata = (
            entry.get('contentRepresentationPriorityList') is not None
            or build_key(entry) is not None
        )
        if asset_counts.get(asset_id, 0) > 1 and has_build_metadata:
            found.add(asset_id)
    return found


def _assign_slots(
    entries: Sequence[object], asset_counts: dict[int, int], texpack_ids: set[int]
) -> dict[int, int]:
    result: dict[int, int] = {}
    build_slots: dict[int, dict[object, int]] = {}
    next_slot: dict[int, int] = {}
    occurrence_slot: dict[int, int] = {}
    for index, value in enumerate(entries):
        entry = as_object_dict(value)
        if entry is None:
            continue
        asset_id = normalize_asset_id(entry.get('assetId'))
        if not isinstance(asset_id, int) or asset_id not in texpack_ids:
            continue
        repeated = asset_counts.get(asset_id, 0) > 1
        slot = decode_slot(entry)

        # Opaque build values still separate the maps, in request order
        if slot is None and repeated and (key := build_key(entry)) is not None:
            slots_for_asset = build_slots.setdefault(asset_id, {})
            if key not in slots_for_asset:
                raw_slot = next_slot.get(asset_id, 0)
                slots_for_asset[key] = min(2, raw_slot)
                next_slot[asset_id] = raw_slot + 1
            slot = slots_for_asset[key]

        # Without any metadata only the order of repeats is left
        elif slot is None and repeated:
            raw_slot = occurrence_slot.get(asset_id, 0)
            occurrence_slot[asset_id] = raw_slot + 1
            slot = min(2, raw_slot)

        if slot is not None:
            result[index] = slot
    return result
