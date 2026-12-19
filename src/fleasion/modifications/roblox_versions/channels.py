"""The release channels Roblox serves to everyone, checked again at most once a day.

Roblox has no endpoint that lists channels, and it opens and closes them
without notice, so the only way to know is to ask for each known name. That
takes over a hundred requests. They share one connection and run in the
background, while the channels found last time are already on show.
"""

from __future__ import annotations

import http.client
import json
import time
from typing import TYPE_CHECKING, Final, cast

from fleasion.utils.logging import log_buffer
from fleasion.utils.net.http import http_get, https_connection
from fleasion.utils.paths import APP_CACHE_DIR

from .deployment import (
    BYPASS_PROXY_HEADERS,
    CHANNEL_UNAVAILABLE_CODES,
    DEFAULT_CHANNEL,
    DeploymentError,
    client_version_path,
    normalise_channel,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from .deployment import HttpGet


INITIAL_CHANNELS: Final = (
    DEFAULT_CHANNEL,
    'z1daflag',
    'z1waflag',
    'zaflag',
    'zcontrol',
    'zprojectuwpua',
)
"""Offered until the first check finishes: the public channels of December 2026."""

CHANNEL_NAMES_URL: Final = 'https://raw.githubusercontent.com/Froststrap/config/main/Channels.json'
"""Froststrap's list of known channel names, public and private."""

CHANNELS_FILE: Final = APP_CACHE_DIR / 'roblox-channels.json'
"""The public channels the last check found; its age decides when to check again."""

_HOST: Final = 'clientsettingscdn.roblox.com'
_CHECK_INTERVAL: Final = 24 * 60 * 60
_TIMEOUT: Final = 20
# Bounds how many requests a check can make, whatever the list grows to
_MAX_NAMES: Final = 500


def _parse_names(payload: bytes) -> list[str]:
    """Read a JSON array of channel names: canonical, each once, without the default channel."""
    try:
        data: object = json.loads(payload)
    except (UnicodeDecodeError, ValueError) as exc:
        msg = 'The channel list is not JSON'
        raise DeploymentError(msg) from exc
    if not isinstance(data, list):
        msg = 'The channel list is not an array'
        raise DeploymentError(msg)
    names: dict[str, None] = {}
    for item in cast('list[object]', data)[:_MAX_NAMES]:
        name = normalise_channel(item) if isinstance(item, str) else None
        if name is not None and name != DEFAULT_CHANNEL:
            names[name] = None
    return list(names)


def _find_public(names: Iterable[str], connection: http.client.HTTPSConnection) -> list[str]:
    """Return the channels that answer without a Roblox staff account."""
    public: list[str] = []
    for name in names:
        connection.request('GET', client_version_path(name), headers=BYPASS_PROXY_HEADERS)
        response = connection.getresponse()
        # The body must be read before the connection can carry the next request
        response.read()
        if response.status == http.client.OK:
            public.append(name)
        elif response.status not in CHANNEL_UNAVAILABLE_CODES:
            msg = f'Checking channel {name} failed (HTTP {response.status})'
            raise DeploymentError(msg)
    return public


def known_channels(cache: Path = CHANNELS_FILE) -> list[str]:
    """Return the public channels found last time, without using the network."""
    try:
        return [DEFAULT_CHANNEL, *_parse_names(cache.read_bytes())]
    except OSError, DeploymentError:
        return list(INITIAL_CHANNELS)


def refresh_channels(
    cache: Path = CHANNELS_FILE,
    *,
    get: HttpGet = http_get,
    connect: Callable[[str, int], http.client.HTTPSConnection] = https_connection,
) -> list[str] | None:
    """Check which channels are public and remember them, unless that was done in the last day.

    Returns
    -------
    list[str] | None
        The public channels, or None when the known ones still stand: they are
        recent, or the check could not finish.
    """
    try:
        if time.time() - cache.stat().st_mtime < _CHECK_INTERVAL:
            return None
    except OSError:
        log_buffer.log('Versions', 'Checking which Roblox channels are public for the first time')
    connection = connect(_HOST, _TIMEOUT)
    try:
        names = _parse_names(get(CHANNEL_NAMES_URL, _TIMEOUT, None))
        public = sorted(_find_public(names, connection))
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(public), 'utf-8')
    except (OSError, http.client.HTTPException, DeploymentError) as exc:
        log_buffer.log('Versions', f'Could not check which Roblox channels are public: {exc}')
        return None
    finally:
        connection.close()
    return [DEFAULT_CHANNEL, *public]
