"""Look up Roblox users and friends lists through Roblox's web APIs."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, NamedTuple, Protocol, cast
from urllib.parse import quote

lazy import requests

from fleasion.utils import log_buffer
from fleasion.utils.formats.json_types import as_json_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fleasion.utils.formats.json_types import JsonObject, JsonValue

_USERS_API = 'https://users.roblox.com/v1'
_FRIENDS_API = 'https://friends.roblox.com/v1/users'
_USERNAME_PATTERN = re.compile(r'\w{3,20}', re.ASCII)
_USER_BATCH = 100
_FRIEND_PAGE = 50
# Roblox caps friends far below this, so it only stops a cursor that never ends
_MAX_FRIEND_PAGES = 100
_ATTEMPTS = 4
_TIMEOUT = 10


class RobloxUser(NamedTuple):
    """One Roblox account."""

    user_id: str
    name: str
    display_name: str


class FriendsPrivateError(RuntimeError):
    """Roblox would not show this user's friends list."""


class _CookieJarWithSet(Protocol):
    def set(self, name: str, value: str, *, domain: str) -> object: ...


def _session(cookie: str | None = None) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    if cookie:
        cast('_CookieJarWithSet', session.cookies).set(
            '.ROBLOSECURITY', cookie, domain='.roblox.com'
        )
    return session


def _send(session: requests.Session, url: str, body: JsonObject | None) -> requests.Response:
    if body is None:
        return session.get(url, timeout=_TIMEOUT)
    return session.post(url, json=body, timeout=_TIMEOUT)


def _request(
    session: requests.Session, url: str, body: JsonObject | None = None
) -> requests.Response:
    """GET, or POST when there is a body, waiting out Roblox's rate limit."""
    response = _send(session, url, body)
    for attempt in range(1, _ATTEMPTS):
        if response.status_code != 429:
            break
        time.sleep(2**attempt)
        response = _send(session, url, body)
    return response


def _payload(response: requests.Response) -> JsonObject:
    response.raise_for_status()
    payload = as_json_object(response.json())
    if payload is None:
        msg = 'Roblox returned an unexpected response'
        raise ValueError(msg)
    return payload


def _items(payload: JsonObject, key: str) -> list[JsonObject]:
    raw = payload.get(key)
    if not isinstance(raw, list):
        return []
    return [item for value in raw if (item := as_json_object(value)) is not None]


def _user(item: JsonObject) -> RobloxUser | None:
    user_id = str(item.get('id') or '')
    if not user_id.isdigit():
        return None
    name = str(item.get('name') or user_id)
    return RobloxUser(user_id, name, str(item.get('displayName') or name))


def looks_like_username(text: str) -> bool:
    """Whether *text* could be a username rather than a user ID or a typo."""
    return not text.isdigit() and _USERNAME_PATTERN.fullmatch(text) is not None


def find_user(query: str) -> RobloxUser | None:
    """Find a user by username or numeric ID, or return None if there is no such user."""
    text = query.strip().removeprefix('@')
    with _session() as session:
        if text.isdigit():
            response = _request(session, f'{_USERS_API}/users/{text}')
            if response.status_code == 404:
                return None
            return _user(_payload(response))
        if not looks_like_username(text):
            return None
        response = _request(
            session,
            f'{_USERS_API}/usernames/users',
            {'usernames': [text], 'excludeBannedUsers': False},
        )
        found = _items(_payload(response), 'data')
        return _user(found[0]) if found else None


def _fetch_users(session: requests.Session, user_ids: Sequence[str]) -> list[RobloxUser]:
    """Name each ID, as the friends endpoints only return IDs."""
    users: dict[str, RobloxUser] = {}
    for start in range(0, len(user_ids), _USER_BATCH):
        batch: list[JsonValue] = [int(value) for value in user_ids[start : start + _USER_BATCH]]
        response = _request(
            session, f'{_USERS_API}/users', {'userIds': batch, 'excludeBannedUsers': True}
        )
        for item in _items(_payload(response), 'data'):
            if (user := _user(item)) is not None:
                users[user.user_id] = user
    return [users[user_id] for user_id in user_ids if user_id in users]


def _check_visible(response: requests.Response) -> None:
    # 401 means "not signed in", which says nothing about the list's privacy
    if response.status_code == 403:
        msg = 'The friends list is private'
        raise FriendsPrivateError(msg)


def _add_ids(ids: dict[str, None], items: list[JsonObject]) -> None:
    for item in items:
        # Deleted accounts appear as -1
        friend_id = str(item.get('id') or '')
        if friend_id.isdigit():
            ids[friend_id] = None


def _friend_ids(session: requests.Session, user_id: str) -> list[str]:
    """Page through the list, falling back to the older endpoint if that fails."""
    ids: dict[str, None] = {}
    cursor = ''
    paged = True
    for _ in range(_MAX_FRIEND_PAGES):
        url = f'{_FRIENDS_API}/{user_id}/friends/find?limit={_FRIEND_PAGE}'
        if cursor:
            url += f'&cursor={quote(cursor, safe="")}'
        response = _request(session, url)
        if not response.ok:
            log_buffer.log('Friends', f'Friends paging answered {response.status_code}')
            paged = False
            break
        payload = _payload(response)
        _add_ids(ids, _items(payload, 'PageItems'))
        cursor = str(payload.get('NextCursor') or '')
        if not cursor:
            break
    if paged:
        return list(ids)
    listing = _request(session, f'{_FRIENDS_API}/{user_id}/friends')
    _check_visible(listing)
    _add_ids(ids, _items(_payload(listing), 'data'))
    return list(ids)


def fetch_friends(user_id: str, cookie: str | None = None) -> list[RobloxUser]:
    """Return a user's friends, signed in as *cookie* when one is given.

    Parameters
    ----------
    user_id : str
        The numeric ID of the user whose friends to list.
    cookie : str | None
        A ``.ROBLOSECURITY`` value, or None to ask as a signed-out visitor.

    Returns
    -------
    list[RobloxUser]
        The friends, sorted by username.

    Raises
    ------
    FriendsPrivateError
        If Roblox hides the list from this viewer.
    """
    with _session(cookie) as session:
        ids = _friend_ids(session, user_id)
        if not ids:
            # A hidden list can come back empty while the public count is not
            response = _request(session, f'{_FRIENDS_API}/{user_id}/friends/count')
            _check_visible(response)
            count = _payload(response).get('count')
            if isinstance(count, int) and count > 0:
                msg = 'The friends list is private'
                raise FriendsPrivateError(msg)
        return sorted(_fetch_users(session, ids), key=lambda user: user.name.casefold())
