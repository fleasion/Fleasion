"""The cache's records of assets, what Roblox says of them, and how they are searched and named."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal, NotRequired, Protocol, TypedDict, overload

from fleasion.utils.roblox.creator_types import CreatorType

if TYPE_CHECKING:
    from collections.abc import Collection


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


type AssetKey = tuple[str, int]
"""An asset's ID and type."""


def asset_key(asset: AssetRecord) -> AssetKey:
    """What tells an asset from every other."""
    return asset['id'], asset['type']


class ResolvedAssetInfo(TypedDict, total=False):
    hash: str
    resolved_name: str | None
    creator_id: int | None
    creator_name: str | None
    creator_type: int | None
    created_at: str | None
    updated_at: str | None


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

_MAX_FILE_NAME_BYTES: Final = 200
"""How much of a name a file keeps, which leaves room for a suffix in the 255 bytes file systems allow."""


def safe_filename(name: str) -> str:
    """A name usable as a file name everywhere, with look-alikes for the characters Windows refuses."""
    return within_bytes(name.translate(_FILENAME_LOOKALIKES), _MAX_FILE_NAME_BYTES)


def within_bytes(text: str, limit: int) -> str:
    """The start of a text that fits in a number of UTF-8 bytes, without splitting a character."""
    return text.encode(errors='ignore')[:limit].decode(errors='ignore')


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


def matches_search(
    asset: AssetRecord, text: str, info: ResolvedAssetInfo, columns: Collection[str]
) -> bool:
    """Whether some lowercase text is in any of these columns of an asset, by their keys."""
    return any(
        text in field.lower() for column in columns for field in _search_fields(asset, info, column)
    )


def _search_fields(asset: AssetRecord, info: ResolvedAssetInfo, column: str) -> tuple[str, ...]:
    """What a search looks at in a column: its text, and a date also as it is stored."""
    match column:
        case 'id':
            fields = (asset['id'],)
        case 'type':
            fields = (asset['type_name'],)
        case 'name':
            fields = (info.get('resolved_name') or '',)
        case 'creator':
            fields = (info.get('creator_name') or '',)
        case 'url':
            fields = (asset.get('url', ''),)
        case 'hash':
            fields = (asset.get('hash', ''),)
        case 'cached_at':
            fields = _date_fields(asset.get('cached_at'))
        case 'updated_at':
            fields = _date_fields(info.get('updated_at') or asset.get('resolved_updated_at'))
        case 'created_at':
            fields = _date_fields(info.get('created_at') or asset.get('resolved_created_at'))
        case _:
            fields = ()
    return fields


def _date_fields(date: str | None) -> tuple[str, ...]:
    return (date or '', format_table_timestamp(date))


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
