"""Lossless envelope conversion for Roblox's V3 asset-delivery batches."""

from __future__ import annotations

import json
from dataclasses import dataclass

from fleasion.utils.formats.json_types import (
    ObjectDict,
    as_object_dict,
    as_object_list,
    is_object_dict,
)


@dataclass(frozen=True)
class V3BatchRequest:
    """Validated V3 request with its original per-asset metadata."""

    envelope: ObjectDict
    by_request_id: dict[str, ObjectDict]


def _dump(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _load(body: bytes) -> object:
    try:
        decoded: object = json.loads(body)
    except ValueError, UnicodeError:
        return None
    return decoded


def _object_dicts(value: object) -> list[ObjectDict] | None:
    """The value as a list of JSON objects, or None if anything else is in it."""
    items = as_object_list(value)
    if items is None or not all(is_object_dict(item) for item in items):
        return None
    return [item for item in items if is_object_dict(item)]


def _items(body: bytes) -> tuple[ObjectDict, list[ObjectDict]] | None:
    envelope = as_object_dict(_load(body))
    if envelope is None:
        return None
    entries = _object_dicts(envelope.get('assets'))
    return (envelope, entries) if entries is not None else None


def _request_key(item: ObjectDict) -> str | None:
    request_id = item.get('requestId')
    if not isinstance(request_id, str | int) or isinstance(request_id, bool):
        return None
    return str(request_id)


def decode_v3_request(body: bytes) -> tuple[bytes, V3BatchRequest] | None:
    """Flatten V3 requests for existing V1/V2 replacer and scraper hooks.

    Fail closed for ambiguous request IDs, rather than associating replaced
    assets with the wrong metadata or changing unrelated hash-backed entries
    """
    decoded = _items(body)
    if decoded is None:
        return None
    envelope, entries = decoded
    flattened: list[ObjectDict] = []
    originals: dict[str, ObjectDict] = {}
    for entry in entries:
        key = _request_key(entry)
        asset = as_object_dict(entry.get('asset'))
        if key is None or asset is None or key in originals:
            return None
        originals[key] = entry
        item = {k: v for k, v in entry.items() if k != 'asset'}
        if 'assetId' in asset:
            item['assetId'] = asset['assetId']
        flattened.append(item)
    return _dump(flattened), V3BatchRequest(envelope, originals)


def encode_v3_request(body: bytes, original: V3BatchRequest) -> bytes | None:
    """Rebuild nested asset IDs without discarding unknown V3 envelope fields."""
    items = _object_dicts(_load(body))
    if items is None:
        return None
    entries: list[ObjectDict] = []
    seen: set[str] = set()
    for item in items:
        key = _request_key(item)
        if key is None or key in seen:
            return None
        seen.add(key)
        rebuilt = _rebuild_entry(item, original.by_request_id.get(key))
        if rebuilt is None:
            return None
        entries.append(rebuilt)
    envelope = dict(original.envelope)
    envelope['assets'] = entries
    return _dump(envelope)


def _rebuild_entry(item: ObjectDict, previous: ObjectDict | None) -> ObjectDict | None:
    """Nest a flattened entry's asset ID back into its original V3 asset object."""
    previous_asset = as_object_dict(previous.get('asset')) if previous is not None else None
    if previous_asset is None:
        return None
    asset = dict(previous_asset)
    if 'assetId' in item:
        asset['assetId'] = item['assetId']
    rebuilt = {k: v for k, v in item.items() if k != 'assetId'}
    rebuilt['asset'] = asset
    return rebuilt


def decode_v3_response(body: bytes) -> tuple[bytes, ObjectDict] | None:
    """Expose V3 result entries while retaining response envelope metadata."""
    decoded = _items(body)
    if decoded is None:
        return None
    envelope, entries = decoded
    return _dump(entries), envelope


def encode_v3_response(body: bytes, envelope: ObjectDict) -> bytes | None:
    """Restore the V3 response schema after replacement URLs are rewritten."""
    entries = _object_dicts(_load(body))
    if entries is None:
        return None
    response = dict(envelope)
    response['assets'] = entries
    return _dump(response)
