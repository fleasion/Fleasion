"""The cache's records of assets, what Roblox says of them, and how they are searched and named."""

from __future__ import annotations

import re
from typing import Final, Literal, NotRequired, Protocol, TypedDict, overload

from fleasion.cache.preview.content import format_size
from fleasion.utils.roblox.creator_types import CreatorType


class AssetRecord(TypedDict):
    id: str
    asset_id: NotRequired[str | int]
    type: int
    type_name: str
    url: NotRequired[str]
    size: NotRequired[int]
    raw_size: NotRequired[int]
    compressed: NotRequired[bool]
    hash: NotRequired[str]
    cached_at: NotRequired[str]
    metadata: NotRequired[dict[str, object]]
    content: NotRequired[str]
    resolved_name: NotRequired[str | None]
    resolved_creator_id: NotRequired[int | None]
    resolved_creator_name: NotRequired[str | None]
    resolved_creator_type: NotRequired[int | None]
    resolved_created_at: NotRequired[str | None]
    resolved_updated_at: NotRequired[str | None]


class ResolvedAssetInfo(TypedDict, total=False):
    hash: str
    resolved_name: str | None
    creator_id: int | None
    creator_name: str | None
    creator_type: int | None
    created_at: str | None
    updated_at: str | None
    row: int | None


class CacheScraperSource(Protocol):
    enabled: bool

    def set_enabled(self, enabled: bool) -> None: ...

    def clear_tracking(self) -> None: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: Literal[False] = False,
    ) -> bytes | None: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 8.0,
        max_redirects: int = 6,
        return_status: Literal[True],
    ) -> tuple[bytes | None, int | None]: ...

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]: ...


def format_table_timestamp(value: object) -> str:
    """Format ISO-ish timestamps for scraper table date columns."""
    text = str(value or '')
    if not text:
        return ''
    try:
        if 'T' in text:
            date_part, time_part = text.split('T', 1)
            time_part = time_part.rstrip('Z')
            time_part = time_part.split('.', 1)[0]
            return f'{date_part} {time_part}'
    except ValueError, AttributeError:
        pass
    return text


def needs_resolution(info: ResolvedAssetInfo) -> bool:
    """Return whether an asset still has display metadata to resolve.

    Creator lookup can fail independently of the asset metadata request.  A
    numeric creator ID is therefore not a completed creator resolution: keep
    the asset eligible for a later retry until the display name is stored.
    """
    if (
        info.get('resolved_name') is None
        or info.get('created_at') is None
        or info.get('updated_at') is None
    ):
        return True

    return info.get('creator_id') is not None and info.get('creator_name') is None


_FILENAME_LOOKALIKES: Final = str.maketrans(
    {
        '/': '∕',  # Division slash
        '\\': '⧵',  # Reverse solidus operator
        ':': '꞉',  # Modifier letter colon
        '*': '∗',  # Asterisk operator
        '?': '？',  # Fullwidth question mark
        '"': '＂',  # Fullwidth quotation mark
        '<': '＜',  # Fullwidth less-than sign
        '>': '＞',  # Fullwidth greater-than sign
        '|': '｜',  # Fullwidth vertical line
    }
)
"""Look-alikes for the characters Windows refuses in file names."""


def safe_filename(name: str) -> str:
    """A name usable as a file name everywhere, with look-alikes for the characters Windows refuses."""
    return name.translate(_FILENAME_LOOKALIKES)


type SearchColumn = tuple[str, bool]
"""A field the search can match, by key, and whether it is searched by default."""

SEARCH_COLUMN_META: list[SearchColumn] = [
    # (key, default_active)
    ('id', True),
    ('type', True),
    ('name', True),
    ('creator', True),
    ('hash', True),
    ('cached_at', True),
    ('updated_at', False),
    ('created_at', False),
    ('url', False),
]
"""The fields the search can match, in the order the search menu lists them."""

ALL_SEARCH_COL_KEYS: frozenset[str] = frozenset(k for k, _default in SEARCH_COLUMN_META)
DEFAULT_SEARCH_COL_KEYS: frozenset[str] = frozenset(
    k for k, default in SEARCH_COLUMN_META if default
)


def matches_search(asset: AssetRecord, text: str, info: ResolvedAssetInfo | None) -> bool:
    """Whether any column of an asset's row contains some lowercase text."""
    created = (info or {}).get('created_at') or asset.get('resolved_created_at') or ''
    updated = (info or {}).get('updated_at') or asset.get('resolved_updated_at') or ''
    fields = (
        asset['id'],
        asset['type_name'],
        asset.get('url', ''),
        asset.get('hash', ''),
        (info or {}).get('resolved_name') or '',
        format_size(asset.get('raw_size', asset.get('size', 0))),
        asset.get('cached_at', ''),
        format_table_timestamp(asset.get('cached_at')),
        created,
        format_table_timestamp(created),
        updated,
        format_table_timestamp(updated),
    )
    return any(text in field.lower() for field in fields)


def creator_page_url(info: ResolvedAssetInfo) -> str | None:
    """The Roblox page of an asset's creator, a user or a group, or None if the creator is unknown."""
    creator_id = info.get('creator_id')
    if not creator_id:
        return None
    creator_type = info.get('creator_type')
    if isinstance(creator_type, int):
        is_group = creator_type == CreatorType.Group
    else:
        text = str(creator_type).lower()
        is_group = 'group' in text or 'community' in text
    if is_group:
        return f'https://www.roblox.com/communities/{creator_id}'
    return f'https://www.roblox.com/users/{creator_id}'


_SEPARATORS = re.compile(r'[\s,;]+')
"""What may separate the IDs typed into a dialog."""


def parse_ids(text: str) -> list[int]:
    """The numeric IDs in some text, each once, in the order typed; anything else is skipped."""
    ids: dict[int, None] = {}
    for part in _SEPARATORS.split(text.strip()):
        if part.isdecimal():
            ids[int(part)] = None
    return list(ids)
