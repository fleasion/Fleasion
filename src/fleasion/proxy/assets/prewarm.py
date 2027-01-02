"""Read and filter the per-place asset prewarm stream.

When joining a place, the client sends ``POST /v3/assets/prewarm`` and receives
a server-sent event stream: a ``bundle`` event naming the place, one ``asset``
event per asset with its signed CDN location, then ``done``. The client then
downloads many of those files without a batch lookup, so replacement rules
keyed by asset ID would never see them. Dropping the events of assets that
have rules makes the client look those assets up in batches instead, where
every rule applies. The cache scraper reads the remaining events, since no
batch lookup names those files either.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from fleasion.utils.formats.json_types import as_json_object

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fleasion.utils.formats.json_types import JsonObject

# Events end with a blank line; the captured group keeps each separator
_EVENT_BOUNDARY = re.compile(rb'(\r?\n\r?\n)')


class _PrewarmEvent(StrEnum):
    """Stream events Fleasion reads; any other event passes through untouched."""

    BUNDLE = 'bundle'
    """Names the place the stream prewarms."""

    ASSET = 'asset'
    """One asset to prewarm."""


_EVENTS: Final = {event.value.encode(): event for event in _PrewarmEvent}
"""Known events by the name the stream gives them."""


@dataclass(frozen=True, slots=True)
class PrewarmAsset:
    """The identity of one ``asset`` event."""

    asset_id: int
    type_id: int | None
    requested_type: str | None


@dataclass(frozen=True, slots=True)
class PrewarmFilterResult:
    """A prewarm stream with some asset events removed."""

    body: bytes
    place_id: int | None
    asset_count: int
    held_back: tuple[int, ...]


def _event_fields(block: bytes) -> tuple[_PrewarmEvent | None, bytes]:
    """Return an event block's known event, if any, and its joined ``data`` lines."""
    event: _PrewarmEvent | None = None
    data: list[bytes] = []
    for raw_line in block.split(b'\n'):
        line = raw_line.removesuffix(b'\r')
        field, _, value = line.partition(b':')
        value = value.removeprefix(b' ')
        if field == b'event':
            event = _EVENTS.get(value)
        elif field == b'data':
            data.append(value)
    return event, b'\n'.join(data)


def _events(body: bytes) -> Iterator[tuple[bytes, _PrewarmEvent | None, bytes]]:
    """Yield each event's original bytes, known event and data; the bytes join back to ``body``."""
    pieces = _EVENT_BOUNDARY.split(body)
    for block, separator in zip(pieces[::2], [*pieces[1::2], b''], strict=True):
        yield block + separator, *_event_fields(block)


def _json_object(data: bytes) -> JsonObject | None:
    try:
        return as_json_object(json.loads(data))
    except ValueError:
        return None


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    if isinstance(value, str) and not value.isdigit():
        return None
    number = int(value)
    return number if number > 0 else None


def _prewarm_asset(data: bytes) -> PrewarmAsset | None:
    item = _json_object(data)
    if item is None:
        return None
    asset_id = _positive_int(item.get('assetId'))
    if asset_id is None:
        return None
    request_key = as_json_object(item.get('requestKey'))
    requested_type = request_key.get('requestedAssetType') if request_key is not None else None
    return PrewarmAsset(
        asset_id,
        _positive_int(item.get('assetTypeId')),
        requested_type if isinstance(requested_type, str) else None,
    )


def _bundle_place_id(data: bytes) -> int | None:
    bundle = _json_object(data)
    target = as_json_object(bundle.get('target')) if bundle is not None else None
    place = as_json_object(target.get('place')) if target is not None else None
    return _positive_int(place.get('placeId')) if place is not None else None


def prewarm_asset_items(body: bytes) -> list[JsonObject]:
    """Return the JSON object from each ``asset`` event in a prewarm stream."""
    items: list[JsonObject] = []
    for _raw, event, data in _events(body):
        if event is not _PrewarmEvent.ASSET:
            continue
        item = _json_object(data)
        if item is not None and _positive_int(item.get('assetId')) is not None:
            items.append(item)
    return items


def prewarm_request_items(items: list[JsonObject]) -> list[JsonObject]:
    """Return prewarm assets shaped like the batch entries that would request them.

    An ``asset`` event nests the representations it was requested with in
    ``requestKey``, while a batch entry has them at its top level.
    """
    requests: list[JsonObject] = []
    for item in items:
        request_key = as_json_object(item.get('requestKey')) or {}
        encoded = request_key.get('encodedContentRepresentationPriorityList')
        requests.append({**item, 'contentRepresentationPriorityList': encoded})
    return requests


def filter_prewarm_stream(
    body: bytes, has_rule: Callable[[PrewarmAsset], bool]
) -> PrewarmFilterResult | None:
    """Drop the ``asset`` events whose asset ``has_rule`` matches.

    Every other byte is kept as it was, including events this does not
    understand. Returns ``None`` when ``body`` is not a prewarm stream.
    """
    kept = bytearray()
    place_id: int | None = None
    asset_count = 0
    held_back: list[int] = []
    for raw, event, data in _events(body):
        if event is _PrewarmEvent.BUNDLE:
            place_id = _bundle_place_id(data)
        elif event is _PrewarmEvent.ASSET and (asset := _prewarm_asset(data)) is not None:
            asset_count += 1
            if has_rule(asset):
                held_back.append(asset.asset_id)
                continue
        kept += raw
    if place_id is None and asset_count == 0:
        return None
    return PrewarmFilterResult(bytes(kept), place_id, asset_count, tuple(held_back))
