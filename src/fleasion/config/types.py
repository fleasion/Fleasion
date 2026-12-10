"""Shared configuration and replacement rule contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, NotRequired, Protocol, TypedDict

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonValue


type ReplacementRules = list[JsonValue]

type ReplacementKey = int | str


class ReplacementMode(StrEnum):
    """What a replacement rule does with the assets it targets."""

    REMOVE = 'remove'
    """Answer requests for the asset as if it did not exist."""

    ID = 'id'
    """Serve another asset ID in its place."""

    CDN = 'cdn'
    """Redirect its download to a CDN URL."""

    LOCAL = 'local'
    """Serve a local file in its place."""


class ProxyMode(StrEnum):
    """How Roblox traffic is routed into Fleasion's local proxy."""

    HOSTS = 'hosts'
    """The hosts file points Roblox domains at the proxy."""

    ENV = 'env'
    """Roblox is launched with proxy environment variables."""


class UpstreamMode(StrEnum):
    """How the proxy reaches Roblox's real servers."""

    AUTO = 'auto'
    """Connect directly, falling back to a detected or configured proxy."""

    DIRECT_IP = 'direct_ip'
    """Connect straight to Roblox's resolved addresses."""

    SYSTEM_PROXY = 'system_proxy'
    """Tunnel through the system's HTTP proxy."""

    HTTP_CONNECT = 'http_connect'
    """Tunnel through a manually configured HTTP CONNECT proxy."""

    SOCKS5 = 'socks5'
    """Tunnel through a manually configured SOCKS5 proxy."""


class ProxyDebugMode(StrEnum):
    """Diagnostic narrowing of what the proxy intercepts, set from the command line."""

    GAMEJOIN = 'a'
    """Intercept only gamejoin."""

    ASSET_DELIVERY = 'b'
    """Intercept gamejoin and asset delivery."""

    CDN = 'c'
    """Intercept gamejoin, asset delivery and the CDN."""

    PASSTHROUGH = 'd'
    """Intercept everything, with wire-preserving passthrough forced on."""

    SYSTEM_PROXY = 'e'
    """Intercept everything, reaching Roblox through the system proxy."""

    FULL = 'full'
    """Intercept everything, as in normal use."""


type ReplacementMaps = tuple[
    dict[ReplacementKey, int],
    set[ReplacementKey],
    dict[ReplacementKey, str],
    dict[ReplacementKey, str],
]

type FileSignature = tuple[int, int] | None

type ReplacementsSignature = tuple[tuple[str, FileSignature], ...]


class ProfileRule(TypedDict, total=False):
    type: Literal['profile']
    name: str
    enabled: bool
    replace_ids: list[int | str]
    mode: str
    remove: bool
    with_id: int
    cdn_url: str
    local_path: str
    filters: dict[str, float]


class GroupRule(TypedDict):
    type: Literal['group']
    name: str
    children: NotRequired[Any]
    expanded: NotRequired[bool]


type RuleEntry = ProfileRule | GroupRule

# Imported entries remain permissive so editing preserves unknown data
type RuleList = list[Any]


type HotkeyBinding = dict[str, int | bool | str]
type HotkeyBindings = dict[str, HotkeyBinding]


class FastFlagAction(TypedDict, total=False):
    flags: dict[str, str]
    keybind: HotkeyBinding


type FastFlagActions = dict[str, FastFlagAction]


class SettingsSource(Protocol):
    @property
    def settings(self) -> dict[str, JsonValue]: ...

    def save(self) -> None: ...
