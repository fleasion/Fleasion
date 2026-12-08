"""Core asyncio TLS proxy server for Fleasion.

Architecture:
  - Hosts file redirects assetdelivery.roblox.com + Roblox CDN hosts -> 127.0.0.1.
  - We listen on 127.0.0.1:443 as a direct TLS server (NOT a CONNECT proxy).
  - Upstream connections use the REAL CDN IPs (resolved before hosts file is written).
  - SNI callback handles cert selection only; host is read from the HTTP Host: header.

Key design principle - minimal modification:
  CDN responses use zstd/gzip encoding that we should NOT strip unless we are
  actually modifying the body. Stripping content-encoding while leaving the bytes
  compressed causes Roblox to receive compressed bytes it can't interpret.

  For responses we don't modify (most CDN asset bytes): forward raw bytes + raw
  headers completely unchanged. Fast and correct.

  For responses we DO modify (solidmodel injection): decompress, modify, send
  the new bytes without compression (explicit content-length).

  For the batch request body we modify: decompress, modify, send uncompressed.
  Roblox's libcurl handles both compressed and uncompressed request bodies.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import json
import logging
import os
import re
import socket
import ssl
import stat
import struct
import sys
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit
lazy from compression.zstd import ZstdDict, compress as zstd_compress

from fleasion.utils import is_roblox_running, log_buffer, macos_rosemary_gate
from fleasion.utils.json_types import JsonValue
from fleasion.utils.sober_bootstrap_keys import native_keylog_path
lazy from fleasion.cache.tools.solidmodel_converter import obj_to_mesh
lazy from fleasion.utils import anim_converter, certs, linux_clients
lazy from fleasion.utils.zstd import ZSTD_MAGIC, ZstdError, zstd_decompress_frame

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence

    from fleasion.config.types import (
        ReplacementMaps as _ReplacementMaps,
    )
    from fleasion.utils.logging import LogBuffer
    from fleasion.utils.replacement_filters import FilteredRoute

    from .addons.cache_scraper import CacheScraper
    from .addons.custom_fflags import CustomFFlagModifier
    from .addons.texture_stripper import TextureStripper
    from .types import (
        AutoReplaceRule as AutoReplaceRule,
        ModuleInterceptor as _ModuleInterceptor,
        ProxyRequestLogEntry as ProxyRequestLogEntry,
    )

from .addons.profile_picture_spoofer import PFP_MAX_IMAGE_BYTES, is_pfp_route
from .addons.texture_stripper import REMOVED_ASSET_ERROR, is_synthetic_cdn_request
from .asset_batch import (
    decode_v3_request,
    decode_v3_response,
    encode_v3_request,
    encode_v3_response,
)
from .asset_delivery import direct_asset_id, is_asset_batch_path, is_direct_asset_path
from .asset_trace import AssetTrace
from .client_settings_cache import (
    CLIENT_SETTINGS_MAX_SNAPSHOT_BYTES,
    ClientSettingsLocalCache,
    ClientSettingsSnapshot,
    client_settings_cache_key,
    client_settings_validator_matches,
    local_client_settings_reply,
    make_local_client_settings_response,
    may_cache_client_settings_response,
)
from .client_settings_long_poll import (
    CLIENT_SETTINGS_MAX_HOLD_SECONDS,
    ClientSettingsHoldOutcome,
    wait_for_client_settings_change,
)
from .h2_transport import H2FeatureBridge
from .roblox_metadata import strip_roblox_metadata
from .splice import SpliceConnection, read_client_hello, read_record
from .splice_keys import KeyProvider
from .upstream import (
    AutoConnector,
    BaseUpstreamConnector,
    DirectIpConnector,
    HttpConnectConnector,
    HttpProxyConfig,
    Socks5Connector,
    Socks5ProxyConfig,
    UnavailableConnector,
    UpstreamConnectResult,
    UpstreamEndpoint,
    UpstreamMode,
    normalize_endpoints,
    normalize_upstream_mode,
)

logger = logging.getLogger(__name__)

ASSET_DELIVERY_HOST = 'assetdelivery.roblox.com'
GAMEJOIN_HOST = 'gamejoin.roblox.com'
PROFILE_API_HOST = 'apis.roblox.com'
PROFILE_API_PATH_FRAGMENT = '/v1/user/profiles/get-profiles'
THUMBNAILS_API_HOST = 'thumbnails.roblox.com'
THUMBNAILS_API_PATH_FRAGMENTS: tuple[str, ...] = (
    '/v1/batch',
    '/v1/users/avatar-headshot',
    '/v1/users/avatar-bust',
)
# JSON API hosts whose responses are handed to the module interceptors.
MODULE_API_HOSTS: frozenset[str] = frozenset({PROFILE_API_HOST, THUMBNAILS_API_HOST})
CLIENT_SETTINGS_HOSTS: frozenset[str] = frozenset(
    {'clientsettingscdn.roblox.com', 'clientsettings.roblox.com'}
)
CDN_HOSTS: frozenset[str] = frozenset({'fts.rbxcdn.com', 'contentdelivery.roblox.com'})
BASE_INTERCEPT_HOSTS: frozenset[str] = frozenset({ASSET_DELIVERY_HOST, GAMEJOIN_HOST, *CDN_HOSTS})
USERNAME_SPOOFER_INTERCEPT_HOSTS: frozenset[str] = frozenset({PROFILE_API_HOST})
PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS: frozenset[str] = frozenset({THUMBNAILS_API_HOST})
# Every optional, module-driven host (used where WebView-visible trust matters).
MODULE_INTERCEPT_HOSTS: frozenset[str] = (
    USERNAME_SPOOFER_INTERCEPT_HOSTS | PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS
)
CUSTOM_FFLAGS_INTERCEPT_HOSTS: frozenset[str] = CLIENT_SETTINGS_HOSTS
INTERCEPT_HOSTS: frozenset[str] = (
    BASE_INTERCEPT_HOSTS | MODULE_INTERCEPT_HOSTS | CUSTOM_FFLAGS_INTERCEPT_HOSTS
)
ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS = 20.0
UPSTREAM_ENDPOINT_REFRESH_COOLDOWN_SECONDS = 5.0
UPSTREAM_ENDPOINT_REFRESH_RETRY_TIMEOUT = 3.0
# Temporary Windows compatibility cap for the TLS endpoint that Roblox talks
# to locally.  Keep the upstream client context unrestricted; this only
# isolates the local interception handshake while diagnosing Windows/OpenSSL
# middlebox failures.
PROXY_TLS_MAX_VERSION = ssl.TLSVersion.TLSv1_2

_GZIP_MAGIC = b'\x1f\x8b'

# Largest body the proxy will inflate from a zstd payload
_ZSTD_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024

_DCZ_DICTIONARY_PATH_RE = re.compile(r'/([0-9a-f]{64})\.dcz(?:$|[?])', re.IGNORECASE)


type _JsonPathTarget = tuple[list[JsonValue], int] | tuple[dict[str, JsonValue], str]
type _AnimRequiredRig = str | frozenset[str]
type _AnimPendingValue = tuple[str, _AnimRequiredRig]

_PENDING_INTERCEPT_SLOTS = ('entry_id', 'stage', 'data', 'event', 'action')


def _roblox_player_running_for_disconnect() -> bool:
    """Check the real Player process only after a connection-level failure."""
    return is_roblox_running()


async def _was_splice_disconnected_by_player_exit(exc: BaseException) -> bool:
    """Treat TCP resets from a closed Player as ordinary socket teardown.

    A Player exit can reset every open TLS stream together. Checking the process
    after a short grace period distinguishes that from a real proxy failure
    without slowing the active request path or suppressing malformed TLS.
    """
    if not isinstance(exc, ConnectionResetError | BrokenPipeError | ConnectionAbortedError):
        return False
    await asyncio.sleep(0.15)
    try:
        return not await asyncio.to_thread(_roblox_player_running_for_disconnect)
    except OSError, RuntimeError, AttributeError, ImportError:
        # On an unavailable process detector, retain the original diagnosis.
        return False


def _best_effort_log(category: str, message: str) -> None:
    try:
        log_buffer.log(category, message)
    except AttributeError, ImportError, OSError, RuntimeError:
        logger.debug('%s', message)


def _run_isolated(
    action: Callable[[], object],
    on_error: Callable[[Exception], None],
) -> None:
    """Run an extension/callback boundary without letting it break proxy flow."""
    try:
        action()
    except Exception as exc:  # ruff: ignore[blind-except]
        on_error(exc)


_BATCH_PASSTHROUGH_LOG_SECONDS = 60.0
_batch_passthrough_logged_at: dict[str, float] = {}


def _log_batch_passthrough(reason: str) -> None:
    """Report, at most once a minute per reason, a batch the replacer could not read."""
    now = time.monotonic()
    if now - _batch_passthrough_logged_at.get(reason, -_BATCH_PASSTHROUGH_LOG_SECONDS) < (
        _BATCH_PASSTHROUGH_LOG_SECONDS
    ):
        return
    _batch_passthrough_logged_at[reason] = now
    log_buffer.log(
        'Replacer',
        f'Asset batch forwarded without replacements or removals: {reason}',
    )


def _zstd_or[T](operation: Callable[[], T], fallback: T) -> T:
    try:
        return operation()
    except TypeError, ValueError, ZstdError:
        return fallback


def _decompress_zstd(body: bytes, dictionary: bytes | None = None) -> bytes:
    return zstd_decompress_frame(
        body, max_size=_ZSTD_MAX_DECOMPRESSED_BYTES, raw_dictionary=dictionary
    )


def _build_host_ssl_context(
    cert_path: Path,
    key_path: Path,
    maximum_version: ssl.TLSVersion,
) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = maximum_version
    context.set_alpn_protocols(['http/1.1'])
    return context


class _TextureBatchProcessor(Protocol):
    def process_batch_request(
        self,
        body: bytes,
        req_headers: dict[bytes, bytes],
        replacements_tuple: _ReplacementMaps,
        batch_id: str = '',
    ) -> tuple[bytes, bytes]: ...

    def process_batch_response(
        self,
        req_body: bytes,
        resp_body: bytes,
        req_headers: dict[bytes, bytes],
        batch_id: str = '',
    ) -> bytes | None: ...

    def discard_batch(self, batch_id: str) -> None: ...


@dataclass
class RawHeaders:
    first_line: bytes
    headers: dict[bytes, bytes]
    raw_header_block: bytes


@dataclass
class RawBody:
    wire: bytes
    payload: bytes
    was_chunked: bool
    has_trailers: bool = False


def _decompress_body(body: bytes, headers: dict[bytes, bytes]) -> bytes:
    """Decompress gzip or zstd body. Used only when we need to READ content."""
    ce = headers.get(b'content-encoding', b'').lower()
    if not body:
        return body
    if ce == b'gzip' or body[:2] == _GZIP_MAGIC:
        try:
            return gzip.decompress(body)
        except EOFError, OSError, zlib.error:
            return body
    if ce == b'zstd' or body[:4] == ZSTD_MAGIC:
        return _zstd_or(lambda: _decompress_zstd(body), body)
    return body


_PREVIEW_CAPTURE_CAP = 512 * 1024  # per direction, per request-log entry


def _capture_request_preview(header: bytes, body: bytes) -> bytes:
    if len(header) >= _PREVIEW_CAPTURE_CAP:
        return header[:_PREVIEW_CAPTURE_CAP]
    remaining = _PREVIEW_CAPTURE_CAP - len(header)
    if len(body) > remaining:
        return b''.join((header, memoryview(body)[:remaining]))
    return header + body


def _looks_binary(text: str) -> bool:
    if '\x00' in text:
        return True
    sample = text[:2048]
    if not sample:
        return False
    printable = sum(1 for ch in sample if ch in '\t\r\n' or 32 <= ord(ch) < 127 or ord(ch) > 159)
    return (printable / len(sample)) < 0.85


def _pretty_body_text(body: bytes) -> str:
    if not body:
        return ''
    try:
        return json.dumps(json.loads(body), indent=2, ensure_ascii=False)
    except json.JSONDecodeError, UnicodeDecodeError:
        pass
    try:
        text = body.decode('utf-8')
    except UnicodeDecodeError:
        return f'<binary body, {len(body)} bytes>'
    if _looks_binary(text):
        return f'<binary body, {len(body)} bytes>'
    return text


async def _format_raw_http_message(raw: bytes) -> str:
    """Re-parse a captured raw HTTP message (headers + body, as actually sent
    on the wire) into human-readable text: header block as-is, body dechunked/
    decompressed and pretty-printed if it's JSON. Reuses the same header/body
    wire parsers the live proxy path uses, fed from an in-memory buffer instead
    of a live socket, so behavior (chunked framing, etc.) stays consistent.
    """
    if not raw:
        return ''
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    parsed = await _read_headers_raw(reader)
    if parsed is None:
        return raw.decode('utf-8', errors='replace')
    header_text = parsed.raw_header_block.decode('ascii', errors='replace').rstrip('\r\n')
    try:
        body_wire = await _read_body_wire(reader, parsed.headers)
    except ConnectionError, OSError, RuntimeError, ValueError:
        return header_text + '\r\n'
    body = _decompress_body(body_wire.payload, parsed.headers)
    body_text = _pretty_body_text(body)
    if not body_text:
        return header_text + '\r\n'
    return f'{header_text}\r\n\r\n{body_text}'


def rebuild_edited_message(text: str) -> bytes:
    """Convert hand-edited preview text (the same header+pretty-body layout
    ``_format_raw_http_message`` produces) back into self-consistent HTTP wire
    bytes.

    A GUI text box only ever gives us ``\\n`` line endings (Qt normalizes them),
    so headers get rejoined with ``\\r\\n``. The body may have been edited
    without the user touching Content-Length, and the original body may no
    longer be validly compressed/chunked after editing - so this always drops
    Content-Length/Transfer-Encoding/Content-Encoding from what the user typed
    and recomputes a correct Content-Length for the edited (uncompressed)
    body, matching how the rest of this module already sends any modified
    body (see ``_build_modified_response``/``_build_modified_request``).
    """
    header_block, sep, body_text = text.partition('\n\n')
    if not sep:
        header_block, body_text = text, ''
    body = body_text.encode('utf-8', errors='replace')
    raw_lines = header_block.split('\n')
    first_line = raw_lines[0].strip('\r').encode('utf-8', errors='replace') if raw_lines else b''
    out_lines = [first_line]
    for raw_line in raw_lines[1:]:
        line = raw_line.strip('\r')
        if not line or ':' not in line:
            continue
        key, _, value = line.partition(':')
        if key.strip().lower() in {'content-length', 'transfer-encoding', 'content-encoding'}:
            continue
        out_lines.append((key.strip() + ': ' + value.strip()).encode('utf-8', errors='replace'))
    out_lines.append(b'content-length: ' + str(len(body)).encode())
    return b'\r\n'.join(out_lines) + b'\r\n\r\n' + body


async def _reparse_request_bytes(raw: bytes) -> tuple[RawHeaders, RawBody] | None:
    """Turn edited-and-rebuilt request wire bytes back into (RawHeaders, RawBody)
    so every downstream branch in ``_http_session`` - including the
    wire-preserving passthrough ones that read ``req_raw``/``req_body``
    directly - sees the edit, not just the branches that reconstruct from the
    parsed parts.
    """
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    parsed = await _read_headers_raw(reader)
    if parsed is None:
        return None
    try:
        body = await _read_body_wire(reader, parsed.headers)
    except ConnectionError, OSError, RuntimeError, ValueError:
        body = RawBody(wire=b'', payload=b'', was_chunked=False)
    return parsed, body


class PendingIntercept:
    """A request or response held open, awaiting a forward/drop decision from the GUI."""

    __slots__ = _PENDING_INTERCEPT_SLOTS

    def __init__(self, entry_id: int, stage: str, data: bytes) -> None:
        self.entry_id = entry_id
        self.stage = stage
        self.data = bytearray(data)
        self.event = threading.Event()
        self.action: str | None = None


def _dcz_dictionary_sha256(path: str) -> str | None:
    """Return the public Roblox compression-dictionary hash from a ``.dcz`` URL."""
    match = _DCZ_DICTIONARY_PATH_RE.search(str(path or ''))
    return match.group(1).lower() if match else None


def _decompress_dcz(body: bytes, dictionary: bytes) -> bytes | None:
    """Decode Roblox ``dcz`` shared-compression payloads."""
    return _zstd_or(lambda: _decompress_zstd(body, dictionary), None)


def _compress_dcz(body: bytes, dictionary: bytes) -> bytes | None:
    """Encode a modified ClientSettings document using the client's ``dcz`` dictionary."""
    zstd_dict = ZstdDict(dictionary, is_raw=True)
    return _zstd_or(lambda: zstd_compress(body, zstd_dict=zstd_dict), None)


def _build_modified_response(
    status_line: bytes,
    headers: dict[bytes, bytes],
    body: bytes,
    content_encoding: bytes | None = None,
) -> bytes:
    """Build a response with a modified body and an explicit content length.

    Bodies are normally served without a content encoding after modification.
    A ``dcz`` ClientSettings body is the exception: retaining that encoding is
    required because the requester advertised a shared Zstandard dictionary.
    """
    lines = [status_line]
    skip = {
        b'transfer-encoding',
        b'content-length',
        b'content-encoding',
        b'content-md5',
        b'etag',
        b'x-signature-ed25519',
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
    }
    for k, v in headers.items():
        if k not in skip:
            lines.append(k + b': ' + v)
    if content_encoding is not None:
        lines.append(b'content-encoding: ' + content_encoding)
    lines.append(b'content-length: ' + str(len(body)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


def _build_modified_request(req_line: bytes, headers: dict[bytes, bytes], body: bytes) -> bytes:
    """Build an HTTP request with a MODIFIED body (always uncompressed JSON for batch)."""
    lines = [req_line]
    skip = {
        b'transfer-encoding',
        b'content-length',
        b'content-encoding',
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
    }
    for k, v in headers.items():
        if k not in skip:
            lines.append(k + b': ' + v)
    lines.append(b'content-length: ' + str(len(body)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


def _auto_replace_filter_matches(value: str, filter_text: str) -> bool:
    """Host/path filter for an Auto Replace rule. Empty means unrestricted.
    A ``!=needle`` prefix negates: the rule applies when the value does NOT
    contain ``needle`` (case-insensitive substring match either way).
    """
    filter_text = (filter_text or '').strip()
    if not filter_text:
        return True
    negate = filter_text.startswith('!=')
    needle = (filter_text[2:] if negate else filter_text).strip().lower()
    if not needle:
        return True
    contains = needle in (value or '').lower()
    return (not contains) if negate else contains


def _auto_replace_rule_applies(rule: AutoReplaceRule, direction: str, host: str, path: str) -> bool:
    if not rule.get('enabled', True):
        return False
    rule_direction = rule.get('direction') or 'both'
    if rule_direction not in {'both', direction}:
        return False
    if not _auto_replace_filter_matches(host, rule.get('host_filter', '')):
        return False
    if not _auto_replace_filter_matches(path, rule.get('path_filter', '')):
        return False
    return bool(rule.get('match'))


def _json_path_child(container: JsonValue, token: str) -> JsonValue | None:
    if token.startswith('['):
        index = int(token[1:-1])
        if isinstance(container, list) and index < len(container):
            return container[index]
        return None
    if isinstance(container, dict):
        return container.get(token)
    return None


def _json_path_target(container: JsonValue, token: str) -> _JsonPathTarget | None:
    if token.startswith('['):
        index = int(token[1:-1])
        if isinstance(container, list) and index < len(container):
            return container, index
        return None
    if isinstance(container, dict):
        return container, token
    return None


def _resolve_json_path(data: JsonValue, path_expr: str) -> _JsonPathTarget | None:
    """Navigate a dot/bracket path expression to its writable target."""
    tokens = re.findall(r'[^.\[\]]+|\[\d+\]', path_expr)
    if not tokens:
        return None
    container = data
    for token in tokens[:-1]:
        child = _json_path_child(container, token)
        if child is None:
            return None
        container = child
    return _json_path_target(container, tokens[-1])


def _coerce_replacement_value(replacement: str) -> JsonValue:
    """A JSON path replacement is typed as plain text in the GUI - coerce it
    back to a JSON-native type so the rewritten body stays valid JSON with
    the field's original *kind* preserved (e.g. a numeric id stays a number,
    not a quoted string).
    """
    stripped = replacement.strip()
    if re.fullmatch(r'-?\d+', stripped):
        return int(stripped)
    if re.fullmatch(r'-?\d+\.\d+', stripped):
        return float(stripped)
    if stripped.lower() in {'true', 'false'}:
        return stripped.lower() == 'true'
    if stripped.lower() == 'null':
        return None
    return replacement


def _apply_auto_replace_body_rule(
    rule_type: str,
    match: str,
    replacement: str,
    body: bytes,
) -> bytes | None:
    if rule_type == 'regex':
        return re.sub(match, replacement, body.decode('utf-8', errors='replace')).encode('utf-8')
    if rule_type == 'json_path':
        # The JSON decoder creates only JSON-compatible builtins
        data = cast('JsonValue', json.loads(body))
        resolved = _resolve_json_path(data, match)
        if resolved is None:
            return None
        container, key = resolved
        value = _coerce_replacement_value(replacement)
        if isinstance(container, list):
            container[cast('int', key)] = value
        else:
            container[cast('str', key)] = value
        return json.dumps(data).encode('utf-8')
    return body.replace(
        match.encode('utf-8', errors='replace'),
        replacement.encode('utf-8', errors='replace'),
    )


def apply_auto_replace_rules(
    rules: Iterable[AutoReplaceRule], direction: str, host: str, path: str, body: bytes
) -> tuple[bytes, bool]:
    """Run the body-affecting Auto Replace rules (plain text / regex / JSON
    path) against a decompressed request/response body. Rules are applied in
    order; each matching rule (enabled, direction, host/path filters)
    transforms the OUTPUT of the previous one. A rule that raises (bad
    regex, invalid JSON, path that doesn't resolve) is logged and skipped -
    one broken rule never blocks the others or breaks the traffic it's
    applied to. Header/query-param rules are handled separately (see
    apply_auto_replace_header_rules / apply_auto_replace_query_rules) since
    they target headers/the URL, not the body.
    """
    if not rules or not body:
        return body, False

    changed = False
    result = body
    for rule in rules:
        rule_type = rule.get('type') or 'plain'
        if rule_type not in {'plain', 'regex', 'json_path'}:
            continue
        if not _auto_replace_rule_applies(rule, direction, host, path):
            continue
        match = rule.get('match') or ''
        replacement = rule.get('replacement') or ''
        try:
            new_result = _apply_auto_replace_body_rule(rule_type, match, replacement, result)
        except (IndexError, KeyError, TypeError, ValueError, re.error, json.JSONDecodeError) as exc:
            log_buffer.log('AutoReplace', f'Rule {match!r} -> {replacement!r} failed: {exc}')
            continue
        if new_result is not None and new_result != result:
            changed = True
            result = new_result
    return result, changed


def apply_auto_replace_header_rules(
    rules: Iterable[AutoReplaceRule],
    direction: str,
    host: str,
    path: str,
    headers: dict[bytes, bytes],
) -> tuple[dict[bytes, bytes], bool]:
    """Run 'Header' type Auto Replace rules: sets a header's value (matched
    by name, case-insensitive) - adds it if it wasn't already there.
    """
    if not rules:
        return headers, False
    changed = False
    result = dict(headers)
    for rule in rules:
        if (rule.get('type') or 'plain') != 'header':
            continue
        if not _auto_replace_rule_applies(rule, direction, host, path):
            continue
        header_name = (rule.get('match') or '').strip().lower().encode('ascii', errors='replace')
        if not header_name:
            continue
        new_value = (rule.get('replacement') or '').encode('utf-8', errors='replace')
        if result.get(header_name) != new_value:
            result[header_name] = new_value
            changed = True
    return result, changed


def apply_auto_replace_query_rules(
    rules: Iterable[AutoReplaceRule], host: str, path: str
) -> tuple[str, bool]:
    """Run 'Query param' type Auto Replace rules: sets a query string
    parameter's value (matched by name) in a request's path - adds it
    (appended) if it wasn't already there. Only meaningful for requests -
    there's no equivalent concept on a response.
    """
    if not rules:
        return path, False
    changed = False
    result_path = path
    for rule in rules:
        if (rule.get('type') or 'plain') != 'query_param':
            continue
        if not _auto_replace_rule_applies(rule, 'request', host, result_path):
            continue
        param_name = (rule.get('match') or '').strip()
        if not param_name:
            continue
        replacement_value = rule.get('replacement') or ''
        split = urlsplit(result_path)
        pairs = parse_qsl(split.query, keep_blank_values=True)
        found = False
        new_pairs: list[tuple[str, str]] = []
        for k, v in pairs:
            if k == param_name:
                new_pairs.append((k, replacement_value))
                found = True
            else:
                new_pairs.append((k, v))
        if not found:
            new_pairs.append((param_name, replacement_value))
        if new_pairs != pairs:
            result_path = urlunsplit(('', '', split.path, urlencode(new_pairs), split.fragment))
            changed = True
    return result_path, changed


def _format_exc(exc: Exception) -> str:
    text = str(exc)
    return f'{type(exc).__name__}: {text}' if text else type(exc).__name__


@dataclass
class _ExplicitTunnelConnectResult:
    reader: asyncio.StreamReader | None
    writer: asyncio.StreamWriter | None
    endpoint: str | None = None
    error: str | None = None


_EXPLICIT_TUNNEL_CONNECT_TIMEOUT = 10.0
_EXPLICIT_TUNNEL_MAX_CANDIDATES = 3


async def _open_explicit_proxy_tunnel(
    host: str,
    port: int,
    *,
    timeout: float = _EXPLICIT_TUNNEL_CONNECT_TIMEOUT,
) -> _ExplicitTunnelConnectResult:
    """Open a plain-TCP upstream for a CONNECT tunnel.

    The client, not Fleasion, performs the TLS handshake after it receives the
    CONNECT 200 response. Resolve here so transient/broken IPv6 routes do not
    consume the entire connection budget before a usable IPv4 candidate is
    tried.
    """
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    try:
        addr_info = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=timeout
        )
    except (OSError, TimeoutError) as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        return _ExplicitTunnelConnectResult(
            reader=None,
            writer=None,
            error=(
                f'phase=dns host={host} port={port} elapsed_ms={elapsed_ms} '
                f'exception={_format_exc(exc)} repr={exc!r}'
            ),
        )

    candidates: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    for family, socktype, _protocol, _canonname, sockaddr in addr_info:
        if family not in {socket.AF_INET, socket.AF_INET6} or socktype != socket.SOCK_STREAM:
            continue
        address = cast('str', sockaddr[0])
        key = (family, address)
        if key not in seen:
            seen.add(key)
            candidates.append(key)
    candidates.sort(key=lambda candidate: candidate[0] != socket.AF_INET)

    if not candidates:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        return _ExplicitTunnelConnectResult(
            reader=None,
            writer=None,
            error=f'phase=dns host={host} port={port} elapsed_ms={elapsed_ms} no_stream_candidates',
        )

    attempt_candidates = candidates[:_EXPLICIT_TUNNEL_MAX_CANDIDATES]
    if attempt_candidates and not any(
        family == socket.AF_INET6 for family, _address in attempt_candidates
    ):
        ipv6_candidate = next(
            (candidate for candidate in candidates if candidate[0] == socket.AF_INET6),
            None,
        )
        if ipv6_candidate is not None:
            # Preserve the IPv4 preference without allowing a large A-record
            # set to consume every bounded attempt before IPv6 is considered.
            attempt_candidates[-1] = ipv6_candidate

    failures: list[str] = []
    for candidate_index, (family, address) in enumerate(attempt_candidates):
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            failures.append('phase=connect budget_exhausted')
            break
        attempt_started = time.monotonic()
        # Share the remaining total budget between the candidates still to be
        # tried. Most Roblox names expose only one usable address; the old
        # fixed three-second cap discarded seven seconds of the ten-second
        # budget and produced avoidable Error 279/asset failures on lossy Wi-Fi.
        candidates_left = len(attempt_candidates) - candidate_index
        attempt_timeout = remaining / candidates_left
        family_name = 'IPv4' if family == socket.AF_INET else 'IPv6'
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(address, port, family=family), timeout=attempt_timeout
            )
            return _ExplicitTunnelConnectResult(
                reader=reader,
                writer=writer,
                endpoint=f'{family_name} {address}',
            )
        except (OSError, TimeoutError) as exc:
            elapsed_ms = round((time.monotonic() - attempt_started) * 1000)
            failures.append(
                f'phase=connect family={family_name} ip={address} elapsed_ms={elapsed_ms} '
                f'exception={_format_exc(exc)} repr={exc!r}'
            )

    total_elapsed_ms = round((time.monotonic() - started) * 1000)
    return _ExplicitTunnelConnectResult(
        reader=None,
        writer=None,
        error=(
            f'host={host} port={port} total_elapsed_ms={total_elapsed_ms} '
            f'candidates={len(candidates)} attempts=[{"; ".join(failures)}]'
        ),
    )


def _parse_status_code(status_line: bytes) -> int:
    try:
        return int(status_line.split(b' ', 2)[1])
    except IndexError, ValueError:
        return 0


class _ResponseTrackingWriter:
    """Wraps a client-facing StreamWriter to tally status/size/duration onto a
    live request-log entry, without having to touch every response branch in
    ``_http_session`` (there are many, and they all end up calling ``write``).
    """

    def __init__(self, writer: asyncio.StreamWriter, proxy: FleasionProxy) -> None:
        self._writer = writer
        self._proxy = proxy
        self._entry: ProxyRequestLogEntry | None = None
        self._start = 0.0
        self._status_captured = False
        self._hold = False
        self._held_buffer: bytearray | None = None
        self._delivery_ack: Callable[[], None] | None = None
        self._delivery_ack_expected: bytes | None = None

    def begin(self, entry: ProxyRequestLogEntry | None, hold: bool = False) -> None:
        self._entry = entry
        self._start = time.time()
        self._status_captured = False
        if entry is not None:
            entry['response_raw'] = bytearray()
        self._hold = hold
        self._held_buffer = bytearray() if hold else None
        self._delivery_ack = None
        self._delivery_ack_expected = None

    def defer_delivery_acknowledgement(self, callback: Callable[[], None]) -> bool:
        """Defer one acknowledgement until an unedited held response is drained.

        Returns False when the current response is not being held.  If the user
        drops or edits a held response, the acknowledgement is discarded so
        callers can keep any delivery-dependent retry state armed.
        """
        if not self._hold or self._held_buffer is None:
            return False
        self._delivery_ack = callback
        self._delivery_ack_expected = bytes(self._held_buffer)
        return True

    def write(self, data: bytes) -> None:
        entry = self._entry
        if entry is None or not data:
            if not self._hold:
                self._writer.write(data)
            return
        entry['size'] = entry.get('size', 0) + len(data)
        if not self._status_captured:
            status = _parse_status_code(data.split(b'\r\n', 1)[0])
            if status:
                entry['status'] = status
                self._status_captured = True
        entry['ms'] = round((time.time() - self._start) * 1000)
        buf = entry.get('response_raw')
        if buf is None:
            buf = bytearray()
            entry['response_raw'] = buf
        response_buffer = cast('bytearray', buf)
        if len(response_buffer) < _PREVIEW_CAPTURE_CAP:
            response_buffer.extend(data[: _PREVIEW_CAPTURE_CAP - len(response_buffer)])

        if self._hold:
            cast('bytearray', self._held_buffer).extend(data)
        else:
            self._writer.write(data)

    async def flush_pending_response(self) -> None:
        """Release a held response: pause for the GUI's forward/drop decision,
        then send whatever was decided (edited or as-is) - or nothing, on drop.

        Called once per request cycle (top of the next iteration, and once
        more when the connection ends) so it works no matter which of
        ``_http_session``'s many response branches produced the bytes.
        """
        if not self._hold or self._held_buffer is None:
            return
        entry = self._entry
        held = bytes(self._held_buffer)
        delivery_ack = self._delivery_ack
        delivery_ack_expected = self._delivery_ack_expected
        self._hold = False
        self._held_buffer = None
        self._delivery_ack = None
        self._delivery_ack_expected = None

        def _ack_if_unchanged(final_bytes: bytes) -> None:
            if delivery_ack is None or final_bytes != delivery_ack_expected:
                return
            _run_isolated(
                delivery_ack,
                lambda exc: logger.debug(
                    'Deferred response delivery acknowledgement failed: %s', exc
                ),
            )

        if entry is None:
            self._writer.write(held)
            await self._writer.drain()
            _ack_if_unchanged(held)
            return
        pending = self._proxy.create_pending(entry, 'response', held)
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, pending.event.wait)
        self._proxy.resolve_pending(entry, 'response')
        if pending.action == 'drop':
            entry['response_raw'] = bytearray(pending.data)
            entry['dropped_response'] = True
            with contextlib.suppress(Exception):
                self._writer.close()
            return
        final_bytes = bytes(pending.data)
        entry['response_raw'] = bytearray(final_bytes)
        entry['size'] = len(final_bytes)
        status = _parse_status_code(final_bytes.split(b'\r\n', 1)[0])
        if status:
            entry['status'] = status
        self._writer.write(final_bytes)
        await self._writer.drain()
        _ack_if_unchanged(final_bytes)

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        self._writer.close()

    def is_closing(self) -> bool:
        return self._writer.is_closing()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._writer, name)


def _without_conditional_client_settings_headers(headers: dict[bytes, bytes]) -> dict[bytes, bytes]:
    """Make one ClientSettings request fetch a current body instead of HTTP 304."""
    conditional_headers = {b'if-none-match', b'if-modified-since'}
    return {key: value for key, value in headers.items() if key not in conditional_headers}


_BROWSER_BYPASS_CUSTOM_FFLAGS_HEADER = b'x-fleasion-bypass-custom-fflags'


def _without_internal_client_settings_headers(headers: dict[bytes, bytes]) -> dict[bytes, bytes]:
    """Remove Fleasion-only ClientSettings headers before contacting Roblox."""
    return {
        key: value for key, value in headers.items() if key != _BROWSER_BYPASS_CUSTOM_FFLAGS_HEADER
    }


def _body_log_snippet(body: bytes, limit: int = 256) -> str:
    if not body:
        return ''
    text = body[:limit].decode('utf-8', errors='replace')
    text = text.replace('\r', '\\r').replace('\n', '\\n')
    if len(body) > limit:
        text += '…'
    return text


def _is_empty_json_array(body: bytes) -> bool:
    return body.strip() == b'[]'


def _make_proxy_error_response(status_code: int, message: str) -> bytes:
    reason_map = {
        400: 'Bad Request',
        403: 'Forbidden',
        404: 'Not Found',
        502: 'Bad Gateway',
        503: 'Service Unavailable',
        504: 'Gateway Timeout',
    }
    reason = reason_map.get(status_code, 'Proxy Error')
    body = message.encode('utf-8', errors='replace')
    return (
        f'HTTP/1.1 {status_code} {reason}\r\n'
        'Content-Type: text/plain; charset=utf-8\r\n'
        f'Content-Length: {len(body)}\r\n'
        'Connection: close\r\n'
        '\r\n'
    ).encode('ascii') + body


_HTTP_HEADER_IDLE_TIMEOUT = 15.0


async def _read_headers_raw(reader: asyncio.StreamReader) -> RawHeaders | None:
    """Read one complete HTTP header block, preserving the exact wire bytes."""
    raw = bytearray()

    try:  # ruff: ignore[too-many-statements-in-try-clause]
        async with asyncio.timeout(None) as deadline:
            loop = asyncio.get_running_loop()
            while True:
                deadline.reschedule(loop.time() + _HTTP_HEADER_IDLE_TIMEOUT)
                try:
                    line = await reader.readline()
                except (ConnectionError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
                    if raw:
                        msg = 'Incomplete HTTP header block'
                        raise ValueError(msg) from exc
                    return None
                if not line:
                    if raw:
                        msg = 'Incomplete HTTP header block'
                        raise ValueError(msg)
                    return None

                raw += line
                if len(raw) > 1024 * 1024:
                    msg = 'HTTP header block too large'
                    raise ValueError(msg)
                if line in {b'\r\n', b'\n'}:
                    break
    except TimeoutError as exc:
        if raw:
            msg = 'Incomplete HTTP header block'
            raise ValueError(msg) from exc
        return None

    raw_header_block = bytes(raw)
    lines = raw_header_block.splitlines()
    if not lines:
        return None

    first_line = lines[0].rstrip(b'\r\n')
    headers: dict[bytes, bytes] = {}
    for line in lines[1:]:
        stripped = line.rstrip(b'\r\n')
        if not stripped:
            continue
        if stripped.startswith((b' ', b'\t')) or b':' not in stripped:
            msg = 'Malformed HTTP header line'
            raise ValueError(msg)
        k, _, v = stripped.partition(b':')
        name = k.strip().lower()
        if not name or name != k.lower():
            msg = 'Malformed HTTP header name'
            raise ValueError(msg)
        if name in {b'content-length', b'transfer-encoding'} and name in headers:
            msg = f'Duplicate HTTP framing header: {name.decode("ascii")}'
            raise ValueError(msg)
        headers[name] = v.strip()

    if b'content-length' in headers and b'transfer-encoding' in headers:
        msg = 'Conflicting HTTP framing headers'
        raise ValueError(msg)

    return RawHeaders(
        first_line=first_line,
        headers=headers,
        raw_header_block=raw_header_block,
    )


async def _read_headers(  # pyright: ignore[reportUnusedFunction]
    reader: asyncio.StreamReader,
) -> tuple[bytes, dict[bytes, bytes]] | None:
    """Compatibility wrapper returning (first_line, lowercase_headers)."""
    raw = await _read_headers_raw(reader)
    if raw is None:
        return None
    return raw.first_line, raw.headers


_HTTP_BODY_IDLE_TIMEOUT = 30.0
_HTTP_BODY_READ_CHUNK = 64 * 1024


async def _read_http_body_line(reader: asyncio.StreamReader) -> bytes:
    try:
        async with asyncio.timeout(_HTTP_BODY_IDLE_TIMEOUT):
            return await reader.readline()
    except TimeoutError as exc:
        msg = 'HTTP body read stalled'
        raise TimeoutError(msg) from exc


async def _read_http_body_bytes(
    reader: asyncio.StreamReader,
    length: int,
    *,
    context: str,
) -> bytes:
    body = bytearray()
    while len(body) < length:
        try:
            async with asyncio.timeout(_HTTP_BODY_IDLE_TIMEOUT):
                chunk = await reader.read(min(length - len(body), _HTTP_BODY_READ_CHUNK))
        except TimeoutError as exc:
            msg = 'HTTP body read stalled'
            raise TimeoutError(msg) from exc
        if not chunk:
            msg = f'Incomplete HTTP {context}'
            raise ValueError(msg)
        if not body and len(chunk) == length:
            return chunk
        body += chunk
    return bytes(body)


async def _read_http_body_to_eof(reader: asyncio.StreamReader) -> bytes:
    body = bytearray()
    while True:
        try:
            async with asyncio.timeout(_HTTP_BODY_IDLE_TIMEOUT):
                chunk = await reader.read(_HTTP_BODY_READ_CHUNK)
        except TimeoutError as exc:
            msg = 'HTTP body read stalled'
            raise TimeoutError(msg) from exc
        if not chunk:
            return bytes(body)
        body += chunk


async def _read_body_wire(reader: asyncio.StreamReader, headers: dict[bytes, bytes]) -> RawBody:
    """Read a complete HTTP body, preserving wire bytes and dechunked payload."""
    te = headers.get(b'transfer-encoding')
    cl_raw = headers.get(b'content-length')
    if te is not None and cl_raw is not None:
        msg = 'Conflicting HTTP framing headers'
        raise ValueError(msg)

    if te is not None:
        if te.strip().lower() != b'chunked':
            msg = 'Unsupported HTTP transfer-encoding'
            raise ValueError(msg)
        wire = bytearray()
        payload = bytearray()
        has_trailers = False
        while True:
            size_line = await _read_http_body_line(reader)
            if not size_line.endswith(b'\r\n'):
                msg = 'Incomplete HTTP chunk size line'
                raise ValueError(msg)
            wire += size_line
            size_str = size_line[:-2].split(b';', 1)[0]
            if not size_str or re.fullmatch(rb'[0-9a-fA-F]+', size_str) is None:
                msg = 'Invalid HTTP chunk size'
                raise ValueError(msg)
            chunk_size = int(size_str, 16)
            if chunk_size == 0:
                while True:
                    trailer_line = await _read_http_body_line(reader)
                    if not trailer_line.endswith(b'\r\n'):
                        msg = 'Incomplete HTTP chunk trailers'
                        raise ValueError(msg)
                    wire += trailer_line
                    if trailer_line == b'\r\n':
                        break
                    if b':' not in trailer_line or trailer_line.startswith((b' ', b'\t')):
                        msg = 'Malformed HTTP chunk trailer'
                        raise ValueError(msg)
                    has_trailers = True
                break
            chunk = await _read_http_body_bytes(reader, chunk_size, context='chunk body')
            crlf = await _read_http_body_bytes(reader, 2, context='chunk body')
            if crlf != b'\r\n':
                msg = 'Invalid HTTP chunk terminator'
                raise ValueError(msg)
            wire.extend(chunk)
            wire.extend(crlf)
            payload += chunk
        return RawBody(
            wire=bytes(wire),
            payload=bytes(payload),
            was_chunked=True,
            has_trailers=has_trailers,
        )

    if cl_raw is not None:
        if re.fullmatch(rb'[0-9]+', cl_raw) is None:
            msg = 'Invalid HTTP content-length'
            raise ValueError(msg)
        length = int(cl_raw)
        if length == 0:
            return RawBody(wire=b'', payload=b'', was_chunked=False)
        body = await _read_http_body_bytes(reader, length, context='content-length body')
        return RawBody(wire=body, payload=body, was_chunked=False)

    return RawBody(wire=b'', payload=b'', was_chunked=False)


async def _relay_unmodified_response_body(
    reader: asyncio.StreamReader,
    writer: _ResponseTrackingWriter,
    headers: dict[bytes, bytes],
    header_block: bytes,
    *,
    response_has_body: bool,
) -> int:
    """Stream an unchanged HTTP response with bounded buffering and backpressure.

    Preserve the upstream framing (including chunk extensions and trailers),
    rather than waiting for the entire CDN asset before sending its first byte.
    """
    if not response_has_body:
        writer.write(header_block)
        await writer.drain()
        return 0

    transfer_encoding = headers.get(b'transfer-encoding')
    content_length = headers.get(b'content-length')
    if transfer_encoding is not None and content_length is not None:
        msg = 'Conflicting HTTP framing headers'
        raise ValueError(msg)
    if transfer_encoding is not None and transfer_encoding.strip().lower() != b'chunked':
        msg = 'Unsupported HTTP transfer-encoding'
        raise ValueError(msg)
    if content_length is not None and re.fullmatch(rb'[0-9]+', content_length) is None:
        msg = 'Invalid HTTP content-length'
        raise ValueError(msg)

    writer.write(header_block)
    await writer.drain()

    async def forward_bytes(length: int | None, *, context: str) -> int:
        total = 0
        while length is None or total < length:
            read_size = (
                _HTTP_BODY_READ_CHUNK
                if length is None
                else min(_HTTP_BODY_READ_CHUNK, length - total)
            )
            try:
                async with asyncio.timeout(_HTTP_BODY_IDLE_TIMEOUT):
                    chunk = await reader.read(read_size)
            except TimeoutError as exc:
                msg = 'HTTP body read stalled'
                raise TimeoutError(msg) from exc
            if not chunk:
                if length is not None:
                    msg = f'Incomplete HTTP {context}'
                    raise ValueError(msg)
                break
            writer.write(chunk)
            await writer.drain()
            total += len(chunk)
        return total

    if transfer_encoding is None:
        if content_length is not None:
            return await forward_bytes(int(content_length), context='content-length body')
        return await forward_bytes(None, context='close-delimited body')

    total = 0
    while True:
        size_line = await _read_http_body_line(reader)
        if not size_line.endswith(b'\r\n'):
            msg = 'Incomplete HTTP chunk size line'
            raise ValueError(msg)
        size_str = size_line[:-2].split(b';', 1)[0]
        if not size_str or re.fullmatch(rb'[0-9a-fA-F]+', size_str) is None:
            msg = 'Invalid HTTP chunk size'
            raise ValueError(msg)
        chunk_size = int(size_str, 16)
        writer.write(size_line)
        if chunk_size == 0:
            while True:
                trailer_line = await _read_http_body_line(reader)
                if not trailer_line.endswith(b'\r\n'):
                    msg = 'Incomplete HTTP chunk trailers'
                    raise ValueError(msg)
                if trailer_line != b'\r\n' and (
                    b':' not in trailer_line or trailer_line.startswith((b' ', b'\t'))
                ):
                    msg = 'Malformed HTTP chunk trailer'
                    raise ValueError(msg)
                writer.write(trailer_line)
                if trailer_line == b'\r\n':
                    await writer.drain()
                    return total
        total += await forward_bytes(chunk_size, context='chunk body')
        terminator = await _read_http_body_bytes(reader, 2, context='chunk body')
        if terminator != b'\r\n':
            msg = 'Invalid HTTP chunk terminator'
            raise ValueError(msg)
        writer.write(terminator)
        await writer.drain()


async def _read_body_raw(  # pyright: ignore[reportUnusedFunction]
    reader: asyncio.StreamReader, headers: dict[bytes, bytes]
) -> bytes:
    """Compatibility wrapper returning the dechunked, still-compressed payload."""
    return (await _read_body_wire(reader, headers)).payload


def _reassemble_raw_response(
    status_line: bytes,
    headers: dict[bytes, bytes],
    body_raw: bytes,
    *,
    bodyless: bool = False,
) -> bytes:
    """Reconstruct an HTTP response forwarding the ORIGINAL body bytes.
    Strips only hop-by-hop headers but preserves content-encoding and content-length.
    """
    lines = [status_line]
    hop_by_hop = {
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
        b'transfer-encoding',
    }  # we already dechunked, switch to content-length
    for k, v in headers.items():
        if k not in hop_by_hop:
            lines.append(k + b': ' + v)
    # Replace/add content-length (body_raw is already dechunked)
    if not bodyless and b'content-length' not in headers:
        lines.append(b'content-length: ' + str(len(body_raw)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body_raw


def _reassemble_raw_request(req_line: bytes, headers: dict[bytes, bytes], body_raw: bytes) -> bytes:
    """Reconstruct an HTTP request after reading/dechunking its body.

    For bodyless requests, do not inject Content-Length: 0 unless the client
    originally sent a body framing header. Roblox/libcurl is usually fine either
    way, but preserving request shape reduces edge-case behavior.
    """
    lines = [req_line]

    hop_by_hop = {
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
        b'transfer-encoding',
    }

    had_body_framing = b'content-length' in headers or b'transfer-encoding' in headers

    for k, v in headers.items():
        if k in hop_by_hop:
            continue
        if k == b'content-length':
            continue
        lines.append(k + b': ' + v)

    if body_raw or had_body_framing:
        lines.append(b'content-length: ' + str(len(body_raw)).encode())

    return b'\r\n'.join(lines) + b'\r\n\r\n' + body_raw


def _keep_alive(first_line: bytes, headers: dict[bytes, bytes]) -> bool:
    conn = headers.get(b'connection', b'').lower()
    if b'close' in conn:
        return False
    return not (b'http/1.0' in first_line.lower() and b'keep-alive' not in conn)


def _read_local_bytes(local_path: str) -> bytes:
    """Read the actual (possibly converted) bytes for caching purposes."""
    path = Path(local_path)
    if path.suffix.lower() == '.obj':
        with contextlib.suppress(Exception):
            path = obj_to_mesh.get_or_create_mesh_from_obj(path)
    return strip_roblox_metadata(path, path.read_bytes()) if path.exists() else b''


def _local_range_bounds(match: re.Match[bytes], total: int) -> tuple[int, int] | None:
    start_text, end_text = match.groups()
    start = int(start_text) if start_text else 0
    end = int(end_text) if end_text else total - 1
    if not start_text:
        suffix = int(end_text)
        start = max(0, total - suffix) if suffix else total
        end = total - 1
    if total == 0 or start >= total or end < start:
        return None
    return start, min(end, total - 1)


def _local_range_unsatisfiable(total: int) -> bytes:
    return (
        'HTTP/1.1 416 Range Not Satisfiable\r\n'
        f'Content-Range: bytes */{total}\r\n'
        'Content-Length: 0\r\nAccept-Ranges: bytes\r\n'
        'Connection: keep-alive\r\n\r\n'
    ).encode('ascii')


_LOCAL_FILE_FAST_MIN_SIZE = 256 * 1024


def _same_local_file_version(before: os.stat_result, after: os.stat_result) -> bool:
    return before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns


def _serve_local_file_range(
    path: Path, range_header: bytes, content_type: str, max_bytes: int | None = None
) -> bytes | None:
    match = re.fullmatch(rb'bytes=(\d*)-(\d*)', range_header.strip(), flags=re.IGNORECASE)
    if match is None or not (match[1] or match[2]):
        return None
    with path.open('rb') as source:
        info = os.fstat(source.fileno())
        # Small virtual files can report a regular-file mode with a fabricated size
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size < _LOCAL_FILE_FAST_MIN_SIZE
            or (max_bytes is not None and info.st_size > max_bytes)
        ):
            return None
        total = info.st_size
        bounds = _local_range_bounds(match, total)
        if bounds is None:
            return (
                _local_range_unsatisfiable(total)
                if _same_local_file_version(info, os.fstat(source.fileno()))
                else None
            )
        start, end = bounds
        try:
            source.seek(start)
        except OSError:
            return None
        content = source.read(end - start + 1)
        if len(content) != end - start + 1 or not _same_local_file_version(
            info, os.fstat(source.fileno())
        ):
            return None
    return (
        f'HTTP/1.1 206 Partial Content\r\nContent-Type: {content_type}\r\n'
        f'Content-Range: bytes {start}-{end}/{total}\r\nAccept-Ranges: bytes\r\n'
        f'Content-Length: {len(content)}\r\nConnection: keep-alive\r\n\r\n'
    ).encode('ascii') + content


def _serve_local_file(  # ruff: ignore[too-many-return-statements]
    local_path: str,
    range_header: bytes | None = None,
    if_range: bytes | None = None,
    head_only: bool = False,
    max_bytes: int | None = None,
) -> bytes:
    path = Path(local_path)
    if path.suffix.lower() == '.obj':
        try:
            path = obj_to_mesh.get_or_create_mesh_from_obj(path)
        except (
            AttributeError,
            ImportError,
            IndexError,
            OSError,
            OverflowError,
            ValueError,
            struct.error,
        ) as exc:
            logger.debug('OBJ->mesh conversion failed: %s', exc)
    try:
        path_info = path.stat()
    except OSError, ValueError:
        return b'HTTP/1.1 404 Not Found\r\ncontent-length: 0\r\nconnection: keep-alive\r\n\r\n'
    if max_bytes is not None and (
        not stat.S_ISREG(path_info.st_mode) or path_info.st_size > max_bytes
    ):
        return _make_local_response(413)
    ext = path.suffix.lower()
    ct_map = {
        '.png': 'image/png',
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.gif': 'image/gif',
        '.webp': 'image/webp',
        '.ogg': 'audio/ogg',
        '.mp3': 'audio/mpeg',
        '.wav': 'audio/wav',
        '.rbxm': 'application/octet-stream',
        '.rbxmx': 'application/xml',
        '.mesh': 'application/octet-stream',
    }
    ct = ct_map.get(ext, 'application/octet-stream')
    large_regular_file = (
        stat.S_ISREG(path_info.st_mode) and path_info.st_size >= _LOCAL_FILE_FAST_MIN_SIZE
    )
    if head_only and range_header is None and ext not in {'', '.bin'} and large_regular_file:
        with path.open('rb') as source:
            info = os.fstat(source.fileno())
            if (
                stat.S_ISREG(info.st_mode)
                and (max_bytes is None or info.st_size <= max_bytes)
                and info.st_size >= _LOCAL_FILE_FAST_MIN_SIZE
                and _same_local_file_version(info, os.fstat(source.fileno()))
            ):
                return (
                    f'HTTP/1.1 200 OK\r\nContent-Type: {ct}\r\n'
                    f'Accept-Ranges: bytes\r\nContent-Length: {info.st_size}\r\n'
                    'Connection: keep-alive\r\n\r\n'
                ).encode('ascii')
    if (
        ext not in {'', '.bin'}
        and large_regular_file
        and range_header is not None
        and if_range is None
        and len(range_header) <= 128
    ):
        partial = _serve_local_file_range(path, range_header, ct, max_bytes)
        if partial is not None:
            return partial.partition(b'\r\n\r\n')[0] + b'\r\n\r\n' if head_only else partial
    if max_bytes is None:
        content = path.read_bytes()
    else:
        with path.open('rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                return _make_local_response(413)
            content = source.read(max_bytes + 1)
        if len(content) > max_bytes:
            return _make_local_response(413)
    content = strip_roblox_metadata(path, content)
    status = '200 OK'
    content_range = ''
    if range_header is not None and if_range is None and len(range_header) <= 128:
        # A single range is supported; ignore malformed and multipart ranges
        match = re.fullmatch(rb'bytes=(\d*)-(\d*)', range_header.strip(), flags=re.IGNORECASE)
        if match is not None and (match[1] or match[2]):
            total = len(content)
            bounds = _local_range_bounds(match, total)
            if bounds is None:
                return _local_range_unsatisfiable(total)
            start, end = bounds
            content_range = f'Content-Range: bytes {start}-{end}/{total}\r\n'
            content = content[start : end + 1]
            status = '206 Partial Content'
    header = (
        f'HTTP/1.1 {status}\r\nContent-Type: {ct}\r\n'
        f'{content_range}Accept-Ranges: bytes\r\n'
        f'Content-Length: {len(content)}\r\nConnection: keep-alive\r\n\r\n'
    ).encode('ascii')
    return header if head_only else header + content


def _make_redirect(target_url: str) -> bytes:
    return (
        b'HTTP/1.1 302 Found\r\nLocation: '
        + target_url.encode()
        + b'\r\nContent-Length: 0\r\nConnection: keep-alive\r\n\r\n'
    )


def _make_local_response(status_code: int = 204, body: bytes = b'') -> bytes:
    reason_map = {
        200: 'OK',
        204: 'No Content',
        400: 'Bad Request',
        403: 'Forbidden',
        404: 'Not Found',
        405: 'Method Not Allowed',
        410: 'Gone',
        413: 'Content Too Large',
        500: 'Internal Server Error',
    }
    reason = reason_map.get(status_code, 'OK')
    base = f'HTTP/1.1 {status_code} {reason}\r\n'.encode('ascii')
    if body:
        return (
            base
            + b'Content-Type: application/json\r\n'
            + f'Content-Length: {len(body)}\r\n'.encode('ascii')
            + b'Connection: keep-alive\r\n\r\n'
            + body
        )
    return base + b'Content-Length: 0\r\nConnection: keep-alive\r\n\r\n'


# ProxyFlow: lightweight mock flow object passed to module interceptors


class _FlowHeaders:
    """Minimal case-insensitive header accessor for module interceptors."""

    def __init__(self, headers: dict[bytes, bytes]) -> None:
        self._h: dict[bytes, bytes] = {k.lower(): v for k, v in headers.items()}

    def get(self, key: str, default: str = '') -> str:
        v = self._h.get(key.lower().encode('ascii', errors='replace'))
        if v is None:
            return default
        return v.decode('ascii', errors='replace')

    def __setitem__(self, key: str, value: str | bytes) -> None:
        self._h[key.lower().encode('ascii', errors='replace')] = (
            value.encode('ascii', errors='replace') if isinstance(value, str) else value
        )

    def __getitem__(self, key: str) -> str:
        v = self._h[key.lower().encode('ascii', errors='replace')]
        return v.decode('ascii', errors='replace')

    def to_bytes_dict(self) -> dict[bytes, bytes]:
        return dict(self._h)


class _FlowRequest:
    def __init__(
        self, first_line: bytes, headers: dict[bytes, bytes], body: bytes, host: str
    ) -> None:
        parts = first_line.split(b' ', 2)
        self._method: bytes = parts[0] if parts else b'POST'
        self._original_path: str = (
            parts[1].decode('ascii', errors='replace') if len(parts) > 1 else '/'
        )
        self._path: str = self._original_path
        self._host: str = host
        self._body: bytes = body
        self.headers: _FlowHeaders = _FlowHeaders(headers)

    @property
    def content(self) -> bytes:
        return self._body

    @property
    def raw_content(self) -> bytes:
        return self._body

    @raw_content.setter
    def raw_content(self, value: bytes) -> None:
        self._body = value

    @property
    def pretty_url(self) -> str:
        return f'https://{self._host}{self._path}'

    @property
    def url(self) -> str:
        return f'https://{self._host}{self._path}'

    @url.setter
    def url(self, value: str) -> None:
        self._path = urlparse(value).path

    def get_modified_first_line(self, original: bytes) -> bytes:
        if self._path == self._original_path:
            return original
        parts = original.split(b' ', 2)
        if len(parts) >= 3:
            return parts[0] + b' ' + self._path.encode('ascii') + b' ' + parts[2]
        return original


class _FlowResponse:
    def __init__(self, status_line: bytes, body: bytes) -> None:
        parts = status_line.split(b' ', 2)
        try:
            self.status_code: int = int(parts[1])
        except IndexError, ValueError:
            self.status_code = 200
        self.content: bytes = body

    def json(self) -> JsonValue:
        return cast('JsonValue', json.loads(self.content))


class ProxyFlow:
    """Minimal flow object passed to module interceptors (request + response hooks)."""

    def __init__(
        self, req_first: bytes, req_headers: dict[bytes, bytes], body: bytes, host: str
    ) -> None:
        self.request: _FlowRequest = _FlowRequest(req_first, req_headers, body, host)
        self.response: _FlowResponse | None = None
        self.drop_request: bool = False
        self.drop_status_code: int = 204
        self.drop_body: bytes = b''


def _flow_response_after_callbacks(flow: ProxyFlow) -> _FlowResponse | None:
    return flow.response


async def _exchange_replay_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    request: bytes,
) -> tuple[RawHeaders, RawBody] | None:
    writer.write(request)
    await writer.drain()
    headers = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
    if headers is None:
        return None
    body = await _read_body_wire(reader, headers.headers)
    return headers, body


async def _copy_tunnel_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    log_entry: ProxyRequestLogEntry | None,
    started: float,
) -> None:
    while True:
        data = await reader.read(64 * 1024)
        if not data:
            return
        writer.write(data)
        await writer.drain()
        if log_entry is not None:
            log_entry['size'] = log_entry.get('size', 0) + len(data)
            log_entry['ms'] = round((time.time() - started) * 1000)


async def _relay_upgraded_streams(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream_writer: asyncio.StreamWriter,
) -> None:
    """Relay opaque bytes after an HTTP/1 protocol upgrade."""
    tasks = (
        asyncio.create_task(_copy_tunnel_stream(client_reader, upstream_writer, None, 0.0)),
        asyncio.create_task(_copy_tunnel_stream(upstream_reader, client_writer, None, 0.0)),
    )
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            try:
                task.result()
            except ConnectionError, OSError:
                pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _read_client_settings_dictionary_response(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    dictionary_sha256: str,
    log_buffer: LogBuffer,
) -> bytes | None:
    request = (
        f'GET /v2/compression-dictionaries/{dictionary_sha256} HTTP/1.1\r\n'
        'Host: clientsettings.roblox.com\r\n'
        'Accept: application/octet-stream\r\n'
        'Accept-Encoding: identity\r\n'
        'User-Agent: Fleasion/1.0\r\n'
        'Connection: close\r\n\r\n'
    ).encode('ascii')
    writer.write(request)
    await writer.drain()
    response = await _read_headers_raw(reader)
    if response is None:
        log_buffer.log('CustomFFlags', 'Roblox compression dictionary returned no response')
        return None
    status_code = _parse_status_code(response.first_line)
    if not 200 <= status_code < 300:
        log_buffer.log(
            'CustomFFlags',
            f'Roblox compression dictionary returned HTTP {status_code}',
        )
        return None
    dictionary = _decompress_body(
        (await _read_body_wire(reader, response.headers)).payload,
        response.headers,
    )
    if hashlib.sha256(dictionary).hexdigest() != dictionary_sha256:
        log_buffer.log(
            'CustomFFlags',
            'Roblox compression dictionary integrity check failed; preserving original response',
        )
        return None
    return dictionary


def _call_module_interceptor(
    interceptor: _ModuleInterceptor,
    flow: ProxyFlow,
    *,
    response: bool,
) -> None:
    stage = 'response' if response else 'request'
    callback = interceptor.response if response else interceptor.request
    _run_isolated(
        lambda: callback(flow),
        lambda exc: logger.debug('Module interceptor %s error: %s', stage, exc),
    )


def _is_module_api_request(host: str, path: str) -> bool:
    """Whether *host*/*path* is an API call that module interceptors may rewrite."""
    if host == PROFILE_API_HOST:
        return PROFILE_API_PATH_FRAGMENT in path
    if host == THUMBNAILS_API_HOST:
        route = path.split('?', 1)[0]
        return any(route.startswith(fragment) for fragment in THUMBNAILS_API_PATH_FRAGMENTS)
    return False


class FleasionProxy:
    """Direct TLS-terminating asyncio proxy for Roblox asset hosts."""

    def __init__(  # ruff: ignore[too-many-positional-arguments]
        self,
        texture_stripper: TextureStripper,
        cache_scraper: CacheScraper,
        host_certs: dict[str, tuple[Path, Path]],
        upstream_endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]] | None = None,
        default_cert: tuple[Path, Path] | None = None,
        port: int = 443,
        max_workers: int = 8,
        upstream_ips: dict[str, list[str]] | None = None,
        upstream_mode: str | UpstreamMode = UpstreamMode.AUTO,
        system_http_proxy: HttpProxyConfig | None = None,
        manual_http_proxy: HttpProxyConfig | None = None,
        manual_socks5_proxy: Socks5ProxyConfig | None = None,
        wire_preserving_passthrough: bool = False,
        explicit_proxy: bool = False,
        intercept_hosts: Iterable[str] | None = None,
        vpn_compat_max_assetdelivery_connections: int = 16,
        vpn_compat_max_cdn_connections: int = 32,
        custom_fflag_modifier: CustomFFlagModifier | None = None,
        on_upstream_connect_failure: Callable[[str, str], None] | None = None,
        upstream_endpoint_refresher: Callable[[str], Sequence[UpstreamEndpoint | str]]
        | None = None,
        ca_cert_path: Path | None = None,
        ca_key_path: Path | None = None,
        cert_cache_dir: Path | None = None,
        intercept_all_hosts: bool = False,
        intercept_excluded_hosts: Iterable[str] | None = None,
        auto_replace_rules: Iterable[AutoReplaceRule] | None = None,
        tls_splice: bool = False,
        splice_client_key: str | None = None,
    ) -> None:
        self.texture_stripper = texture_stripper
        self.cache_scraper = cache_scraper
        self.custom_fflag_modifier = custom_fflag_modifier
        self.port = port
        self._module_interceptors: list[_ModuleInterceptor] = []
        if upstream_endpoints is None:
            upstream_endpoints = cast(
                'dict[str, Sequence[UpstreamEndpoint | str]]', upstream_ips or {}
            )
        self._upstream_endpoints = normalize_endpoints(upstream_endpoints)
        self._server: asyncio.Server | None = None
        self._servers: list[asyncio.Server] = []
        self._listening_loopbacks: set[str] = set()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix='fleasion-cpu'
        )
        self._sni_diagnostics_seen: set[str] = set()
        self._fallback_diagnostics_seen: set[tuple[str, str]] = set()
        self._client_settings_dictionary_cache: dict[str, bytes] = {}
        self._client_settings_local_cache = ClientSettingsLocalCache()
        self._client_settings_max_hold_seconds = CLIENT_SETTINGS_MAX_HOLD_SECONDS
        self._batch_routes_event = asyncio.Event()
        self._wire_preserving_passthrough = bool(wire_preserving_passthrough)
        self._explicit_proxy = bool(explicit_proxy)
        self._tls_splice = bool(tls_splice)
        self._splice_keys: KeyProvider | None = None
        self._splice_tasks: set[asyncio.Task[object]] = set()
        self._splice_decrypted_hosts: set[str] = set()
        self._splice_client_key = splice_client_key
        self._verified_sober_session_identity: tuple[str, str] | None = None
        if self._tls_splice:
            self._splice_keys = self._new_splice_key_provider(splice_client_key)
        self._intercept_hosts: frozenset[str] = (
            frozenset(intercept_hosts) if intercept_hosts is not None else INTERCEPT_HOSTS
        )
        self._intercept_all_hosts = bool(intercept_all_hosts)
        self._intercept_excluded_hosts = frozenset(
            str(host).strip().lower().rstrip('.')
            for host in (intercept_excluded_hosts or ())
            if str(host).strip()
        )
        self._auto_replace_rules: list[AutoReplaceRule] = (
            list(auto_replace_rules) if auto_replace_rules else []
        )
        self._ca_cert_path = ca_cert_path
        self._ca_key_path = ca_key_path
        self._cert_cache_dir = cert_cache_dir
        self._asset_trace = AssetTrace()
        self._request_log_lock = threading.Lock()
        self._request_log: list[ProxyRequestLogEntry] = []
        self._request_log_max = 4000
        self._next_entry_id = 0
        self._intercept_match_text = ''
        self._pending_lock = threading.Lock()
        self._pending: dict[tuple[int, str], PendingIntercept] = {}
        self._last_gamejoin_time: float = 0.0
        self._last_asset_traffic_time: float = 0.0
        self._asset_diag_generation: int = 0
        self._asset_diag_tasks: set[asyncio.Task[None]] = set()
        self._on_upstream_connect_failure = on_upstream_connect_failure
        self._upstream_connect_failure_notified = False
        self._upstream_endpoint_refresher = upstream_endpoint_refresher
        self._last_upstream_endpoint_refresh: dict[str, float] = {}

        asset_limit = max(1, int(vpn_compat_max_assetdelivery_connections or 16))
        cdn_limit = max(1, int(vpn_compat_max_cdn_connections or 32))
        self._upstream_host_limits = {
            ASSET_DELIVERY_HOST: asyncio.Semaphore(asset_limit),
            PROFILE_API_HOST: asyncio.Semaphore(asset_limit),
            THUMBNAILS_API_HOST: asyncio.Semaphore(asset_limit),
            'clientsettingscdn.roblox.com': asyncio.Semaphore(asset_limit),
            'clientsettings.roblox.com': asyncio.Semaphore(asset_limit),
            'contentdelivery.roblox.com': asyncio.Semaphore(asset_limit),
            'fts.rbxcdn.com': asyncio.Semaphore(cdn_limit),
        }

        self._direct_connector = DirectIpConnector()
        self._system_http_connector: BaseUpstreamConnector | None = (
            HttpConnectConnector(system_http_proxy, method='system_http_connect')
            if system_http_proxy is not None
            else None
        )
        self._manual_http_connector: BaseUpstreamConnector | None = (
            HttpConnectConnector(manual_http_proxy) if manual_http_proxy is not None else None
        )
        self._manual_socks5_connector: BaseUpstreamConnector | None = (
            Socks5Connector(manual_socks5_proxy) if manual_socks5_proxy is not None else None
        )
        self._upstream_mode = normalize_upstream_mode(upstream_mode)
        self._connector = self._build_connector()

        self._local_tls_max_version = PROXY_TLS_MAX_VERSION
        self._host_ssl_ctxs: dict[str, ssl.SSLContext] = {}
        for host, (cert_path, key_path) in host_certs.items():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert_path), str(key_path))
            ctx.verify_mode = ssl.CERT_NONE
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.maximum_version = self._local_tls_max_version
            ctx.set_alpn_protocols(['http/1.1'])
            self._host_ssl_ctxs[host] = ctx

        # Upstream: verify Roblox certificates while forcing HTTP/1.1 (we don't implement h2).
        self._upstream_ssl_ctx = ssl.create_default_context()
        self._upstream_ssl_ctx.set_alpn_protocols(['http/1.1'])

        if default_cert is None and not self._tls_splice:
            msg = 'default_cert is required'
            raise ValueError(msg)
        if default_cert is not None:
            default_cert_path, default_key_path = default_cert
            self._server_ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._server_ssl_ctx.load_cert_chain(str(default_cert_path), str(default_key_path))
            self._server_ssl_ctx.verify_mode = ssl.CERT_NONE
            self._server_ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self._server_ssl_ctx.maximum_version = self._local_tls_max_version
            self._server_ssl_ctx.set_alpn_protocols(['http/1.1'])
            self._server_ssl_ctx.set_servername_callback(self._sni_callback)
        else:
            self._server_ssl_ctx = None  # type: ignore[assignment]

    def set_local_tls_max_version(self, version: ssl.TLSVersion) -> None:
        """Update the TLS ceiling used by local client-facing contexts.

        Fleasion normally caps local interception at TLS 1.2 for Windows
        compatibility.  Startup diagnostics may relax that ceiling when a
        machine cannot complete the capped loopback handshake.
        """
        self._local_tls_max_version = version
        if self._server_ssl_ctx is not None:
            self._server_ssl_ctx.maximum_version = version
        for ctx in self._host_ssl_ctxs.values():
            ctx.maximum_version = version

    def _log_sni_once(self, key: str, message: str) -> None:
        if key in self._sni_diagnostics_seen:
            return
        self._sni_diagnostics_seen.add(key)
        _best_effort_log('TLS', message)

    def _notify_upstream_connect_failure_once(self, host: str, error: str) -> None:
        if self._upstream_connect_failure_notified or self._on_upstream_connect_failure is None:
            return
        self._upstream_connect_failure_notified = True
        callback = self._on_upstream_connect_failure
        _run_isolated(
            lambda: callback(host, error),
            lambda exc: _best_effort_log(
                'Proxy', f'Failed to report upstream connection failure: {exc}'
            ),
        )

    def _sni_callback(
        self,
        ssl_obj: ssl.SSLSocket | ssl.SSLObject,
        server_name: str | None,
        _initial_ctx: ssl.SSLSocket,
    ) -> None:
        name = (server_name or '').lower()
        if name in self._intercept_excluded_hosts:
            self._log_sni_once(
                f'excluded:{name}',
                f'SNI {name} is excluded from interception; using tunnel passthrough',
            )
            return
        if name in self._host_ssl_ctxs:
            self._log_sni_once(
                f'known:{name}',
                f'SNI matched {name}; using default multi-host certificate',
            )
            return
        if name and self._intercept_all_hosts:
            ctx = self._get_or_generate_host_ctx(name)
            if ctx is not None:
                ssl_obj.context = ctx
                self._log_sni_once(
                    f'generated:{name}', f'Generated an on-the-fly certificate for {name}'
                )
                return
        if name:
            self._log_sni_once(
                f'unknown:{name}',
                f'SNI {name} is not intercepted; using default multi-host certificate',
            )
        else:
            self._log_sni_once(
                'missing',
                'Client connected without SNI; using default multi-host certificate',
            )
        return

    def _get_or_generate_host_ctx(self, host: str) -> ssl.SSLContext | None:
        """Generate (and cache) a leaf cert signed by our own CA for a host we
        weren't pre-provisioned for, so intercept-all mode can TLS-terminate
        literally anything Roblox connects to, not just the fixed feature set.
        """
        if self._ca_cert_path is None or self._ca_key_path is None or self._cert_cache_dir is None:
            return None
        try:
            cert_path, key_path = certs.generate_host_cert(
                host, self._ca_cert_path, self._ca_key_path, self._cert_cache_dir
            )
            ctx = _build_host_ssl_context(cert_path, key_path, self._local_tls_max_version)
        except Exception as exc:  # ruff: ignore[blind-except]
            _best_effort_log('TLS', f'Could not generate a certificate for {host}: {exc}')
            return None
        self._host_ssl_ctxs[host] = ctx
        return ctx

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client,
            host='127.0.0.1',
            port=self.port,
            ssl=None if self._explicit_proxy or self._tls_splice else self._server_ssl_ctx,
            backlog=256,
            reuse_address=True,
        )
        # Port 0 is used by the Windows Env Proxy fallback. Capture the
        # kernel-assigned port before opening the IPv6 companion listener.
        self.port = int(self._server.sockets[0].getsockname()[1])
        self._servers = [self._server]
        self._listening_loopbacks = {'127.0.0.1'}
        mode = (
            'HTTP CONNECT'
            if self._explicit_proxy
            else ('TLS splice' if self._tls_splice else 'TLS')
        )
        logger.info('Fleasion proxy listening on 127.0.0.1:%d (%s)', self.port, mode)

        try:
            ipv6_server = await asyncio.start_server(
                self._handle_client,
                host='::1',
                port=self.port,
                ssl=None if self._explicit_proxy or self._tls_splice else self._server_ssl_ctx,
                backlog=256,
                reuse_address=True,
            )
            self._servers.append(ipv6_server)
            self._listening_loopbacks.add('::1')
            logger.info('Fleasion proxy listening on [::1]:%d (%s)', self.port, mode)
        except OSError as exc:
            _best_effort_log(
                'Proxy',
                f'IPv6 loopback listener unavailable on [::1]:{self.port}: {exc}',
            )

    async def serve_forever(self) -> None:
        if not self._servers:
            return
        await asyncio.gather(*(server.serve_forever() for server in self._servers))

    @staticmethod
    def _new_splice_key_provider(client_key: str | None) -> KeyProvider:
        """Create a fresh, client-scoped key provider without reusing TLS secrets."""
        keylog = os.environ.get('FLEASION_SPLICE_KEYLOG')
        return KeyProvider(
            Path(keylog) if keylog else None,
            linux_client_key=client_key,
            sober_native_keylog=(
                native_keylog_path()
                if not keylog and client_key == 'sober' and sys.platform == 'linux'
                else None
            ),
        )

    def switch_splice_linux_client(self, client_key: str) -> bool:
        """Rebind future TLS connections to one Linux client without restarting.

        Called on the proxy's asyncio event-loop thread. Existing connections
        retain the provider captured by _serve_splice, while old pending key
        scans are stopped so they cannot continue searching another client.
        """
        if (
            not self._tls_splice
            or self._splice_keys is None
            or client_key not in {'rosemary', 'sober', 'mocktail', 'nightcap', 'cordial'}
        ):
            return False
        if self._splice_client_key == client_key:
            return True
        replacement = self._new_splice_key_provider(client_key)
        old_provider = self._splice_keys
        self._splice_keys = replacement
        self._splice_client_key = client_key
        self._verified_sober_session_identity = None
        self._splice_decrypted_hosts.clear()
        old_provider.clear()
        return True

    def mark_splice_decrypted(self, host: str) -> bool:
        """Record verified Sober traffic against its current Flatpak session."""
        if (
            self._splice_client_key == 'sober'
            and self._verified_sober_session_identity is None
            and os.name == 'posix'
        ) and (scope := linux_clients.sober_flatpak_session_identity()):
            self._verified_sober_session_identity = ('sober-session', scope)
        if host in self._splice_decrypted_hosts:
            return False
        self._splice_decrypted_hosts.add(host)
        return True

    def verified_sober_session_identity(self) -> tuple[str, str] | None:
        """Return only a Sober scope observed during real decrypted traffic."""
        return self._verified_sober_session_identity

    def set_module_interceptors(self, interceptors: Iterable[_ModuleInterceptor]) -> None:
        """Set the list of module interceptors for gamejoin traffic hooks."""
        self._module_interceptors = list(interceptors)

    def set_upstream_endpoints(
        self, endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]]
    ) -> None:
        self._upstream_endpoints = normalize_endpoints(endpoints)

    def set_intercept_hosts(self, hosts: Iterable[str]) -> None:
        """Update the feature-gated host set used by explicit-proxy CONNECT handling."""
        self._intercept_hosts = frozenset(hosts)

    def _record_request(
        self,
        host: str,
        port: int,
        method: str,
        path: str,
        intercepted: bool,
    ) -> ProxyRequestLogEntry:
        """Append one row per request/tunnel seen through the explicit proxy.

        Intercepted (TLS-terminated) hosts get one entry per actual HTTP request.
        Tunneled hosts can't be decrypted, so they get one entry per CONNECT
        (i.e. per tunneled connection) instead. The returned dict is the live
        entry itself, so callers can fill in status/size/ms as they become
        known instead of having to touch every response code path.
        """
        with self._request_log_lock:
            entry_id = self._next_entry_id
            self._next_entry_id += 1
            entry: ProxyRequestLogEntry = {
                'id': entry_id,
                'time': time.time(),
                'host': host,
                'port': port,
                'method': method,
                'path': path,
                'intercepted': intercepted,
                'status': None,
                'size': 0,
                'ms': None,
                'request_raw': None,
                'response_raw': None,
                'pending_stage': None,
                'was_intercepted': False,
            }
            self._request_log.append(entry)
            overflow = len(self._request_log) - self._request_log_max
            if overflow > 0:
                del self._request_log[:overflow]
        return entry

    def get_request_log(self) -> list[ProxyRequestLogEntry]:
        """Return a snapshot of every request/tunnel the explicit proxy has logged."""
        with self._request_log_lock:
            return [entry.copy() for entry in self._request_log]

    def clear_request_log(self) -> None:
        with self._request_log_lock:
            self._request_log.clear()

    def format_request_preview(self, entry: ProxyRequestLogEntry) -> str:
        """Human-readable request text for a request-log entry, for the Proxy tab."""
        raw = entry.get('request_raw')
        if not raw:
            return ''
        return asyncio.run(_format_raw_http_message(bytes(raw)))

    def format_response_preview(self, entry: ProxyRequestLogEntry) -> str:
        """Human-readable response text for a request-log entry, for the Proxy tab."""
        raw = entry.get('response_raw')
        if not raw:
            return ''
        return asyncio.run(_format_raw_http_message(bytes(raw)))

    async def replay_request(
        self, entry_id: int, raw_request: bytes, host: str
    ) -> ProxyRequestLogEntry | None:
        """Resend a captured (or edited) request to *host* fresh, overwriting
        the SAME log entry's request/response fields in place - no new row.
        Must be scheduled onto this proxy's own event loop (e.g. via
        ``run_coroutine_threadsafe``), since it shares upstream connection
        limits/state with the live traffic path.
        """
        entry = None
        with self._request_log_lock:
            for candidate in self._request_log:
                if candidate['id'] == entry_id:
                    entry = candidate
                    break
        if entry is None:
            return None

        reparsed = await _reparse_request_bytes(raw_request)
        if reparsed is None:
            entry['response_raw'] = b'<replay failed: could not parse the request>'
            return entry

        req_raw, req_body = reparsed
        parts = req_raw.first_line.split(b' ', 2)
        entry['method'] = parts[0].decode('ascii', errors='replace') if parts else entry['method']
        entry['path'] = (
            parts[1].decode('ascii', errors='replace') if len(parts) > 1 else entry['path']
        )
        entry['request_raw'] = raw_request[:_PREVIEW_CAPTURE_CAP]
        entry['status'] = None
        entry['size'] = 0
        entry['ms'] = None

        start = time.time()
        try:
            connect_result = await self._connect_upstream(host)
        except (OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
            entry['response_raw'] = f'<replay error: {exc}>'.encode()
            return entry
        if connect_result.writer is None or connect_result.reader is None:
            entry['response_raw'] = (
                f'<replay failed: {connect_result.error or "no upstream reachable"}>'.encode()
            )
            return entry

        up_reader = connect_result.reader
        up_writer = connect_result.writer
        try:
            response = await _exchange_replay_request(
                up_reader,
                up_writer,
                req_raw.raw_header_block + req_body.wire,
            )
        except (OSError, RuntimeError, TimeoutError, asyncio.IncompleteReadError) as exc:
            entry['response_raw'] = f'<replay error: {exc}>'.encode()
            return entry
        finally:
            with contextlib.suppress(Exception):
                up_writer.close()
        if response is None:
            entry['response_raw'] = b'<replay: upstream sent no response>'
        else:
            resp_headers, resp_body = response
            full_response = resp_headers.raw_header_block + resp_body.wire
            entry['response_raw'] = full_response[:_PREVIEW_CAPTURE_CAP]
            entry['size'] = len(full_response)
            entry['status'] = _parse_status_code(resp_headers.first_line)
            entry['ms'] = round((time.time() - start) * 1000)
        return entry

    def set_intercept_match(self, text: str) -> None:
        """Set the host/path substring that pauses matching traffic for edit/forward/drop.

        Interception is armed purely by this being non-empty - nothing else.
        """
        self._intercept_match_text = (text or '').strip().lower()

    def set_intercept_all_hosts(self, enabled: bool) -> None:
        """Toggle whether traffic to hosts OUTSIDE Fleasion's own feature set
        (texture stripper/custom FastFlags/username spoofer/etc) also gets
        decrypted and logged. Those feature hosts always work either way -
        this only widens or narrows what ELSE is visible/interceptable.
        """
        self._intercept_all_hosts = bool(enabled)

    def set_intercept_excluded_hosts(self, hosts: Iterable[str]) -> None:
        """Update hosts that must remain CONNECT tunnels in explicit-proxy mode."""
        self._intercept_excluded_hosts = frozenset(
            str(host).strip().lower().rstrip('.') for host in hosts if str(host).strip()
        )

    def _should_intercept_explicit_host(self, host: str, port: int) -> bool:
        """Return whether an explicit-proxy CONNECT should be TLS-terminated."""
        normalized_host = (host or '').strip().lower().rstrip('.')
        return (
            port == 443
            and normalized_host not in self._intercept_excluded_hosts
            and (self._intercept_all_hosts or normalized_host in self._intercept_hosts)
        )

    def set_auto_replace_rules(self, rules: Iterable[AutoReplaceRule]) -> None:
        """Replace the live set of Auto Replace rules (see apply_auto_replace_rules)."""
        self._auto_replace_rules = list(rules) if rules else []

    def _intercept_matches(self, host: str, path: str) -> bool:
        if not self._intercept_match_text:
            return False
        text = self._intercept_match_text
        return text in host.lower() or text in path.lower()

    def create_pending(
        self, entry: ProxyRequestLogEntry, stage: str, data: bytes
    ) -> PendingIntercept:
        pending = PendingIntercept(entry['id'], stage, data)
        with self._pending_lock:
            self._pending[entry['id'], stage] = pending
        entry['pending_stage'] = stage
        entry['was_intercepted'] = True
        return pending

    def resolve_pending(self, entry: ProxyRequestLogEntry, stage: str) -> None:
        with self._pending_lock:
            self._pending.pop((entry['id'], stage), None)
        if entry.get('pending_stage') == stage:
            entry['pending_stage'] = None

    def get_pending_data(self, entry_id: int, stage: str) -> bytes | None:
        """Current (possibly not-yet-submitted) editable bytes for a held request/response."""
        with self._pending_lock:
            pending = self._pending.get((entry_id, stage))
        return bytes(pending.data) if pending is not None else None

    def get_pending_intercepts(self) -> list[tuple[int, str]]:
        """(entry_id, stage) pairs currently held open awaiting a forward/drop decision."""
        with self._pending_lock:
            return list(self._pending.keys())

    def submit_pending(
        self, entry_id: int, stage: str, action: str, edited_text: str | None = None
    ) -> bool:
        """Resolve a held request/response. edited_text, if given, is the (possibly
        hand-edited) preview text - rebuilt into wire bytes here so the caller
        never has to deal with HTTP framing directly. None means "use whatever
        was already pending" (e.g. a bulk 'forward all' that didn't touch this one).
        """
        with self._pending_lock:
            pending = self._pending.get((entry_id, stage))
        if pending is None:
            return False
        if edited_text is not None:
            pending.data = bytearray(rebuild_edited_message(edited_text))
        pending.action = action
        pending.event.set()
        return True

    def _preserve_unmodified_wire_for_host(self, host: str) -> bool:
        """Whether untouched traffic for *host* must retain its original wire form.

        Browser calls to ``apis.roblox.com`` (and ``thumbnails.roblox.com``)
        include CORS preflights and can
        depend on repeated response headers.  Reassembling an untouched API
        response from the normalized header map drops repeated headers, which
        makes the browser report a CORS failure even when Roblox accepted the
        request.  The Username and Profile Picture spoofers still receive and can
        modify their own endpoints; only untouched API traffic gets raw
        passthrough.
        """
        # Game-join requests may carry duplicate or signed headers, so never
        # reconstruct an unchanged request/response from the normalized map
        return (
            self._wire_preserving_passthrough or host == GAMEJOIN_HOST or host in MODULE_API_HOSTS
        )

    def upstream_endpoints_for_hosts(
        self,
        hosts: Sequence[str],
    ) -> dict[str, list[UpstreamEndpoint]]:
        """Return a copy of the already-resolved routes for *hosts*.

        Hosts intercepted through the local proxy cannot safely be resolved via
        the OS resolver again: they deliberately resolve to loopback.  Keeping
        these routes available lets optional intercepts be added without
        replacing working upstream CDN/API routes with public-DNS fallbacks.
        """
        return {
            host: list(self._upstream_endpoints[host])
            for host in hosts
            if host in self._upstream_endpoints
        }

    def _build_connector(self) -> BaseUpstreamConnector:
        if self._upstream_mode == UpstreamMode.DIRECT_IP:
            return self._direct_connector
        if self._upstream_mode == UpstreamMode.SYSTEM_PROXY:
            return self._system_http_connector or UnavailableConnector(
                'system_http_connect',
                'no system HTTP proxy detected',
            )
        if self._upstream_mode == UpstreamMode.HTTP_CONNECT:
            return self._manual_http_connector or UnavailableConnector(
                UpstreamMode.HTTP_CONNECT.value,
                'manual HTTP CONNECT proxy is not configured',
            )
        if self._upstream_mode == UpstreamMode.SOCKS5:
            return self._manual_socks5_connector or UnavailableConnector(
                UpstreamMode.SOCKS5.value,
                'manual SOCKS5 proxy is not configured',
            )
        return AutoConnector(
            direct=self._direct_connector,
            system_http_proxy=self._system_http_connector,
            manual_http_proxy=self._manual_http_connector,
            manual_socks5=self._manual_socks5_connector,
        )

    async def stop(self) -> None:
        cache = getattr(self, '_client_settings_local_cache', None)
        if cache is not None:
            cache.clear()
        # Wake up any request/response held open awaiting a forward/drop
        # decision so its coroutine (and the executor thread it's parked on)
        # doesn't block shutdown indefinitely.
        with self._pending_lock:
            pending_items = list(self._pending.values())
            self._pending.clear()
        for pending in pending_items:
            pending.action = 'drop'
            pending.event.set()

        if self._splice_keys is not None:
            self._splice_keys.clear()
        splice_tasks = list(self._splice_tasks)
        for task in splice_tasks:
            task.cancel()
        await asyncio.gather(*splice_tasks, return_exceptions=True)

        servers = list(self._servers)
        if self._server is not None and self._server not in servers:
            servers.append(self._server)
        for server in servers:
            server.close()
        for server in servers:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), timeout=3.0)
        self._servers = []
        self._server = None
        self._listening_loopbacks = set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def loopback_ips_for_hosts(self) -> tuple[str, ...]:
        ordered: list[str] = [ip for ip in ('127.0.0.1', '::1') if ip in self._listening_loopbacks]
        return tuple(ordered) or ('127.0.0.1',)

    def _note_asset_traffic(self) -> None:
        self._last_asset_traffic_time = time.monotonic()

    def _note_gamejoin_traffic(self) -> None:
        self._last_gamejoin_time = time.monotonic()
        self._asset_diag_generation += 1
        generation = self._asset_diag_generation
        task = asyncio.create_task(
            self._warn_if_asset_traffic_missing(generation, self._last_gamejoin_time)
        )
        self._asset_diag_tasks.add(task)
        task.add_done_callback(self._asset_diag_tasks.discard)

    async def _warn_if_asset_traffic_missing(self, generation: int, gamejoin_time: float) -> None:
        await asyncio.sleep(ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS)
        if generation != self._asset_diag_generation:
            return
        if self._last_asset_traffic_time >= gamejoin_time:
            return
        _best_effort_log(
            'ProxyDiag',
            'Game join traffic was intercepted, but no assetdelivery/CDN requests reached Fleasion '
            f'within {ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS:.0f}s. '
            'Possible asset traffic bypass: IPv6 loopback, stale DNS cache, hosts-file protection, '
            'or security/VPN filtering.',
        )

    def _endpoints_for_host(
        self,
        host: str,
        max_targets: int | None = None,
    ) -> list[UpstreamEndpoint]:
        endpoints = self._upstream_endpoints.get(host, []) or [UpstreamEndpoint(host=host)]
        if max_targets is not None:
            endpoints = endpoints[:max_targets]
        return endpoints

    def _uses_direct_path_without_fallback(self) -> bool:
        """Whether a failed request has no transport other than direct IP."""
        if self._upstream_mode == UpstreamMode.DIRECT_IP:
            return True
        return (
            self._upstream_mode == UpstreamMode.AUTO
            and self._system_http_connector is None
            and self._manual_http_connector is None
            and self._manual_socks5_connector is None
        )

    async def _refresh_upstream_endpoints_after_failure(self, host: str) -> list[UpstreamEndpoint]:
        """Ask the lifecycle layer for fresh DNS-bypass endpoints, at most once per host.

        Intercepted hosts resolve to loopback while Fleasion is active, so the
        server cannot safely use the normal resolver itself.  The master owns
        a resolver that bypasses that redirect.  A short refresh cooldown
        prevents a burst of client retries from repeatedly querying DNS.
        """
        refresher = self._upstream_endpoint_refresher
        if refresher is None:
            return []

        now = time.monotonic()
        last_attempt = self._last_upstream_endpoint_refresh.get(host, 0.0)
        if now - last_attempt < UPSTREAM_ENDPOINT_REFRESH_COOLDOWN_SECONDS:
            return []
        self._last_upstream_endpoint_refresh[host] = now

        try:
            refreshed_raw = await asyncio.to_thread(refresher, host)
        except Exception as exc:  # ruff: ignore[blind-except]
            log_buffer.log('Proxy', f'Runtime endpoint refresh failed for {host}: {exc}')
            return []

        refreshed = normalize_endpoints({host: refreshed_raw}).get(host, [])
        if not refreshed:
            return []

        previous = self._upstream_endpoints.get(host, [])
        self._upstream_endpoints[host] = refreshed

        candidate_ips = [endpoint.ip for endpoint in refreshed if endpoint.ip]
        update_ips = getattr(self.cache_scraper, 'update_real_ips', None)
        if callable(update_ips) and candidate_ips:
            _run_isolated(
                lambda: update_ips({host: candidate_ips}),
                lambda exc: log_buffer.log(
                    'Cache', f'Could not refresh API bypass endpoints for {host}: {exc}'
                ),
            )

        old_ips = ', '.join(endpoint.ip or endpoint.host for endpoint in previous)
        new_ips = ', '.join(endpoint.ip or endpoint.host for endpoint in refreshed)

        log_buffer.log(
            'Proxy',
            f'Refreshed upstream endpoints for {host}: {old_ips or "none"} -> {new_ips}',
        )
        return refreshed

    async def _connect_upstream(
        self,
        host: str,
        *,
        timeout: float = 10.0,
        max_targets: int | None = None,
    ) -> UpstreamConnectResult:
        endpoints = self._endpoints_for_host(host, max_targets=max_targets)
        sem = self._upstream_host_limits.get(host)
        if sem is None:
            return await self._connect_upstream_with_recovery(host, endpoints, timeout)
        async with sem:
            return await self._connect_upstream_with_recovery(host, endpoints, timeout)

    async def _connect_upstream_with_recovery(
        self,
        host: str,
        endpoints: Sequence[UpstreamEndpoint],
        timeout: float,
    ) -> UpstreamConnectResult:
        result = await self._connector.connect(host, endpoints, self._upstream_ssl_ctx, timeout)

        if result.writer is not None or not self._uses_direct_path_without_fallback():
            return result

        refreshed = await self._refresh_upstream_endpoints_after_failure(host)
        if not refreshed:
            return result

        retry = await self._direct_connector.connect(
            host,
            refreshed,
            self._upstream_ssl_ctx,
            timeout=min(timeout, UPSTREAM_ENDPOINT_REFRESH_RETRY_TIMEOUT),
        )
        if retry.writer is None:
            if retry.error:
                result.error = (
                    f'{result.error or "direct path failed"} | refreshed direct_ip: {retry.error}'
                )
            return result

        if isinstance(self._connector, AutoConnector):
            self._connector.note_direct_success(host)

        log_buffer.log(
            'Proxy',
            f'Upstream recovered for {host} after endpoint refresh via {retry.endpoint}',
        )
        return retry

    async def _open_upstream(
        self,
        host: str,
        *,
        timeout: float = 10.0,
        max_targets: int | None = None,
    ) -> tuple[
        asyncio.StreamReader | None,
        asyncio.StreamWriter | None,
        str | None,
        list[str],
    ]:
        result = await self._connect_upstream(host, timeout=timeout, max_targets=max_targets)
        if result.writer is not None:
            return (
                result.reader,
                result.writer,
                result.endpoint,
                list(result.prior_errors),
            )
        return None, None, None, [result.error or 'upstream connect failed']

    async def log_upstream_self_test(self, hosts: set[str] | None = None) -> None:
        hosts_to_test = sorted(hosts or set(self._upstream_endpoints.keys()))

        matrix: list[BaseUpstreamConnector] = [self._direct_connector]
        if self._system_http_connector is not None:
            matrix.append(self._system_http_connector)
        if self._manual_http_connector is not None:
            matrix.append(self._manual_http_connector)
        if self._manual_socks5_connector is not None:
            matrix.append(self._manual_socks5_connector)

        async def probe(host: str) -> None:
            endpoints = self._endpoints_for_host(host, max_targets=3)
            first_ok_method: str | None = None
            direct_failed = False

            for connector in matrix:
                result = await connector.connect(
                    host, endpoints, self._upstream_ssl_ctx, timeout=3.0
                )
                if result.writer is not None:
                    log_buffer.log(
                        'ProxyDiag',
                        f'{host} {result.method}: OK via {result.endpoint}',
                    )
                    if first_ok_method is None:
                        first_ok_method = result.method
                    with contextlib.suppress(Exception):
                        result.writer.close()
                        wait_closed = getattr(result.writer, 'wait_closed', None)
                        if callable(wait_closed):
                            await cast('Callable[[], Awaitable[None]]', wait_closed)()
                else:
                    log_buffer.log(
                        'ProxyDiag',
                        f'{host} {result.method}: FAILED {result.error or "unknown error"}',
                    )
                    if result.method == UpstreamMode.DIRECT_IP.value:
                        direct_failed = True

            if first_ok_method is not None:
                log_buffer.log('ProxyDiag', f'selected upstream mode for {host}: {first_ok_method}')
                if (
                    first_ok_method != UpstreamMode.DIRECT_IP.value
                    and direct_failed
                    and isinstance(self._connector, AutoConnector)
                ):
                    self._connector.prime_host(host, first_ok_method)
            elif len(matrix) == 1:
                log_buffer.log(
                    'ProxyDiag',
                    'No proxy-capable upstream transport is configured. '
                    'VPN may not route Fleasion direct-IP sockets.',
                )

        # Several Roblox hostnames commonly resolve to the same edge IP. Probe
        # them serially so startup does not look like a connection burst to
        # fragile home-router flood protection, and fully close each probe
        # before opening the next one.
        for host in hosts_to_test:
            await probe(host)

    async def _run_http_session_safely(
        self,
        first_request: RawHeaders,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        *,
        error_label: str,
    ) -> None:
        try:
            await self._http_session(first_request, reader, writer, host)
        except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError:
            return
        except Exception as exc:  # ruff: ignore[blind-except]
            log_buffer.log('Proxy', f'{error_label} for {host}: {exc}')

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._tls_splice:
            task = asyncio.current_task()
            if task is not None:
                self._splice_tasks.add(task)
            try:
                if self._explicit_proxy:
                    await self._handle_explicit_proxy_client(reader, writer)
                else:
                    await self._handle_direct_splice(reader, writer)
            finally:
                writer.close()
                if task is not None:
                    self._splice_tasks.discard(task)
            return

        if self._explicit_proxy:
            await self._handle_explicit_proxy_client(reader, writer)
            return

        try:
            result = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        except TimeoutError:
            writer.close()
            return
        if result is None:
            writer.close()
            return
        req_headers = result.headers

        host_hdr = req_headers.get(b'host', b'').decode('ascii', errors='replace').lower()
        host = host_hdr.split(':')[0].strip()

        if host not in INTERCEPT_HOSTS:
            writer.close()
            return

        try:
            await self._run_http_session_safely(
                result,
                reader,
                writer,
                host,
                error_label='Session error',
            )
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _handle_explicit_proxy_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            connect_headers = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        except TimeoutError:
            writer.close()
            return
        if connect_headers is None:
            writer.close()
            return

        parts = connect_headers.first_line.split()
        method = parts[0].upper() if parts else b''
        target = parts[1].decode('ascii', errors='replace') if len(parts) >= 2 else ''
        host, _sep, port_text = target.rpartition(':')
        host = host.strip('[]').lower()
        try:
            port = int(port_text)
        except ValueError:
            port = 0

        if method != b'CONNECT' or not host or not 0 < port <= 65535:
            writer.write(b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n')
            try:
                await writer.drain()
            finally:
                writer.close()
            return

        should_intercept = self._should_intercept_explicit_host(host, port)
        if not should_intercept:
            # Feature hosts (self._intercept_hosts) always work regardless of
            # this toggle - that's Fleasion's own texture stripper/custom
            # FastFlags/username spoofer/etc, and none of those ever reach
            # this branch (they're already covered by `should_intercept`
            # above). This branch only ever sees traffic UNRELATED to those
            # features, so it's the one gated by "log/intercept everything":
            # when off, don't even record that this connection happened.
            entry = (
                self._record_request(host, port, 'CONNECT', '', intercepted=False)
                if self._intercept_all_hosts
                else None
            )
            await self._tunnel_explicit_proxy_connection(
                reader, writer, host, port, log_entry=entry
            )
            return

        if self._tls_splice:
            await self._serve_splice(reader, writer, host, port, explicit=True)
            return

        await self._handle_intercepted_explicit_proxy_client(reader, writer, host, log_buffer)

    async def _serve_splice(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
        *,
        explicit: bool,
        client_records: Sequence[bytes] = (),
    ) -> None:
        del port

        keys = self._splice_keys
        if keys is None:
            msg = 'Splice key provider is unavailable'
            raise ValueError(msg)
        result = await self._connector.connect(host, self._endpoints_for_host(host), None, 10.0)
        if result.reader is None or result.writer is None:
            if explicit:
                writer.write(b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n')
                await writer.drain()
            writer.close()
            self._notify_upstream_connect_failure_once(host, result.error or 'TCP tunnel failed')
            return
        if explicit:
            writer.write(b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: Fleasion\r\n\r\n')
            await writer.drain()
            # A CONNECT response only establishes a TCP tunnel. Startup probes
            # close the tunnel without sending a ClientHello; don't treat their
            # absence as a 20-second TLS secret-recovery failure.
            try:
                first_record = await asyncio.wait_for(read_record(reader), timeout=10.0)
            except asyncio.IncompleteReadError, ConnectionResetError, TimeoutError:
                result.writer.close()
                writer.close()
                return
            except (OSError, ValueError) as exc:
                log_buffer.log(
                    'Proxy',
                    f'Invalid TLS record after CONNECT for {host}: {type(exc).__name__}: {exc}',
                )
                result.writer.close()
                writer.close()
                return
            if first_record[0] != 22:
                log_buffer.log('Proxy', f'Expected TLS ClientHello after CONNECT for {host}')
                result.writer.close()
                writer.close()
                return
            client_records = (*client_records, first_record)
        connection = SpliceConnection(
            reader,
            writer,
            result.reader,
            result.writer,
            keys=keys,
            client_records=client_records,
            require_interception=(
                sys.platform == 'darwin' and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
            ),
        )
        self._asset_trace.splice(host, 'open')
        try:
            await connection.run(self, host)
            if connection.transparent_passthrough:
                log_buffer.log(
                    'TLS',
                    f'TLS connection for {host} used transparent passthrough '
                    f'({connection.passthrough_reason})',
                )
        except (OSError, ValueError, TimeoutError) as exc:
            if not await _was_splice_disconnected_by_player_exit(exc):
                if connection.require_interception and isinstance(exc, TimeoutError):
                    log_buffer.log(
                        'Error',
                        f'Required TLS interception failed for {host}: key recovery timed out; '
                        'the connection was closed, not bypassed',
                    )
                self._asset_trace.splice(host, 'error', detail=type(exc).__name__)
                log_buffer.log(
                    'Proxy',
                    f'TLS splice failed for {host}: {type(exc).__name__}: {exc}; '
                    f'{connection.diagnostic_state()}',
                )
        finally:
            self._asset_trace.splice(host, 'closed', detail=connection.diagnostic_state())
            result.writer.close()
            writer.close()

    async def _handle_direct_splice(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            host, records = await asyncio.wait_for(read_client_hello(reader), timeout=15.0)
            if host not in self._intercept_hosts:
                writer.close()
                return
            await self._serve_splice(
                reader, writer, host, 443, explicit=False, client_records=records
            )
        except asyncio.IncompleteReadError, TimeoutError:
            writer.close()
        except (OSError, ValueError) as exc:
            if not await _was_splice_disconnected_by_player_exit(exc):
                log_buffer.log('Proxy', f'Direct TLS splice failed: {exc}')
            writer.close()

    async def serve_spliced_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        upstream: UpstreamConnectResult,
    ) -> None:
        """Run Fleasion's HTTP/1 or HTTP/2 engine on a spliced TLS stream.

        Parameters
        ----------
        reader : asyncio.StreamReader
            Decrypted client stream reader.
        writer : asyncio.StreamWriter
            Client writer encrypting outbound response data.
        host : str
            Requested hostname.
        upstream : UpstreamConnectResult
            Decrypted upstream connection streams.
        """
        first = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        if first is None:
            return
        if first.first_line == b'PRI * HTTP/2.0':
            await self.serve_decrypted_h2_session(
                reader,
                writer,
                host,
                upstream,
                initial_client_data=first.raw_header_block,
            )
            return
        if b' HTTP/1.' not in first.first_line:
            msg = 'The negotiated splice application protocol is not HTTP/1.1'
            raise ValueError(msg)
        await self._http_session(first, reader, writer, host, upstream=upstream)

    async def _handle_intercepted_explicit_proxy_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        log_buffer: LogBuffer,
    ) -> None:
        writer.write(b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: Fleasion\r\n\r\n')
        await writer.drain()

        if self._server_ssl_ctx is None:
            writer.close()
            return

        try:
            await writer.start_tls(
                self._server_ssl_ctx,
                ssl_handshake_timeout=15.0,
            )
        except (ConnectionResetError, BrokenPipeError) as exc:
            log_buffer.log('TLS', f'Explicit proxy TLS upgrade connection closed for {host}: {exc}')
            return
        except OSError as exc:
            log_buffer.log('TLS', f'Explicit proxy TLS upgrade socket error for {host}: {exc!r}')
            return
        except (RuntimeError, ValueError) as exc:
            log_buffer.log('Proxy', f'Explicit proxy TLS upgrade failed for {host}: {exc}')
            writer.close()
            return

        try:
            first_tls_request = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        except TimeoutError:
            writer.close()
            return
        if first_tls_request is None:
            writer.close()
            return

        try:
            await self._run_http_session_safely(
                first_tls_request,
                reader,
                writer,
                host,
                error_label='Explicit proxy session error',
            )
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _tunnel_explicit_proxy_connection(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        host: str,
        port: int,
        log_entry: ProxyRequestLogEntry | None = None,
    ) -> None:
        start = time.time()

        result = await _open_explicit_proxy_tunnel(host, port)
        if result.writer is None or result.reader is None:
            log_buffer.log(
                'Proxy',
                f'Explicit proxy tunnel failed for {host}:{port}: {result.error or "unknown error"}',
            )
            client_writer.write(b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n')
            if log_entry is not None:
                log_entry['status'] = 502
                log_entry['ms'] = round((time.time() - start) * 1000)
            try:
                await client_writer.drain()
            except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError:
                pass
            finally:
                client_writer.close()
            return
        upstream_reader = result.reader
        upstream_writer = result.writer

        client_writer.write(b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: Fleasion\r\n\r\n')
        try:
            await client_writer.drain()
        except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError:
            # Roblox can close a CONNECT socket while the response is in flight
            # during a failed launch. This is a client disconnect, not a proxy
            # crash, so do not emit an unhandled callback traceback.
            upstream_writer.close()
            client_writer.close()
            return

        async def _pipe(
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
            track: bool = False,
        ) -> None:
            tracked_entry = log_entry if track else None
            try:
                await _copy_tunnel_stream(reader, writer, tracked_entry, start)
            except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError:
                pass
            finally:
                with contextlib.suppress(Exception):
                    writer.close()

        try:
            await asyncio.gather(
                _pipe(client_reader, upstream_writer),
                _pipe(upstream_reader, client_writer, track=True),
            )
        finally:
            for tunnel_writer in (upstream_writer, client_writer):
                with contextlib.suppress(Exception):
                    tunnel_writer.close()

    async def serve_decrypted_http_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        upstream: UpstreamConnectResult,
    ) -> None:
        """Run Fleasion's existing HTTP/1 feature engine on externally verified streams.

        The caller owns TLS authentication and stream decryption. This method
        does not extract session secrets, negotiate TLS, or authenticate either peer.
        It never creates a replacement upstream connection if the supplied
        authenticated connection becomes unusable.
        """
        normalized_host = host.strip().lower().rstrip('.')
        if not self._should_intercept_explicit_host(normalized_host, 443):
            msg = 'Host is not enabled for HTTP interception'
            raise ValueError(msg)
        if upstream.reader is None or upstream.writer is None:
            msg = 'Authenticated upstream streams are required'
            raise ValueError(msg)

        first = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        if first is None:
            return
        if b' HTTP/1.' not in first.first_line:
            msg = 'Only HTTP/1.x is supported by this stream adapter'
            raise ValueError(msg)
        request_host = (
            first.headers.get(b'host', b'')
            .decode('ascii', errors='replace')
            .strip()
            .lower()
            .split(':', 1)[0]
            .rstrip('.')
        )
        if request_host != normalized_host:
            msg = 'Request Host does not match authenticated session host'
            raise ValueError(msg)
        await self._http_session(first, reader, writer, normalized_host, upstream=upstream)

    async def serve_decrypted_h2_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        upstream: UpstreamConnectResult,
        *,
        initial_client_data: bytes = b'',
    ) -> None:
        """Run multiplexed HTTP/2 features on already authenticated plaintext streams.

        The caller must verify both TLS peers and negotiate HTTP/2 before entry.
        No production listener calls this experimental adapter yet.
        """
        normalized_host = host.strip().lower().rstrip('.')
        if not self._should_intercept_explicit_host(normalized_host, 443):
            msg = 'Host is not enabled for HTTP interception'
            raise ValueError(msg)
        await H2FeatureBridge(self, normalized_host, reader, writer, upstream).run(
            initial_client_data=initial_client_data
        )

    def may_stream_untouched_cdn(self) -> bool:
        """Whether all body-inspection hooks are inactive for CDN responses."""
        return (
            not self.cache_scraper.enabled
            and not self._auto_replace_rules
            and not self._intercept_all_hosts
            and not self._asset_trace.enabled
            and not self.texture_stripper.blocks_unsolicited_cdn
        )

    def batch_route_change_event(self) -> asyncio.Event:
        """Return the current event for pending asset-batch completion."""
        return self._batch_routes_event

    def _signal_batch_route_change(self) -> None:
        """Wake CDN requests waiting for a completed asset-delivery batch."""
        event = self._batch_routes_event
        self._batch_routes_event = asyncio.Event()
        event.set()

    async def _http_session(
        self,
        first_req: RawHeaders,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        *,
        upstream: UpstreamConnectResult | None = None,
    ) -> None:
        response_writer = _ResponseTrackingWriter(writer, self)
        custom_fflag_modifier_present = self.custom_fflag_modifier is not None
        custom_fflag_modifier = cast('CustomFFlagModifier', self.custom_fflag_modifier)
        texture_batch_processor = cast('_TextureBatchProcessor', self.texture_stripper)

        pending_req: RawHeaders | None = first_req
        up_reader: asyncio.StreamReader | None = None
        up_writer: asyncio.StreamWriter | None = None
        upstream_failure_hint_logged = False
        supplied_upstream_used = False
        pending_batches: set[str] = set()

        def finish_batch(batch_id: str) -> None:
            if batch_id not in pending_batches:
                return
            pending_batches.discard(batch_id)
            texture_batch_processor.discard_batch(batch_id)
            self._signal_batch_route_change()

        async def ensure_upstream(path_for_log: str) -> bool:
            nonlocal up_reader, up_writer, upstream_failure_hint_logged, supplied_upstream_used

            if up_reader is not None and up_writer is not None and not up_writer.is_closing():
                return True

            if upstream is not None:
                if supplied_upstream_used:
                    # Do not silently replace a previously authenticated TLS session
                    return False
                connect_result = upstream
                supplied_upstream_used = True
            else:
                connect_result = await self._connect_upstream(host)
            up_reader = connect_result.reader
            up_writer = connect_result.writer

            if up_reader is not None and up_writer is not None:
                if (
                    connect_result.method != UpstreamMode.DIRECT_IP.value
                    and connect_result.prior_errors
                ):
                    key = (host, connect_result.method)
                    if key not in self._fallback_diagnostics_seen:
                        self._fallback_diagnostics_seen.add(key)
                        log_buffer.log(
                            'Proxy',
                            f'Upstream direct_ip failed for {host}; using '
                            f'{connect_result.method} via {connect_result.endpoint}',
                        )
                return True

            failure_text = connect_result.error or 'no targets attempted'
            log_buffer.log(
                'Proxy',
                f'Upstream connect failed for {host}{path_for_log[:180]}; tried {failure_text}',
            )

            if host in {ASSET_DELIVERY_HOST, *CDN_HOSTS} and not upstream_failure_hint_logged:
                upstream_failure_hint_logged = True
                log_buffer.log(
                    'Proxy',
                    f'Asset delivery path is blocked: Fleasion cannot open outbound TLS to {host}. '
                    'Hosts/TLS interception may be working locally, but firewall, AV, VPN, or WFP filtering '
                    'may be blocking Fleasion.exe/Python outbound traffic.',
                )
                self._notify_upstream_connect_failure_once(host, failure_text)

            response_writer.write(
                _make_proxy_error_response(
                    502,
                    f'Fleasion could not connect upstream to {host}. See Fleasion logs for details.',
                )
            )
            with contextlib.suppress(Exception):
                await response_writer.drain()
            return False

        async def fetch_client_settings_dictionary(dictionary_sha256: str) -> bytes | None:
            """Fetch and cache a public Roblox shared-compression dictionary."""
            if not re.fullmatch(r'[0-9a-f]{64}', dictionary_sha256):
                return None
            cached = self._client_settings_dictionary_cache.get(dictionary_sha256)
            if cached is not None:
                return cached

            dictionary_host = 'clientsettings.roblox.com'
            connection = await self._connect_upstream(dictionary_host)
            dictionary_reader, dictionary_writer = connection.reader, connection.writer
            if dictionary_reader is None or dictionary_writer is None:
                log_buffer.log(
                    'CustomFFlags',
                    'Could not retrieve the Roblox compression dictionary: '
                    f'{connection.error or "upstream connection failed"}',
                )
                return None

            try:
                dictionary = await _read_client_settings_dictionary_response(
                    dictionary_reader,
                    dictionary_writer,
                    dictionary_sha256,
                    log_buffer,
                )
            except (
                ConnectionResetError,
                BrokenPipeError,
                asyncio.IncompleteReadError,
                OSError,
            ) as exc:
                log_buffer.log('CustomFFlags', f'Roblox compression dictionary fetch failed: {exc}')
                dictionary = None
            finally:
                with contextlib.suppress(Exception):
                    dictionary_writer.close()
                    await dictionary_writer.wait_closed()

            if dictionary is not None:
                self._client_settings_dictionary_cache[dictionary_sha256] = dictionary
            return dictionary

        async def modify_custom_fflag_response(
            path: str,
            resp_headers: dict[bytes, bytes],
            resp_body_raw: bytes,
        ) -> tuple[bytes, bool, bytes | None, tuple[tuple[str, str], ...] | None]:
            content_encoding = resp_headers.get(b'content-encoding', b'').lower()
            if content_encoding != b'dcz':
                resp_body_plain = _decompress_body(resp_body_raw, resp_headers)
                modified_settings, delivered_signature = (
                    custom_fflag_modifier.modify_response_with_delivery(path, resp_body_plain)
                )
                if delivered_signature is None or modified_settings == resp_body_plain:
                    return resp_body_raw, False, None, delivered_signature
                return modified_settings, True, None, delivered_signature

            dictionary_sha256 = _dcz_dictionary_sha256(path)
            dictionary = (
                await fetch_client_settings_dictionary(dictionary_sha256)
                if dictionary_sha256 is not None
                else None
            )
            resp_body_plain = (
                _decompress_dcz(resp_body_raw, dictionary) if dictionary is not None else None
            )
            if resp_body_plain is None:
                custom_fflag_modifier.log_response_failure(
                    'dcz-decode',
                    'Could not decode dictionary-compressed ClientSettings; preserving original response',
                )
                return resp_body_raw, False, None, None

            modified_settings, delivered_signature = (
                custom_fflag_modifier.modify_response_with_delivery(path, resp_body_plain)
            )
            if delivered_signature is None or modified_settings == resp_body_plain:
                return resp_body_raw, False, None, delivered_signature

            recompressed = _compress_dcz(modified_settings, cast('bytes', dictionary))
            if recompressed is None:
                custom_fflag_modifier.log_response_failure(
                    'dcz-encode',
                    'Could not re-encode dictionary-compressed ClientSettings; preserving original response',
                )
                return resp_body_raw, False, None, None
            return recompressed, True, b'dcz', delivered_signature

        async def handle_cdn_short_circuit(
            path: str,
            req_first: bytes,
            req_headers: dict[bytes, bytes],
        ) -> tuple[tuple[str, object] | None, bool, bool]:
            if host not in CDN_HOSTS:
                return None, False, True
            has_range = b'range' in req_headers
            conditional = b'if-none-match' in req_headers or b'if-modified-since' in req_headers
            managed = is_synthetic_cdn_request(host, path)
            is_head = req_first.startswith(b'HEAD ')
            if not req_first.startswith(b'GET ') and not (managed and is_head):
                if managed:
                    response_writer.write(_make_local_response(405))
                    await response_writer.drain()
                else:
                    # Metadata probes must not consume a replacement intended for a GET
                    raw_method = req_first.partition(b' ')[0]
                    method_name = (
                        raw_method.decode('ascii')
                        if raw_method in {b'HEAD', b'POST', b'OPTIONS', b'PUT', b'DELETE', b'PATCH'}
                        else 'OTHER'
                    )
                    self._asset_trace.cdn(
                        host,
                        path,
                        None,
                        method=method_name,
                        has_range=has_range,
                        conditional=conditional,
                    )
                return None, managed, _keep_alive(req_first, req_headers) if managed else True

            short_circuit = cast(
                'tuple[str, object] | None', self.texture_stripper.check_cdn_request(host, path)
            )
            if short_circuit is None and not managed and self.texture_stripper.has_pending():
                # A batch may still be publishing the CDN URL for this asset.
                # Wait for completion notifications, not 50ms polling ticks
                # Keep the original 600ms upper bound for network failures
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 0.6
                while self.texture_stripper.has_pending():
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    event = self._batch_routes_event
                    try:
                        await asyncio.wait_for(event.wait(), timeout=remaining)
                    except TimeoutError:
                        break
                    short_circuit = cast(
                        'tuple[str, object] | None',
                        self.texture_stripper.check_cdn_request(host, path),
                    )
                    if short_circuit is not None:
                        break

            solicited: bool | None = None
            learned_ids: tuple[int, ...] = ()
            if self._asset_trace.enabled and not managed:
                solicited, learned_ids = self.texture_stripper.location_origin(host, path)
            self._asset_trace.cdn(
                host,
                path,
                short_circuit[0] if short_circuit is not None else None,
                has_range=has_range,
                conditional=conditional,
                solicited=solicited,
                learned_ids=learned_ids,
            )
            if short_circuit is None:
                if managed:
                    # A stale synthetic URL must never reach Roblox's real CDN
                    response_writer.write(_make_local_response(410))
                    await response_writer.drain()
                return None, managed, _keep_alive(req_first, req_headers) if managed else True

            action, value = short_circuit
            if action == 'local':
                local_value = cast('str', value)
                serve_path = Path(local_value)
                serve_category = (
                    'TexPackTrace' if serve_path.suffix.lower() in {'.ktx', '.ktx2'} else 'Local'
                )
                log_path = path.partition('?')[0].partition('#')[0][:160]
                log_buffer.log(
                    serve_category,
                    f'CDN local serve start: host={host} path={log_path} file={serve_path.name}',
                )
                response = await asyncio.get_event_loop().run_in_executor(
                    self._executor,
                    _serve_local_file,
                    local_value,
                    None if is_head else req_headers.get(b'range'),
                    None if is_head else req_headers.get(b'if-range'),
                    is_head,
                    PFP_MAX_IMAGE_BYTES if is_pfp_route(host, path) else None,
                )
                status_line = (
                    response.split(b'\r\n', 1)[0].decode('ascii', errors='replace')
                    if response
                    else 'empty'
                )
                log_buffer.log(
                    serve_category,
                    f'CDN local serve complete: host={host} path={log_path} '
                    f'file={serve_path.name} status={status_line} response_bytes={len(response)}',
                )
                self._asset_trace.response(
                    host, path, _parse_status_code(response.split(b'\r\n', 1)[0]), len(response)
                )
                response_writer.write(response)
                await response_writer.drain()
                if self.cache_scraper.enabled and not managed and not is_head:
                    with contextlib.suppress(Exception):
                        # Reuse the already-loaded payload for whole-file 200s,
                        # avoiding another disk read and metadata strip
                        if (
                            status_line.startswith('HTTP/1.1 200 ')
                            and not has_range
                            and b'if-range' not in req_headers
                        ):
                            file_bytes = response.partition(b'\r\n\r\n')[2]
                        else:
                            file_bytes = await asyncio.get_event_loop().run_in_executor(
                                self._executor, _read_local_bytes, local_value
                            )
                        if file_bytes:
                            full_url = f'https://{host}{path}'
                            self.cache_scraper.process_cdn_response(
                                full_url,
                                path,
                                file_bytes,
                                'application/octet-stream',
                            )
                return short_circuit, True, _keep_alive(req_first, req_headers)

            if action in {'cdn', 'deny'}:
                if action == 'cdn':
                    redirect_url = cast('str', value)
                    self.texture_stripper.note_issued_location(redirect_url)
                    immediate = _make_redirect(redirect_url)
                    self._asset_trace.response(host, path, 302, 0)
                else:
                    # A removed asset found by its learned location, or an unsolicited download
                    denial_status = int(cast('str', value))
                    immediate = _make_local_response(denial_status)
                    self._asset_trace.response(host, path, denial_status, len(immediate))
                response_writer.write(immediate)
                await response_writer.drain()
                return short_circuit, True, _keep_alive(req_first, req_headers)

            # 'solid', 'solid_v3', and 'anim_rig' need the upstream response.
            return short_circuit, False, True

        def note_upstream_location(
            path: str,
            status_code: int,
            resp_headers: dict[bytes, bytes],
            body: bytes,
            *,
            id_rewritten: bool,
            rerouted: bool,
        ) -> None:
            """Record CDN locations the client receives from upstream redirects and JSON."""
            if host != ASSET_DELIVERY_HOST and host not in CDN_HOSTS:
                return
            location = ''
            if 300 <= status_code < 400:
                location = resp_headers.get(b'location', b'').decode('ascii', errors='replace')
            # A rewritten request's answer belongs to the replacement ID, not this path's
            if host == ASSET_DELIVERY_HOST and not id_rewritten:
                self.texture_stripper.learn_direct_response(
                    path, location, body, handed_out=not rerouted
                )
            elif location:
                self.texture_stripper.note_issued_location(location)

        async def forward_gamejoin_request(
            path: str,
            req_raw: RawHeaders,
            req_body: RawBody,
            req_body_raw: bytes,
        ) -> tuple[ProxyFlow | None, str]:
            req_first, req_headers = req_raw.first_line, req_raw.headers
            req_body_plain = _decompress_body(req_body_raw, req_headers)
            if not self._module_interceptors:
                if not await ensure_upstream(path):
                    return None, 'break'
                if self._preserve_unmodified_wire_for_host(host):
                    outgoing = req_raw.raw_header_block + req_body.wire
                else:
                    outgoing = _reassemble_raw_request(req_first, req_headers, req_body_raw)
                cast('asyncio.StreamWriter', up_writer).write(outgoing)
                return None, 'sent'

            gamejoin_flow = ProxyFlow(req_first, req_headers, req_body_plain, host)
            original_flow_headers = gamejoin_flow.request.headers.to_bytes_dict()
            for interceptor in list(self._module_interceptors):
                _call_module_interceptor(interceptor, gamejoin_flow, response=False)
            if gamejoin_flow.drop_request:
                drop_body = gamejoin_flow.drop_body
                if isinstance(drop_body, str):
                    drop_body = drop_body.encode('utf-8', errors='replace')
                response_writer.write(
                    _make_local_response(gamejoin_flow.drop_status_code, drop_body)
                )
                await response_writer.drain()
                action = 'continue' if _keep_alive(req_first, req_headers) else 'break'
                return gamejoin_flow, action

            new_first = gamejoin_flow.request.get_modified_first_line(req_first)
            new_body = gamejoin_flow.request.raw_content
            new_headers = gamejoin_flow.request.headers.to_bytes_dict()
            request_changed = (
                new_first != req_first
                or new_body != req_body_plain
                or new_headers != original_flow_headers
            )
            if request_changed and req_body.has_trailers:
                msg = 'Cannot modify gamejoin requests carrying chunked trailers'
                raise ValueError(msg)
            if not await ensure_upstream(path):
                return gamejoin_flow, 'break'
            if request_changed:
                outgoing = _build_modified_request(new_first, new_headers, new_body)
            elif self._preserve_unmodified_wire_for_host(host):
                outgoing = req_raw.raw_header_block + req_body.wire
            else:
                outgoing = _reassemble_raw_request(req_first, req_headers, req_body_raw)
            cast('asyncio.StreamWriter', up_writer).write(outgoing)
            return gamejoin_flow, 'sent'

        def pick_rig_matched_file(
            orig_bytes: bytes,
            repl_path: str,
            required_rig: _AnimRequiredRig = 'any',
        ) -> bytes:
            orig_rig = anim_converter.detect_rig(orig_bytes)
            if required_rig != 'any' and orig_rig not in required_rig:
                log_buffer.log(
                    'AnimConv',
                    f'Skipping replacement: original rig={orig_rig}, required={required_rig}',
                )
                return orig_bytes
            if anim_converter.is_curve_animation(orig_bytes):
                if orig_rig == 'unknown':
                    target_rig = self.texture_stripper.detect_repl_rig(repl_path)
                    if target_rig == 'unknown':
                        target_rig = 'R15'
                else:
                    target_rig = orig_rig
                repl_p = Path(repl_path)
                if not repl_p.exists():
                    log_buffer.log('AnimConv', f'Replacement file not found: {repl_p.name}')
                    return orig_bytes
                conv_path = self.texture_stripper.get_or_create_converted_curve(
                    repl_path, target_rig
                )
                if conv_path:
                    log_buffer.log(
                        'AnimConv',
                        f'Serving {target_rig} CurveAnimation replacement ({Path(conv_path).name})',
                    )
                    return Path(conv_path).read_bytes()
                log_buffer.log(
                    'AnimConv',
                    f'CurveAnimation conversion failed for {repl_p.name} → {target_rig}',
                )
                return orig_bytes

            final_path = repl_path
            conv_rig = (
                orig_rig if orig_rig != 'unknown' else anim_converter.detect_player_rig(orig_bytes)
            )
            if conv_rig != 'unknown':
                repl_rig = self.texture_stripper.detect_repl_rig(repl_path)
                if repl_rig == 'unknown':
                    log_buffer.log(
                        'AnimConv',
                        f'Rig detection unknown for replacement: {Path(repl_path).name}',
                    )
                elif repl_rig != conv_rig:
                    conv = self.texture_stripper.get_or_create_converted(repl_path, conv_rig)
                    if conv:
                        final_path = conv
            final = Path(final_path)
            return (
                strip_roblox_metadata(final, final.read_bytes()) if final.exists() else orig_bytes
            )

        async def modify_cdn_response(
            path: str,
            resp_headers: dict[bytes, bytes],
            resp_body_raw: bytes,
            short_circuit: tuple[str, object] | None,
        ) -> tuple[bytes, bool, bytes | None]:
            """Return the body, whether it changed, and a redirect to send instead."""
            full_url = f'https://{host}{path}'
            response_modified = False
            redirect: bytes | None = None
            original_body_for_cache: bytes | None = None
            if short_circuit is not None and short_circuit[0] in {'solid', 'solid_v3'}:
                resp_body_plain = _decompress_body(resp_body_raw, resp_headers)
                cdn_base_url = full_url.partition('?')[0]
                prefer_v3 = short_circuit[0] == 'solid_v3'
                resp_body_raw = await asyncio.get_event_loop().run_in_executor(
                    self._executor,
                    self.texture_stripper.process_solidmodel_response,
                    resp_body_plain,
                    cast('str', short_circuit[1]),
                    cdn_base_url,
                    prefer_v3,
                )
                response_modified = True
            elif short_circuit is not None and short_circuit[0] == 'filtered':
                original_body = _decompress_body(resp_body_raw, resp_headers)
                original_body_for_cache = original_body
                filtered_route = await asyncio.get_event_loop().run_in_executor(
                    self._executor,
                    self.texture_stripper.choose_filtered_route,
                    cast('tuple[FilteredRoute, ...]', short_circuit[1]),
                    original_body,
                    full_url,
                )
                if filtered_route is not None and filtered_route.mode == 'cdn':
                    redirect = _make_redirect(filtered_route.value)
                elif filtered_route is not None:
                    replacement_body = await asyncio.get_event_loop().run_in_executor(
                        self._executor, _read_local_bytes, filtered_route.value
                    )
                    # A missing replacement file keeps the original
                    if replacement_body:
                        resp_body_raw = replacement_body
                        response_modified = True
            elif short_circuit is not None and short_circuit[0] == 'anim_rig':
                anim_repl_path, required_rig = cast('_AnimPendingValue', short_circuit[1])
                orig_bytes = _decompress_body(resp_body_raw, resp_headers)
                resp_body_raw = await asyncio.get_event_loop().run_in_executor(
                    self._executor,
                    pick_rig_matched_file,
                    orig_bytes,
                    anim_repl_path,
                    required_rig,
                )
                response_modified = True

            if self.cache_scraper.enabled:
                resp_body_for_cache = (
                    original_body_for_cache
                    if original_body_for_cache is not None
                    else (
                        resp_body_raw
                        if response_modified
                        else _decompress_body(resp_body_raw, resp_headers)
                    )
                )
                ct = resp_headers.get(b'content-type', b'').decode('ascii', errors='replace')
                self.cache_scraper.process_cdn_response(full_url, path, resp_body_for_cache, ct)
            return resp_body_raw, response_modified, redirect

        async def run_session_loop() -> None:
            nonlocal pending_req

            while True:  # ruff: ignore[too-many-nested-blocks]
                # Release the previous iteration's held response (if any) before
                # moving on - this is the one choke point every response branch
                # below eventually passes through, on its way back here.
                await response_writer.flush_pending_response()

                # Read request
                if pending_req is not None:
                    req_raw = pending_req
                    pending_req = None
                else:
                    result = await _read_headers_raw(reader)
                    if result is None:
                        break
                    req_raw = result

                req_first, req_headers = req_raw.first_line, req_raw.headers
                if upstream is not None:
                    # Every request on the existing TLS session must use its verified host
                    request_host = (
                        req_headers.get(b'host', b'')
                        .decode('ascii', errors='replace')
                        .strip()
                        .lower()
                        .split(':', 1)[0]
                        .rstrip('.')
                    )
                    if request_host != host:
                        msg = 'Request Host does not match authenticated session host'
                        raise ValueError(msg)

                # The request body must be read before feature processing, so let a
                # client waiting on Expect: 100-continue begin its upload locally
                expect_tokens = {
                    token.strip().lower() for token in req_headers.get(b'expect', b'').split(b',')
                }
                try:
                    declared_body_length = int(req_headers.get(b'content-length', b'0'))
                except ValueError:
                    declared_body_length = 0
                sent_continue_locally = b'100-continue' in expect_tokens and (
                    declared_body_length > 0
                    or b'chunked' in req_headers.get(b'transfer-encoding', b'').lower()
                )
                if sent_continue_locally:
                    writer.write(b'HTTP/1.1 100 Continue\r\n\r\n')
                    await writer.drain()

                # Read request body. payload is dechunked; wire preserves chunk framing.
                req_body = await _read_body_wire(reader, req_headers)
                req_body_raw = req_body.payload
                request_has_trailers = req_body.has_trailers
                original_request_headers = req_raw.raw_header_block
                original_request_wire = req_body.wire

                parts = req_first.split(b' ', 2)
                method = parts[0].decode('ascii', errors='replace') if parts else ''
                path = parts[1].decode('ascii', errors='replace') if len(parts) > 1 else '/'
                # Proxy-tab visibility (logging + the pause/edit/forward/drop
                # machinery, which only makes sense on a visible row) is
                # gated by the "log/intercept all APIs" toggle - including
                # for Fleasion's own feature hosts. The feature processing
                # itself (texture stripper, custom FastFlags, gamejoin, etc.)
                # further down in this function doesn't depend on
                # _log_entry, so it keeps working either way.
                log_entry = (
                    self._record_request(host, 443, method, path, intercepted=True)
                    if self._intercept_all_hosts
                    else None
                )
                if log_entry is not None:
                    log_entry['request_raw'] = _capture_request_preview(
                        req_raw.raw_header_block, req_body_raw
                    )

                    if self._intercept_matches(host, path):
                        req_pending = self.create_pending(
                            log_entry, 'request', bytes(log_entry['request_raw'])
                        )
                        await asyncio.get_event_loop().run_in_executor(None, req_pending.event.wait)
                        self.resolve_pending(log_entry, 'request')
                        edited_request = bytes(req_pending.data)
                        log_entry['request_raw'] = edited_request
                        if req_pending.action == 'drop':
                            log_entry['dropped_request'] = True
                            log_entry['status'] = None
                            with contextlib.suppress(Exception):
                                response_writer.close()
                            break
                        reparsed = await _reparse_request_bytes(edited_request)
                        if reparsed is not None:
                            req_raw, req_body = reparsed
                            req_first, req_headers = req_raw.first_line, req_raw.headers
                            req_body_raw = req_body.payload
                            rparts = req_first.split(b' ', 2)
                            method = (
                                rparts[0].decode('ascii', errors='replace') if rparts else method
                            )
                            path = (
                                rparts[1].decode('ascii', errors='replace')
                                if len(rparts) > 1
                                else path
                            )
                            log_entry['method'] = method
                            log_entry['path'] = path

                # Auto Replace runs independently of the Proxy tab's own
                # logging/intercept toggles - it's a separate, always-on
                # feature. Query-param/header/body rules are collected
                # first, then rebuilt through _reparse_request_bytes ONCE
                # (the same path a manual pending-edit takes) if any of them
                # actually changed something - that keeps every downstream
                # branch, including wire-preserving passthrough (which reads
                # req_raw/req_body directly), in sync with the replacement.
                if self._auto_replace_rules:
                    ar_path, query_changed = apply_auto_replace_query_rules(
                        self._auto_replace_rules, host, path
                    )
                    ar_headers, header_changed = apply_auto_replace_header_rules(
                        self._auto_replace_rules, 'request', host, ar_path, req_headers
                    )
                    req_plain = _decompress_body(req_body_raw, ar_headers)
                    req_replaced, body_changed = apply_auto_replace_rules(
                        self._auto_replace_rules, 'request', host, ar_path, req_plain
                    )
                    req_changed = query_changed or header_changed or body_changed
                    if req_changed:
                        ar_req_line = req_first
                        if query_changed:
                            line_parts = req_first.split(b' ', 2)
                            line_parts[1] = ar_path.encode('ascii', errors='replace')
                            ar_req_line = b' '.join(line_parts)
                        rebuilt_request = _build_modified_request(
                            ar_req_line, ar_headers, req_replaced
                        )
                        reparsed_ar = await _reparse_request_bytes(rebuilt_request)
                        if reparsed_ar is not None:
                            req_raw, req_body = reparsed_ar
                            req_first, req_headers = req_raw.first_line, req_raw.headers
                            req_body_raw = req_body.payload
                            ar_parts = req_first.split(b' ', 2)
                            method = (
                                ar_parts[0].decode('ascii', errors='replace')
                                if ar_parts
                                else method
                            )
                            path = (
                                ar_parts[1].decode('ascii', errors='replace')
                                if len(ar_parts) > 1
                                else path
                            )
                            if log_entry is not None:
                                log_entry['request_raw'] = _capture_request_preview(
                                    req_raw.raw_header_block, req_body_raw
                                )
                                log_entry['method'] = method
                                log_entry['path'] = path

                if request_has_trailers and (
                    not req_body.has_trailers
                    or req_raw.raw_header_block != original_request_headers
                    or req_body.wire != original_request_wire
                ):
                    msg = 'Cannot rewrite an HTTP request carrying chunked trailers'
                    raise ValueError(msg)

                response_writer.begin(
                    log_entry,
                    hold=self._intercept_all_hosts and self._intercept_matches(host, path),
                )
                is_batch = (
                    host == ASSET_DELIVERY_HOST
                    and method.upper() == 'POST'
                    and is_asset_batch_path(path)
                )
                is_v3_batch = is_batch and path.split('?', 1)[0].rstrip('/') == '/v3/assets/batch'
                v3_request_context = None
                replacements_tuple: _ReplacementMaps = (
                    self.texture_stripper.config_manager.get_all_replacements()
                    if host == ASSET_DELIVERY_HOST
                    else ({}, set(), {}, {})
                )
                if host == ASSET_DELIVERY_HOST and self._asset_trace.enabled:
                    self._asset_trace.rule_state(
                        replacements_tuple, self.texture_stripper.config_manager.enabled_configs
                    )
                batch_requires_hooks = is_batch and (
                    any(replacements_tuple)
                    or self.texture_stripper.has_filtered_replacements()
                    or self.texture_stripper.blocks_unsolicited_cdn
                    or self.cache_scraper.enabled
                    or self._asset_trace.enabled
                )
                batch_id = ''
                req_body_modified = req_body_raw
                scraper_body = req_body_raw
                bypass_custom_fflags = (
                    req_headers.get(_BROWSER_BYPASS_CUSTOM_FFLAGS_HEADER, b'').strip() == b'1'
                )
                gamejoin_flow: ProxyFlow | None = None
                profile_flow: ProxyFlow | None = None
                upstream_req_first = req_first
                upstream_req_headers = (
                    _without_internal_client_settings_headers(req_headers)
                    if bypass_custom_fflags
                    else req_headers
                )

                custom_fflag_request = (
                    host in CLIENT_SETTINGS_HOSTS
                    and custom_fflag_modifier_present
                    and custom_fflag_modifier.handles_path(path)
                    and not bypass_custom_fflags
                )
                custom_fflag_request_generation = (
                    custom_fflag_modifier.delivery_generation() if custom_fflag_request else None
                )
                custom_fflag_request_enabled = (
                    custom_fflag_request and custom_fflag_modifier.is_enabled()
                )
                cache = getattr(self, '_client_settings_local_cache', None)
                cache_key = (
                    client_settings_cache_key(host, path, method, req_headers, req_body_raw)
                    if (
                        cache is not None
                        and custom_fflag_request_enabled
                        and not request_has_trailers
                        and not self._intercept_all_hosts
                        and not self._auto_replace_rules
                    )
                    else None
                )
                if custom_fflag_request_enabled and custom_fflag_modifier.requires_fresh_response():
                    upstream_req_headers = _without_conditional_client_settings_headers(req_headers)

                # A local snapshot handles frame-rate polls. Only the first
                # request after each revalidation interval contacts Roblox.
                if cache_key is not None and cache is not None:
                    generation = custom_fflag_modifier.delivery_generation()
                    needs_signed_304 = (
                        b'if-modified-since' in req_headers and b'if-none-match' not in req_headers
                    )
                    if not cache.should_fetch(
                        cache_key, generation, need_upstream_304=needs_signed_304
                    ):
                        snapshot = cache.snapshot(cache_key, generation)
                        if snapshot is not None:
                            changed_snapshot = False
                            previous_snapshot = snapshot
                            desired_signature = tuple(
                                sorted(custom_fflag_modifier.runtime_flags().items())
                            )
                            if desired_signature != snapshot.signature:
                                (
                                    new_body,
                                    changed,
                                    new_encoding,
                                    new_signature,
                                ) = await modify_custom_fflag_response(
                                    path, snapshot.headers, snapshot.upstream_body
                                )
                                if new_signature == desired_signature:
                                    encoding = (
                                        new_encoding
                                        if changed
                                        else snapshot.headers.get(b'content-encoding')
                                    )
                                    new_etag, new_response = make_local_client_settings_response(
                                        new_body, encoding, snapshot.status_line, snapshot.headers
                                    )
                                    snapshot = replace(
                                        snapshot,
                                        delivered_body=new_body,
                                        encoding=encoding,
                                        signature=new_signature,
                                        etag=new_etag,
                                        response=new_response,
                                    )
                                    changed_snapshot = True
                                else:
                                    snapshot = None
                            if snapshot is not None:
                                reply, has_body = local_client_settings_reply(
                                    snapshot, req_headers, force_body=changed_snapshot
                                )
                                # Long-poll unchanged cached responses even when Roblox
                                # requests an unconditional HTTP 200 every frame
                                # A stale conditional validator still gets a full 200
                                has_validator = bool(
                                    req_headers.get(b'if-none-match')
                                    or req_headers.get(b'if-modified-since')
                                )
                                hold_unchanged = not changed_snapshot and (
                                    not has_validator
                                    or client_settings_validator_matches(snapshot, req_headers)
                                )
                                if hold_unchanged:
                                    hold_outcome = await wait_for_client_settings_change(
                                        snapshot.signature,
                                        generation,
                                        lambda: tuple(
                                            sorted(custom_fflag_modifier.runtime_flags().items())
                                        ),
                                        custom_fflag_modifier.delivery_generation,
                                        response_writer.is_closing,
                                        change_signal=custom_fflag_modifier.change_signal,
                                        max_hold_seconds=self._client_settings_max_hold_seconds,
                                    )
                                    if hold_outcome == ClientSettingsHoldOutcome.EXPIRED:
                                        custom_fflag_modifier.check_external_settings_changes()
                                        if (
                                            tuple(
                                                sorted(
                                                    custom_fflag_modifier.runtime_flags().items()
                                                )
                                            )
                                            != snapshot.signature
                                        ):
                                            hold_outcome = ClientSettingsHoldOutcome.CHANGED
                                    if hold_outcome in {
                                        ClientSettingsHoldOutcome.RESTARTED,
                                        ClientSettingsHoldOutcome.DISCONNECTED,
                                    }:
                                        break
                                    if hold_outcome == ClientSettingsHoldOutcome.CHANGED:
                                        if not custom_fflag_modifier.is_enabled():
                                            break
                                        desired_signature = tuple(
                                            sorted(custom_fflag_modifier.runtime_flags().items())
                                        )
                                        (
                                            hold_body,
                                            hold_modified,
                                            hold_encoding,
                                            hold_signature,
                                        ) = await modify_custom_fflag_response(
                                            path, snapshot.headers, snapshot.upstream_body
                                        )
                                        if (
                                            hold_signature == desired_signature
                                            and custom_fflag_modifier.delivery_generation()
                                            == generation
                                        ):
                                            encoding = (
                                                hold_encoding
                                                if hold_modified
                                                else snapshot.headers.get(b'content-encoding')
                                            )
                                            hold_etag, hold_response = (
                                                make_local_client_settings_response(
                                                    hold_body,
                                                    encoding,
                                                    snapshot.status_line,
                                                    snapshot.headers,
                                                )
                                            )
                                            snapshot = replace(
                                                snapshot,
                                                delivered_body=hold_body,
                                                encoding=encoding,
                                                signature=hold_signature,
                                                etag=hold_etag,
                                                response=hold_response,
                                            )
                                            reply = hold_response
                                            has_body = True
                                            changed_snapshot = True
                                    if response_writer.is_closing():
                                        break
                                response_writer.write(reply)
                                try:
                                    await response_writer.drain()
                                except ConnectionResetError, BrokenPipeError, OSError:
                                    break
                                if custom_fflag_modifier.delivery_generation() == generation:
                                    if has_body:
                                        custom_fflag_modifier.note_response_success(
                                            snapshot.signature, generation=generation
                                        )
                                    if changed_snapshot:
                                        cache.update_render(cache_key, previous_snapshot, snapshot)
                                if not _keep_alive(req_first, req_headers):
                                    break
                                continue
                    else:
                        cache.note_fetch_attempt(cache_key)
                    # Preserve native conditional requests during periodic
                    # revalidation, but fetch a complete representation for
                    # a new session or a pending custom-flag change
                    if (
                        not needs_signed_304
                        or cache.snapshot(cache_key, generation) is None
                        or custom_fflag_modifier.requires_fresh_response()
                    ):
                        upstream_req_headers = _without_conditional_client_settings_headers(
                            req_headers
                        )

                direct_id_rewritten = False
                # Unbatched requests bypass batch removal and URL routing, so
                # apply both here instead of letting the original through
                direct_route: tuple[str, str] | None = None
                if (
                    host == ASSET_DELIVERY_HOST
                    and not is_batch
                    and method.upper() in {'GET', 'HEAD'}
                    and is_direct_asset_path(path)
                    and not request_has_trailers
                ):
                    direct_action = self.texture_stripper.direct_asset_action(
                        path, replacements_tuple
                    )
                    if direct_action is not None and direct_action[0] == 'remove':
                        self._note_asset_traffic()
                        removed_id = direct_asset_id(path) or '?'
                        self.texture_stripper.log_removals([removed_id], unbatched=True)
                        response_writer.write(
                            _make_local_response(
                                404,
                                json.dumps(
                                    {'errors': [REMOVED_ASSET_ERROR]}, separators=(',', ':')
                                ).encode(),
                            )
                        )
                        await response_writer.drain()
                        if not _keep_alive(req_first, req_headers):
                            break
                        continue
                    direct_route = direct_action
                    updated_path = self.texture_stripper.rewrite_direct_asset_id(
                        path, replacements_tuple
                    )
                    if updated_path != path:
                        parts = req_first.split(b' ', 2)
                        if len(parts) == 3:
                            upstream_req_first = (
                                parts[0] + b' ' + updated_path.encode('ascii') + b' ' + parts[2]
                            )
                            direct_id_rewritten = True
                            original_asset = direct_asset_id(path) or ''
                            new_asset = direct_asset_id(updated_path) or ''
                            log_buffer.log(
                                'Replacer',
                                f'Replaced {original_asset} -> {new_asset} (unbatched)',
                            )

                if host == ASSET_DELIVERY_HOST or host in CDN_HOSTS:
                    self._note_asset_traffic()
                    self._asset_trace.request(
                        host, method, path, replacements_tuple, rewritten=direct_id_rewritten
                    )

                # ── TextureStripper: CDN short-circuit (replace before upstream) ──
                (
                    short_circuit,
                    short_circuit_handled,
                    short_circuit_keep_alive,
                ) = await handle_cdn_short_circuit(path, req_first, req_headers)
                if short_circuit_handled:
                    if not short_circuit_keep_alive:
                        break
                    continue

                # Avoid JSON decoding and rebuilding for unmodified batches
                # The scraper and asset trace still receive full batches when
                # enabled, even if no replacement rules are active
                if is_batch and not batch_requires_hooks:
                    if not await ensure_upstream(path):
                        break
                    cast('asyncio.StreamWriter', up_writer).write(
                        req_raw.raw_header_block + req_body.wire
                    )
                # Modify batch request body if needed
                elif is_batch:
                    if request_has_trailers:
                        msg = 'Cannot process asset batches carrying chunked trailers'
                        raise ValueError(msg)
                    # Only rewrite encodings that were decoded successfully
                    content_encoding = req_headers.get(b'content-encoding', b'').strip().lower()
                    supported_encoding = content_encoding in {b'', b'identity', b'gzip', b'zstd'}
                    req_body_plain = (
                        _decompress_body(req_body_raw, req_headers)
                        if supported_encoding
                        else req_body_raw
                    )
                    decoded = supported_encoding and (
                        content_encoding not in {b'gzip', b'zstd'} or req_body_plain != req_body_raw
                    )
                    # Normalize the V3 request only for the add-on hooks;
                    # preserve its exact nested wire payload if unchanged
                    addon_request = req_body_plain
                    if decoded and is_v3_batch:
                        normalized = decode_v3_request(req_body_plain)
                        if normalized is None:
                            decoded = False
                        else:
                            addon_request, v3_request_context = normalized
                    # Unique ID for this specific batch request/response pair.
                    # Keyed into _pending as f'{batch_id}_{req_id}' so parallel
                    # connections using the same req_id integers don't collide —
                    # the same root cause mitmproxy solved with its flow_id prefix.
                    batch_id = uuid.uuid4().hex
                    pending_batches.add(batch_id)
                    # Run synchronously — process_batch_request is pure Python (JSON parse +
                    # dict ops), not I/O bound. Using run_in_executor here introduced a gap:
                    # the await released the event loop, the CDN coroutine ran, saw empty
                    # _pending, skipped the wait, and forwarded unreplaced assets. Running
                    # synchronously ensures _pending is populated before any CDN coroutine
                    # can check has_pending().
                    if decoded:
                        req_body_modified, scraper_body = (
                            texture_batch_processor.process_batch_request(
                                addon_request,
                                req_headers,
                                replacements_tuple,
                                batch_id,
                            )
                        )
                        self._asset_trace.batch(
                            addon_request, req_body_modified, replacements_tuple
                        )
                        if is_v3_batch:
                            # Removed V3 requests are answered in V3's own error schema
                            self.texture_stripper.mark_v3_batch(batch_id)
                    else:
                        # A pass-through must preserve compression, even when we
                        # cannot inspect a dictionary-compressed or future format
                        req_body_modified = req_body_raw
                        scraper_body = req_body_raw
                        if any(replacements_tuple):
                            if not supported_encoding:
                                encoding_name = content_encoding.decode(errors='replace')
                                reason = f'unsupported content-encoding {encoding_name}'
                            elif req_body_plain == req_body_raw and content_encoding in {
                                b'gzip',
                                b'zstd',
                            }:
                                reason = 'request body could not be decompressed'
                            else:
                                reason = 'unrecognized V3 request envelope'
                            _log_batch_passthrough(reason)
                    if (
                        decoded
                        and _is_empty_json_array(req_body_modified)
                        and not _is_empty_json_array(addon_request)
                    ):
                        removed_items = self.texture_stripper.take_removed_response_items(batch_id)
                        empty_body = json.dumps(
                            {'assets': removed_items} if is_v3_batch else removed_items,
                            separators=(',', ':'),
                        ).encode()
                        finish_batch(batch_id)
                        response_writer.write(_make_local_response(200, empty_body))
                        await response_writer.drain()
                        if not _keep_alive(req_first, req_headers):
                            break
                        continue
                    if not await ensure_upstream(path):
                        break
                    if not decoded or req_body_modified == addon_request:
                        # Preserve the original compressed or chunked bytes
                        cast('asyncio.StreamWriter', up_writer).write(
                            req_raw.raw_header_block + req_body.wire
                        )
                    else:
                        outgoing_body = (
                            encode_v3_request(req_body_modified, v3_request_context)
                            if v3_request_context is not None
                            else req_body_modified
                        )
                        if outgoing_body is None:
                            msg = 'Asset batch request could not be rebuilt as V3'
                            raise ValueError(msg)
                        cast('asyncio.StreamWriter', up_writer).write(
                            _build_modified_request(req_first, req_headers, outgoing_body)
                        )
                elif host == GAMEJOIN_HOST:
                    # Module interceptors may modify or locally drop gamejoin requests.
                    gamejoin_flow, gamejoin_action = await forward_gamejoin_request(
                        path, req_raw, req_body, req_body_raw
                    )
                    if gamejoin_action == 'break':
                        break
                    if gamejoin_action == 'continue':
                        continue
                elif _is_module_api_request(host, path) and self._module_interceptors:
                    req_body_plain_ = _decompress_body(req_body_raw, req_headers)
                    if not await ensure_upstream(path):
                        break
                    profile_flow = ProxyFlow(req_first, req_headers, req_body_plain_, host)
                    if self._preserve_unmodified_wire_for_host(host):
                        cast('asyncio.StreamWriter', up_writer).write(
                            req_raw.raw_header_block + req_body.wire
                        )
                    else:
                        cast('asyncio.StreamWriter', up_writer).write(
                            _reassemble_raw_request(req_first, req_headers, req_body_raw)
                        )
                else:
                    # Forward request as-is.
                    if request_has_trailers and (
                        upstream_req_first != req_first or upstream_req_headers is not req_headers
                    ):
                        msg = 'Cannot alter HTTP request headers carrying chunked trailers'
                        raise ValueError(msg)
                    if not await ensure_upstream(path):
                        break
                    if (
                        (self._preserve_unmodified_wire_for_host(host) or request_has_trailers)
                        and upstream_req_first == req_first
                        and upstream_req_headers is req_headers
                    ):
                        cast('asyncio.StreamWriter', up_writer).write(
                            req_raw.raw_header_block + req_body.wire
                        )
                    else:
                        cast('asyncio.StreamWriter', up_writer).write(
                            _reassemble_raw_request(
                                upstream_req_first, upstream_req_headers, req_body_raw
                            )
                        )

                try:
                    await cast('asyncio.StreamWriter', up_writer).drain()
                except ConnectionResetError, BrokenPipeError, OSError:
                    break

                # Forward provisional responses without completing the request
                while True:
                    resp_result = await _read_headers_raw(cast('asyncio.StreamReader', up_reader))
                    if resp_result is None:
                        break
                    status_code = _parse_status_code(resp_result.first_line)
                    if not 100 <= status_code < 200 or status_code == 101:
                        break
                    if not (sent_continue_locally and status_code == 100):
                        writer.write(resp_result.raw_header_block)
                        await writer.drain()
                if resp_result is None:
                    break
                resp_raw = resp_result
                resp_first, resp_headers = resp_raw.first_line, resp_raw.headers
                status_code = _parse_status_code(resp_first)
                if status_code == 304 and cache_key is not None and cache is not None:
                    # Unsigned upstream 304s cannot prime local replay: Roblox
                    # would repeatedly rewrite its cache without a signature
                    signed_304 = bool(resp_headers.get(b'x-signature-ed25519'))
                    cache.note_not_modified(
                        cache_key,
                        custom_fflag_modifier.delivery_generation(),
                        resp_raw.raw_header_block if signed_304 else None,
                    )
                if status_code == 101:
                    # After Switching Protocols the connection is no longer HTTP
                    response_writer.write(resp_raw.raw_header_block)
                    await response_writer.drain()
                    await response_writer.flush_pending_response()
                    await _relay_upgraded_streams(
                        reader,
                        writer,
                        cast('asyncio.StreamReader', up_reader),
                        cast('asyncio.StreamWriter', up_writer),
                    )
                    return
                response_has_body = (
                    method.upper() != 'HEAD'
                    and status_code not in {204, 304}
                    and not 100 <= status_code < 200
                )
                close_delimited = (
                    response_has_body
                    and b'content-length' not in resp_headers
                    and b'transfer-encoding' not in resp_headers
                )
                # Unmodified CDN and direct asset responses can be large. Forward
                # Each chunk arrives immediately instead of buffering the entire response
                # before Roblox receives the headers or first body bytes
                # Keep the buffered path whenever hooks, logging/interception,
                # or response rewriting need to inspect the complete payload
                cdn_passthrough = host in CDN_HOSTS and short_circuit is None
                asset_passthrough = (
                    host == ASSET_DELIVERY_HOST
                    and not batch_requires_hooks
                    and not direct_id_rewritten
                    and direct_route is None
                    # Unsolicited blocking must see every location in direct JSON answers
                    and not self.texture_stripper.blocks_unsolicited_cdn
                )
                can_stream_passthrough = (
                    (cdn_passthrough or asset_passthrough)
                    and not self.cache_scraper.enabled
                    and not self._auto_replace_rules
                    and not self._intercept_all_hosts
                    and getattr(writer, 'supports_incremental_responses', True)
                    and status_code < 400
                )
                if can_stream_passthrough:
                    body_size = await _relay_unmodified_response_body(
                        cast('asyncio.StreamReader', up_reader),
                        response_writer,
                        resp_headers,
                        resp_raw.raw_header_block,
                        response_has_body=response_has_body,
                    )
                    self._asset_trace.response(
                        host,
                        path,
                        status_code,
                        body_size,
                        location=resp_headers.get(b'location'),
                    )
                    note_upstream_location(
                        path,
                        status_code,
                        resp_headers,
                        b'',
                        id_rewritten=direct_id_rewritten,
                        rerouted=direct_route is not None,
                    )
                    if (
                        close_delimited
                        or not _keep_alive(req_first, req_headers)
                        or not _keep_alive(resp_first, resp_headers)
                    ):
                        break
                    continue

                if not response_has_body:
                    # HEAD, 1xx, 204 and 304 have no body even with Content-Length
                    resp_body = RawBody(wire=b'', payload=b'', was_chunked=False)
                elif close_delimited:
                    # HTTP/1 responses without framing end at upstream EOF
                    payload = await _read_http_body_to_eof(cast('asyncio.StreamReader', up_reader))
                    resp_body = RawBody(wire=payload, payload=payload, was_chunked=False)
                else:
                    resp_body = await _read_body_wire(
                        cast('asyncio.StreamReader', up_reader), resp_headers
                    )
                resp_body_raw = resp_body.payload
                upstream_settings_body = resp_body_raw

                custom_fflag_response_enabled = (
                    custom_fflag_request and custom_fflag_modifier.is_enabled()
                )
                if custom_fflag_response_enabled and status_code >= 400:
                    custom_fflag_modifier.log_response_failure(
                        'upstream-http',
                        f'ClientSettings upstream returned HTTP {status_code}; response left unchanged',
                    )
                elif (
                    custom_fflag_response_enabled and 200 <= status_code < 300 and not resp_body_raw
                ):
                    custom_fflag_modifier.log_response_failure(
                        'empty-success',
                        f'ClientSettings upstream returned HTTP {status_code} with an empty body; '
                        'response left unchanged',
                    )
                if host == GAMEJOIN_HOST and 200 <= status_code < 400:
                    self._note_gamejoin_traffic()
                if status_code in {400, 429} and host in {
                    ASSET_DELIVERY_HOST,
                    *CDN_HOSTS,
                }:
                    ct = resp_headers.get(b'content-type', b'').decode('ascii', errors='replace')
                    retry_after = resp_headers.get(b'retry-after', b'').decode(
                        'ascii', errors='replace'
                    )
                    preview = resp_body_raw[:300].decode('utf-8', errors='replace')
                    preview = preview.replace('\r', ' ').replace('\n', ' ')
                    log_buffer.log(
                        'Proxy',
                        f'Upstream HTTP {status_code} from {host}{path[:180]} '
                        f'content-type={ct or "unknown"} body={len(resp_body_raw)} bytes '
                        f'retry-after={retry_after or "none"} preview={preview!r}',
                    )
                elif status_code >= 400 and host in {
                    ASSET_DELIVERY_HOST,
                    GAMEJOIN_HOST,
                    *CDN_HOSTS,
                }:
                    ct = resp_headers.get(b'content-type', b'').decode('ascii', errors='replace')
                    snippet = _body_log_snippet(resp_body_raw)
                    snippet_text = f' snippet={snippet}' if snippet else ''
                    log_buffer.log(
                        'Proxy',
                        f'Upstream HTTP {status_code} from {host}{path[:180]} '
                        f'content-type={ct or "unknown"} body={len(resp_body_raw)} bytes{snippet_text}',
                    )

                self._asset_trace.response(
                    host,
                    path,
                    status_code,
                    len(resp_body_raw),
                    location=resp_headers.get(b'location'),
                )
                if not is_batch:
                    note_upstream_location(
                        path,
                        status_code,
                        resp_headers,
                        _decompress_body(resp_body_raw, resp_headers)
                        if host == ASSET_DELIVERY_HOST
                        and not direct_id_rewritten
                        and 200 <= status_code < 300
                        else b'',
                        id_rewritten=direct_id_rewritten,
                        rerouted=direct_route is not None,
                    )

                # Determine if we need to modify the response body
                # We only modify if: solidmodel injection is requested.
                # All other responses are forwarded raw (preserving content-encoding).
                response_modified = False
                modified_content_encoding: bytes | None = None
                custom_fflag_delivered_signature: tuple[tuple[str, str], ...] | None = None
                # A filtered CDN-URL replacement answers with a redirect instead
                filtered_redirect: bytes | None = None

                if batch_requires_hooks:
                    # Batch response: forward raw to Roblox, decompress only for addon hooks
                    resp_body_plain = _decompress_body(resp_body_raw, resp_headers)
                    # Addon hooks must use req_body_modified (what we actually sent to
                    # upstream), NOT req_body_raw. The upstream response is index-aligned
                    # with the modified request. If assets were removed by process_batch_request
                    # (strip_textures, removal rules), using req_body_raw causes every index
                    # after a removed item to map to the wrong response item, producing wrong
                    # assetTypeId values (the root cause of SolidModel/Mesh being typed as Image).
                    # V3 wraps its per-asset results inside {"assets": [...]}
                    # Preserve the original envelope if any response URL changes
                    response_context = None
                    if is_v3_batch and v3_request_context is not None:
                        normalized_response = decode_v3_response(resp_body_plain)
                        if normalized_response is not None:
                            resp_body_plain, response_context = normalized_response
                    can_process_batch = not is_v3_batch or (
                        v3_request_context is not None and response_context is not None
                    )
                    try:
                        rewritten_batch = (
                            texture_batch_processor.process_batch_response(
                                req_body_modified, resp_body_plain, req_headers, batch_id
                            )
                            if can_process_batch
                            and not resp_body.has_trailers
                            and 200 <= status_code < 300
                            else None
                        )
                    finally:
                        # Clear orphan IDs on HTTP errors, malformed responses,
                        # and partial batches as well as successful responses
                        finish_batch(batch_id)
                    if can_process_batch and self.cache_scraper.enabled:
                        self.cache_scraper.process_batch_response(scraper_body, resp_body_plain)
                    if rewritten_batch is not None and rewritten_batch != resp_body_plain:
                        if response_context is not None:
                            rebuilt_response = encode_v3_response(rewritten_batch, response_context)
                            if rebuilt_response is None:
                                msg = 'Asset batch response could not be rebuilt as V3'
                                raise ValueError(msg)
                            resp_body_raw = rebuilt_response
                        else:
                            resp_body_raw = rewritten_batch
                        response_modified = True

                elif host == ASSET_DELIVERY_HOST and not is_batch:
                    # Non-batch assetdelivery response (confirmed rare/non-existent
                    # in practice for TexturePack sub-assets after dedup fix).
                    # Still wire up the scraper hook as a fallback.
                    if self.cache_scraper.enabled:
                        resp_body_plain_nb = _decompress_body(resp_body_raw, resp_headers)
                        resp_status_code = _parse_status_code(resp_first)
                        resp_location = resp_headers.get(b'location', b'').decode(
                            'ascii', errors='replace'
                        )
                        if resp_body_plain_nb:
                            self.cache_scraper.process_direct_asset_response(
                                path,
                                resp_status_code,
                                resp_location,
                                resp_body_plain_nb,
                                resp_headers.get(b'content-type', b'').decode(
                                    'ascii', errors='replace'
                                ),
                            )
                    # Point the endpoint's CDN location at the local/CDN replacement
                    if (
                        direct_route is not None
                        and 200 <= status_code < 400
                        and not resp_body.has_trailers
                    ):
                        direct_location = (
                            resp_headers.get(b'location', b'').decode('ascii', errors='replace')
                            if 300 <= status_code < 400
                            else ''
                        )
                        direct_body = _decompress_body(resp_body_raw, resp_headers)
                        new_location, new_body = (
                            self.texture_stripper.rewrite_direct_asset_response(
                                path, direct_route, direct_location, direct_body
                            )
                        )
                        if new_location is not None:
                            resp_headers = {**resp_headers, b'location': new_location.encode()}
                            resp_body_raw = direct_body
                            response_modified = True
                        elif new_body is not None:
                            resp_body_raw = new_body
                            response_modified = True

                elif host in CDN_HOSTS:
                    # A partial, bodyless, or trailer-bearing response is not a
                    # complete original asset: do not evaluate its filters
                    cdn_route = (
                        None
                        if short_circuit is not None
                        and short_circuit[0] == 'filtered'
                        and (status_code != 200 or resp_body.has_trailers)
                        else short_circuit
                    )
                    resp_body_raw, response_modified, filtered_redirect = await modify_cdn_response(
                        path, resp_headers, resp_body_raw, cdn_route
                    )

                elif custom_fflag_response_enabled and 200 <= status_code < 300 and resp_body_raw:
                    (
                        resp_body_raw,
                        response_modified,
                        modified_content_encoding,
                        custom_fflag_delivered_signature,
                    ) = await modify_custom_fflag_response(path, resp_headers, resp_body_raw)

                if (
                    host == GAMEJOIN_HOST
                    and gamejoin_flow is not None
                    and self._module_interceptors
                ):
                    resp_body_plain_ = _decompress_body(resp_body_raw, resp_headers)
                    gamejoin_flow.response = _FlowResponse(resp_first, resp_body_plain_)
                    for interceptor in list(self._module_interceptors):
                        _call_module_interceptor(interceptor, gamejoin_flow, response=True)
                    gamejoin_response = _flow_response_after_callbacks(gamejoin_flow)
                    if (
                        gamejoin_response is not None
                        and gamejoin_response.content != resp_body_plain_
                    ):
                        resp_body_raw = gamejoin_response.content
                        response_modified = True
                elif (
                    host in MODULE_API_HOSTS
                    and profile_flow is not None
                    and self._module_interceptors
                ):
                    resp_body_plain_ = _decompress_body(resp_body_raw, resp_headers)
                    profile_flow.response = _FlowResponse(resp_first, resp_body_plain_)
                    for interceptor in list(self._module_interceptors):
                        _call_module_interceptor(interceptor, profile_flow, response=True)
                    profile_response = _flow_response_after_callbacks(profile_flow)
                    if (
                        profile_response is not None
                        and profile_response.content != resp_body_plain_
                    ):
                        resp_body_raw = profile_response.content
                        response_modified = True

                # Auto Replace runs last, on whatever body is about to be
                # sent (Fleasion's own feature processing above included) -
                # skipped for a dcz-recompressed ClientSettings body since
                # that's already a specific binary encoding, not something a
                # text/regex replace should touch.
                if self._auto_replace_rules and modified_content_encoding != b'dcz':
                    resp_headers, resp_header_changed = apply_auto_replace_header_rules(
                        self._auto_replace_rules, 'response', host, path, resp_headers
                    )
                    resp_plain = (
                        resp_body_raw
                        if response_modified
                        else _decompress_body(resp_body_raw, resp_headers)
                    )
                    resp_replaced, resp_body_changed = apply_auto_replace_rules(
                        self._auto_replace_rules, 'response', host, path, resp_plain
                    )
                    if resp_header_changed or resp_body_changed:
                        # Whenever EITHER changed, resp_body_raw must end up
                        # as plain (decompressed) bytes - modified_content_encoding
                        # is about to be cleared, so whatever's sent must
                        # actually match "no content-encoding" being true.
                        resp_body_raw = resp_replaced if resp_body_changed else resp_plain
                        response_modified = True
                        modified_content_encoding = None
                        if (
                            custom_fflag_delivered_signature is not None
                            and not custom_fflag_modifier.body_carries_signature(
                                resp_body_raw, custom_fflag_delivered_signature
                            )
                        ):
                            custom_fflag_delivered_signature = None

                # Trailers may attest to the original body or headers
                if resp_body.has_trailers and response_modified:
                    msg = 'Cannot rewrite an HTTP response carrying chunked trailers'
                    raise ValueError(msg)

                # Forward response to Roblox
                cache_candidate: ClientSettingsSnapshot | None = None
                eligible_snapshot = (
                    cache_key is not None
                    and cache is not None
                    and custom_fflag_delivered_signature is not None
                )
                if filtered_redirect is not None:
                    outgoing_response = filtered_redirect
                elif (
                    eligible_snapshot
                    and may_cache_client_settings_response(
                        status_code, resp_headers, upstream_settings_body
                    )
                    and len(resp_body_raw) <= CLIENT_SETTINGS_MAX_SNAPSHOT_BYTES
                    and not resp_body.has_trailers
                ):
                    delivered_encoding = (
                        modified_content_encoding
                        if response_modified
                        else resp_headers.get(b'content-encoding')
                    )
                    etag, outgoing_response = make_local_client_settings_response(
                        resp_body_raw, delivered_encoding, resp_first, resp_headers
                    )
                    cache_candidate = ClientSettingsSnapshot(
                        status_line=resp_first,
                        headers=dict(resp_headers),
                        upstream_body=upstream_settings_body,
                        delivered_body=resp_body_raw,
                        encoding=delivered_encoding,
                        signature=cast(
                            'tuple[tuple[str, str], ...]', custom_fflag_delivered_signature
                        ),
                        generation=custom_fflag_request_generation or 0,
                        checked_at=time.monotonic(),
                        etag=etag,
                        response=outgoing_response,
                    )
                elif resp_body.has_trailers:
                    outgoing_response = resp_raw.raw_header_block + resp_body.wire
                elif response_modified:
                    outgoing_response = _build_modified_response(
                        resp_first,
                        resp_headers,
                        resp_body_raw,
                        content_encoding=modified_content_encoding,
                    )
                elif self._preserve_unmodified_wire_for_host(host):
                    outgoing_response = resp_raw.raw_header_block + resp_body.wire
                else:
                    outgoing_response = _reassemble_raw_response(
                        resp_first, resp_headers, resp_body_raw, bodyless=not response_has_body
                    )
                response_writer.write(outgoing_response)

                delivery_ack_deferred = False
                if custom_fflag_delivered_signature is not None:
                    delivered_signature = custom_fflag_delivered_signature
                    delivery_generation = custom_fflag_request_generation

                    def _ack_custom_fflag_delivery(
                        signature: tuple[tuple[str, str], ...] = delivered_signature,
                        generation: int | None = delivery_generation,
                    ) -> None:
                        custom_fflag_modifier.note_response_success(
                            signature,
                            generation=generation,
                        )

                    delivery_ack_deferred = response_writer.defer_delivery_acknowledgement(
                        _ack_custom_fflag_delivery
                    )

                try:
                    await response_writer.drain()
                except ConnectionResetError, BrokenPipeError, OSError:
                    break

                if custom_fflag_delivered_signature is not None and not delivery_ack_deferred:
                    custom_fflag_modifier.note_response_success(
                        custom_fflag_delivered_signature,
                        generation=custom_fflag_request_generation,
                    )
                if (
                    cache_candidate is not None
                    and cache is not None
                    and cache_key is not None
                    and not delivery_ack_deferred
                    and custom_fflag_request_generation
                    == custom_fflag_modifier.delivery_generation()
                ):
                    cache.store(cache_key, cache_candidate)

                if (
                    close_delimited
                    or not _keep_alive(req_first, req_headers)
                    or not _keep_alive(resp_first, resp_headers)
                ):
                    break

        try:
            await run_session_loop()
        finally:
            for unfinished_batch in tuple(pending_batches):
                finish_batch(unfinished_batch)
            with contextlib.suppress(Exception):
                await response_writer.flush_pending_response()
            if up_writer is not None:
                with contextlib.suppress(Exception):
                    up_writer.close()
