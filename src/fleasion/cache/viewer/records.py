"""The cache viewer's records of assets, the protocols it is given, and how it labels them."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Final, Literal, NotRequired, Protocol, TypedDict, cast, overload

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QTableWidgetItem

from fleasion.cache import asset_type_filter as _asset_type_filter
from fleasion.cache.asset_content import AssetContent
from fleasion.cache.cache_manager import entry_content
from fleasion.cache.preview.panel import format_size
from fleasion.localization import tr
from fleasion.utils import open_folder
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.utils.roblox.creator_types import CreatorType

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from PySide6.QtCore import QRect

    from fleasion.cache.preview.rbxm_preview import PreviewDocument
    from fleasion.utils.formats.json_types import JsonValue

type AssetTypeFilter = int | str
"""A type filter: an asset type ID, or the name of a content the payload decides."""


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


class RbxmDraft(TypedDict):
    cached_at: str
    document: PreviewDocument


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


class CacheViewerConfig(Protocol):
    @property
    def settings(self) -> dict[str, JsonValue]: ...

    @property
    def audio_volume(self) -> int: ...

    @audio_volume.setter
    def audio_volume(self, value: int) -> None: ...
    @property
    def show_names(self) -> bool: ...

    @show_names.setter
    def show_names(self, value: bool) -> None: ...
    @property
    def show_creator_id(self) -> bool: ...

    @show_creator_id.setter
    def show_creator_id(self, value: bool) -> None: ...
    @property
    def scraper_blacklist(self) -> list[str]: ...

    @scraper_blacklist.setter
    def scraper_blacklist(self, value: list[str]) -> None: ...

    def save(self) -> None: ...


class ConstrainablePopup(Protocol):
    def constrain_to_available_geometry(
        self, available_geometry: QRect, anchor_y: int | None = None
    ) -> None: ...


def set_tray_cache_scraper_enabled(tray: object, enabled: bool) -> bool:
    """Use the tray's compatibility hook without exposing private-member access at call sites."""
    setter = getattr(tray, '_set_cache_scraper_enabled', None)
    if not callable(setter):
        return False
    cast('Callable[[bool], None]', setter)(enabled)
    return True


def open_export_path(target: Path, *, select_file: bool, export_dir: Path) -> None:
    """Open an export path, selecting a file in Explorer when available."""
    if select_file:
        if target.is_file():
            explorer = shutil.which('explorer.exe')
            if explorer is not None:
                started, _pid = QProcess.startDetached(
                    explorer,
                    ['/select,', str(target.resolve())],
                )
                if started:
                    return
        open_folder(target.parent)
        return
    open_folder(target if target.is_dir() else export_dir)


asset_type_display_name = _asset_type_filter.asset_type_display_name

JSON_FILTER = AssetContent.JSON.type_name or ''
"""The type filter's name for assets whose payload is JSON."""

CONTENT_TYPES: Final[Mapping[AssetContent, AssetType]] = {
    AssetContent.IMAGE: AssetType.Image,
    AssetContent.MESH: AssetType.Mesh,
    AssetContent.AUDIO: AssetType.Audio,
}
"""The asset type a payload's content is listed as, when it overrides the declared one."""


def asset_type_label(asset_type: int, content: AssetContent | None = None) -> str:
    """An asset's type as the table shows it: what its payload holds instead, or its type's name."""
    if content is AssetContent.DOCUMENT:
        return tr('ui.cache.cache_viewer.rbxm_rbxmx')
    if content is AssetContent.JSON:
        return asset_type_display_name(JSON_FILTER)
    shown = CONTENT_TYPES.get(content, asset_type) if content is not None else asset_type
    if shown in AssetType:
        return asset_type_display_name(shown)
    return tr('cache.asset_type.unknown', type_id=asset_type)


def record_type_label(asset: Mapping[str, object]) -> str:
    """An asset record's type as the table shows it, or its type name if it has no type ID."""
    asset_type = asset.get('type')
    if not isinstance(asset_type, int):
        return str(asset.get('type_name') or '')
    return asset_type_label(asset_type, entry_content(asset))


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


class NumericSortItem(QTableWidgetItem):
    """Custom table item that sorts based on a numeric value rather than text."""

    def __init__(self, numeric_val: float, text: str) -> None:
        super().__init__(text)
        self.numeric_val = numeric_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, NumericSortItem):
            return self.numeric_val < other.numeric_val
        return super().__lt__(other)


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
