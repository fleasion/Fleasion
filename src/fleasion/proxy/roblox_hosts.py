"""The Roblox hosts the proxy intercepts, grouped by the feature that needs them."""

from __future__ import annotations

# Asset delivery and the CDNs it redirects to
ASSET_DELIVERY_HOST = 'assetdelivery.roblox.com'
CDN_HOSTS: frozenset[str] = frozenset({'fts.rbxcdn.com', 'contentdelivery.roblox.com'})
GAMEJOIN_HOST = 'gamejoin.roblox.com'
BASE_INTERCEPT_HOSTS: frozenset[str] = frozenset({ASSET_DELIVERY_HOST, GAMEJOIN_HOST, *CDN_HOSTS})

# JSON APIs whose responses the username and profile picture spoofers rewrite
PROFILE_API_HOST = 'apis.roblox.com'
PROFILE_API_PATH_FRAGMENT = '/v1/user/profiles/get-profiles'
THUMBNAILS_API_HOST = 'thumbnails.roblox.com'
THUMBNAILS_API_PATH_FRAGMENTS: tuple[str, ...] = (
    '/v1/batch',
    '/v1/users/avatar-headshot',
    '/v1/users/avatar-bust',
)
MODULE_API_HOSTS: frozenset[str] = frozenset({PROFILE_API_HOST, THUMBNAILS_API_HOST})
USERNAME_SPOOFER_INTERCEPT_HOSTS: frozenset[str] = frozenset({PROFILE_API_HOST})
PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS: frozenset[str] = frozenset({THUMBNAILS_API_HOST})

# Every optional, module-driven host, for places where WebView-visible trust matters
MODULE_INTERCEPT_HOSTS: frozenset[str] = (
    USERNAME_SPOOFER_INTERCEPT_HOSTS | PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS
)

# Custom FastFlags rewrite the client settings documents
CLIENT_SETTINGS_HOSTS: frozenset[str] = frozenset(
    {
        'clientsettingscdn.roblox.com',
        'clientsettings.roblox.com',
    }
)
CUSTOM_FFLAGS_INTERCEPT_HOSTS: frozenset[str] = CLIENT_SETTINGS_HOSTS

INTERCEPT_HOSTS: frozenset[str] = (
    BASE_INTERCEPT_HOSTS | MODULE_INTERCEPT_HOSTS | CUSTOM_FFLAGS_INTERCEPT_HOSTS
)


def is_module_api_request(host: str, path: str) -> bool:
    """Whether *host* and *path* name an API call the module interceptors may rewrite."""
    if host == PROFILE_API_HOST:
        return PROFILE_API_PATH_FRAGMENT in path
    if host == THUMBNAILS_API_HOST:
        route = path.split('?', 1)[0]
        return any(route.startswith(fragment) for fragment in THUMBNAILS_API_PATH_FRAGMENTS)
    return False
