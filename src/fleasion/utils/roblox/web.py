"""Roblox's web APIs as Fleasion uses them: asset metadata, creator names and asset downloads."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast

lazy import requests

from fleasion.utils.logging import log_buffer
from fleasion.utils.roblox.creator_types import CreatorType
lazy from fleasion.proxy.addons.cache_scraper import (
    CREATOR_GAME_MAX_SCAN,
    CREATOR_GAME_PAGE_LIMITS,
    creator_game_base_paths,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

ASSET_DELIVERY = 'https://assetdelivery.roblox.com/v1/asset/?id={asset_id}'
"""Where Roblox serves an asset's file, by its ID."""

METADATA_BATCH = 50
"""The most assets the develop API describes in one request."""

_SESSION_HEADERS = {
    'User-Agent': 'Roblox/WinInet',
    'Content-Type': 'application/json',
    'Accept': 'application/json',
    'Referer': 'https://www.roblox.com/',
    'Origin': 'https://www.roblox.com',
}


class AssetScraper(Protocol):
    """The proxy's cache scraper, which downloads assets the way the game client does."""

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]: ...


@dataclass(slots=True)
class AssetMetadata:
    """What the develop API says of an asset."""

    name: str
    """The asset's name."""

    type: int
    """The asset's type ID."""

    creator_id: int | None
    """The user or group that made the asset, if known."""

    creator_type: int | None
    """Whether the creator is a user or a group, as a `CreatorType`, if known."""

    created_at: str
    """When the asset was created, as an ISO timestamp, or empty."""

    updated_at: str
    """When the asset was last updated, as an ISO timestamp, or empty."""

    creator_name: str | None = None
    """The creator's name, once `fetch_creator_names` resolves it."""


def cookie_headers(cookie: str | None) -> dict[str, str] | None:
    """The header that signs a request in with a .ROBLOSECURITY cookie, or None without one."""
    return {'Cookie': f'.ROBLOSECURITY={cookie};'} if cookie else None


def session(cookie: str | None) -> requests.Session:
    """A session for Roblox's JSON APIs, signed in with the cookie when there is one.

    It ignores the environment's proxies, so requests never loop through
    Fleasion's own proxy.
    """
    sess = requests.Session()
    sess.trust_env = False
    sess.proxies = {}
    sess.headers.update(_SESSION_HEADERS)

    # The cookie is for Roblox only, so a redirect to another host never carries it
    if cookie:
        sess.cookies.set('.ROBLOSECURITY', cookie, domain='.roblox.com', secure=True)
    return sess


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(cast('int | str', value))
    except TypeError, ValueError:
        return None


def _entries(response_json: object) -> list[dict[str, object]]:
    """The objects in a Roblox response's ``data`` list."""
    if not isinstance(response_json, dict):
        return []
    entries = cast('dict[str, object]', response_json).get('data', [])
    if not isinstance(entries, list):
        return []
    return [
        cast('dict[str, object]', entry)
        for entry in cast('list[object]', entries)
        if isinstance(entry, dict)
    ]


def asset_metadata_from_response(response_json: object) -> dict[str, AssetMetadata]:
    """Each asset's metadata in a develop API response, by asset ID."""
    result: dict[str, AssetMetadata] = {}
    for item in _entries(response_json):
        asset_id = item.get('id')
        if asset_id is None:
            continue

        # Newer responses nest the creator; older ones have flat fields
        creator_id: int | None = None
        creator_type: int | None = None
        creator = item.get('creator')
        if isinstance(creator, dict) and creator:
            creator_data = cast('dict[str, object]', creator)
            creator_id = _optional_int(creator_data.get('targetId'))
            creator_type = _optional_int(creator_data.get('typeId'))
        if creator_id is None:
            creator_id = _optional_int(item.get('creatorTargetId'))
        if creator_type is None:
            creator_type = _optional_int(item.get('creatorType'))
        result[str(asset_id)] = AssetMetadata(
            name=str(item.get('name', 'Unknown')),
            type=_optional_int(item.get('typeId') or item.get('assetTypeId')) or 1,
            creator_id=creator_id,
            creator_type=creator_type,
            created_at=str(item.get('created') or ''),
            updated_at=str(item.get('updated') or ''),
        )
    return result


def creator_names_from_response(response_json: object) -> dict[int, str]:
    """Each user's name in a users API response, by user ID."""
    result: dict[int, str] = {}
    for entry in _entries(response_json):
        user_id = entry.get('id')
        name = entry.get('name') or entry.get('displayName') or 'Unknown'
        if isinstance(user_id, int) and isinstance(name, str):
            result[user_id] = name
    return result


def fetch_asset_metadata(
    sess: requests.Session, asset_ids: Sequence[str]
) -> dict[str, AssetMetadata]:
    """Describe up to `METADATA_BATCH` assets in one request; raises `requests.RequestException`."""
    query = ','.join(asset_ids)
    response = sess.get(f'https://develop.roblox.com/v1/assets?assetIds={query}', timeout=10)
    response.raise_for_status()
    return asset_metadata_from_response(cast('object', response.json()))


def fetch_creator_names(
    sess: requests.Session,
    creators: Mapping[int, int],
    *,
    stopped: Callable[[], bool] = lambda: False,
) -> dict[int, str]:
    """Name the creators of some assets, by creator ID, from their IDs and creator types.

    A lookup that fails is logged and left out. Once `stopped` is true, the
    groups left are skipped.
    """
    result: dict[int, str] = {}
    user_ids = [cid for cid, ctype in creators.items() if ctype == CreatorType.User]
    group_ids = [cid for cid, ctype in creators.items() if ctype == CreatorType.Group]

    # Users in one request, then groups one by one, as there is no batch endpoint
    if user_ids:
        try:
            response = sess.post(
                'https://users.roblox.com/v1/users',
                json={'userIds': user_ids, 'excludeBannedUsers': False},
                timeout=10,
            )
            response.raise_for_status()
            result.update(creator_names_from_response(cast('object', response.json())))
        except (ValueError, requests.RequestException) as exc:
            log_buffer.log('Scraper', f'Failed to fetch user names: {exc}')
    for group_id in group_ids:
        if stopped():
            break
        try:
            response = sess.get(f'https://groups.roblox.com/v1/groups/{group_id}', timeout=10)
            response.raise_for_status()
            group = cast('object', response.json())
        except (ValueError, requests.RequestException) as exc:
            log_buffer.log('Scraper', f'Failed to fetch group {group_id}: {exc}')
            continue
        name = cast('dict[str, object]', group).get('name') if isinstance(group, dict) else None
        if isinstance(name, str):
            result[group_id] = name
    return result


def creators_of(metadata: Mapping[str, AssetMetadata]) -> dict[int, int]:
    """The creator type of each creator some assets name, by creator ID."""
    return {
        meta.creator_id: meta.creator_type
        for meta in metadata.values()
        if meta.creator_id is not None and meta.creator_type is not None
    }


def creator_place_ids(sess: requests.Session, creator_id: int, creator_type: int) -> Iterator[int]:
    """The root place of each of a creator's games, as the games API lists them."""
    seen: set[int] = set()
    attempted: set[str] = set()
    for limit in CREATOR_GAME_PAGE_LIMITS:
        found_before = len(seen)
        max_pages = max(1, (CREATOR_GAME_MAX_SCAN + limit - 1) // limit)
        for game_path in creator_game_base_paths(creator_id, creator_type, limit):
            if game_path in attempted:
                continue
            attempted.add(game_path)
            cursor = ''
            for _page in range(max_pages):
                path = game_path + (f'&cursor={cursor}' if cursor else '')
                response = sess.get(f'https://games.roblox.com{path}', timeout=10)
                if response.status_code != 200:
                    break
                page = cast('object', response.json())
                for game in _entries(page):
                    root_place = game.get('rootPlace')
                    place_id = (
                        _optional_int(cast('dict[str, object]', root_place).get('id'))
                        if isinstance(root_place, dict)
                        else None
                    )
                    if place_id is not None and place_id not in seen:
                        seen.add(place_id)
                        yield place_id
                if not isinstance(page, dict):
                    break
                cursor = str(cast('dict[str, object]', page).get('nextPageCursor') or '')
                if not cursor:
                    break
        if len(seen) > found_before:
            return


def download_asset(
    asset_id: str,
    *,
    cookie: str | None,
    scraper: AssetScraper | None = None,
    metadata: AssetMetadata | None = None,
) -> tuple[bytes | None, int | None]:
    """Download an asset's file, and the HTTP status of the last attempt.

    The proxy's scraper downloads it when there is one. Otherwise a
    forbidden asset is tried again from each of its creator's places, which
    Roblox allows for assets those places use; `metadata` names the creator,
    or the develop API is asked.
    """
    if scraper is not None:
        return scraper.fetch_asset_with_place_id_retry(
            asset_id, extra_headers=cookie_headers(cookie)
        )

    sess = session(cookie)
    url = ASSET_DELIVERY.format(asset_id=asset_id)
    response = sess.get(url, timeout=15, allow_redirects=True)
    status = response.status_code
    if status == 200 and response.content:
        return response.content, status
    if status != 403:
        return None, status

    # Finding the creator's places is best effort: any failure is a miss
    with contextlib.suppress(ValueError, KeyError, requests.RequestException):
        if metadata is None:
            metadata = fetch_asset_metadata(sess, [asset_id]).get(asset_id)
        if metadata is None or metadata.creator_id is None or metadata.creator_type is None:
            return None, status
        for place_id in creator_place_ids(sess, metadata.creator_id, metadata.creator_type):
            retry = sess.get(url, headers={'Roblox-Place-Id': str(place_id)}, timeout=15)
            status = retry.status_code
            if status == 200 and retry.content:
                log_buffer.log('Scraper', f'Place-ID bypass succeeded for {asset_id}')
                return retry.content, status
    return None, status
