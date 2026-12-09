"""Proxy-owned CDN URLs that point Roblox at one replacement.

A batch response normally names a content-hash CDN URL that many assets may
share. A synthetic URL instead names one asset and the replacement it gets, so
Roblox can cache and re-request it without the proxy confusing two assets.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from fleasion.proxy.addons.profile_picture_spoofer import is_pfp_route

from .routes import RouteAction

if TYPE_CHECKING:
    from .routes import PendingValue

PATH_PREFIX: Final = '/__fleasion__/asset/'
CDN_HOSTS: Final = frozenset({'fts.rbxcdn.com', 'contentdelivery.roblox.com'})
DEFAULT_CDN_HOST: Final = 'fts.rbxcdn.com'

# Keys link tokens to this run, so a restarted proxy never reissues a token
# that Roblox has already cached for different content
_TOKEN_KEY: Final = secrets.token_bytes(32)


def _path_part(value: object) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value)
    if isinstance(value, str) and value.isdigit():
        return value
    return '-'


def _route_fingerprint(kind: RouteAction, target: str) -> str:
    """Identify what a route serves, including edits to a local file in place."""
    if kind is not RouteAction.LOCAL:
        return f'{kind}|{target}'
    try:
        stat = Path(target).stat()
    except OSError:
        return f'{kind}|{target}'
    return f'{kind}|{target}|{stat.st_mtime_ns}|{stat.st_size}'


def synthetic_cdn_path(
    asset_id: object = None,
    map_index: object = None,
    type_id: object = None,
    *,
    route: PendingValue | None = None,
    generation: int = 0,
) -> str:
    """Build an opaque proxy-owned CDN path that still names its asset.

    The token keeps assets sharing a content hash apart. With a ``route`` it is
    derived from the asset, slot, type, and what the route serves, so a
    repeated batch for an unchanged replacement receives the same URL and
    Roblox can reuse its earlier download. Without one it is random. The
    trailing asset, slot, and type fields let a path that outlived its route
    (config change, proxy restart, Roblox's persistent redirect cache) be
    resolved again from the current rules instead of failing.
    """
    fields = f'{_path_part(asset_id)}/{_path_part(map_index)}/{_path_part(type_id)}'
    if route is None:
        token = secrets.token_hex(16)
    else:
        payload = f'{generation}|{fields}|{_route_fingerprint(*route)}'.encode()
        token = hmac.new(_TOKEN_KEY, payload, hashlib.sha256).hexdigest()[:32]
    return f'{PATH_PREFIX}{token}/{fields}'


def parse_synthetic_cdn_path(path: str) -> tuple[int, int | None, int | None] | None:
    """Return the asset, slot, and type fields of a self-describing synthetic path."""
    route = path.split('?', 1)[0]
    if not route.startswith(PATH_PREFIX):
        return None
    parts = route.removeprefix(PATH_PREFIX).split('/')
    if len(parts) != 4 or not parts[1].isdigit():
        return None
    slot = int(parts[2]) if parts[2].isdigit() else None
    type_id = int(parts[3]) if parts[3].isdigit() else None
    return int(parts[1]), slot, type_id


def is_synthetic_cdn_request(host: str, path: str) -> bool:
    """Identify proxy-owned CDN paths, including stale or malformed tokens."""
    route = path.split('?', 1)[0]
    return host.lower() in CDN_HOSTS and (
        route.startswith(PATH_PREFIX) or is_pfp_route(host, route)
    )


def trusted_cdn_host(url: str) -> str | None:
    """Require a trusted CDN HTTPS origin for a synthetic response URL."""
    try:
        location = urlsplit(url)
        if location.scheme != 'https' or location.hostname not in CDN_HOSTS:
            return None
        if location.username is not None or location.password is not None:
            return None
        if location.port not in {None, 443} or location.fragment:
            return None
    except ValueError:
        return None
    return location.hostname
