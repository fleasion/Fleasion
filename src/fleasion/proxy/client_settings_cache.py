"""Short-lived, bounded, proxy-local ClientSettings snapshot for dynamic FastFlags."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http import HTTPMethod

from .client_settings_long_poll import CLIENT_SETTINGS_MAX_HOLD_SECONDS

type ClientSettingsKey = tuple[str, str, bytes, bytes]
type FlagSignature = tuple[tuple[str, str], ...]

CLIENT_SETTINGS_UPSTREAM_REVALIDATE_SECONDS = 120.0
CLIENT_SETTINGS_UPSTREAM_RETRY_SECONDS = 5.0
CLIENT_SETTINGS_MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
CLIENT_SETTINGS_MAX_SNAPSHOTS = 8


@dataclass(slots=True)
class ClientSettingsSnapshot:
    """Validated upstream body plus the last delivered client-facing response."""

    status_line: bytes
    headers: dict[bytes, bytes]
    upstream_body: bytes
    delivered_body: bytes
    encoding: bytes | None
    signature: FlagSignature
    generation: int
    checked_at: float
    etag: bytes
    response: bytes
    upstream_304_response: bytes | None = None


def client_settings_cache_key(
    host: str, path: str, method: str, headers: dict[bytes, bytes], body: bytes
) -> ClientSettingsKey | None:
    """Only cache ordinary, public GET variants of dynamic ClientSettings."""
    if (
        method.upper() != HTTPMethod.GET
        or body
        or any(name in headers for name in (b'authorization', b'range', b'if-range'))
    ):
        return None
    # Cookie-bearing requests may be cached only within their own exact cookie
    # scope. Keep a digest in the key rather than retaining credentials in memory
    cookie = headers.get(b'cookie', b'')
    cookie_scope = hashlib.sha256(cookie).digest() if cookie else b''
    # Current ClientSettings responses vary only on Origin. Headers outside
    # that Vary set (such as User-Agent or Accept-Encoding) must not create
    # extra cache variants, or conditional requests can miss the stored 200
    return host, path, headers.get(b'origin', b''), cookie_scope


def may_cache_client_settings_response(
    status: int, headers: dict[bytes, bytes], upstream_body: bytes
) -> bool:
    """Avoid caching malformed, private, or unexpectedly large documents."""
    if (
        status != 200
        or not upstream_body
        or len(upstream_body) > CLIENT_SETTINGS_MAX_SNAPSHOT_BYTES
    ):
        return False
    if b'set-cookie' in headers or b'www-authenticate' in headers:
        return False
    directives = headers.get(b'cache-control', b'').lower()
    if b'private' in directives or b'no-store' in directives:
        return False
    vary = headers.get(b'vary', b'').strip().lower()
    # Only Origin and Cookie are represented in the narrowed cache key.
    # Any other Vary field must bypass the cache rather than mix variants
    return not vary or all(token.strip() in {b'origin', b'cookie'} for token in vary.split(b','))


def make_local_client_settings_response(
    body: bytes,
    encoding: bytes | None,
    status_line: bytes,
    headers: dict[bytes, bytes],
) -> tuple[bytes, bytes]:
    """Build a strong local ETag for the *modified* representation."""
    checksum = hashlib.sha256((encoding or b'') + b'\x00' + body).hexdigest().encode('ascii')
    etag = b'"fleasion-' + checksum + b'"'
    excluded = {
        b'content-length',
        b'transfer-encoding',
        b'content-encoding',
        b'etag',
        b'content-md5',
        b'x-signature-ed25519',
        b'connection',
        b'cache-control',
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
    }
    header_lines = [key + b': ' + value for key, value in headers.items() if key not in excluded]
    if encoding is not None:
        header_lines.append(b'content-encoding: ' + encoding)
    header_lines.extend(
        (
            b'etag: ' + etag,
            b'cache-control: no-cache',
            b'content-length: ' + str(len(body)).encode('ascii'),
            b'connection: keep-alive',
        )
    )
    return etag, b'\r\n'.join([status_line, *header_lines]) + b'\r\n\r\n' + body


def client_settings_validator_matches(
    snapshot: ClientSettingsSnapshot, req_headers: dict[bytes, bytes]
) -> bool:
    """Return whether the request validates the current cached representation."""
    if validators := req_headers.get(b'if-none-match', b''):
        return validators == snapshot.etag or snapshot.etag in {
            tag.strip() for tag in validators.split(b',')
        }
    if modified_since := req_headers.get(b'if-modified-since', b''):
        last_modified = snapshot.headers.get(b'last-modified', b'')
        if last_modified:
            try:
                client_date = parsedate_to_datetime(modified_since.decode('ascii'))
                server_date = parsedate_to_datetime(last_modified.decode('ascii'))
            except ValueError, TypeError, UnicodeDecodeError:
                return False
            else:
                return (
                    client_date.tzinfo is not None
                    and server_date.tzinfo is not None
                    and server_date <= client_date
                )
    return False


def local_client_settings_reply(
    snapshot: ClientSettingsSnapshot,
    req_headers: dict[bytes, bytes],
    *,
    force_body: bool = False,
) -> tuple[bytes, bool]:
    """Honor matching ETags and Last-Modified validators for cached variants.

    A freshly changed override must receive a full representation even if its
    upstream Last-Modified date matches the client's previous version.
    """
    if force_body:
        return snapshot.response, True

    validators = req_headers.get(b'if-none-match', b'')
    if not client_settings_validator_matches(snapshot, req_headers):
        return snapshot.response, True

    # Preserve authentic upstream signing metadata. An upstream 200 may carry
    # a signature even when subsequent 304s omit it; never invent signature bytes
    if not validators and snapshot.upstream_304_response is not None:
        return snapshot.upstream_304_response, False
    if not validators and not snapshot.headers.get(b'x-signature-ed25519'):
        return snapshot.response, True

    lines = [
        b'HTTP/1.1 304 Not Modified',
        b'ETag: ' + snapshot.etag,
        b'Cache-Control: no-cache',
        b'Content-Length: 0',
        b'Connection: keep-alive',
    ]
    lines.extend(
        name + b': ' + value
        for name in (b'last-modified', b'vary', b'x-signature-ed25519')
        if (value := snapshot.headers.get(name))
    )
    return b'\r\n'.join(lines) + b'\r\n\r\n', False


class ClientSettingsLocalCache:
    """Bound snapshot count and revalidate Roblox periodically, not per frame."""

    def __init__(self) -> None:
        self._snapshots: dict[ClientSettingsKey, ClientSettingsSnapshot] = {}
        self._next_retry: dict[ClientSettingsKey, float] = {}

    def snapshot(self, key: ClientSettingsKey, generation: int) -> ClientSettingsSnapshot | None:
        result = self._snapshots.get(key)
        return result if result is not None and result.generation == generation else None

    def should_fetch(
        self, key: ClientSettingsKey, generation: int, *, need_upstream_304: bool = False
    ) -> bool:
        snapshot = self.snapshot(key, generation)
        if snapshot is None:
            return True
        if (
            need_upstream_304
            and snapshot.upstream_304_response is None
            and not snapshot.headers.get(b'x-signature-ed25519')
        ):
            return True
        return (
            time.monotonic() - snapshot.checked_at >= CLIENT_SETTINGS_UPSTREAM_REVALIDATE_SECONDS
            and time.monotonic() >= self._next_retry.get(key, 0.0)
        )

    def note_fetch_attempt(self, key: ClientSettingsKey) -> None:
        if key in self._snapshots:
            self._next_retry[key] = time.monotonic() + CLIENT_SETTINGS_UPSTREAM_RETRY_SECONDS

    def note_not_modified(
        self, key: ClientSettingsKey, generation: int, raw_response: bytes | None = None
    ) -> None:
        snapshot = self.snapshot(key, generation)
        if snapshot is not None:
            snapshot.checked_at = time.monotonic()
            if raw_response is not None:
                snapshot.upstream_304_response = raw_response
            self._next_retry.pop(key, None)

    def store(self, key: ClientSettingsKey, snapshot: ClientSettingsSnapshot) -> None:
        if key not in self._snapshots and len(self._snapshots) >= CLIENT_SETTINGS_MAX_SNAPSHOTS:
            oldest_key = min(self._snapshots, key=lambda item: self._snapshots[item].checked_at)
            self._snapshots.pop(oldest_key)
            self._next_retry.pop(oldest_key, None)
        self._snapshots[key] = snapshot
        self._next_retry.pop(key, None)

    def update_render(
        self,
        key: ClientSettingsKey,
        previous: ClientSettingsSnapshot,
        updated: ClientSettingsSnapshot,
    ) -> None:
        """Avoid overwriting a newer upstream response after an asynchronous render."""
        if self._snapshots.get(key) is previous:
            self._snapshots[key] = updated

    def clear(self) -> None:
        self._snapshots.clear()
        self._next_retry.clear()


@dataclass(slots=True)
class ClientSettingsCaches:
    """The ClientSettings caches every session of one proxy shares."""

    local: ClientSettingsLocalCache | None = field(default_factory=ClientSettingsLocalCache)
    """Snapshots served locally between upstream revalidations, or None to always fetch."""

    dictionaries: dict[str, bytes] = field(default_factory=dict[str, bytes])
    """Shared compression dictionaries, by dictionary ID."""

    max_hold_seconds: float = CLIENT_SETTINGS_MAX_HOLD_SECONDS
    """How long a long-poll request may be held before it is answered."""
