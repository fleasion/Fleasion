"""Shared proxy traffic and interception contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict, runtime_checkable

if TYPE_CHECKING:
    from .flow import ProxyFlow


class Direction(StrEnum):
    """Which half of an exchange traffic belongs to."""

    REQUEST = 'request'
    """Traffic from Roblox to its servers."""

    RESPONSE = 'response'
    """Traffic from the servers back to Roblox."""


class RuleDirection(StrEnum):
    """Which traffic an Auto Replace rule applies to."""

    BOTH = 'both'
    """Apply to requests and responses."""

    REQUEST = 'request'
    """Apply to requests only."""

    RESPONSE = 'response'
    """Apply to responses only."""


class AutoReplaceType(StrEnum):
    """What an Auto Replace rule rewrites, and how it matches."""

    PLAIN = 'plain'
    """Replace a literal substring of the body."""

    REGEX = 'regex'
    """Replace regular expression matches in the body."""

    JSON_PATH = 'json_path'
    """Set the value at a JSON path in the body."""

    QUERY_PARAM = 'query_param'
    """Set a request query parameter."""

    HEADER = 'header'
    """Set a header."""


class InterceptAction(StrEnum):
    """The user's decision on traffic held open in the Proxy tab."""

    FORWARD = 'forward'
    """Send the held traffic on, edits included."""

    DROP = 'drop'
    """Discard the held traffic and close the connection."""


class ProxyStartError(StrEnum):
    """Why the proxy could not start or may have stopped working, reported to the app."""

    PORT_BIND_FAILED = 'port_bind_failed'
    """The proxy could not listen on its port."""

    UPSTREAM_CONNECT_FAILED = 'upstream_connect_failed'
    """The proxy could not reach Roblox's servers."""

    TLS_SELF_TEST_FAILED = 'tls_self_test_failed'
    """The local TLS self-test failed."""

    HOSTS_WRITE_EXHAUSTED = 'hosts_write_exhausted'
    """Writing the hosts file kept failing."""

    HOSTS_ENTRIES_WOULD_EXCEED_LIMIT = 'hosts_entries_would_exceed_limit'
    """Adding Fleasion's entries would push the hosts file past its size limit."""

    HOSTS_FILE_TOO_LARGE = 'hosts_file_too_large'
    """The hosts file is already past its size limit."""

    HOSTS_FILE_REPAIR_FAILED = 'hosts_file_repair_failed'
    """Shrinking an oversized hosts file failed."""

    LINUX_HOSTS_READ_ONLY = 'linux_hosts_read_only'
    """The Linux hosts file is on a read-only filesystem."""

    LINUX_HELPER_UNAVAILABLE = 'linux_helper_unavailable'
    """The Linux privileged helper could not be started."""

    LINUX_ENV_PROXY_OVERRIDE_FAILED = 'linux_env_proxy_override_failed'
    """The selected Linux client's proxy override could not be armed."""

    MACOS_HELPER_UNAVAILABLE = 'macos_helper_unavailable'
    """The macOS proxy helper is not installed or not running."""

    MACOS_HELPER_LOST = 'macos_helper_lost'
    """The macOS proxy helper stopped answering while the proxy was running."""

    MACOS_CA_PATCH_FAILED = 'macos_ca_patch_failed'
    """Fleasion's CA could not be added to Roblox's bundle on macOS."""

    MACOS_CA_TRUST_FAILED = 'macos_ca_trust_failed'
    """macOS would not trust Fleasion's CA."""

    MACOS_RELAY_FAILED = 'macos_relay_failed'
    """The macOS helper's relay did not start."""

    ROBLOX_CA_PATCH_FAILED = 'roblox_ca_patch_failed'
    """Fleasion's CA could not be added to Roblox's CA bundle."""


class AutoReplaceRule(TypedDict, total=False):
    enabled: bool
    direction: str
    host_filter: str
    path_filter: str
    type: str
    match: str
    replacement: str


class ProxyRequestLogEntry(TypedDict):
    id: int
    time: float
    host: str
    port: int
    method: str
    path: str
    intercepted: bool
    status: int | None
    size: int
    ms: int | None
    request_raw: bytes | bytearray | None
    response_raw: bytes | bytearray | None
    pending_stage: Direction | None
    was_intercepted: bool
    dropped_request: NotRequired[bool]
    dropped_response: NotRequired[bool]


class ModuleInterceptor(Protocol):
    def request(self, flow: ProxyFlow) -> None: ...

    def response(self, flow: ProxyFlow) -> None: ...


@runtime_checkable
class JoinWatcher(Protocol):
    """An interceptor told when a join could not be decrypted."""

    def join_unreadable(self) -> None: ...
