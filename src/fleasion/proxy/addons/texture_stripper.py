"""TextureStripper: batch request/response modifier and CDN redirect manager.

All cross-connection state is held at the class level (singleton dicts) behind a
threading.Lock so it is safely shared across all MITM thread-pool workers.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import struct
import time
import zlib
from collections import OrderedDict
from functools import partial
from itertools import batched
from pathlib import Path
from threading import Lock, Thread, Timer
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol, cast, overload
from urllib.parse import parse_qsl, urlparse, urlsplit
lazy import xml.etree.ElementTree as ET  # ruff: ignore[suspicious-xml-etree-import] - Writer only

lazy from defusedxml.ElementTree import fromstring as defused_fromstring

from fleasion.config.manager import ANIMATION_TYPE_KEYS
from fleasion.proxy.addons.learned_locations import LearnedAsset, location_key
from fleasion.proxy.addons.profile_picture_spoofer import is_pfp_route, lookup_local_image
from fleasion.proxy.asset_delivery import (
    batch_response_locations,
    direct_asset_id,
    is_direct_asset_path,
)
from fleasion.proxy.roblox_metadata import strip_roblox_metadata
from fleasion.utils import APP_CACHE_DIR, format_count, log_buffer
from fleasion.utils.http import http_download_to
from fleasion.utils.json_types import (
    JsonArray as _JsonList,
    JsonObject as _JsonObject,
    JsonValue as _JsonValue,
    as_json_array,
    as_json_object,
)
from fleasion.utils.replacement_filters import ALWAYS, FilteredRoute, choose_route
lazy from fleasion.cache.tools import orm_compositor, rgba_ktx2
lazy from fleasion.cache.tools.image_to_ktx2 import converter as image_to_ktx2
lazy from fleasion.cache.tools.solidmodel_converter import (
    converter as solidmodel_converter,
    csg_mesh,
    mesh_intermediary,
    obj_to_csg,
)
lazy from fleasion.cache.tools.solidmodel_converter.rbxm import serializer
lazy from fleasion.cache.tools.solidmodel_converter.rbxm.types import PropertyFormat, RbxProperty
lazy from fleasion.utils import anim_converter, r15_to_r6, rig_data
lazy from fleasion.utils.zstd import zstd_decompress_frame

if TYPE_CHECKING:
    from types import TracebackType

    from fleasion.cache.tools.solidmodel_converter.rbxm.types import RbxDocument
    from fleasion.config.manager import ConfigManager
    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.learned_locations import LearnedLocations
    from fleasion.utils.r15_to_r6 import JointMap, PartMap

type _BuildType = int | str | None
type _ReplacementKey = int | str
type _AnimRequiredRig = str | frozenset[str]
type _PendingValue = tuple[str, str]
type _AnimPendingValue = tuple[str, _AnimRequiredRig]
type _CdnMatch = tuple[str, str | _AnimPendingValue | tuple[FilteredRoute, ...]]
type _MipmapMode = Literal['color', 'normal', 'linear']

_SYNTHETIC_CDN_PATH_PREFIX = '/__fleasion__/asset/'
_SYNTHETIC_CDN_ROUTE_LIMIT = 8192
# Original-URL routes kept across repeat requests while durable routes are on
_STICKY_ROUTE_LIMIT = 8192
_SYNTHETIC_CDN_HOSTS = frozenset({'fts.rbxcdn.com', 'contentdelivery.roblox.com'})
_DIRECT_ASSET_FALLBACK_URL = 'https://assetdelivery.roblox.com/v1/asset?id={asset_id}'

# Removed batch entries are answered with a permanent per-request error. A
# silently missing entry reads as "No response from AD", a transient failure
# the client retries for as long as the asset stays referenced. The shapes
# below copy Roblox's own answers for an asset that does not exist
REMOVED_ASSET_ERROR: _JsonObject = {'code': 404, 'message': 'Request asset was not found'}
_REMOVED_V1_ERROR: _JsonObject = {**REMOVED_ASSET_ERROR, 'customErrorCode': 14}
_REMOVED_V3_ERROR: _JsonObject = {
    'code': 'ASSET_VERSION_NOT_FOUND',
    'message': 'Request asset was not found',
    'details': {'reason': 'ASSET_NOT_FOUND', 'additionalProperties': {}},
}
_REMOVAL_LOG_SAMPLE = 8
_REMOVAL_REPEAT_LOG_SECONDS = 60.0
_REPORTED_REMOVALS_LIMIT = 4096

# Original CDN locations handed to the client this session
_ISSUED_LOCATION_LIMIT = 65536
# Only the asset CDN is blocked; contentdelivery may serve the URL lists themselves
_UNSOLICITED_BLOCK_HOSTS = frozenset({'fts.rbxcdn.com'})
_UNSOLICITED_LOG_SECONDS = 30.0
# Rule targets looked up per run to learn their original CDN files
_PRELEARN_LIMIT = 4096
# Entries per V3 batch the proxy sends to learn rule targets
_PRELEARN_BATCH_SIZE = 50
# Seconds to wait for config edits to settle before learning new rule targets
_PRELEARN_DEBOUNCE_SECONDS = 2.0
# V3 per-asset errors that will not go away on a retry. INVALID_REQUEST is
# left out: it blames the request, not the asset
_UNAVAILABLE_V3_ERRORS = frozenset(
    {'ASSET_NOT_FOUND', 'ASSET_VERSION_NOT_FOUND', 'NOT_FOUND', 'PERMISSION_DENIED'}
)
# Roblox asset IDs are signed 64-bit; larger rule keys are typos
_MAX_ASSET_ID = 2**63 - 1
# Batch entry fields that identify one request rather than how assets are asked for
_TEMPLATE_EXCLUDED_FIELDS = frozenset({'assetId', 'requestId'})
_SOLIDMODEL_TYPE_ID = 39
_TEXTUREPACK_TYPE_ID = 63
# Replacement files that must be converted before they can be served directly
_CONVERTED_REPLACEMENT_SUFFIXES = frozenset({'.obj', '.bin', '.rbxmx'})


def _env_flag(name: str) -> bool | None:
    """Read an explicit on/off environment switch, or None when it is unset."""
    value = os.environ.get(name, '').strip().lower()
    if value in {'1', 'true', 'yes', 'on'}:
        return True
    if value in {'0', 'false', 'no', 'off'}:
        return False
    return None


def _synthetic_path_part(value: object) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value)
    if isinstance(value, str) and value.isdigit():
        return value
    return '-'


# Keys link tokens to this run, so a restarted proxy never reissues a token
# that Roblox has already cached for different content
_SYNTHETIC_TOKEN_KEY = secrets.token_bytes(32)


def _route_fingerprint(kind: str, target: str) -> str:
    """Identify what a route serves, including edits to a local file in place."""
    if kind != 'local':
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
    route: tuple[str, str] | None = None,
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
    fields = (
        f'{_synthetic_path_part(asset_id)}/{_synthetic_path_part(map_index)}/'
        f'{_synthetic_path_part(type_id)}'
    )
    if route is None:
        token = secrets.token_hex(16)
    else:
        payload = f'{generation}|{fields}|{_route_fingerprint(*route)}'.encode()
        token = hmac.new(_SYNTHETIC_TOKEN_KEY, payload, hashlib.sha256).hexdigest()[:32]
    return f'{_SYNTHETIC_CDN_PATH_PREFIX}{token}/{fields}'


def _parse_synthetic_cdn_path(path: str) -> tuple[int, int | None, int | None] | None:
    """Return the asset, slot, and type fields of a self-describing synthetic path."""
    route = path.split('?', 1)[0]
    if not route.startswith(_SYNTHETIC_CDN_PATH_PREFIX):
        return None
    parts = route.removeprefix(_SYNTHETIC_CDN_PATH_PREFIX).split('/')
    if len(parts) != 4 or not parts[1].isdigit():
        return None
    slot = int(parts[2]) if parts[2].isdigit() else None
    type_id = int(parts[3]) if parts[3].isdigit() else None
    return int(parts[1]), slot, type_id


def is_synthetic_cdn_request(host: str, path: str) -> bool:
    """Identify proxy-owned CDN paths, including stale or malformed tokens."""
    route = path.split('?', 1)[0]
    return host.lower() in _SYNTHETIC_CDN_HOSTS and (
        route.startswith(_SYNTHETIC_CDN_PATH_PREFIX) or is_pfp_route(host, route)
    )


def _take_route[V](routes: dict[str, V], key: str, *, sticky: bool) -> V | None:
    """Read a route, consuming it unless it must survive repeat requests."""
    if key not in routes:
        return None
    value = routes.pop(key)
    if sticky:
        # Re-insert to keep the most recently used routes when trimming
        routes[key] = value
    return value


def _trim_oldest[V](routes: dict[str, V], limit: int) -> None:
    while len(routes) > limit:
        del routes[next(iter(routes))]


def _synthetic_cdn_host(url: str) -> str | None:
    """Require a trusted CDN HTTPS origin for a synthetic response URL."""
    try:
        location = urlsplit(url)
        if location.scheme != 'https' or location.hostname not in _SYNTHETIC_CDN_HOSTS:
            return None
        if location.username is not None or location.password is not None:
            return None
        if location.port not in {None, 443} or location.fragment:
            return None
    except ValueError:
        return None
    return location.hostname


_MIPMAP_MODES: dict[int | None, _MipmapMode] = {
    None: 'color',
    0: 'color',
    1: 'normal',
    2: 'linear',
}


class _CacheManagerLike(Protocol):
    def get_texturepack_slot_path(self, asset_id: str | int, slot: int) -> Path: ...


class _CacheScraperLike(Protocol):
    @property
    def cache_manager(self) -> _CacheManagerLike: ...

    def prefetch_texpack_layout(self, parent_id: int) -> None: ...
    def get_roblosecurity(self, *, wait: bool = False) -> str | None: ...
    def fetch_asset_with_place_id_retry(
        self,
        asset_id: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes | None, int | None]: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        return_status: Literal[False] = False,
    ) -> bytes | None: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        return_status: Literal[True],
    ) -> tuple[bytes | None, int | None]: ...

    def https_post_json(
        self,
        hostname: str,
        path: str,
        body: bytes,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> bytes | None: ...


class _DynamicBoundaryError(RuntimeError):
    """Wrap failures from optional/dynamically loaded integration boundaries."""


class _DynamicBoundary:
    """Re-raise any failure inside the block as `_DynamicBoundaryError`.

    Converters, lazily imported tools and the scraper are best effort, so
    callers catch one error type for whatever they raise. That includes a
    lazy import that fails to resolve on first use.
    """

    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if isinstance(exc, Exception):
            raise _DynamicBoundaryError(str(exc)) from exc


_dynamic_boundary = _DynamicBoundary()


_BEST_EFFORT_ERRORS = (
    _DynamicBoundaryError,
    OSError,
    TypeError,
    ValueError,
    EOFError,
    OverflowError,
    struct.error,
    zlib.error,
)


def _scraper_get_roblosecurity(scraper: _CacheScraperLike, *, wait: bool = False) -> str | None:
    with _dynamic_boundary:
        return scraper.get_roblosecurity(wait=wait)


def _scraper_https_get(
    scraper: _CacheScraperLike,
    hostname: str,
    path: str,
    extra_headers: dict[str, str] | None = None,
) -> bytes | None:
    with _dynamic_boundary:
        return scraper.https_get(hostname, path, extra_headers=extra_headers)


def _scraper_https_post_json(
    scraper: _CacheScraperLike,
    hostname: str,
    path: str,
    body: bytes,
    extra_headers: dict[str, str] | None = None,
) -> bytes | None:
    with _dynamic_boundary:
        return scraper.https_post_json(hostname, path, body, extra_headers=extra_headers)


def _scraper_https_get_status(
    scraper: _CacheScraperLike,
    hostname: str,
    path: str,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes | None, int | None]:
    with _dynamic_boundary:
        return scraper.https_get(hostname, path, extra_headers=extra_headers, return_status=True)


def _scraper_fetch_asset_with_place_id_retry(
    scraper: _CacheScraperLike,
    asset_id: str,
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes | None, int | None]:
    with _dynamic_boundary:
        return scraper.fetch_asset_with_place_id_retry(asset_id, extra_headers=extra_headers)


def _zstd_decompress(data: bytes) -> bytes:
    with _dynamic_boundary:
        return zstd_decompress_frame(data, max_size=64 * 1024 * 1024)


def _deserialize_rbxm(data: bytes) -> RbxDocument:
    with _dynamic_boundary:
        return solidmodel_converter.deserialize_rbxm(data)


def _detect_csgmdl_version(data: bytes) -> int | None:
    with _dynamic_boundary:
        return csg_mesh.detect_csgmdl_version(data)


def _export_csg_mesh(obj_path: Path, *, version: int) -> bytes:
    with _dynamic_boundary:
        return obj_to_csg.export_csg_mesh(obj_path, version=version)


def _write_rbxm(doc: RbxDocument) -> bytes:
    with _dynamic_boundary:
        return serializer.write_rbxm(doc)


def _make_rbx_property(name: str, fmt_name: str, value: object) -> RbxProperty:
    with _dynamic_boundary:
        return RbxProperty(name=name, fmt=PropertyFormat[fmt_name], value=value)


def _mesh_file_to_cached_obj(path: Path) -> Path:
    with _dynamic_boundary:
        return mesh_intermediary.mesh_file_to_cached_obj(path)


def _bin_file_to_cached_obj(path: Path) -> Path:
    with _dynamic_boundary:
        return mesh_intermediary.bin_file_to_cached_obj(path)


def _rbxmx_file_to_cached_obj(path: Path) -> Path:
    with _dynamic_boundary:
        return mesh_intermediary.rbxmx_file_to_cached_obj(path)


def _is_binary_rbxm(data: bytes) -> bool:
    with _dynamic_boundary:
        return mesh_intermediary.is_binary_rbxm(data)


def _detect_rig(data: bytes) -> str:
    with _dynamic_boundary:
        return anim_converter.detect_rig(data)


def _rbxm_to_rbxmx(data: bytes) -> bytes:
    with _dynamic_boundary:
        return anim_converter.rbxm_to_rbxmx(data)


def _curve_anim_to_keyframe_xml(data: bytes) -> bytes:
    with _dynamic_boundary:
        return r15_to_r6.curve_anim_to_keyframe_xml(data)


def _sanitize_xml(data: bytes) -> str:
    with _dynamic_boundary:
        return r15_to_r6.sanitize_xml(data)


def _defused_xml_fromstring(data: bytes | str) -> ET.Element:
    with _dynamic_boundary:
        return defused_fromstring(data)


def _element_tree(root: ET.Element) -> ET.ElementTree[ET.Element]:
    with _dynamic_boundary:
        return ET.ElementTree(root)


def _rig_maps() -> tuple[PartMap, JointMap, PartMap, JointMap]:
    with _dynamic_boundary:
        return rig_data.R6_PARTS, rig_data.R6_JOINTS, rig_data.R15_PARTS, rig_data.R15_JOINTS


def _convert_keyframe(
    keyframe: ET.Element,
    *,
    target_rig: str,
    r6_parts: PartMap,
    r6_joints: JointMap,
    r15_parts: PartMap,
    r15_joints: JointMap,
) -> None:
    with _dynamic_boundary:
        if target_rig == 'R6':
            r15_to_r6.convert_keyframe_r15_to_r6(
                keyframe, r6_parts, r6_joints, r15_parts, r15_joints
            )
        else:
            r15_to_r6.convert_keyframe_r6_to_r15(
                keyframe, r6_parts, r6_joints, r15_parts, r15_joints
            )


def _keyframe_to_curve_anim(data: bytes) -> bytes:
    with _dynamic_boundary:
        return r15_to_r6.keyframe_to_curve_anim(data)


def _write_rig_converted_animation(data: bytes, out_path: Path, target_rig: str) -> None:
    xml_data = _rbxm_to_rbxmx(data) if data[:8] == b'<roblox!' else data
    if b'CurveAnimation' in xml_data:
        xml_data = _curve_anim_to_keyframe_xml(xml_data)

    root = _defused_xml_fromstring(_sanitize_xml(xml_data))
    etree = _element_tree(root)
    r6_parts, r6_joints, r15_parts, r15_joints = _rig_maps()
    sequence = root.find("Item[@class='KeyframeSequence']")
    if sequence is None:
        msg = 'No KeyframeSequence found'
        raise ValueError(msg)
    keyframes = sequence.findall("Item[@class='Keyframe']")
    if not keyframes:
        msg = 'No Keyframes found'
        raise ValueError(msg)

    for keyframe in keyframes:
        _convert_keyframe(
            keyframe,
            target_rig=target_rig,
            r6_parts=r6_parts,
            r6_joints=r6_joints,
            r15_parts=r15_parts,
            r15_joints=r15_joints,
        )
    etree.write(str(out_path), encoding='utf-8', xml_declaration=True)


def _write_curve_converted_animation(data: bytes, out_path: Path, target_rig: str) -> None:
    xml_data = _rbxm_to_rbxmx(data) if data[:10].startswith(b'<roblox!\x89\xff') else data
    if b'CurveAnimation' in xml_data:
        xml_data = _curve_anim_to_keyframe_xml(xml_data)

    src_rig = _detect_rig(xml_data)
    if src_rig not in {'unknown', target_rig}:
        root = _defused_xml_fromstring(_sanitize_xml(xml_data))
        sequence = root.find("Item[@class='KeyframeSequence']")
        if sequence is None:
            msg = 'No KeyframeSequence found after curve conversion'
            raise ValueError(msg)
        keyframes = sequence.findall("Item[@class='Keyframe']")
        if not keyframes:
            msg = 'No Keyframes found after curve conversion'
            raise ValueError(msg)
        r6_parts, r6_joints, r15_parts, r15_joints = _rig_maps()
        for keyframe in keyframes:
            _convert_keyframe(
                keyframe,
                target_rig=target_rig,
                r6_parts=r6_parts,
                r6_joints=r6_joints,
                r15_parts=r15_parts,
                r15_joints=r15_joints,
            )
        buffer = io.BytesIO()
        _element_tree(root).write(buffer, encoding='utf-8', xml_declaration=True)
        xml_data = buffer.getvalue()

    out_path.write_bytes(_keyframe_to_curve_anim(xml_data))


def _get_or_create_ktx2_from_image(
    path: Path,
    *,
    mipmap_mode: _MipmapMode = 'color',
) -> Path:
    with _dynamic_boundary:
        return image_to_ktx2.get_or_create_ktx2_from_image(path, mipmap_mode=mipmap_mode)


def _rgba8_ktx2_cache_version() -> bytes:
    with _dynamic_boundary:
        return rgba_ktx2.RGBA8_KTX2_CACHE_VERSION


def _read_rgba8_ktx2_levels(data: bytes) -> tuple[list[bytes], int, int] | None:
    with _dynamic_boundary:
        return rgba_ktx2.read_rgba8_ktx2_levels(data)


def _write_rgba8_ktx2(
    rgba: bytes,
    width: int,
    height: int,
    out_path: Path,
    *,
    mipmap_mode: _MipmapMode,
) -> None:
    with _dynamic_boundary:
        rgba_ktx2.write_rgba8_ktx2(rgba, width, height, out_path, mipmap_mode=mipmap_mode)


def _normalized_rgba8_ktx2_path(path: Path, *, mipmap_mode: _MipmapMode) -> Path:
    data = path.read_bytes()
    parsed = _read_rgba8_ktx2_levels(data)
    if parsed is None:
        return path
    levels, width, height = parsed
    if len(levels) > 1:
        return path

    digest = hashlib.md5(
        data + _rgba8_ktx2_cache_version() + mipmap_mode.encode('ascii'),
        usedforsecurity=False,
    ).hexdigest()[:16]
    out_path = APP_CACHE_DIR / f'{path.stem}_rgba8_{digest}.ktx2'
    if not out_path.exists():
        _write_rgba8_ktx2(
            levels[0],
            width,
            height,
            out_path,
            mipmap_mode=mipmap_mode,
        )
    return out_path


def _composite_orm(
    baseline: Path | None,
    channels: dict[str, Path | None],
    *,
    cache_dir: Path,
    normal_source: Path | None,
    normal_baseline: Path | None,
) -> str | None:
    with _dynamic_boundary:
        return orm_compositor.composite_orm(
            baseline,
            channels,
            cache_dir,
            normal_source=normal_source,
            normal_baseline=normal_baseline,
        )


def _mipmap_mode(map_index: int | None) -> _MipmapMode:
    return _MIPMAP_MODES.get(map_index, 'color')


def _read_replacement_bytes(path: Path) -> bytes | None:
    try:
        return strip_roblox_metadata(path, path.read_bytes())
    except OSError:
        return None


def _read_replacement_prefix(path: Path, size: int) -> bytes | None:
    if path.suffix.lower() in {'', '.bin'}:
        content = _read_replacement_bytes(path)
        return content[:size] if content is not None else None
    try:
        with path.open('rb') as source:
            return source.read(size)
    except OSError:
        return None


def _decode_request_entries(body: bytes) -> tuple[_JsonList, list[str]]:
    try:
        loaded = _loads(body)
    except TypeError, ValueError:
        return [], []
    if not isinstance(loaded, list):
        return [], []
    request_ids = [
        str(entry.get('requestId', '')) if isinstance(entry, dict) else '' for entry in loaded
    ]
    return loaded, request_ids


def _cdn_target_diagnostics(target: object) -> tuple[str, bool, int, str]:
    path = Path(str(target))
    exists = path.exists()
    size = path.stat().st_size if exists else 0
    return _file_value(str(target)), exists, size, path.suffix.lower()


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    body = chunk_type + data
    return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)


def _ensure_blank_png(path: Path) -> bool:
    try:
        signature = b'\x89PNG\r\n\x1a\n'
        ihdr = _png_chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
        idat = _png_chunk(b'IDAT', zlib.compress(b'\x00\xff\xff\xff\xff', 9))
        iend = _png_chunk(b'IEND', b'')
        path.write_bytes(signature + ihdr + idat + iend)
    except (OSError, struct.error, zlib.error) as exc:
        log_buffer.log('TexPack', f'Failed to create blank placeholder PNG: {exc}')
        return False
    log_buffer.log('TexPack', 'Created blank 1×1 placeholder PNG')
    return True


# Use orjson when available (2-3x faster JSON parse)
try:
    import orjson

    def _loads(data: bytes) -> _JsonValue:
        # The decoder produces only JSON-compatible builtins
        return cast('_JsonValue', orjson.loads(data))

    def _dumps(obj: _JsonValue) -> bytes:
        return orjson.dumps(obj)
except ImportError:

    def _loads(data: bytes) -> _JsonValue:
        return cast('_JsonValue', json.loads(data))

    def _dumps(obj: _JsonValue) -> bytes:
        return json.dumps(obj, separators=(',', ':')).encode()


logger = logging.getLogger(__name__)

_ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'
_GZIP_MAGIC = b'\x1f\x8b'

_TEXPACK_SLOT_NAMES = {
    0: 'Color',
    1: 'Normal',
    2: 'ORM',
}


def _texpack_slot_label(slot: int | None) -> str:
    if slot is None:
        return 'unknown'
    name = _TEXPACK_SLOT_NAMES.get(slot, 'unknown')
    return f'{slot}:{name}'


def _short_value(value: object, limit: int = 120) -> str:
    if value is None:
        return 'remove/default'
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + '...'


def _file_value(value: object) -> str:
    if value is None:
        return 'remove/default'
    text = str(value)
    if text.startswith(('http://', 'https://')):
        return _short_value(text)
    return Path(text).name or text


def _b64decode_padded(value: object) -> bytes:
    raw = str(value).encode('ascii', errors='ignore')
    raw += b'=' * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(raw)
    except ValueError as exc:
        msg = 'invalid base64 payload'
        raise ValueError(msg) from exc


def _normalized_build_type(value: object) -> _BuildType:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return int(text)
        except ValueError:
            pass
    return ''.join(ch for ch in text.lower() if ch.isalnum())


def _texpack_slot_from_build_type(value: object) -> int | None:
    normalized = _normalized_build_type(value)
    if isinstance(normalized, int):
        return normalized if 0 <= normalized <= 2 else None
    if not isinstance(normalized, str) or not normalized:
        return None
    if any(token in normalized for token in ('color', 'albedo', 'diffuse', 'basecolor')):
        return 0
    if any(token in normalized for token in ('normal', 'bump')):
        return 1
    orm_tokens = ('metal', 'rough', 'emiss', 'height', 'displace')
    if normalized == 'orm' or any(token in normalized for token in orm_tokens):
        return 2
    return None


def _texpack_slot_from_request(e: _JsonObject) -> int | None:
    for key in (
        'requestedBuildType',
        'buildType',
        'textureType',
        'textureMap',
        'mapType',
        'contentType',
    ):
        slot = _texpack_slot_from_build_type(e.get(key))
        if slot is not None:
            return slot
    return None


def _texpack_build_key(e: _JsonObject) -> _BuildType:
    for key in (
        'requestedBuildType',
        'buildType',
        'textureType',
        'textureMap',
        'mapType',
        'contentType',
    ):
        value = _normalized_build_type(e.get(key))
        if value is not None:
            return value
    return None


def _representation_matches_requested(representation: _JsonObject, requested: _BuildType) -> bool:
    for key in (
        'requestedBuildType',
        'buildType',
        'contentType',
        'type',
        'format',
        'name',
        'representationType',
    ):
        if _normalized_build_type(representation.get(key)) == requested:
            return True
    return False


def _requested_content_representation(
    decoded: _JsonList,
    requested: _BuildType,
) -> _JsonObject | None:
    for representation in decoded:
        if isinstance(representation, dict) and _representation_matches_requested(
            representation,
            requested,
        ):
            return representation
    if isinstance(requested, int) and 0 <= requested < len(decoded):
        representation = decoded[requested]
        if isinstance(representation, dict):
            return representation
    return None


def _select_content_representation(e: _JsonObject) -> _JsonObject | None:
    crpl = e.get('contentRepresentationPriorityList')
    if not crpl:
        return None
    try:
        decoded = _loads(_b64decode_padded(crpl))
    except TypeError, ValueError:
        return None
    if not isinstance(decoded, list) or not decoded:
        return None

    requested = _normalized_build_type(e.get('requestedBuildType'))
    if requested is not None:
        selected = _requested_content_representation(decoded, requested)
        if selected is not None:
            return selected

    first = decoded[0]
    return first if isinstance(first, dict) else None


def _decode_fidelity_slot_quality(fidelity_b64: object | None) -> tuple[int, int] | None:
    if not fidelity_b64:
        return None
    try:
        fb = _b64decode_padded(fidelity_b64)
    except TypeError, ValueError:
        return None
    if len(fb) < 2:
        return None
    slot = (fb[0] & 0x60) >> 5
    if slot > 2:
        return None
    quality = (fb[1] & 0xC0) >> 6
    return slot, quality


def _decode_texpack_slot_quality(e: _JsonObject) -> tuple[int, int] | None:
    request_slot = _texpack_slot_from_request(e)
    if request_slot is not None:
        return request_slot, 0
    representation = _select_content_representation(e)
    if not representation:
        return None
    return _decode_fidelity_slot_quality(representation.get('fidelity'))


def _decode_selected_representation_slot_quality(e: _JsonObject) -> tuple[int, int] | None:
    representation = e.get('contentRepresentationSpecifier')
    if not isinstance(representation, dict):
        return None
    return _decode_fidelity_slot_quality(representation.get('fidelity'))


if TYPE_CHECKING:
    _ = _decode_selected_representation_slot_quality


def _decode_v3_requested_slot(e: _JsonObject) -> int | None:
    """Return the TexturePack slot a V3 entry's representation list asks for."""
    representation = as_json_object(e.get('representation'))
    priority = as_json_array(representation.get('priorityList')) if representation else None
    first = as_json_object(priority[0]) if priority else None
    slot_quality = _decode_fidelity_slot_quality(first.get('fidelity')) if first else None
    return slot_quality[0] if slot_quality is not None else None


def _shape_id(shape: _JsonObject) -> str:
    """Identify a V3 entry shape regardless of key order."""
    return json.dumps(shape, sort_keys=True, separators=(',', ':'))


def _template_key(type_id: int, map_index: int | None) -> str:
    """Key the client's V3 entry shape by asset type, and by slot for TexturePacks."""
    return str(type_id) if map_index is None else f'{type_id}:{map_index}'


def _v3_error_codes(item: _JsonObject) -> set[str]:
    codes: set[str] = set()
    for raw_error in as_json_array(item.get('errors')) or ():
        error = as_json_object(raw_error)
        code = error.get('code') if error is not None else None
        if isinstance(code, str):
            codes.add(code)
    return codes


def _decompress_cdn_response(data: bytes) -> bytes:
    if data[:4] == _ZSTD_MAGIC:
        data = _zstd_decompress(data)
        log_buffer.log('CDN', f'Decompressed zstd CDN payload: {len(data)} bytes')
    elif data[:2] == _GZIP_MAGIC:
        data = gzip.decompress(data)
        log_buffer.log('CDN', f'Decompressed gzip CDN payload: {len(data)} bytes')
    return data


def _inject_obj_into_solidmodel(bin_data: bytes, obj_path: Path, prefer_v3: bool = False) -> bytes:
    bin_data = _decompress_cdn_response(bin_data)
    doc = _deserialize_rbxm(bin_data)
    injectable = frozenset(
        {'PartOperationAsset', 'UnionOperation', 'NegateOperation', 'PartOperation'}
    )

    csg_version = 3
    if prefer_v3:
        log_buffer.log('SolidModel', 'Using forced CSGMDL v3 for direct OBJ replacement')
    else:
        for inst in doc.roots:
            if inst.class_name in injectable:
                prop = inst.properties.get('MeshData')
                if prop is not None and prop.value:
                    mesh_bytes = (
                        prop.value
                        if isinstance(prop.value, bytes)
                        else bytes(prop.value, 'latin-1')
                    )
                    detected = _detect_csgmdl_version(mesh_bytes)
                    if detected is not None:
                        csg_version = detected
                        log_buffer.log('SolidModel', f'Detected original CSGMDL v{csg_version}')
                break

    csg_bytes = _export_csg_mesh(obj_path, version=csg_version)
    injected = 0
    for inst in doc.roots:
        if inst.class_name in injectable:
            inst.properties['MeshData'] = _make_rbx_property(
                'MeshData',
                'STRING',
                csg_bytes,
            )
            inst.properties['Color'] = _make_rbx_property(
                'Color',
                'COLOR3UINT8',
                {'R': 255, 'G': 255, 'B': 255},
            )
            injected += 1

    if injected == 0:
        msg = f'No injectable root (roots: {[r.class_name for r in doc.roots]})'
        raise ValueError(msg)
    log_buffer.log('SolidModel', f'Injected CSGMDL into {format_count(injected, "root")}')
    return _write_rbxm(doc)


def _try_mesh_to_obj(path: Path, ctx: str) -> Path | None:
    try:
        return _mesh_file_to_cached_obj(path)
    except _BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{ctx}: .mesh->OBJ failed: {exc}')
        return None


def _decompress_bin_candidate(raw: bytes) -> bytes:
    if raw[:4] == b'\x28\xb5\x2f\xfd':
        return _zstd_decompress(raw)
    if raw[:2] == b'\x1f\x8b':
        return gzip.decompress(raw)
    return raw


def _contains_injectable_csgmdl(data: bytes) -> bool:
    if not _is_binary_rbxm(data):
        return False
    doc = _deserialize_rbxm(data)
    injectable = frozenset(
        {'PartOperationAsset', 'UnionOperation', 'NegateOperation', 'PartOperation'}
    )
    for inst in doc.roots:
        if inst.class_name not in injectable:
            continue
        prop = inst.properties.get('MeshData')
        if prop is None or not prop.value:
            continue
        mesh_bytes = prop.value if isinstance(prop.value, bytes) else bytes(prop.value, 'latin-1')
        if _detect_csgmdl_version(mesh_bytes) is not None:
            return True
    return False


def _is_csgmdl_bin(path: Path) -> bool:
    """Return whether a .bin file contains an injectable CSGMDL payload."""
    try:
        return _contains_injectable_csgmdl(_decompress_bin_candidate(path.read_bytes()))
    except _BEST_EFFORT_ERRORS:
        return False


def _try_bin_to_obj(path: Path, ctx: str) -> Path | None:
    try:
        return _bin_file_to_cached_obj(path)
    except _BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{ctx}: .bin->OBJ failed: {exc}')
        return None


def _try_rbxmx_to_obj(path: Path, ctx: str) -> Path | None:
    try:
        return _rbxmx_file_to_cached_obj(path)
    except _BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{ctx}: .rbxmx->OBJ failed: {exc}')
        return None


def _download_remote_file(url: str, dest: Path, label: str) -> bool:
    try:
        APP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return True
        log_buffer.log('Downloader', f'Downloading remote {label}: {url}')
        http_download_to(
            url,
            dest,
            timeout=30,
            headers={
                'User-Agent': (
                    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                    'AppleWebKit/537.36 (KHTML, like Gecko) '
                    'Chrome/120.0.0.0 Safari/537.36'
                )
            },
        )
    except (OSError, RuntimeError, ValueError) as exc:
        log_buffer.log('Downloader', f'Failed to download {label}: {exc}')
        return False
    log_buffer.log('Downloader', f'Saved {label}: {dest.name}')
    return True


class TextureStripper:
    """Modifies Roblox asset batch requests/responses and manages CDN redirects."""

    # Shared singleton state (class-level)
    _lock: Lock = Lock()
    _pending: ClassVar[dict[str, tuple[str, str]]] = {}  # requestId -> (kind, value)
    _cdn_redirects: ClassVar[dict[str, str]] = {}  # base_cdn_url -> redirect_url
    _local_redirects: ClassVar[dict[str, str]] = {}  # base_cdn_url -> local_path
    _solidmodel_injections: ClassVar[dict[str, str]] = {}  # base_cdn_url -> obj_path
    _solidmodel_force_v3: ClassVar[set[str]] = (
        set()
    )  # base_cdn_url values that should force v3 CSG export
    _batch_generations: ClassVar[dict[str, int]] = {}  # batch_id -> route generation
    _synthetic_routes: ClassVar[OrderedDict[str, _PendingValue]] = OrderedDict()
    _routes_generation: int = 0
    # batch_id -> (requestId, assetId) pairs dropped from the outbound batch by removal rules
    _removed_request_ids: ClassVar[dict[str, list[tuple[_JsonValue, _JsonValue]]]] = {}
    # Batches whose response uses the V3 per-asset schema
    _v3_batches: ClassVar[set[str]] = set()
    # Removal log coalescing: IDs already named once, and repeats since the last summary
    _reported_removals: ClassVar[set[_ReplacementKey]] = set()
    _repeat_removals: ClassVar[int] = 0
    _repeat_removals_logged_at: ClassVar[float] = 0.0
    # Original CDN locations handed to the client, kept across route resets
    # Location key -> routes generation it was handed out under
    _issued_locations: ClassVar[OrderedDict[str, int]] = OrderedDict()
    # Learned locations already logged as caught since the last route reset
    _learned_logged: ClassVar[set[str]] = set()
    _blocked_unsolicited: ClassVar[int] = 0
    _blocked_unsolicited_logged_at: ClassVar[float] = 0.0

    ASSET_TYPES: ClassVar[dict[int, str]] = {
        1: 'Image',
        2: 'TShirt',
        3: 'Audio',
        4: 'Mesh',
        5: 'Lua',
        6: 'HTML',
        7: 'Text',
        8: 'Hat',
        9: 'Place',
        10: 'Model',
        11: 'Shirt',
        12: 'Pants',
        13: 'Decal',
        16: 'Avatar',
        17: 'Head',
        18: 'Face',
        19: 'Gear',
        21: 'Badge',
        22: 'GroupEmblem',
        24: 'Animation',
        25: 'Arms',
        26: 'Legs',
        27: 'Torso',
        28: 'RightArm',
        29: 'LeftArm',
        30: 'LeftLeg',
        31: 'RightLeg',
        32: 'Package',
        33: 'YouTubeVideo',
        34: 'GamePass',
        35: 'App',
        37: 'Code',
        38: 'Plugin',
        39: 'SolidModel',
        40: 'MeshPart',
        41: 'HairAccessory',
        42: 'FaceAccessory',
        43: 'NeckAccessory',
        44: 'ShoulderAccessory',
        45: 'FrontAccessory',
        46: 'BackAccessory',
        47: 'WaistAccessory',
        48: 'ClimbAnimation',
        49: 'DeathAnimation',
        50: 'FallAnimation',
        51: 'IdleAnimation',
        52: 'JumpAnimation',
        53: 'RunAnimation',
        54: 'SwimAnimation',
        55: 'WalkAnimation',
        56: 'PoseAnimation',
        57: 'EarAccessory',
        58: 'EyeAccessory',
        59: 'LocalizationTableManifest',
        60: 'LocalizationTableTranslation',
        61: 'EmoteAnimation',
        62: 'Video',
        63: 'TexturePack',
        64: 'TShirtAccessory',
        65: 'ShirtAccessory',
        66: 'PantsAccessory',
        67: 'JacketAccessory',
        68: 'SweaterAccessory',
        69: 'ShortsAccessory',
        70: 'LeftShoeAccessory',
        71: 'RightShoeAccessory',
        72: 'DressSkirtAccessory',
        73: 'FontFamily',
        74: 'FontFace',
        75: 'MeshHiddenSurfaceRemoval',
        76: 'EyebrowAccessory',
        77: 'EyelashAccessory',
        78: 'MoodAnimation',
        79: 'DynamicHead',
        80: 'CodeSnippet',
    }
    _REVERSE: ClassVar[dict[str, int]] = {name.lower(): tid for tid, name in ASSET_TYPES.items()}

    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager
        self._cache_scraper: _CacheScraperLike | None = (
            None  # Set by ProxyMaster after construction
        )
        self._precheck_state_lock = Lock()
        self._precheck_retry_after: dict[int, float] = {}
        self._precheck_network_failure_count = 0
        self._seen_replacements_generation = getattr(
            config_manager, 'replacements_generation', None
        )
        # An explicit FLEASION_ASSET_SYNTHETIC_CDN always wins over the client default
        self._synthetic_cdn_override = _env_flag('FLEASION_ASSET_SYNTHETIC_CDN')
        self._synthetic_cdn_enabled = bool(self._synthetic_cdn_override)

        # Set by ProxyMaster; without it nothing is learned or persisted
        self._learned_locations: LearnedLocations | None = None
        self._prelearn_attempted: set[int] = set()
        # (asset ID, template key, request shape) replayed this session
        self._prelearn_client_attempted: set[tuple[int, str, str]] = set()
        # Own lock: config change listeners may run under the config manager's lock
        self._prelearn_timer_lock = Lock()
        self._prelearn_timer: Timer | None = None
        # Experiment: refuse asset CDN downloads whose URL this session never handed out
        self._block_unsolicited = _env_flag('FLEASION_BLOCK_UNSOLICITED_CDN') is True

    def set_synthetic_cdn_default(self, enabled: bool) -> None:
        """Choose durable per-asset CDN routes unless the environment decided already.

        Legacy routes are keyed by the original content-hash URL and consumed by
        the first GET. Roblox's redirect cache re-requests that URL without a new
        batch after a server hop, a retry, or a ranged audio read, which then
        receives the original asset.
        """
        if self._synthetic_cdn_override is None:
            self._synthetic_cdn_enabled = enabled

    @property
    def synthetic_cdn_enabled(self) -> bool:
        """Whether replaced batch entries receive durable per-asset CDN locations."""
        return self._synthetic_cdn_enabled

    def set_learned_locations(self, index: LearnedLocations | None) -> None:
        """Use ``index`` to recognise original CDN files the client downloads directly."""
        self._learned_locations = index

    def flush_learned_locations(self) -> None:
        """Write learned CDN locations to disk now."""
        if self._learned_locations is not None:
            self._learned_locations.flush()

    def schedule_prelearn(self) -> None:
        """Learn the CDN files of newly enabled rule targets once edits settle."""
        with self._prelearn_timer_lock:
            if self._prelearn_timer is not None:
                self._prelearn_timer.cancel()
            timer = Timer(_PRELEARN_DEBOUNCE_SECONDS, self._run_scheduled_prelearn)
            timer.daemon = True
            timer.name = 'fleasion-prelearn-locations'
            self._prelearn_timer = timer
            timer.start()

    def relearn(self) -> None:
        """Learn every enabled rule target again, as after the index was cleared."""
        with self._precheck_state_lock:
            self._prelearn_attempted.clear()
            self._prelearn_client_attempted.clear()
        self.schedule_prelearn()

    def cancel_prelearn(self) -> None:
        """Drop a pending :meth:`schedule_prelearn` run."""
        with self._prelearn_timer_lock:
            if self._prelearn_timer is not None:
                self._prelearn_timer.cancel()
                self._prelearn_timer = None

    def _run_scheduled_prelearn(self) -> None:
        with self._prelearn_timer_lock:
            self._prelearn_timer = None
        scraper = self._cache_scraper
        if scraper is not None:
            self._prelearn_rule_locations(scraper, self.config_manager.get_all_replacements())

    @property
    def blocks_unsolicited_cdn(self) -> bool:
        """Whether asset CDN downloads this session never handed out are refused."""
        return self._block_unsolicited

    def note_issued_location(self, url: str) -> None:
        """Record a CDN URL the client received through the proxy."""
        key = location_key(url)
        if key is None:
            return
        with self._lock:
            self._note_issued_locked(key)

    def _note_issued_locked(self, key: str) -> None:
        self._issued_locations[key] = self._routes_generation
        self._issued_locations.move_to_end(key)
        while len(self._issued_locations) > _ISSUED_LOCATION_LIMIT:
            self._issued_locations.popitem(last=False)

    def location_origin(self, host: str, path: str) -> tuple[bool, tuple[int, ...]]:
        """Return whether this session handed out a CDN URL, and its learned assets."""
        key = location_key(f'https://{host}{path}')
        if key is None:
            return False, ()
        with self._lock:
            solicited = key in self._issued_locations
        index = self._learned_locations
        learned = index.lookup(key) if index is not None else ()
        return solicited, tuple(dict.fromkeys(asset.asset_id for asset in learned))

    @classmethod
    def reset_routes(cls, reason: str = '') -> dict[str, int]:
        """Discard every request-derived route without deleting reusable assets."""
        with cls._lock:
            counts = {
                'pending': len(cls._pending),
                'local': len(cls._local_redirects),
                'cdn': len(cls._cdn_redirects),
                'solid': len(cls._solidmodel_injections),
                'filtered': len(cls._filtered_cdn_routes) + len(cls._filtered_pending),
                'batches': len(cls._batch_generations),
                'synthetic': len(cls._synthetic_routes),
            }
            cls._pending.clear()
            cls._filtered_pending.clear()
            cls._filtered_cdn_routes.clear()
            cls._local_redirects.clear()
            cls._cdn_redirects.clear()
            cls._solidmodel_injections.clear()
            cls._solidmodel_force_v3.clear()
            cls._batch_generations.clear()
            cls._synthetic_routes.clear()
            cls._removed_request_ids.clear()
            cls._v3_batches.clear()
            cls._reported_removals.clear()
            cls._repeat_removals = 0
            cls._repeat_removals_logged_at = 0.0
            cls._learned_logged.clear()
            cls._routes_generation += 1
        with cls._anim_lock:
            counts['anim_pending'] = len(cls._anim_local_pending)
            counts['anim_routes'] = len(cls._anim_rig_local)
            cls._anim_local_pending.clear()
            cls._anim_rig_local.clear()

        if reason and any(counts.values()):
            summary = ', '.join(f'{name}={count}' for name, count in counts.items())
            log_buffer.log('Replacer', f'Cleared stale routes ({reason}): {summary}')
        return counts

    def _sync_replacements_generation(self) -> None:
        generation = getattr(self.config_manager, 'replacements_generation', None)
        if generation is None or generation == self._seen_replacements_generation:
            return
        self.reset_routes('replacement configuration changed')
        self._seen_replacements_generation = generation

    def _register_batch(self, batch_id: str) -> int:
        self._sync_replacements_generation()
        with self._lock:
            generation = self._routes_generation
            self._batch_generations[batch_id] = generation
            return generation

    def _queue_pending(self, req_id: str, value: _PendingValue) -> bool:
        batch_id = req_id.split('_', 1)[0]
        with self._lock:
            generation = self._batch_generations.get(batch_id)
            if generation is None or generation != self._routes_generation:
                return False
            self._pending[req_id] = value
            return True

    def _queue_filtered_pending(self, req_id: str, routes: tuple[FilteredRoute, ...]) -> bool:
        batch_id = req_id.split('_', 1)[0]
        with self._lock:
            generation = self._batch_generations.get(batch_id)
            if generation is None or generation != self._routes_generation:
                return False
            self._filtered_pending[req_id] = routes
            return True

    def _queue_anim_pending(self, req_id: str, value: _AnimPendingValue) -> bool:
        batch_id = req_id.split('_', 1)[0]
        with self._lock:
            generation = self._batch_generations.get(batch_id)
            if generation is None or generation != self._routes_generation:
                return False
            with self._anim_lock:
                self._anim_local_pending[req_id] = value
            return True

    def discard_batch(self, batch_id: str) -> None:
        """Discard unresolved routes when a batch completes or fails.

        A failed or partially populated upstream response cannot provide the
        missing CDN URLs. Keeping its pending IDs would unnecessarily delay
        every unrelated CDN request waiting for mappings that can never arrive.
        """
        if not batch_id:
            return
        prefix = f'{batch_id}_'
        with self._lock:
            self._batch_generations.pop(batch_id, None)
            self._removed_request_ids.pop(batch_id, None)
            self._v3_batches.discard(batch_id)
            for key in tuple(self._pending):
                if key.startswith(prefix):
                    del self._pending[key]
            with self._anim_lock:
                for key in tuple(self._anim_local_pending):
                    if key.startswith(prefix):
                        del self._anim_local_pending[key]

    @classmethod
    def log_removals(cls, asset_ids: list[_ReplacementKey], *, unbatched: bool = False) -> None:
        """Log removed assets by ID once, then summarize repeats instead of every batch."""
        if not asset_ids:
            return
        now = time.monotonic()
        with cls._lock:
            new_ids = list(dict.fromkeys(i for i in asset_ids if i not in cls._reported_removals))
            if len(cls._reported_removals) + len(new_ids) > _REPORTED_REMOVALS_LIMIT:
                cls._reported_removals.clear()
            cls._reported_removals.update(new_ids)
            cls._repeat_removals += len(asset_ids) - len(new_ids)
            repeats = 0
            if (
                cls._repeat_removals
                and now - cls._repeat_removals_logged_at >= _REMOVAL_REPEAT_LOG_SECONDS
            ):
                repeats = cls._repeat_removals
                cls._repeat_removals = 0
                cls._repeat_removals_logged_at = now
        suffix = ' (unbatched)' if unbatched else ''
        if new_ids:
            sample = ', '.join(str(i) for i in new_ids[:_REMOVAL_LOG_SAMPLE])
            more = len(new_ids) - _REMOVAL_LOG_SAMPLE
            extra = f' (+{more} more)' if more > 0 else ''
            log_buffer.log(
                'Remover',
                f'Removed {format_count(len(new_ids), "asset")}{suffix}: {sample}{extra}',
            )
        if repeats:
            log_buffer.log(
                'Remover',
                f'Removed {format_count(repeats, "repeat request")} for already listed assets '
                'since the last summary',
            )

    def mark_v3_batch(self, batch_id: str) -> None:
        """Answer this batch's removed entries in the V3 per-asset schema."""
        with self._lock:
            self._v3_batches.add(batch_id)

    def take_removed_response_items(self, batch_id: str) -> list[_JsonObject]:
        """Return permanent error entries for the requests a batch's removals dropped.

        The entries share the module's error objects and are meant only to be
        serialized into the response, not modified.
        """
        with self._lock:
            removed = self._removed_request_ids.pop(batch_id, [])
            is_v3 = batch_id in self._v3_batches
            self._v3_batches.discard(batch_id)
        if is_v3:
            return [
                {
                    'requestId': request_id,
                    'assetId': asset_id,
                    'assetTypeId': 0,
                    'errors': [_REMOVED_V3_ERROR],
                }
                for request_id, asset_id in removed
            ]
        return [
            {
                'errors': [_REMOVED_V1_ERROR],
                'requestId': request_id,
                'isArchived': False,
                'assetTypeId': 0,
                'isRecordable': False,
            }
            for request_id, _ in removed
        ]

    def direct_asset_action(
        self, path: str, replacements_tuple: ReplacementMaps
    ) -> tuple[Literal['remove', 'local', 'cdn'], str] | None:
        """Decide how an unbatched asset request is affected by removal and URL rules.

        ID-to-ID swaps are handled by :meth:`rewrite_direct_asset_id`. Specificity
        matches batches: any replacement for the ID beats its removal, and a local
        file beats a CDN URL.
        """
        raw_id = direct_asset_id(path) if is_direct_asset_path(path) else None
        if raw_id is None:
            return None
        asset_id = int(raw_id)
        replacements, removals, cdn_replacements, local_replacements = replacements_tuple
        action: tuple[Literal['remove', 'local', 'cdn'], str] | None = None
        if asset_id in local_replacements:
            action = 'local', local_replacements[asset_id]
        elif asset_id in cdn_replacements:
            action = 'cdn', cdn_replacements[asset_id]
        elif asset_id in replacements:
            replacement_id = replacements[asset_id]
            predownloaded = (
                self._predownloaded.get(int(replacement_id))
                if str(replacement_id).isdigit()
                else None
            )
            if predownloaded is not None and not self._is_texturepack_manifest(predownloaded):
                action = 'local', predownloaded
        elif asset_id in removals:
            action = 'remove', ''
        return action

    @staticmethod
    def _is_texturepack_manifest(path: str) -> bool:
        try:
            with Path(path).open('rb') as replacement_file:
                head = replacement_file.read(2048).lower()
        except OSError:
            return False
        return b'<texturepack_version>' in head

    def issue_direct_route(
        self, asset_id: object, kind: str, target: str, original_location: str = ''
    ) -> str:
        """Register a durable synthetic CDN URL for an unbatched replacement."""
        host = _synthetic_cdn_host(original_location) or 'fts.rbxcdn.com'
        path = synthetic_cdn_path(
            asset_id, route=(kind, target), generation=self._routes_generation
        )
        url = f'https://{host}{path}'
        with self._lock:
            self._synthetic_routes[url] = (kind, target)
            while len(self._synthetic_routes) > _SYNTHETIC_CDN_ROUTE_LIMIT:
                self._synthetic_routes.popitem(last=False)
        return url

    def rewrite_direct_asset_response(
        self,
        path: str,
        action: tuple[str, str],
        location: str,
        body: bytes,
    ) -> tuple[str | None, bytes | None]:
        """Point a direct endpoint's CDN location at the replacement.

        ``/v1/asset`` answers with a ``302`` Location; the ``assetId`` and V2
        endpoints answer with JSON ``location``/``locations``. Only the URL is
        changed so every other field the client relies on is preserved.

        Returns
        -------
        tuple[str | None, bytes | None]
            The new Location header and the new JSON body; ``None`` where unchanged.
        """
        kind, target = action
        asset_id = direct_asset_id(path)
        if location:
            url = self.issue_direct_route(asset_id, kind, target, location)
            log_buffer.log('Replacer', f'Will serve {kind} replacement for {asset_id} (unbatched)')
            return url, None
        try:
            decoded = _loads(body) if body else None
        except TypeError, ValueError:
            return None, None
        item = as_json_object(decoded)
        if item is None:
            return None, None
        locations = batch_response_locations(item)
        if not locations:
            return None, None
        url = self.issue_direct_route(asset_id, kind, target, locations[0])
        plural = item.get('locations')
        if isinstance(plural, list):
            for entry in plural:
                entry_object = as_json_object(entry)
                if entry_object is not None and isinstance(entry_object.get('location'), str):
                    entry_object['location'] = url
        if isinstance(item.get('location'), str):
            item['location'] = url
        log_buffer.log('Replacer', f'Will serve {kind} replacement for {asset_id} (unbatched)')
        return None, _dumps(item)

    def _resolve_stale_synthetic(self, host: str, path: str) -> _PendingValue | None:
        """Rebuild a synthetic route that outlived its table entry from current rules.

        Roblox keeps batch locations in a persistent redirect cache, so it can
        request a synthetic URL after a config change or proxy restart cleared
        it. A whole asset falls back to the direct endpoint, which applies the
        current rules or serves the original. A TexturePack slot has no such
        endpoint, so it is rebuilt only while a rule still covers it.
        """
        parsed = _parse_synthetic_cdn_path(path)
        if parsed is None:
            return None
        asset_id, map_index, type_id = parsed
        maps = self.config_manager.get_all_replacements()
        resolved = (
            self._resolve_stale_asset(asset_id, type_id, maps)
            if map_index is None
            else self._resolve_stale_slot(asset_id, map_index, type_id, maps)
        )
        if resolved is None:
            return None

        base_url = f'https://{host}{path}'.split('?', 1)[0]
        with self._lock:
            self._synthetic_routes[base_url] = resolved
            while len(self._synthetic_routes) > _SYNTHETIC_CDN_ROUTE_LIMIT:
                self._synthetic_routes.popitem(last=False)
        slot = '' if map_index is None else f' slot {map_index}'
        log_buffer.log(
            'Replacer',
            f'Re-resolved expired replacement route for {asset_id}{slot} ({resolved[0]})',
        )
        return resolved

    def _resolve_stale_asset(
        self, asset_id: int, type_id: int | None, maps: ReplacementMaps
    ) -> _PendingValue:
        replacements, _, cdn_replacements, local_replacements = maps
        resolved: _PendingValue | None = None
        for key in (asset_id, *(() if type_id is None else (type_id,))):
            if key in local_replacements:
                resolved = ('local', local_replacements[key])
            elif key in cdn_replacements:
                resolved = ('cdn', cdn_replacements[key])
            elif key in replacements:
                replacement_id = replacements[key]
                predownloaded = self._predownloaded.get(replacement_id)
                if predownloaded is not None and not self._is_texturepack_manifest(predownloaded):
                    resolved = ('local', predownloaded)
            if resolved is not None or key in replacements:
                break
        if resolved is None:
            resolved = ('cdn', _DIRECT_ASSET_FALLBACK_URL.format(asset_id=asset_id))
        return resolved

    def _resolve_stale_slot(
        self, asset_id: int, map_index: int, type_id: int | None, maps: ReplacementMaps
    ) -> _PendingValue | None:
        """Rebuild a TexturePack slot route the way batch responses choose it."""
        replacements, _, cdn_replacements, local_replacements = maps

        # Slot 2 serves a composite when ORM channels are overridden
        if map_index == 2:
            orm_overrides, normal_overrides = self._texpack_channel_overrides(
                replacements, cdn_replacements, local_replacements
            )
            channels: dict[str, str | None] = {
                **orm_overrides.get('TexturePack', {}),
                **orm_overrides.get(asset_id, {}),
            }
            if channels:
                normal_source = normal_overrides.get(asset_id, normal_overrides.get('TexturePack'))
                composite = self._build_orm_composite(
                    asset_id, channels, normal_source=normal_source
                )
                if composite:
                    return 'local', composite

        # Same specificity as batch responses: exact slot, asset, wildcard slot, type
        keys: list[_ReplacementKey] = [
            f'{asset_id}:{map_index}',
            asset_id,
            f'TexturePack:{map_index}',
            *(() if type_id is None else (type_id,)),
        ]
        local_key = next((k for k in keys if k in local_replacements), None)
        if local_key is not None:
            return 'local', self._convert_texpack_local(
                local_replacements[local_key], map_index=map_index
            )
        cdn_key = next((k for k in keys if k in cdn_replacements), None)
        if cdn_key is not None:
            return 'cdn', cdn_replacements[cdn_key]
        return None

    def set_cache_scraper(self, scraper: _CacheScraperLike) -> None:
        """Wire in the CacheScraper for place-ID lookups on replacement assets."""
        self._cache_scraper = scraper

    # Pre-downloaded private replacement assets: replacement_id -> local file path.
    # Populated eagerly at proxy startup by precheck_replacements().
    _predownloaded: ClassVar[dict[int, str]] = {}
    # IDs confirmed publicly accessible (no pre-download needed).
    _checked_public: ClassVar[set[int]] = set()
    # IDs currently being checked in a precheck thread (to avoid duplicate spawns).
    _precheck_pending: ClassVar[set[int]] = set()

    _PREDOWNLOAD_DIR: Path = APP_CACHE_DIR / 'predownloaded'
    _PRECHECK_NETWORK_RETRY_BASE_SECONDS = 120.0
    _PRECHECK_NETWORK_RETRY_MAX_SECONDS = 15 * 60.0
    _PRECHECK_HTTP_RETRY_SECONDS = 15 * 60.0

    # Animation type IDs (main + all subtypes)
    _ANIM_TYPE_IDS: frozenset[int] = ANIMATION_TYPE_KEYS
    _CONV_CACHE_DIR: Path = APP_CACHE_DIR / 'rig_converted'

    # Virtual rig-filter type keys -> required original rig ('R6', 'R15', 'unknown')
    _VIRTUAL_ANIM_RIG: ClassVar[dict[str, str]] = {
        'R6Animation': 'R6',
        'R15Animation': 'R15',
        'NonPlayerAnimation': 'unknown',
    }

    # rig of replacement local file, keyed by normalised path string
    _anim_repl_rig: ClassVar[dict[str, str]] = {}
    # converted file path, keyed by f'{content_hash16}_{target_rig}'
    _anim_conv_paths: ClassVar[dict[str, str]] = {}
    # CDN URLs for animation replacements that need upstream rig detection before serving.
    # Populated by process_batch_response; checked by check_cdn_request.
    # These do NOT short-circuit - upstream response is read to detect original rig.
    # Value: (local_path, required_rig) where required_rig is 'R6'|'R15'|'unknown'|'any'
    _anim_rig_local: ClassVar[
        dict[str, _AnimPendingValue]
    ] = {}  # base_cdn_url -> (local_path, required_rig)
    # pending_key -> (local_path, required_rig)
    _anim_local_pending: ClassVar[dict[str, _AnimPendingValue]] = {}
    # requestId -> candidate routes decided from the original's bytes
    _filtered_pending: ClassVar[dict[str, tuple[FilteredRoute, ...]]] = {}
    # base_cdn_url -> candidate routes decided from the original's bytes
    _filtered_cdn_routes: ClassVar[dict[str, tuple[FilteredRoute, ...]]] = {}
    # separate lock for rig-conversion state (avoids holding _lock during file I/O)
    _anim_lock: Lock = Lock()

    def precheck_replacements(self) -> None:
        """Eagerly check all replacement asset IDs and pre-download private ones.

        Called in a background thread at proxy startup. For each ID-based
        replacement target, tests accessibility:
          - 200 → public, normal ID swap will work, skip.
          - 403 → private, download via place-ID bypass, save to disk.
          - 404 → deleted/invalid, log warning.

        Pre-downloaded files are served as local file replacements so the
        batch request body stays unmodified (no placeId injection needed).
        """
        scraper = self._cache_scraper
        if scraper is None:
            log_buffer.log('Replacer', 'No scraper wired — skipping replacement precheck')
            return

        replacements_tuple = self.config_manager.get_all_replacements()
        self._precheck_texpack_layouts(replacements_tuple)
        Thread(
            target=self._prelearn_rule_locations,
            args=(scraper, replacements_tuple),
            daemon=True,
            name='fleasion-prelearn-locations',
        ).start()
        replacements = replacements_tuple[0]  # dict[int, int]: original -> replacement

        if not replacements:
            return

        # Deduplicate and keep failed probes on a cooldown. A failed target used
        # to become immediately "unknown" again, so the first asset batch could
        # start all 100+ startup probes a second time while the network was
        # already failing.
        now = time.monotonic()
        with self._precheck_state_lock:
            unique_targets = {
                int(target_id)
                for target_id in replacements.values()
                if int(target_id) not in self._precheck_pending
                and self._precheck_retry_after.get(int(target_id), 0.0) <= now
            }
            self._precheck_pending.update(unique_targets)
        if not unique_targets:
            return
        log_buffer.log(
            'Replacer',
            f'Pre-checking {format_count(unique_targets, "replacement asset")}...',
        )

        self._PREDOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

        cookie = _scraper_get_roblosecurity(scraper, wait=True)
        extra: dict[str, str] = {}
        if cookie:
            extra['Cookie'] = f'.ROBLOSECURITY={cookie};'

        public_count = 0
        private_count = 0
        failed_count = 0

        targets = sorted(unique_targets)
        network_deferred: set[int] = set()
        for index, target_id in enumerate(targets):
            local_path = self._PREDOWNLOAD_DIR / f'{target_id}.dat'
            legacy_path = self._PREDOWNLOAD_DIR / f'{target_id}.bin'

            # Do not trust a previous-session file until the accessibility
            # check below establishes that this target actually needs the
            # private/local route. Public non-animation assets must remain ID
            # swaps; otherwise TexturePack XML is served as texture bytes.
            if legacy_path.exists() and legacy_path.stat().st_size > 0:
                legacy_path.rename(local_path)

            # Quick accessibility check — needs auth cookie just to use the API.
            # A 200 here means the asset is publicly downloadable (no place-ID
            # needed); the cookie is required for API auth, not ownership.
            data_, status = _scraper_https_get_status(
                scraper,
                'assetdelivery.roblox.com',
                f'/v1/asset/?id={target_id}',
                extra_headers=dict(extra) if extra else None,
            )
            if data_:
                # 200 — publicly accessible.
                # Only animations require a local copy for rig conversion.
                # All other public assets use the normal ID swap.
                needs_rig_conversion = any(
                    value == target_id and self._is_anim_replacement_key(key)
                    for key, value in replacements.items()
                )
                if needs_rig_conversion:
                    try:
                        local_path.write_bytes(data_)
                        self._predownloaded[int(target_id)] = str(local_path)
                        log_buffer.log(
                            'Replacer',
                            f'Cached public animation {target_id} for rig conversion ({len(data_)} bytes)',
                        )
                    except OSError:
                        self._checked_public.add(int(target_id))
                else:
                    self._predownloaded.pop(int(target_id), None)
                    self._checked_public.add(int(target_id))
                public_count += 1
                continue

            if status == 404:
                log_buffer.log(
                    'Replacer',
                    f'Replacement asset {target_id} not found (404) — skipping',
                )
                failed_count += 1
                with self._precheck_state_lock:
                    self._precheck_retry_after[target_id] = (
                        time.monotonic() + self._PRECHECK_HTTP_RETRY_SECONDS
                    )
                continue

            if status != 403:
                log_buffer.log(
                    'Replacer',
                    f'Replacement asset {target_id} returned status {status} — skipping',
                )
                failed_count += 1
                if status is None:
                    # A transport failure is not an asset verdict. Stop the
                    # batch instead of hammering every remaining target while
                    # Windows, the router, or a WFP filter is unhealthy.
                    network_deferred.update(targets[index:])
                    break
                with self._precheck_state_lock:
                    self._precheck_retry_after[target_id] = (
                        time.monotonic() + self._PRECHECK_HTTP_RETRY_SECONDS
                    )
                continue

            # 403 — private asset, download via place-ID bypass
            if local_path.exists() and local_path.stat().st_size > 0:
                self._predownloaded[int(target_id)] = str(local_path)
                private_count += 1
                log_buffer.log('Replacer', f'Reusing cached private pre-download for {target_id}')
                continue
            log_buffer.log(
                'Replacer',
                f'Replacement asset {target_id} is private, pre-downloading...',
            )
            data, dl_status = _scraper_fetch_asset_with_place_id_retry(
                scraper,
                str(target_id),
                extra_headers=dict(extra) if extra else None,
            )
            if data:
                try:
                    local_path.write_bytes(data)
                    self._predownloaded[int(target_id)] = str(local_path)
                    private_count += 1
                    log_buffer.log(
                        'Replacer',
                        f'Pre-downloaded private asset {target_id} ({len(data)} bytes)',
                    )
                except OSError as exc:
                    log_buffer.log(
                        'Replacer',
                        f'Failed to save pre-download for {target_id}: {exc}',
                    )
                    failed_count += 1
            else:
                log_buffer.log(
                    'Replacer',
                    f'Could not pre-download private asset {target_id} (status {dl_status})',
                )
                failed_count += 1
                retry_seconds = (
                    self._PRECHECK_NETWORK_RETRY_BASE_SECONDS
                    if dl_status is None
                    else self._PRECHECK_HTTP_RETRY_SECONDS
                )
                with self._precheck_state_lock:
                    self._precheck_retry_after[target_id] = time.monotonic() + retry_seconds
                if dl_status is None:
                    network_deferred.update(targets[index:])
                    break

        with self._precheck_state_lock:
            self._precheck_pending.difference_update(unique_targets)
            if network_deferred:
                self._precheck_network_failure_count += 1
                exponent = min(self._precheck_network_failure_count - 1, 3)
                network_retry_seconds = min(
                    self._PRECHECK_NETWORK_RETRY_BASE_SECONDS * (2**exponent),
                    self._PRECHECK_NETWORK_RETRY_MAX_SECONDS,
                )
            else:
                self._precheck_network_failure_count = 0
                network_retry_seconds = self._PRECHECK_NETWORK_RETRY_BASE_SECONDS
            retry_at = time.monotonic() + network_retry_seconds
            for target_id in network_deferred:
                self._precheck_retry_after[target_id] = retry_at
        if network_deferred:
            log_buffer.log(
                'Replacer',
                f'Paused replacement precheck after a network failure; '
                f'{len(network_deferred)} target(s) deferred for '
                f'{network_retry_seconds:.0f}s',
            )
        log_buffer.log(
            'Replacer',
            f'Pre-check complete: {public_count} public, {private_count} private (pre-downloaded), {failed_count} failed',
        )

    def _prelearn_rule_locations(self, scraper: _CacheScraperLike, maps: ReplacementMaps) -> None:
        """Learn the original CDN files of enabled rule targets.

        Roblox may preload these files without any lookup the proxy can see, so
        waiting to learn them from the client's own batches can miss the first
        session. A target Roblox answered for is looked up again after a day,
        which picks up files that changed because the asset was updated, so
        proxy restarts and client switches do not repeat the work.
        """
        index = self._learned_locations
        if index is None:
            return
        targets = self._rule_target_ids(maps)
        with self._precheck_state_lock:
            pending = sorted(index.due(targets - self._prelearn_attempted))
            pending = pending[:_PRELEARN_LIMIT]
            self._prelearn_attempted.update(pending)
        if not pending:
            return
        answered = self._prelearn_default_files(scraper, index, pending)
        # The default file can differ from the client's, as with mesh versions
        unanswered = self._prelearn_client_files(scraper, asset_ids=answered)
        index.mark_checked(answered - unanswered)

    def _rule_target_ids(self, maps: ReplacementMaps) -> set[int]:
        targets: set[int] = set()
        for key in (*maps[0], *maps[1], *maps[2], *maps[3]):
            # A TexturePack slot rule, 'packId:slot', targets its pack
            parent, separator, slot = key.partition(':') if isinstance(key, str) else ('', '', '')
            asset_id = self._normalize_asset_id(parent if separator and slot.isdigit() else key)
            if isinstance(asset_id, int) and 0 < asset_id <= _MAX_ASSET_ID:
                targets.add(asset_id)
        return targets

    def _post_prelearn_batch(
        self, scraper: _CacheScraperLike, entries: _JsonList, headers: dict[str, str] | None
    ) -> list[_JsonObject]:
        """Send one V3 batch for prelearning and return its per-asset results."""
        try:
            data = _scraper_https_post_json(
                scraper,
                'assetdelivery.roblox.com',
                '/v3/assets/batch',
                _dumps({'assets': entries}),
                headers,
            )
            envelope = as_json_object(_loads(data)) if data else None
        except _BEST_EFFORT_ERRORS:
            return []
        items = as_json_array(envelope.get('assets')) if envelope is not None else None
        return [item for raw in items or () if (item := as_json_object(raw)) is not None]

    def _prelearn_default_files(
        self, scraper: _CacheScraperLike, index: LearnedLocations, wanted: list[int]
    ) -> set[int]:
        """Learn each target's default file and asset type, 50 targets per batch.

        Returns the targets Roblox answered for, including refusals such as
        private or deleted assets, which are not worth asking about again soon.
        """
        started = time.perf_counter()
        cookie = _scraper_get_roblosecurity(scraper)
        headers = {'Cookie': f'.ROBLOSECURITY={cookie};'} if cookie else None
        learned = 0
        answered: set[int] = set()
        unavailable: list[int] = []
        for chunk in batched(wanted, _PRELEARN_BATCH_SIZE, strict=False):
            entries: _JsonList = [
                {
                    'requestId': str(asset_id),
                    'asset': {'assetId': asset_id},
                    'version': {'stable': {}},
                }
                for asset_id in chunk
            ]
            for item in self._post_prelearn_batch(scraper, entries, headers):
                request_id = str(item.get('requestId'))
                if not request_id.isdigit():
                    continue
                asset_id = int(request_id)
                if _v3_error_codes(item) & _UNAVAILABLE_V3_ERRORS:
                    unavailable.append(asset_id)
                    answered.add(asset_id)
                    continue
                raw_type = item.get('assetTypeId')
                if not isinstance(raw_type, int) or isinstance(raw_type, bool) or raw_type <= 0:
                    continue
                answered.add(asset_id)
                # A TexturePack manifest location is not one of its slot files
                if raw_type == _TEXTUREPACK_TYPE_ID:
                    index.remember_type(asset_id, raw_type)
                    continue
                urls = batch_response_locations(item)
                for url in urls:
                    index.learn(url, LearnedAsset(asset_id, None, raw_type))
                learned += bool(urls)
        log_buffer.log(
            'Replacer',
            f'Learned original CDN files for {learned} of {format_count(wanted, "rule target")}'
            + (f'; {len(unavailable)} unavailable' if unavailable else '')
            + f' in {time.perf_counter() - started:.1f}s',
        )
        return answered

    def _prelearn_client_files(
        self,
        scraper: _CacheScraperLike,
        *,
        asset_ids: set[int] | None = None,
        template_keys: set[str] | None = None,
    ) -> set[int]:
        """Ask for rule targets the way the client does, to learn the files it downloads.

        Replays each V3 batch entry shape the client was seen using for an
        asset type, for every rule target of that type. TexturePacks replay
        one entry per slot. This covers a bulk download that comes before any
        join in which the client looked those targets up. Each shape is
        replayed at most once per target per session, so a client alternating
        between shapes, such as image qualities, does not repeat the work.
        ``template_keys`` limits the run to the keys that just gained a shape.

        Returns the targets Roblox gave no answer for.
        """
        index = self._learned_locations
        if index is None:
            return set()
        templates = index.v3_templates()
        if template_keys is not None:
            templates = {key: value for key, value in templates.items() if key in template_keys}
        if not templates:
            return set()
        if asset_ids is None:
            asset_ids = self._rule_target_ids(self.config_manager.get_all_replacements())
        types = index.asset_types(asset_ids)
        with self._precheck_state_lock:
            pending = sorted(
                (asset_id, key, shape_id)
                for asset_id, type_id in types.items()
                for key, shapes in templates.items()
                if key.partition(':')[0] == str(type_id)
                for shape_id in map(_shape_id, shapes)
                if (asset_id, key, shape_id) not in self._prelearn_client_attempted
            )[:_PRELEARN_LIMIT]
            self._prelearn_client_attempted.update(pending)
        if not pending:
            return set()
        shapes_by_id = {
            (key, _shape_id(shape)): shape for key, shapes in templates.items() for shape in shapes
        }

        started = time.perf_counter()
        cookie = _scraper_get_roblosecurity(scraper)
        headers = {'Cookie': f'.ROBLOSECURITY={cookie};'} if cookie else None
        learned: set[int] = set()
        replied: set[int] = set()
        for chunk in batched(pending, _PRELEARN_BATCH_SIZE, strict=False):
            entries: _JsonList = [
                {
                    **shapes_by_id[key, shape_id],
                    'requestId': f'{asset_id}/{key}/{number}',
                    'asset': {'assetId': asset_id},
                }
                for number, (asset_id, key, shape_id) in enumerate(chunk)
            ]
            for item in self._post_prelearn_batch(scraper, entries, headers):
                # requestId is 'assetId/templateKey/entryNumber'
                parts = str(item.get('requestId')).split('/')
                if len(parts) != 3 or not parts[0].isdigit() or int(parts[0]) not in types:
                    continue
                asset_id, key = int(parts[0]), parts[1]
                replied.add(asset_id)
                slot = key.partition(':')[2]
                map_index = int(slot) if slot.isdigit() else None
                for url in batch_response_locations(item):
                    index.learn(url, LearnedAsset(asset_id, map_index, types[asset_id]))
                    learned.add(asset_id)
        targets = {asset_id for asset_id, _, _ in pending}
        log_buffer.log(
            'Replacer',
            f"Learned the client's own CDN files for {len(learned)} of "
            f'{format_count(targets, "rule target")} in {time.perf_counter() - started:.1f}s',
        )
        return targets - replied

    def _precheck_texpack_layouts(self, replacements_tuple: ReplacementMaps) -> None:
        """Pre-fetch layouts for pack-specific ORM slot keys in any replacement mode."""
        scraper = self._cache_scraper
        if scraper is None or not hasattr(scraper, 'prefetch_texpack_layout'):
            return

        replacements, removals, cdn_replacements, local_replacements = replacements_tuple
        replacements = {
            key: value
            for key, value in replacements.items()
            if self._normalize_asset_id(value) not in {0, 1}
        }
        parent_ids: set[int] = set()
        for key in (
            set(replacements.keys())
            | set(cdn_replacements.keys())
            | set(local_replacements.keys())
            | set(removals)
        ):
            if not isinstance(key, str) or ':' not in key:
                continue
            parent_raw, global_index_raw = key.split(':', 1)
            if not parent_raw.isdigit() or not global_index_raw.isdigit():
                continue
            if int(global_index_raw) >= 2:
                parent_ids.add(int(parent_raw))

        for parent_id in sorted(parent_ids):
            log_buffer.log(
                'TexPackTrace',
                f'Precheck: fetching TexturePack XML layout for pack {parent_id} because a slot >=2 rule exists',
            )
            scraper.prefetch_texpack_layout(parent_id)

    # Rig auto-conversion helpers

    def _is_anim_asset_id(self, asset_id: int) -> bool:
        """Check whether an asset ID is an animation type via the economy API."""
        scraper = self._cache_scraper
        if scraper is None:
            return False
        try:
            cookie = _scraper_get_roblosecurity(scraper)
            extra = {'Cookie': f'.ROBLOSECURITY={cookie};'} if cookie else {}
            data = _scraper_https_get(
                scraper,
                'economy.roblox.com',
                f'/v2/assets/{asset_id}/details',
                extra_headers=extra or None,
            )
            if data:
                info = json.loads(data)
                return int(info.get('AssetTypeId', -1)) in self._ANIM_TYPE_IDS
        except OSError, RuntimeError, TypeError, ValueError:
            pass
        return False

    def _is_anim_replacement_key(self, key: object) -> bool:
        """Return True if this local-replacement key targets an animation asset."""
        # All animation-related string keys: virtual rig-filter types + every
        # named animation asset type from ASSET_TYPES
        if isinstance(key, str):
            if key in self._VIRTUAL_ANIM_RIG:
                return True
            type_id = self._REVERSE.get(key.lower())
            if type_id in self._ANIM_TYPE_IDS and self.ASSET_TYPES.get(type_id) == key:
                return True
            # TexturePack slot keys (e.g. "12345:2") are never animations
            if ':' in key:
                return False
        # Numeric asset ID — look up via economy API
        if not isinstance(key, int | str) or isinstance(key, bool):
            return False
        try:
            aid = int(key)
        except TypeError, ValueError:
            return False
        return self._is_anim_asset_id(aid)

    def precheck_anim_rigs(self) -> None:
        try:
            self._CONV_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        replacements_tuple = self.config_manager.get_all_replacements()
        _, _, _, local_replacements = replacements_tuple

        anim_exts = {'.rbxm', '.rbxmx'}

        # Collect local paths that are definitely animation replacements.
        # Check: animation key/type, .rbxm/.rbxmx extension, or asset type via API.
        paths_to_process: dict[str, None] = {}

        for key, path_value in local_replacements.items():
            local_path = str(path_value)
            if local_path in paths_to_process:
                continue
            if Path(local_path).suffix.lower() in anim_exts or self._is_anim_replacement_key(key):
                paths_to_process[local_path] = None

        # Predownloaded ID-to-ID replacements: check replacement asset ID via API,
        # then fall back to extension and magic-byte sniffing.
        for repl_id, path_value in self._predownloaded.items():
            local_path = str(path_value)
            if local_path in paths_to_process:
                continue
            if Path(local_path).suffix.lower() in anim_exts:
                paths_to_process[local_path] = None
                continue
            # Check the replacement asset ID itself via economy API
            try:
                if self._is_anim_asset_id(int(repl_id)):
                    paths_to_process[local_path] = None
                    continue
            except TypeError, ValueError:
                pass
            # Last resort: peek at magic bytes for .dat / extensionless files
            path = Path(local_path)
            head = _read_replacement_prefix(path, 64)
            if head is not None and (
                head.startswith(b'<roblox!')
                or b'KeyframeSequence' in head
                or b'CurveAnimation' in head
            ):
                paths_to_process[local_path] = None

        converted = 0
        for local_path in paths_to_process:
            p = Path(local_path)
            if not p.exists():
                continue
            data = _read_replacement_bytes(p)
            if data is None:
                continue

            # Only process animation files
            rig = _detect_rig(data)
            if rig == 'unknown':
                continue

            with self._anim_lock:
                self._anim_repl_rig[local_path] = rig

            # Pre-create the opposite rig KeyframeSequence version
            for target_rig in ('R6', 'R15'):
                if target_rig == rig:
                    continue
                self.get_or_create_converted(local_path, target_rig, data=data)

            # Pre-create CurveAnimation versions for both rigs (needed when the CDN
            # asset is a CurveAnimation — we must serve back a CurveAnimation)
            for target_rig in ('R6', 'R15'):
                self.get_or_create_converted_curve(local_path, target_rig, data=data)
            converted += 1

        log_buffer.log(
            'AnimConv',
            f'Pre-conversion complete: {format_count(converted, "animation")} processed',
        )

    def get_or_create_converted(
        self, local_path: str, target_rig: str, data: bytes | None = None
    ) -> str | None:
        """Return path to a rig-converted copy of local_path, creating it if needed."""
        p = Path(local_path)
        if not p.exists():
            return None

        try:
            if data is None:
                data = strip_roblox_metadata(p, p.read_bytes())
            content_key = hashlib.sha256(data).hexdigest()[:16]
        except OSError:
            return None

        cache_key = f'{content_key}_{target_rig}'

        with self._anim_lock:
            if cache_key in self._anim_conv_paths:
                cp = Path(self._anim_conv_paths[cache_key])
                if cp.exists():
                    return str(cp)

        # Build converted file path
        out_path = self._CONV_CACHE_DIR / f'{cache_key}.rbxmx'
        if out_path.exists():
            with self._anim_lock:
                self._anim_conv_paths[cache_key] = str(out_path)
            return str(out_path)

        try:
            self._CONV_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _write_rig_converted_animation(data, out_path, target_rig)
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log('AnimConv', f'Conversion failed for {p.name} -> {target_rig}: {exc}')
            return None

        with self._anim_lock:
            self._anim_conv_paths[cache_key] = str(out_path)
        log_buffer.log('AnimConv', f'Created {target_rig} version: {out_path.name}')
        return str(out_path)

    def get_or_create_converted_curve(
        self, local_path: str, target_rig: str, data: bytes | None = None
    ) -> str | None:
        """Return path to a rig-converted CurveAnimation copy of local_path, creating it if needed.

        Pipeline: source -> XML (if binary) -> KeyframeSequence (if CurveAnimation)
                  -> rig-convert if needed -> CurveAnimation
        """
        p = Path(local_path)
        if not p.exists():
            return None

        try:
            if data is None:
                data = strip_roblox_metadata(p, p.read_bytes())
            content_key = hashlib.sha256(data).hexdigest()[:16]
        except OSError:
            return None

        cache_key = f'{content_key}_{target_rig}_curve'

        with self._anim_lock:
            if cache_key in self._anim_conv_paths:
                cp = Path(self._anim_conv_paths[cache_key])
                if cp.exists():
                    return str(cp)

        out_path = self._CONV_CACHE_DIR / f'{cache_key}.rbxmx'
        if out_path.exists():
            with self._anim_lock:
                self._anim_conv_paths[cache_key] = str(out_path)
            return str(out_path)

        try:
            self._CONV_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _write_curve_converted_animation(data, out_path, target_rig)
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log(
                'AnimConv',
                f'CurveAnim conversion failed for {p.name} -> {target_rig}: {exc}',
            )
            return None

        with self._anim_lock:
            self._anim_conv_paths[cache_key] = str(out_path)
        log_buffer.log(
            'AnimConv',
            f'Created {target_rig} CurveAnimation version: {out_path.name}',
        )
        return str(out_path)

    def detect_repl_rig(self, local_path: str) -> str:
        """Detect and cache the rig type of a local replacement animation file."""
        with self._anim_lock:
            if local_path in self._anim_repl_rig:
                return self._anim_repl_rig[local_path]
        try:
            path = Path(local_path)
            rig = _detect_rig(strip_roblox_metadata(path, path.read_bytes()))
        except _BEST_EFFORT_ERRORS:
            rig = 'unknown'
        with self._anim_lock:
            self._anim_repl_rig[local_path] = rig
        return rig

    def _is_anim_entry(self, e: _JsonObject) -> bool:
        """Return True if batch entry is an animation asset type."""
        tid = e.get('assetTypeId')
        if tid in self._ANIM_TYPE_IDS:
            return True
        at_name = str(e.get('assetType', '')).lower()
        mapped = self._REVERSE.get(at_name)
        return mapped in self._ANIM_TYPE_IDS

    def _route_texpack_slot_id_replacement(
        self,
        *,
        batch_id: str,
        req_id: object,
        aid: _ReplacementKey,
        replacement_id: int,
        source_key: _ReplacementKey,
        map_index: int | None,
        is_solidmodel: bool,
    ) -> bool:
        scraper = self._cache_scraper
        if scraper is None:
            return False

        local_tgt = self._predownloaded.get(replacement_id)
        if local_tgt is None:
            dl_path = APP_CACHE_DIR / f'predownloaded/{replacement_id}.dat'
            dl_path.parent.mkdir(parents=True, exist_ok=True)
            if not dl_path.exists():
                log_buffer.log(
                    'Replacer',
                    f'Downloading asset {replacement_id} for KTX2 conversion...',
                )
                extra_hdrs: dict[str, str] = {}
                cookie = _scraper_get_roblosecurity(scraper)
                if cookie:
                    extra_hdrs['Cookie'] = f'.ROBLOSECURITY={cookie};'
                scraped_data, _dl_status = _scraper_fetch_asset_with_place_id_retry(
                    scraper,
                    str(replacement_id),
                    extra_headers=extra_hdrs or None,
                )
                if scraped_data:
                    dl_path.write_bytes(scraped_data)
            if dl_path.exists():
                local_tgt = str(dl_path)

        if local_tgt is None:
            return False

        self._route_local(
            f'{batch_id}_{req_id}',
            aid,
            local_tgt,
            is_solidmodel=is_solidmodel,
            is_texpack=True,
            source_key=source_key,
            map_index=map_index,
        )
        return True

    @staticmethod
    def rewrite_direct_asset_id(path: str, replacements_tuple: ReplacementMaps) -> str:
        """Apply exact ID swaps to unbatched asset-delivery requests."""
        if not is_direct_asset_path(path) or direct_asset_id(path) is None:
            return path
        parsed = urlparse(path)
        id_path = re.fullmatch(r'/v[12]/assetId/([0-9]+)/?', parsed.path)
        if id_path is not None:
            original_id = int(id_path.group(1))
            start, end = id_path.span(1)
        else:
            matches = list(re.finditer(r'([?&])id=([0-9]+)(?=&|$)', path))
            if len(matches) != 1:
                return path
            match = matches[0]
            ids = [
                value
                for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                if key == 'id'
            ]
            if ids != [match.group(2)]:
                return path
            original_id = int(match.group(2))
            start, end = match.span(2)
        replacements, removals, cdn_replacements, local_replacements = replacements_tuple
        if (
            original_id in removals
            or original_id in local_replacements
            or original_id in cdn_replacements
        ):
            return path
        replacement_id = replacements.get(original_id)
        # Private predownloaded targets cannot be resolved through the public direct endpoint
        if (
            replacement_id is None
            or replacement_id in {0, 1, original_id}
            or replacement_id in TextureStripper._predownloaded
        ):
            return path
        return f'{path[:start]}{replacement_id}{path[end:]}'

    # Batch request (called from server MITM thread)

    def process_batch_request(
        self,
        body: bytes,
        req_headers: dict[str, str],
        replacements_tuple: ReplacementMaps,
        batch_id: str = '',
    ) -> tuple[bytes, bytes] | bytes:
        """Modify batch JSON: removals, ID replacements, CDN/local routing.

        Returns ``(modified_body, scraper_body)`` where *scraper_body* has
        the original asset IDs restored (index-aligned with the upstream
        response) so the cache scraper stores content under original IDs.
        """
        del req_headers
        if not body:
            return body, body
        try:
            data = _loads(body)
        except TypeError, ValueError:
            return body
        if not isinstance(data, list):
            return body
        self._register_batch(batch_id)
        # The server's tuple may have been read just before a UI config toggle.
        # Resolve it again after synchronizing the generation so this batch is
        # never populated from the old config snapshot.
        if getattr(self.config_manager, 'replacements_generation', None) is not None:
            replacements_tuple = self.config_manager.get_all_replacements()

        replacements, removals, cdn_replacements, local_replacements = replacements_tuple
        filtered_routes = self._filtered_replacements()
        replacements = {
            key: value
            for key, value in replacements.items()
            if self._normalize_asset_id(value) not in {0, 1}
        }
        # Move pre-downloaded private replacements into local_replacements so
        # they follow the exact same code path as user-configured local files
        # (keeps batch body unmodified, CDN URL mapped at response time).
        if self._predownloaded:
            replacements = dict(replacements)
            local_replacements = dict(local_replacements)
            for orig_id, repl_id in list(replacements.items()):
                predownloaded = self._predownloaded.get(int(repl_id))
                if predownloaded is not None:
                    # A TexturePack API download is an XML manifest, not a
                    # texture payload. Never route it to Color/Normal/ORM CDN
                    # requests; retain the parent ID replacement instead.
                    try:
                        with Path(predownloaded).open('rb') as replacement_file:
                            head = replacement_file.read(2048).lower()
                    except OSError:
                        head = b''
                    if b'<texturepack_version>' in head:
                        continue
                    del replacements[orig_id]
                    local_replacements[orig_id] = predownloaded

        # Pre-resolve TexturePack sub-asset IDs to slot keys.
        # If the user targets a sub-asset ID (e.g. 7547298681, the normal map),
        # we convert it to "parentId:mapIndex" (e.g. "7547298786:1") so the slot
        # replacement below can match the correct batch entry.
        # This lookup is populated by cache_scraper whenever a TexturePack is cached.
        if self._cache_scraper is not None:
            lookup = getattr(self._cache_scraper, '_texpack_subasset_lookup', {})
            if lookup:
                all_src_ids = (
                    set(replacements.keys())
                    | set(cdn_replacements.keys())
                    | set(local_replacements.keys())
                    | removals
                )
                needs_resolve = all_src_ids & set(lookup.keys())
                if needs_resolve:
                    replacements = dict(replacements)
                    cdn_replacements = dict(cdn_replacements)
                    local_replacements = dict(local_replacements)
                    removals = set(removals)
                    for sub_id in needs_resolve:
                        parent_id, map_idx = lookup[sub_id]
                        slot_key = f'{parent_id}:{map_idx}'
                        if sub_id in replacements:
                            replacements[slot_key] = replacements.pop(sub_id)
                        if sub_id in cdn_replacements:
                            cdn_replacements[slot_key] = cdn_replacements.pop(sub_id)
                        if sub_id in local_replacements:
                            local_replacements[slot_key] = local_replacements.pop(sub_id)
                        if sub_id in removals:
                            removals.discard(sub_id)
                            removals.add(slot_key)

        # If any replacement targets are newly added (not yet checked),
        # trigger a background precheck so the next batch can serve them locally.
        if replacements and self._cache_scraper is not None:
            now = time.monotonic()
            with self._precheck_state_lock:
                unknown = {
                    int(v)
                    for v in replacements.values()
                    if int(v) not in self._predownloaded
                    and int(v) not in self._checked_public
                    and int(v) not in self._precheck_pending
                    and self._precheck_retry_after.get(int(v), 0.0) <= now
                }
            if unknown:
                Thread(
                    target=self.precheck_replacements,
                    name='ReplacementPrecheck',
                    daemon=True,
                ).start()

        modified = False
        # Track original IDs for items that undergo ID replacement so the
        # scraper body can be built with original IDs after the loop.
        id_swapped: dict[int, _JsonValue] = {}  # index → original_aid

        # Convert TexturePack slot removals to blank-placeholder local routes.
        # Dropping a slot from the batch breaks the entire TexturePack in Roblox;
        # serving a 1x1 blank KTX2 keeps the pack intact for the other slots.
        # Matches "parentId:mapIndex" and wildcard "TexturePack:N" removal keys.
        synthetic_slot_removals: set[int | str] = set()
        if removals:
            tp_slot_removals = {
                r
                for r in removals
                if (
                    isinstance(r, str)
                    and ':' in r
                    and r.split(':', 1)[1].isdigit()
                    and (r.split(':', 1)[0].isdigit() or r.split(':', 1)[0] == 'TexturePack')
                )
            }
            if tp_slot_removals:
                blank = self._get_blank_ktx2_path()
                if blank:
                    removals = set(removals) - tp_slot_removals
                    local_replacements = dict(local_replacements)
                    for r in tp_slot_removals:
                        # An explicit replacement for this slot wins over a
                        # removal inherited from another enabled config.
                        if r not in local_replacements:
                            local_replacements[r] = blank
                            synthetic_slot_removals.add(r)
                    log_buffer.log(
                        'TexPack',
                        f'Routing {format_count(tp_slot_removals, "slot removal")} to blank placeholder',
                    )

        slot_target_ids: set[int] = set()
        all_texpack_rule_keys = (
            set(replacements.keys())
            | set(cdn_replacements.keys())
            | set(local_replacements.keys())
            | set(removals)
        )
        for key in all_texpack_rule_keys:
            if isinstance(key, str) and ':' in key:
                pk = key.split(':', 1)[0]
                if pk.isdigit():
                    slot_target_ids.add(int(pk))
        texpack_request_slots = self._build_texpack_request_slot_map(data, slot_target_ids)

        orig_len = len(data)
        filtered_data: _JsonList = []
        filtered_slots: dict[int, int] = {}
        filtered_type_keys: list[list[_ReplacementKey]] = []
        filtered_anim_flags: list[bool] = []
        removed_ids: list[_ReplacementKey] = []
        removed_request_ids: list[tuple[_JsonValue, _JsonValue]] = []
        removed_entries: _JsonList = []
        any_replacement = False
        for old_idx, e in enumerate(data):
            if not isinstance(e, dict):
                continue
            map_index = texpack_request_slots.get(old_idx)
            aid = self._normalize_asset_id(e.get('assetId'))
            slot_key = f'{aid}:{map_index}' if (aid is not None and map_index is not None) else None
            wildcard_key = f'TexturePack:{map_index}' if map_index is not None else None
            type_keys = self._get_type_keys(e)
            is_animation = self._is_anim_entry(e)
            replacement_keys = (
                ([slot_key] if slot_key else [])
                + ([wildcard_key] if wildcard_key else [])
                + ([aid] if aid is not None else [])
                + type_keys
            )
            if is_animation:
                replacement_keys += list(self._VIRTUAL_ANIM_RIG)
            has_replacement = any(
                key in source
                and not (source is local_replacements and key in synthetic_slot_removals)
                for key in replacement_keys
                for source in (replacements, cdn_replacements, local_replacements)
            )
            any_replacement |= has_replacement
            if not has_replacement and self._should_remove(e, removals, map_index):
                removed_ids.append(aid if aid is not None else '?')
                request_id = e.get('requestId')
                if isinstance(request_id, str | int) and not isinstance(request_id, bool):
                    removed_request_ids.append((request_id, e.get('assetId')))
                    removed_entries.append(e)
                continue
            new_idx = len(filtered_data)
            filtered_data.append(e)
            filtered_type_keys.append(type_keys)
            filtered_anim_flags.append(is_animation)
            if old_idx in texpack_request_slots:
                filtered_slots[new_idx] = texpack_request_slots[old_idx]
        data = filtered_data
        texpack_request_slots = filtered_slots
        if len(data) < orig_len:
            self.log_removals(removed_ids)
            removals_recorded = False
            if removed_request_ids and batch_id:
                with self._lock:
                    if batch_id in self._batch_generations:
                        self._removed_request_ids[batch_id] = removed_request_ids
                        removals_recorded = True
            if not removals_recorded:
                removed_entries = []
            modified = True

        # Slot rules can affect an ORM request even when its own slot did not match
        if (
            not modified
            and not any_replacement
            and not filtered_routes
            and not any(isinstance(key, str) and ':' in key for key in all_texpack_rule_keys)
        ):
            return body, body

        # Pre-build ORM channel override index.
        # Global indices 2-5 in local_replacements map to ORM sub-channels:
        #   GI2 = Metalness (ORM.R), GI3 = Roughness (ORM.G),
        #   GI4 = Emissive  (ORM.B), GI5 = Height    (ORM.A).
        # All route through the ORM compositor targeting Roblox fidelity slot 2
        # (the combined ORM CDN request).  The mapping is GLOBAL and FIXED —
        # it does NOT depend on the per-asset XML tag ordering.
        global_index_channel = {
            2: 'metalness',
            3: 'roughness',
            4: 'emissive',
            5: 'height',
        }
        # _orm_overrides: pack_id_or_'TexturePack' -> {channel_name: local_path}
        orm_overrides: dict[int | str, dict[str, str | None]] = {}
        # Normal is a full physical slot (GI1), but ORM roughness mip generation
        # needs its vectors as an input when the same TexturePack overrides it.
        normal_overrides: dict[int | str, str | int | None] = {}
        # Seed GI1 from ID replacements, then let CDN/local replacements win on
        # the same key just like the normal routing specificity rules do.
        for nk, nv in replacements.items():
            if not isinstance(nk, str) or ':' not in nk:
                continue
            npk, ngi = nk.split(':', 1)
            if ngi != '1' or self._normalize_asset_id(nv) in {0, 1}:
                continue
            normal_overrides[int(npk) if npk.isdigit() else npk] = nv
        # Scan both cdn_replacements and local_replacements. Local replacements
        # are processed last so they win on key collisions.
        vs2_sources: dict[_ReplacementKey, str] = {**cdn_replacements, **local_replacements}
        for ck, cv in vs2_sources.items():
            if not isinstance(ck, str) or ':' not in ck:
                continue
            pk, gi_str = ck.split(':', 1)
            if not gi_str.isdigit():
                continue
            gi = int(gi_str)
            pk_key: int | str = int(pk) if pk.isdigit() else pk
            if gi == 1:
                normal_overrides[pk_key] = cv
                continue
            if gi < 2:
                continue  # GI0 is the Color full-slot route.
            ch = global_index_channel.get(gi)
            if not ch:
                continue
            # KTX2/KTX paths (e.g. blank placeholder) are not valid scalar PNG
            # sources; treat them as None = zero out the requested ORM channel.
            cv_value = cv
            cv_resolved: str | None = (
                None if (cv_value.lower().endswith(('.ktx2', '.ktx'))) else cv_value
            )
            orm_overrides.setdefault(pk_key, {})[ch] = cv_resolved
        for idx, e in enumerate(data):
            if not isinstance(e, dict):
                continue
            aid_raw = e.get('assetId')
            aid = self._normalize_asset_id(aid_raw)
            req_id = e.get('requestId')
            type_keys = filtered_type_keys[idx]
            is_animation = filtered_anim_flags[idx]
            is_solidmodel = (e.get('assetTypeId') == 39) or (
                self._REVERSE.get(str(e.get('assetType', '')).lower()) == 39
            )

            # Build slot key from request metadata first. The fidelity field can
            # collapse distinct TexturePack CDN entries to slot 0.
            # slot_key = "assetId:mapIndex" (e.g. "7547298786:1" for the normal-map slot).
            # wildcard_key = "TexturePack:N" matches the N-th slot of ANY TexturePack.
            map_index = texpack_request_slots.get(idx)
            slot_key = f'{aid}:{map_index}' if (aid is not None and map_index is not None) else None
            wildcard_key = f'TexturePack:{map_index}' if map_index is not None else None

            # Resolve specificity across *all* replacement modes before doing
            # anything. An exact local/CDN rule must prevent a broader type ID
            # rule from rewriting the request to a shared asset, otherwise the
            # exact override becomes attached to CDN URLs used by every asset
            # rewritten by that type rule.
            replacement_key_groups: tuple[list[_ReplacementKey], ...] = (
                ([slot_key] if slot_key else []),
                ([aid] if aid is not None else []),
                ([wildcard_key] if wildcard_key else []),
                type_keys,
            )
            winning_keys: list[_ReplacementKey] = next(
                (
                    keys
                    for keys in replacement_key_groups
                    if any(
                        key in source
                        for key in keys
                        for source in (
                            replacements,
                            cdn_replacements,
                            local_replacements,
                        )
                    )
                ),
                list[_ReplacementKey](),
            )
            winning_local_key = next(
                (key for key in winning_keys if key in local_replacements), None
            )
            winning_cdn_key = next((key for key in winning_keys if key in cdn_replacements), None)
            if filtered_routes and req_id and aid and map_index is None and not is_solidmodel:
                candidates = self._filtered_candidates(
                    replacement_key_groups,
                    winning_keys,
                    filtered_routes,
                    local_replacements.get(winning_local_key)
                    if winning_local_key is not None
                    else None,
                    cdn_replacements.get(winning_cdn_key) if winning_cdn_key is not None else None,
                )
                if candidates:
                    self._queue_filtered_pending(f'{batch_id}_{req_id}', candidates)
                    continue
            matched = None
            if winning_local_key is None and winning_cdn_key is None:
                matched = next((key for key in winning_keys if key in replacements), None)
            if matched is not None:
                replacement_id = replacements[matched]

                # Only a slot/sub-asset rule represents a single image that
                # needs downloading and KTX2 conversion.  Whole TexturePack
                # ID/type rules must keep the normal parent-ID swap below so
                # Roblox resolves every map from the replacement pack.  Treating
                # a whole pack as an image downloads its XML and serves that XML
                # for every slot, effectively removing all textures.
                is_texpack_slot_match = matched in {slot_key, wildcard_key}

                if (
                    is_texpack_slot_match
                    and req_id
                    and aid
                    and str(replacement_id).isdigit()
                    and self._route_texpack_slot_id_replacement(
                        batch_id=batch_id,
                        req_id=req_id,
                        aid=aid,
                        replacement_id=int(replacement_id),
                        source_key=matched,
                        map_index=map_index,
                        is_solidmodel=is_solidmodel,
                    )
                ):
                    modified = True
                    continue  # Skip the usual e['assetId'] = replacement_id logic

                e['assetId'] = replacement_id
                id_swapped[idx] = aid_raw
                slot_info = f' (slot {map_index})' if (slot_key and slot_key == matched) else ''
                log_buffer.log('Replacer', f'Replaced {aid} -> {replacement_id}{slot_info}')
                modified = True

            # CDN / local routing — slot key / wildcard key takes priority
            if req_id and aid:
                # ORM channel compositing (virtual slots 2-5)
                # When the fidelity slot is 2 (ORM) and per-channel PNG overrides
                # are configured via VSN keys (N≥2), composite them into one texture.
                # This check runs BEFORE normal local_key routing so that e.g.
                # "packId:2 → metalness.png" is composited rather than served raw.
                if map_index == 2 and orm_overrides:
                    orm_chs: dict[str, str | None] = {}
                    # Wildcard always lowest priority
                    orm_chs.update(orm_overrides.get('TexturePack', {}))
                    # Pack-specific overrides win
                    if aid in orm_overrides:
                        orm_chs.update(orm_overrides[aid])
                    if orm_chs:
                        normal_source = normal_overrides.get('TexturePack')
                        if aid in normal_overrides:
                            normal_source = normal_overrides[aid]
                        comp = self._build_orm_composite(
                            aid,
                            orm_chs,
                            normal_source=normal_source,
                        )
                        if comp:
                            self._route_local(
                                f'{batch_id}_{req_id}',
                                aid,
                                comp,
                                is_solidmodel=is_solidmodel,
                                is_texpack=True,
                                source_key=f'ORM[{", ".join(sorted(orm_chs))}]',
                                map_index=map_index,
                            )
                            modified = True
                            continue
                        # Composite failed — fall through to normal routing as best-effort

                # Only the globally winning specificity may route this asset.
                # Prefer explicit local content, then CDN, then the ID rule
                # already handled above when conflicting configs use the same
                # key at the same specificity.
                all_keys = list(winning_keys)
                # For animation entries, also check virtual rig-filter keys as fallback
                if is_animation:
                    all_keys += list(self._VIRTUAL_ANIM_RIG)

                cdn_key = winning_cdn_key
                # Prefer real local replacements over blank routes synthesized
                # from removal rules. A synthesized route is only a fallback
                # when no replacement of any kind matched this asset.
                local_key = (
                    winning_local_key if winning_local_key not in synthetic_slot_removals else None
                )
                if local_key is None and matched is None and cdn_key is None:
                    local_key = next(
                        (
                            k
                            for k in all_keys
                            if k in local_replacements and k in synthetic_slot_removals
                        ),
                        None,
                    )
                if local_key is not None:
                    # Check if this replacement specifically targets a TexturePack slot or type
                    is_texpack = (
                        (':' in str(local_key))
                        or (e.get('assetTypeId') == 63)
                        or (self._REVERSE.get(str(e.get('assetType', '')).lower()) == 63)
                    )
                    repl_local_path = local_replacements[local_key]
                    self._route_local(
                        f'{batch_id}_{req_id}',
                        aid,
                        repl_local_path,
                        is_solidmodel=is_solidmodel,
                        is_texpack=is_texpack,
                        source_key=local_key,
                        map_index=map_index,
                    )
                    # Tag animation replacements for upstream rig detection.
                    # Determine required_rig from virtual type keys, or 'any' for normal types.
                    if is_animation:
                        if str(local_key) in self._VIRTUAL_ANIM_RIG:
                            # Collect all virtual keys in local_replacements pointing to the
                            # same file — user may have "R6Animation, R15Animation" in one rule.
                            covered = frozenset(
                                self._VIRTUAL_ANIM_RIG[vk]
                                for vk in self._VIRTUAL_ANIM_RIG
                                if local_replacements.get(vk) == repl_local_path
                            )
                            required_rig = 'any' if covered >= {'R6', 'R15', 'unknown'} else covered
                        else:
                            required_rig = 'any'
                        self._queue_anim_pending(
                            f'{batch_id}_{req_id}',
                            (str(repl_local_path), required_rig),
                        )
                elif cdn_key is not None:
                    is_texpack_cdn = (
                        (':' in str(cdn_key))
                        or (e.get('assetTypeId') == 63)
                        or (self._REVERSE.get(str(e.get('assetType', '')).lower()) == 63)
                    )
                    self._route_cdn(
                        f'{batch_id}_{req_id}',
                        aid,
                        cdn_replacements[cdn_key],
                        is_solidmodel=is_solidmodel,
                        is_texpack=is_texpack_cdn,
                        map_index=map_index,
                    )

        if modified:
            # Removed entries still go upstream, after every routed entry so
            # response indexes stay aligned. Their answers teach the exact file
            # the client would download, and are replaced by removal errors
            result = _dumps([*data, *removed_entries])
            # Build scraper body: same structure but with original IDs restored
            # so the cache scraper stores content under the original asset IDs.
            if id_swapped:
                for i, orig_aid in id_swapped.items():
                    item = as_json_object(data[i])
                    if item is None:
                        continue
                    item['assetId'] = orig_aid
                scraper_body = _dumps(data)
            else:
                # The scraper never indexes removed assets
                scraper_body = _dumps(data) if removed_entries else result
            return result, scraper_body
        return body, body

    def _issue_synthetic_location_locked(
        self,
        item: _JsonObject,
        kind: str,
        target: str,
        *,
        req_item: _JsonObject | None = None,
        map_index: int | None = None,
    ) -> bool:
        """Assign a request-specific CDN URL for one replacement representation."""
        locations = batch_response_locations(item)
        if len(locations) != 1 or kind not in {'local', 'cdn'}:
            return False
        host = _synthetic_cdn_host(locations[0])
        if host is None:
            return False
        request = req_item or {}
        type_id = request.get('assetTypeId') or self._REVERSE.get(
            str(request.get('assetType', '')).lower()
        )
        synthetic_path = synthetic_cdn_path(
            self._normalize_asset_id(request.get('assetId')),
            map_index,
            type_id,
            route=(kind, target),
            generation=self._routes_generation,
        )
        synthetic_url = f'https://{host}{synthetic_path}'
        plural = item.get('locations')
        if isinstance(item.get('location'), str) and isinstance(plural, list):
            return False
        if isinstance(plural, list):
            if len(plural) != 1 or not isinstance(plural[0], dict):
                return False
            plural[0]['location'] = synthetic_url
        else:
            item['location'] = synthetic_url
        synthetic_key = f'https://{host}{synthetic_path}'
        self._synthetic_routes[synthetic_key] = (kind, target)
        while len(self._synthetic_routes) > _SYNTHETIC_CDN_ROUTE_LIMIT:
            self._synthetic_routes.popitem(last=False)
        return True

    def _process_batch_response_entry_locked(
        self,
        *,
        idx: int,
        item: _JsonObject,
        batch_id: str,
        req_data: _JsonList,
        req_ids_by_index: list[str],
        texpack_request_slots: dict[int, int],
        local_replacements: dict[_ReplacementKey, str],
        cdn_replacements: dict[_ReplacementKey, str],
        orm_overrides: dict[int | str, dict[str, str | None]],
        normal_overrides: dict[int | str, str | int | None],
    ) -> bool:
        """Register CDN routes and indicate whether this response item was rewritten."""
        req_id_raw = str(item.get('requestId', ''))
        # V1 has one location; V2 supplies per-format locations
        base_locs = tuple(
            dict.fromkeys(url.split('?', 1)[0] for url in batch_response_locations(item))
        )

        pending_key = ''
        if req_id_raw:
            by_response_id = f'{batch_id}_{req_id_raw}'
            if by_response_id in self._pending or by_response_id in self._filtered_pending:
                pending_key = by_response_id

        # Fallback: map by response index to the outbound requestId.
        # This handles batches where Roblox rewrites requestIds in the response.
        mapped_req_id = req_ids_by_index[idx] if idx < len(req_ids_by_index) else ''
        if not pending_key and mapped_req_id:
            by_request_index = f'{batch_id}_{mapped_req_id}'
            if by_request_index in self._pending or by_request_index in self._filtered_pending:
                pending_key = by_request_index

        req_item = as_json_object(req_data[idx]) if idx < len(req_data) else None
        if req_item is None:
            req_item = {}
        aid = self._normalize_asset_id(req_item.get('assetId'))
        map_index = texpack_request_slots.get(idx)

        if base_locs and not pending_key and aid is not None and map_index is not None:
            if map_index == 2 and orm_overrides:
                orm_chs: dict[str, str | None] = {}
                orm_chs.update(orm_overrides.get('TexturePack', {}))
                if aid in orm_overrides:
                    orm_chs.update(orm_overrides[aid])
                if orm_chs:
                    normal_source = normal_overrides.get('TexturePack')
                    if aid in normal_overrides:
                        normal_source = normal_overrides[aid]
                    comp = self._build_orm_composite(
                        aid,
                        orm_chs,
                        normal_source=normal_source,
                    )
                    if comp:
                        if not (
                            self._synthetic_cdn_enabled
                            and self._issue_synthetic_location_locked(
                                item, 'local', comp, req_item=req_item, map_index=map_index
                            )
                        ):
                            self._local_redirects.update(dict.fromkeys(base_locs, comp))
                        log_buffer.log(
                            'Local',
                            f'Will serve local for {base_locs[0][:60]}... '
                            f'(key=ORM[{", ".join(sorted(orm_chs))}], slot={map_index}, file={Path(comp).name})',
                        )
                        return False

            slot_key = f'{aid}:{map_index}'
            wildcard_key = f'TexturePack:{map_index}'
            # Match the request-side specificity order so an exact
            # asset override always beats a TexturePack wildcard or
            # type fallback during response recovery as well.
            all_keys = [slot_key, aid, wildcard_key, *self._get_type_keys(req_item)]
            local_key = next((k for k in all_keys if k in local_replacements), None)
            cdn_key = next((k for k in all_keys if k in cdn_replacements), None)
            if local_key is not None:
                local_path = self._convert_texpack_local(
                    local_replacements[local_key],
                    map_index=map_index,
                )
                if not (
                    self._synthetic_cdn_enabled
                    and self._issue_synthetic_location_locked(
                        item, 'local', local_path, req_item=req_item, map_index=map_index
                    )
                ):
                    for base_loc in base_locs:
                        self._local_redirects[base_loc] = local_path
                log_buffer.log(
                    'Local',
                    f'Will serve local for {base_locs[0][:60]}... '
                    f'(key={local_key}, slot={map_index}, file={Path(local_path).name})',
                )
                return False
            if cdn_key is not None:
                if not (
                    self._synthetic_cdn_enabled
                    and self._issue_synthetic_location_locked(
                        item,
                        'cdn',
                        cdn_replacements[cdn_key],
                        req_item=req_item,
                        map_index=map_index,
                    )
                ):
                    for base_loc in base_locs:
                        self._cdn_redirects[base_loc] = cdn_replacements[cdn_key]
                log_buffer.log(
                    'CDN',
                    f'Will redirect {base_locs[0][:60]}... (key={cdn_key}, slot={map_index})',
                )
                return False

        if not base_locs and pending_key and item.get('errors'):
            return self._route_unavailable_asset_locked(item, req_item, aid, pending_key)
        if not base_locs or not pending_key:
            return False
        filtered = self._filtered_pending.pop(pending_key, None)
        if filtered is not None:
            self._filtered_cdn_routes.update(dict.fromkeys(base_locs, filtered))
            log_buffer.log('Replacer', f'Will filter replacement for {base_locs[0][:60]}...')
        else:
            url_type, url_value = self._pending.pop(pending_key)
            with self._anim_lock:
                anim_pending = self._anim_local_pending.pop(pending_key, None)
            if not (
                anim_pending is None
                and self._synthetic_cdn_enabled
                and self._issue_synthetic_location_locked(
                    item, url_type, url_value, req_item=req_item, map_index=map_index
                )
            ):
                for base_loc in base_locs:
                    self._register_batch_response_route_locked(
                        base_loc, url_type, url_value, anim_pending
                    )

        return False

    def _texpack_channel_overrides(
        self,
        replacements: dict[_ReplacementKey, int],
        cdn_replacements: dict[_ReplacementKey, str],
        local_replacements: dict[_ReplacementKey, str],
    ) -> tuple[dict[int | str, dict[str, str | None]], dict[int | str, str | int | None]]:
        """Collect per-slot ORM channel and normal-map overrides for TexturePacks."""
        global_index_channel = {
            2: 'metalness',
            3: 'roughness',
            4: 'emissive',
            5: 'height',
        }
        orm_overrides: dict[int | str, dict[str, str | None]] = {}
        normal_overrides: dict[int | str, str | int | None] = {}
        for nk, nv in replacements.items():
            if not isinstance(nk, str) or ':' not in nk:
                continue
            npk, ngi = nk.split(':', 1)
            if ngi != '1' or self._normalize_asset_id(nv) in {0, 1}:
                continue
            normal_overrides[int(npk) if npk.isdigit() else npk] = nv
        for ck, cv in {**cdn_replacements, **local_replacements}.items():
            if not isinstance(ck, str) or ':' not in ck:
                continue
            pk, gi_str = ck.split(':', 1)
            if not gi_str.isdigit():
                continue
            gi = int(gi_str)
            pk_key: int | str = int(pk) if pk.isdigit() else pk
            if gi == 1:
                normal_overrides[pk_key] = cv
                continue
            ch = global_index_channel.get(gi)
            if not ch:
                continue
            cv_resolved: str | None = None if cv.lower().endswith(('.ktx2', '.ktx')) else cv
            orm_overrides.setdefault(pk_key, {})[ch] = cv_resolved
        return orm_overrides, normal_overrides

    def _trim_sticky_routes_locked(self) -> None:
        """Bound original-URL routes that are no longer consumed on use."""
        if not self._synthetic_cdn_enabled:
            return
        _trim_oldest(self._local_redirects, _STICKY_ROUTE_LIMIT)
        _trim_oldest(self._cdn_redirects, _STICKY_ROUTE_LIMIT)
        _trim_oldest(self._filtered_cdn_routes, _STICKY_ROUTE_LIMIT)
        with self._anim_lock:
            _trim_oldest(self._anim_rig_local, _STICKY_ROUTE_LIMIT)

    def _register_batch_response_route_locked(
        self,
        base_loc: str,
        url_type: str,
        url_value: str,
        anim_pending: _AnimPendingValue | None,
    ) -> None:
        if url_type == 'cdn':
            self._cdn_redirects[base_loc] = url_value
            log_buffer.log('CDN', f'Will redirect {base_loc[:60]}...')
        elif url_type == 'local':
            # Check if this is a tagged animation replacement — if so, put it in
            # _anim_rig_local so server.py reads the upstream CDN response first
            # to detect the original rig, rather than short-circuiting immediately.
            if anim_pending is not None:
                anim_path, required_rig = anim_pending
                self._anim_rig_local[base_loc] = (anim_path, required_rig)
                log_buffer.log('AnimConv', f'Queued rig-detect for {base_loc[:60]}...')
            else:
                self._local_redirects[base_loc] = url_value
                log_buffer.log('Local', f'Will serve local for {base_loc[:60]}...')
        elif url_type == 'solid':
            self._solidmodel_injections[base_loc] = url_value
            self._solidmodel_force_v3.discard(base_loc)
            log_buffer.log('SolidModel', f'Will inject OBJ for {base_loc[:60]}...')
        elif url_type == 'solid_obj':
            self._solidmodel_injections[base_loc] = url_value
            self._solidmodel_force_v3.add(base_loc)
            log_buffer.log('SolidModel', f'Will inject OBJ for {base_loc[:60]}...')

    def _route_unavailable_asset_locked(
        self,
        item: _JsonObject,
        req_item: _JsonObject,
        aid: int | str | None,
        pending_key: str,
    ) -> bool:
        """Serve an explicit local/CDN replacement even if the original is unavailable.

        A moderated or private asset has no CDN location in its batch result.
        Generate a proxy-owned CDN URL, retaining the existing route's target.
        This must run under ``self._lock`` and never forward the source error.
        """
        pending = self._pending.get(pending_key)
        if pending is None or pending[0] not in {'local', 'cdn'}:
            return False
        errors = item.get('errors')
        if not isinstance(errors, list) or not any(isinstance(error, dict) for error in errors):
            return False
        # Only synthesize for a genuinely absent location, not malformed or
        # partially populated CDN representations that we cannot interpret
        if 'locations' in item and item['locations'] != []:
            return False
        if item.get('location') or batch_response_locations(item):
            return False

        type_id = req_item.get('assetTypeId') or self._REVERSE.get(
            str(req_item.get('assetType', '')).lower()
        )
        path = synthetic_cdn_path(
            aid, None, type_id, route=pending, generation=self._routes_generation
        )
        url = f'https://fts.rbxcdn.com{path}'
        item.pop('errors', None)
        if 'locations' in item:
            item['locations'] = [{'location': url}]
        else:
            item['location'] = url
        if 'assetTypeId' not in item:
            type_id = req_item.get('assetTypeId') or self._REVERSE.get(
                str(req_item.get('assetType', '')).lower()
            )
            if type_id is not None:
                item['assetTypeId'] = type_id

        self._pending.pop(pending_key)
        with self._anim_lock:
            # Without the original, animation rig detection cannot run
            self._anim_local_pending.pop(pending_key, None)
        self._synthetic_routes[url] = pending
        while len(self._synthetic_routes) > _SYNTHETIC_CDN_ROUTE_LIMIT:
            self._synthetic_routes.popitem(last=False)

        first_error = as_json_object(errors[0]) if errors else None
        reason = (
            f' ({first_error.get("code")}: {first_error.get("message")})'
            if first_error is not None
            else ''
        )
        log_buffer.log(
            'Replacer',
            f'Asset {aid} unavailable upstream{reason}; serving its replacement',
        )
        return True

    # Batch response (called from server MITM thread)

    def process_batch_response(
        self,
        req_body: bytes,
        resp_body: bytes,
        req_headers: dict[str, str],
        batch_id: str = '',
    ) -> bytes | None:
        """Commit replacement routes and answer requests dropped by removal rules.

        Returns the rewritten response body, or ``None`` when it is unchanged.
        """
        del req_headers
        with self._lock:
            is_v3 = batch_id in self._v3_batches
        removed_items = self.take_removed_response_items(batch_id) if batch_id else []
        rewritten = self._process_batch_response_routes(
            req_body, resp_body, batch_id, removed_items, is_v3=is_v3
        )
        if rewritten is not None or not removed_items:
            return rewritten
        # An undecodable response still answers every removed request
        try:
            data = _loads(resp_body)
        except TypeError, ValueError:
            return None
        if not isinstance(data, list):
            return None
        data.extend(removed_items)
        return _dumps(data)

    def _learn_batch_locations(
        self, resp_data: _JsonList, req_data: _JsonList, *, is_v3: bool = False
    ) -> None:
        """Learn which asset each original location in a batch delivers.

        Entries are paired by requestId only. An index fallback could pair a
        location with the wrong asset, and a wrong pairing would be persisted.
        """
        requests_by_id: dict[str, _JsonObject] = {}
        for entry in req_data:
            req_item = as_json_object(entry)
            if req_item is not None and req_item.get('requestId') is not None:
                requests_by_id[str(req_item['requestId'])] = req_item

        index = self._learned_locations
        if index is None:
            return
        new_template_keys: set[str] = set()
        for raw_item in resp_data:
            item = as_json_object(raw_item)
            if item is None:
                continue
            req_item = requests_by_id.get(str(item.get('requestId')))
            asset = self._learned_asset(item, req_item) if req_item is not None else None
            if asset is None or req_item is None:
                continue
            urls = batch_response_locations(item)
            for url in urls:
                index.learn(url, asset)
            # Remember how the client asks for this type or slot, to replay rule
            # targets when it uses a new shape, as after a client update or switch
            if is_v3 and urls and asset.type_id is not None:
                template = {
                    key: value
                    for key, value in req_item.items()
                    if key not in _TEMPLATE_EXCLUDED_FIELDS
                }
                template_key = _template_key(asset.type_id, asset.map_index)
                if index.remember_v3_template(template_key, template):
                    new_template_keys.add(template_key)

        scraper = self._cache_scraper
        if new_template_keys and scraper is not None:
            Thread(
                target=partial(
                    self._prelearn_client_files, scraper, template_keys=new_template_keys
                ),
                daemon=True,
                name='fleasion-prelearn-client-files',
            ).start()

    def learn_direct_response(
        self, path: str, location: str, body: bytes, *, handed_out: bool = True
    ) -> None:
        """Learn the locations a direct asset endpoint returned for its asset ID.

        ``handed_out`` is false when the proxy rewrites the answer, so the
        client never receives these original locations.
        """
        raw_id = direct_asset_id(path) if is_direct_asset_path(path) else None
        if raw_id is None:
            return
        urls: tuple[str, ...] = (location,) if location else ()
        type_id: int | None = None
        if not urls and body:
            try:
                item = as_json_object(_loads(body))
            except TypeError, ValueError:
                item = None
            if item is not None:
                urls = batch_response_locations(item)
                raw_type = item.get('assetTypeId')
                if isinstance(raw_type, int) and not isinstance(raw_type, bool) and raw_type > 0:
                    type_id = raw_type
        keys = [key for key in map(location_key, urls) if key is not None]
        if not keys:
            return
        if handed_out:
            with self._lock:
                for key in keys:
                    self._note_issued_locked(key)
        index = self._learned_locations
        # A TexturePack manifest location is not one of its slot files
        if index is not None and type_id != _TEXTUREPACK_TYPE_ID:
            for key in keys:
                index.learn(key, LearnedAsset(int(raw_id), None, type_id))

    def _learned_asset(self, item: _JsonObject, req_item: _JsonObject) -> LearnedAsset | None:
        """Identify the asset a batch entry's locations deliver, or ``None`` if unsure."""
        asset_id = self._normalize_asset_id(req_item.get('assetId'))
        if not isinstance(asset_id, int) or asset_id <= 0:
            return None
        if 'assetId' in item and self._normalize_asset_id(item.get('assetId')) != asset_id:
            return None

        raw_response_type = item.get('assetTypeId')
        response_type = (
            raw_response_type
            if isinstance(raw_response_type, int)
            and not isinstance(raw_response_type, bool)
            and raw_response_type > 0
            else None
        )
        raw_request_type = req_item.get('assetTypeId') or self._REVERSE.get(
            str(req_item.get('assetType', '')).lower()
        )
        request_type = (
            raw_request_type
            if isinstance(raw_request_type, int) and not isinstance(raw_request_type, bool)
            else None
        )
        if response_type is not None and request_type is not None and response_type != request_type:
            return None
        type_id = response_type if response_type is not None else request_type

        # A slot location must never be mistaken for the whole asset
        build_slot = _texpack_slot_from_request(req_item)
        if type_id != _TEXTUREPACK_TYPE_ID:
            return None if build_slot is not None else LearnedAsset(asset_id, None, type_id)
        map_index = self._learned_texpack_slot(req_item)
        if map_index is None:
            return None
        return LearnedAsset(asset_id, map_index, type_id)

    def _learned_texpack_slot(self, req_item: _JsonObject) -> int | None:
        """Return the slot a TexturePack batch entry asks for, from the request alone.

        Selected response specifiers can report slot 0 for distinct slot files,
        and a wrong slot would be persisted.
        """
        v1_slot = self._get_texpack_map_index(req_item)
        return v1_slot if v1_slot is not None else _decode_v3_requested_slot(req_item)

    def _process_batch_response_routes(
        self,
        req_body: bytes,
        resp_body: bytes,
        batch_id: str,
        removed_items: list[_JsonObject] | None = None,
        *,
        is_v3: bool = False,
    ) -> bytes | None:
        """Commit CDN URL -> redirect/local/solid mappings from batch response."""
        if not resp_body:
            return
        try:
            resp_data = _loads(resp_body)
        except TypeError, ValueError:
            return
        if not isinstance(resp_data, list):
            return

        # Roblox may renumber response requestIds after the request body has
        # been filtered/rewritten. Keep an index-aligned copy of outbound
        # requestIds so we can map each response entry back to the right
        # pending route even when response requestIds drift.
        req_data: _JsonList = []
        req_ids_by_index: list[str] = []
        if req_body:
            req_data, req_ids_by_index = _decode_request_entries(req_body)
        self._learn_batch_locations(resp_data, req_data, is_v3=is_v3)
        if removed_items:
            self._answer_removed_items(resp_data, removed_items)
        try:
            rewritten = self._commit_batch_routes(
                resp_data, resp_body, req_data, req_ids_by_index, batch_id
            )
        finally:
            # Only what the client finally receives counts as handed out
            self._note_batch_locations(resp_data)
        if rewritten is None and removed_items:
            return _dumps(resp_data)
        return rewritten

    @staticmethod
    def _answer_removed_items(resp_data: _JsonList, removed_items: list[_JsonObject]) -> None:
        """Replace upstream answers for removed requests with their removal errors."""
        by_request_id = {str(item['requestId']): item for item in removed_items}
        for index, raw_item in enumerate(resp_data):
            item = as_json_object(raw_item)
            if item is None:
                continue
            removal = by_request_id.pop(str(item.get('requestId')), None)
            if removal is not None:
                resp_data[index] = removal
        # Requests Roblox did not answer still receive a permanent error
        resp_data.extend(by_request_id.values())

    def _note_batch_locations(self, resp_data: _JsonList) -> None:
        with self._lock:
            for raw_item in resp_data:
                item = as_json_object(raw_item)
                if item is None:
                    continue
                for key in map(location_key, batch_response_locations(item)):
                    if key is not None:
                        self._note_issued_locked(key)

    def _commit_batch_routes(
        self,
        resp_data: _JsonList,
        resp_body: bytes,
        req_data: _JsonList,
        req_ids_by_index: list[str],
        batch_id: str,
    ) -> bytes | None:
        """Register routes for a decoded batch response and return its rewritten body."""
        self._sync_replacements_generation()
        replacements, _, cdn_replacements, local_replacements = (
            self.config_manager.get_all_replacements()
        )
        orm_overrides, normal_overrides = self._texpack_channel_overrides(
            replacements, cdn_replacements, local_replacements
        )

        slot_target_ids: set[int] = set()
        all_texpack_route_keys = set(cdn_replacements.keys()) | set(local_replacements.keys())
        for key in all_texpack_route_keys:
            if isinstance(key, str) and ':' in key:
                pk = key.split(':', 1)[0]
                if pk.isdigit():
                    slot_target_ids.add(int(pk))
        texpack_request_slots = self._build_texpack_request_slot_map(req_data, slot_target_ids)

        rewritten_unavailable = False
        with self._lock:
            original_locations = (
                tuple(
                    batch_response_locations(item) for item in resp_data if isinstance(item, dict)
                )
                if self._synthetic_cdn_enabled
                else ()
            )
            batch_generation = self._batch_generations.pop(batch_id, None)
            if batch_generation is None or batch_generation != self._routes_generation:
                return
            for idx, item in enumerate(resp_data):
                if not isinstance(item, dict):
                    continue
                rewritten_unavailable |= self._process_batch_response_entry_locked(
                    idx=idx,
                    item=item,
                    batch_id=batch_id,
                    req_data=req_data,
                    req_ids_by_index=req_ids_by_index,
                    texpack_request_slots=texpack_request_slots,
                    local_replacements=local_replacements,
                    cdn_replacements=cdn_replacements,
                    orm_overrides=orm_overrides,
                    normal_overrides=normal_overrides,
                )
            self._trim_sticky_routes_locked()
            if rewritten_unavailable or (
                self._synthetic_cdn_enabled
                and original_locations
                != tuple(
                    batch_response_locations(item) for item in resp_data if isinstance(item, dict)
                )
            ):
                rewritten = _dumps(resp_data)
                return rewritten if rewritten != resp_body else None
        return None

    # CDN request check (called from server MITM thread for Roblox CDN hosts)

    def check_cdn_request(self, host: str, path: str) -> _CdnMatch | None:
        """Returns ('local'|'cdn'|'solid'|'solid_v3'|'anim_rig', value) or None.

        'anim_rig' means: let the upstream CDN request proceed normally so server.py
        can read the original response bytes, detect the rig, then serve the
        rig-matched local replacement file instead.
        """
        self._sync_replacements_generation()
        base_url = f'https://{host}{path}'.split('?')[0]
        if is_synthetic_cdn_request(host, path):
            with self._lock:
                entry = self._synthetic_routes.get(base_url)
                if entry is not None:
                    self._synthetic_routes.move_to_end(base_url)
                    return entry
            # Profile Picture spoofer images live in their own registry so a
            # replacement-config change (which clears the routes above) can't
            # break a thumbnail Roblox already received.
            pfp_file = lookup_local_image(host, path)
            if pfp_file is not None:
                return ('local', pfp_file)
            return self._resolve_stale_synthetic(host, path)

        match = self._check_legacy_cdn_request(base_url)
        if match is not None:
            return match
        learned = self._learned_route(base_url)
        if learned is not None:
            return learned
        return self._unsolicited_block(host, base_url)

    def has_cdn_route(self, host: str, path: str) -> bool:
        """Check whether a CDN route requires feature processing without consuming it.

        The HTTP/2 streaming path must not consume one-shot routes just to
        determine whether the request can be forwarded unmodified.
        """
        self._sync_replacements_generation()
        base_url = f'https://{host}{path}'.split('?', 1)[0]
        if is_synthetic_cdn_request(host, path):
            return True
        with self._lock:
            routed = (
                base_url in self._local_redirects
                or base_url in self._cdn_redirects
                or base_url in self._solidmodel_injections
                or base_url in self._filtered_cdn_routes
            )
        if routed:
            return True
        with self._anim_lock:
            if base_url in self._anim_rig_local:
                return True
        if self._learned_route(base_url, announce=False) is not None:
            return True
        return self._unsolicited_block(host, base_url, count=False) is not None

    def _learned_route(self, base_url: str, *, announce: bool = True) -> _CdnMatch | None:
        """Apply current rules to an original CDN file the client found on its own.

        Roblox can preload files with URLs it never asked the proxy for. A path
        learned from an earlier lookup still identifies the asset, so its rule
        applies no matter how the client came to know the URL.

        Identical files share one path, as with a normal map used by several
        TexturePacks. A URL a batch handed out this session was already kept
        by the current rules for some asset, and a file whose assets want
        different routes is left alone, so a rule never reaches an asset it
        does not name.
        """
        index = self._learned_locations
        if index is None:
            return None
        key = location_key(base_url)
        assets = index.lookup(base_url)
        if key is None or not assets:
            return None
        # Rules changed since then may now name the file
        with self._lock:
            if self._issued_locations.get(key) == self._routes_generation:
                return None
        maps = self.config_manager.get_all_replacements()
        filtered = self._filtered_replacements()
        # Filters need the original bytes and the request that chose them
        if any(asset.asset_id in filtered for asset in assets):
            return None
        routes = [self._resolve_learned_asset(asset, maps) for asset in assets]
        route = routes[0]
        if route is None or any(other != route for other in routes[1:]):
            return None
        if announce:
            self._announce_learned(base_url, assets[0], route[0])
        return route

    def _resolve_learned_asset(
        self, asset: LearnedAsset, maps: ReplacementMaps
    ) -> _CdnMatch | None:
        """Choose a learned asset's route with the specificity batches use."""
        removals = maps[1]
        if asset.map_index is not None:
            route = self._resolve_stale_slot(asset.asset_id, asset.map_index, asset.type_id, maps)
            if route is not None:
                return route
            return self._learned_slot_removal(asset.asset_id, asset.map_index, maps)
        type_keys: list[_ReplacementKey] = []
        if asset.type_id is not None:
            type_keys.append(asset.type_id)
            type_name = self.ASSET_TYPES.get(asset.type_id)
            if type_name is not None:
                type_keys.append(type_name)

        # An exact asset rule beats a type rule; any replacement beats a removal
        exact_keys: tuple[_ReplacementKey, ...] = (asset.asset_id,)
        for keys in (exact_keys, tuple(type_keys)):
            matched, route = self._learned_replacement(asset, keys, maps)
            if matched:
                return route
            if any(key in removals for key in keys):
                return 'deny', '404'
        return None

    def _learned_slot_removal(
        self, asset_id: int, map_index: int, maps: ReplacementMaps
    ) -> _CdnMatch | None:
        """Remove a learned TexturePack slot file the way batches do.

        A removed slot gets a blank texture so the pack's other slots still
        load; removing the whole pack or type refuses the file. An ID swap
        leaves the original, as no slot file of the replacement is known.
        """
        replacements, removals = maps[0], maps[1]
        for key in (f'{asset_id}:{map_index}', f'TexturePack:{map_index}'):
            if key in replacements:
                return None
            if key in removals:
                blank = self._get_blank_ktx2_path()
                return ('local', blank) if blank else ('deny', '404')
        for key in (asset_id, _TEXTUREPACK_TYPE_ID, 'TexturePack'):
            if key in replacements:
                return None
            if key in removals:
                return 'deny', '404'
        return None

    def _learned_replacement(
        self, asset: LearnedAsset, keys: tuple[_ReplacementKey, ...], maps: ReplacementMaps
    ) -> tuple[bool, _CdnMatch | None]:
        """Return whether a replacement rule covers ``keys``, and its route if servable.

        Replacements that are converted per request (SolidModels, OBJ or CSG
        files) or swaps keyed by type cannot be rebuilt without the batch, so
        they report a match without a route and the original is served.
        """
        replacements, _, cdn_replacements, local_replacements = maps
        local_key = next((key for key in keys if key in local_replacements), None)
        if local_key is not None:
            return True, self._learned_local_route(asset, local_replacements[local_key])

        cdn_key = next((key for key in keys if key in cdn_replacements), None)
        if cdn_key is not None:
            target = cdn_replacements[cdn_key]
            converted = (
                asset.type_id == _SOLIDMODEL_TYPE_ID
                or Path(urlparse(target).path).suffix.lower() in _CONVERTED_REPLACEMENT_SUFFIXES
            )
            return True, None if converted else ('cdn', target)

        swap_key = next((key for key in keys if key in replacements), None)
        if swap_key is None:
            return False, None
        replacement_id = replacements[swap_key]
        predownloaded = self._predownloaded.get(replacement_id)
        if predownloaded is not None and not self._is_texturepack_manifest(predownloaded):
            return True, ('local', predownloaded)
        if swap_key != asset.asset_id:
            return True, None
        # The direct endpoint applies the ID swap for this asset
        return True, ('cdn', _DIRECT_ASSET_FALLBACK_URL.format(asset_id=asset.asset_id))

    def _learned_local_route(self, asset: LearnedAsset, target: str) -> _CdnMatch | None:
        if asset.type_id in self._ANIM_TYPE_IDS:
            # Rig detection reads the original from this same URL
            return 'anim_rig', (target, 'any')
        if (
            asset.type_id == _SOLIDMODEL_TYPE_ID
            or Path(target).suffix.lower() in _CONVERTED_REPLACEMENT_SUFFIXES
        ):
            return None
        return 'local', target

    def _announce_learned(self, base_url: str, asset: LearnedAsset, kind: str) -> None:
        with self._lock:
            if base_url in self._learned_logged:
                return
            self._learned_logged.add(base_url)
        slot = '' if asset.map_index is None else f' slot {asset.map_index}'
        log_buffer.log(
            'Replacer',
            f'Caught direct CDN download of {asset.asset_id}{slot}; applying its rule ({kind})',
        )

    def _unsolicited_block(
        self, host: str, base_url: str, *, count: bool = True
    ) -> _CdnMatch | None:
        """Refuse an asset CDN download whose URL this session never handed out.

        Experimental and opt-in. The 403 matches an expired signed URL, which
        should make Roblox look the asset up again through asset delivery.
        """
        if not self._block_unsolicited or host not in _UNSOLICITED_BLOCK_HOSTS:
            return None
        key = location_key(base_url)
        if key is None:
            return None
        cls = TextureStripper
        with self._lock:
            if key in self._issued_locations:
                return None
            if not count:
                return 'deny', '403'
            cls._blocked_unsolicited += 1
            now = time.monotonic()
            if now - cls._blocked_unsolicited_logged_at < _UNSOLICITED_LOG_SECONDS:
                return 'deny', '403'
            blocked = cls._blocked_unsolicited
            cls._blocked_unsolicited = 0
            cls._blocked_unsolicited_logged_at = now
        log_buffer.log(
            'Replacer',
            f'Blocked {format_count(blocked, "CDN download")} the client never looked up '
            '(FLEASION_BLOCK_UNSOLICITED_CDN)',
        )
        return 'deny', '403'

    def _check_legacy_cdn_request(self, base_url: str) -> _CdnMatch | None:
        def _log_cdn_match(action: str, value: str | _AnimPendingValue) -> None:
            target = value[0] if action == 'anim_rig' and isinstance(value, tuple) else value
            try:
                display, exists, size, ext = _cdn_target_diagnostics(target)
            except OSError as exc:
                log_buffer.log('CDN', f'CDN short-circuit log failed for {base_url[:80]}: {exc}')
                return
            category = 'TexPackTrace' if ext in {'.ktx', '.ktx2'} else 'CDN'
            log_buffer.log(
                category,
                f'CDN short-circuit match: action={action} url={base_url[:120]} '
                f'target={display} exists={exists} bytes={size}',
            )

        # Check animation rig-detect entries first (separate dict, no _lock needed here
        # since _anim_lock guards it; checked before _local_redirects so these never
        # accidentally land in the normal short-circuit path).
        sticky = self._synthetic_cdn_enabled
        with self._anim_lock:
            anim_entry = _take_route(self._anim_rig_local, base_url, sticky=sticky)
        if anim_entry is not None:
            _log_cdn_match('anim_rig', anim_entry)
            return ('anim_rig', anim_entry)

        with self._lock:
            match = self._pop_cdn_route_locked(base_url)
        if match is not None and match[0] in {'local', 'solid', 'solid_v3'}:
            _log_cdn_match(match[0], cast('str', match[1]))
        return match

    def _pop_cdn_route_locked(self, base_url: str) -> _CdnMatch | None:
        """Take the route registered for a CDN URL. Called with ``self._lock`` held.

        With durable routes on, original-URL routes are the ones that depend on
        the original bytes (filters, rig detection) or could not be given a
        synthetic URL. Roblox re-requests these URLs from its redirect cache, so
        they are kept until the configuration changes instead of being consumed.
        """
        sticky = self._synthetic_cdn_enabled
        filtered = _take_route(self._filtered_cdn_routes, base_url, sticky=sticky)
        if filtered is not None:
            return ('filtered', filtered)
        local = _take_route(self._local_redirects, base_url, sticky=sticky)
        if local is not None:
            return ('local', local)
        redirect = _take_route(self._cdn_redirects, base_url, sticky=sticky)
        if redirect is not None:
            return ('cdn', redirect)
        if base_url in self._solidmodel_injections:
            action = 'solid_v3' if base_url in self._solidmodel_force_v3 else 'solid'
            return (action, self._solidmodel_injections[base_url])
        return None

    def _filtered_replacements(self) -> dict[_ReplacementKey, tuple[FilteredRoute, ...]]:
        getter = getattr(self.config_manager, 'get_filtered_replacements', None)
        if not callable(getter):
            return {}
        return cast('dict[_ReplacementKey, tuple[FilteredRoute, ...]]', getter())

    @staticmethod
    def _filtered_candidates(
        key_groups: tuple[list[_ReplacementKey], ...],
        winning_keys: list[_ReplacementKey],
        filtered_routes: dict[_ReplacementKey, tuple[FilteredRoute, ...]],
        unconditional_local: str | None,
        unconditional_cdn: str | None,
    ) -> tuple[FilteredRoute, ...]:
        """Filtered routes for one asset, ending with its unfiltered fallback.

        Specificity works as for unfiltered rules: a filtered type rule never
        overrides an unfiltered rule for the asset's own ID. At equal
        specificity the filtered rules are tried first, and the unfiltered
        local/CDN rule serves whatever they do not match. ID rules at that
        level are not applied, since the request must keep the original ID.
        """
        filtered_level = next(
            (i for i, keys in enumerate(key_groups) if any(k in filtered_routes for k in keys)),
            None,
        )
        if filtered_level is None:
            return ()
        winning_level = next(
            (i for i, keys in enumerate(key_groups) if keys is winning_keys and keys),
            len(key_groups),
        )
        if winning_level < filtered_level:
            return ()
        candidates = [
            route for key in key_groups[filtered_level] for route in filtered_routes.get(key, ())
        ]
        if winning_level == filtered_level:
            if unconditional_local is not None:
                candidates.append(FilteredRoute(ALWAYS, 'local', unconditional_local))
            elif unconditional_cdn is not None:
                candidates.append(FilteredRoute(ALWAYS, 'cdn', unconditional_cdn))
        return tuple(candidates)

    @staticmethod
    def choose_filtered_route(
        routes: tuple[FilteredRoute, ...], original: bytes, url: str
    ) -> FilteredRoute | None:
        """Pick the route for a downloaded original; ``None`` keeps the original."""
        route = choose_route(routes, original)
        if route is None:
            outcome = 'no filter matched, kept original'
        elif route.mode == 'local':
            outcome = f'serving {Path(route.value).name}'
        else:
            outcome = f'redirecting to {route.value[:60]}'
        log_buffer.log(
            'Replacer', f'Filtered replacement for {url[:60]}... ({len(original)} bytes): {outcome}'
        )
        return route

    def has_filtered_replacements(self) -> bool:
        """Return whether enabled configs contain a replacement needing CDN bytes."""
        return bool(self._filtered_replacements())

    def has_pending(self) -> bool:
        """Return True if any batch req_ids are awaiting CDN URL mapping.

        Used by the server to decide whether to wait briefly for the batch
        response coroutine to register a CDN URL before giving up.
        """
        self._sync_replacements_generation()
        with self._lock:
            return bool(self._pending or self._filtered_pending)

    # SolidModel response injection (called from server MITM thread)

    def process_solidmodel_response(
        self,
        resp_body: bytes,
        obj_path_str: str,
        cdn_url: str = '',
        prefer_v3: bool = False,
    ) -> bytes:
        # Pop ONLY this specific CDN URL, not every URL mapped to the same obj.
        # Popping all-by-value was the root cause of the SolidModel partial-replacement
        # bug: SolidModel A's injection would pop entries for B, C, D, E (same .obj),
        # so their CDN requests found nothing and passed through unreplaced.
        obj_path = Path(obj_path_str)
        with self._lock:
            if cdn_url:
                self._solidmodel_injections.pop(cdn_url, None)
                self._solidmodel_force_v3.discard(cdn_url)
            else:
                # Fallback: pop all by value (legacy path, shouldn't be hit)
                to_pop = [k for k, v in self._solidmodel_injections.items() if v == obj_path_str]
                for k in to_pop:
                    self._solidmodel_injections.pop(k, None)
                    self._solidmodel_force_v3.discard(k)
        try:
            modified = _inject_obj_into_solidmodel(resp_body, obj_path, prefer_v3=prefer_v3)
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log('SolidModel', f'Injection failed: {exc}')
            return resp_body
        log_buffer.log('SolidModel', f'Injected OBJ ({len(modified)} bytes)')
        return modified

    # Internal routing helpers

    @staticmethod
    def _convert_texpack_local(local_path: str, map_index: int | None = None) -> str:
        path = Path(local_path)
        ext = path.suffix.lower()
        mipmap_mode = _mipmap_mode(map_index)
        if ext == '.ktx2':
            normalized = TextureStripper._normalize_rgba8_ktx2(
                path,
                mipmap_mode=mipmap_mode,
            )
            if normalized != path:
                log_buffer.log(
                    'TexPackTrace',
                    f'Normalized local RGBA8 KTX2 for Roblox: input={path.name} output={normalized.name}',
                )
                return str(normalized)
            log_buffer.log('TexPackTrace', f'Local TexturePack map already KTX: file={path.name}')
            return local_path
        if ext == '.ktx':
            log_buffer.log('TexPackTrace', f'Local TexturePack map already KTX: file={path.name}')
            return local_path
        try:
            log_buffer.log(
                'TexPackTrace',
                f'Converting local TexturePack map to KTX2: input={path.name}',
            )
            converted_path = _get_or_create_ktx2_from_image(
                path,
                mipmap_mode=mipmap_mode,
            )
            if converted_path:
                converted_path = TextureStripper._normalize_rgba8_ktx2(
                    converted_path,
                    mipmap_mode=mipmap_mode,
                )
                log_buffer.log(
                    'TexPackTrace',
                    f'Converted local TexturePack map: input={path.name} output={converted_path.name}',
                )
                return str(converted_path)
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log('Local', f'Failed to convert {path.name} to KTX2: {exc}')
            log_buffer.log(
                'TexPackTrace',
                f'Local TexturePack KTX2 conversion failed for {path.name}: {exc}',
            )
        return local_path

    @staticmethod
    def _normalize_rgba8_ktx2(
        path: Path, *, mipmap_mode: Literal['color', 'normal', 'linear'] = 'color'
    ) -> Path:
        """Normalize RGBA8 KTX2 while preserving authored mip chains."""
        try:
            return _normalized_rgba8_ktx2_path(path, mipmap_mode=mipmap_mode)
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log(
                'TexPackTrace',
                f'RGBA8 KTX2 normalization skipped for {path.name}: {exc}',
            )
            return path

    def _route_cdn(
        self,
        req_id: str,
        aid: object,
        cdn_url: str,
        *,
        is_solidmodel: bool,
        is_texpack: bool = False,
        map_index: int | None = None,
    ) -> None:
        parsed = urlparse(str(cdn_url))
        ext = Path(parsed.path).suffix.lower()
        url_hash = hashlib.md5(str(cdn_url).encode(), usedforsecurity=False).hexdigest()
        if is_texpack:
            log_buffer.log(
                'TexPackTrace',
                f'Queue CDN TexturePack route req={req_id} aid={aid} ext={ext or "none"} url={_short_value(cdn_url)}',
            )

        if ext == '.obj':
            local_cache = APP_CACHE_DIR / f'{url_hash}.obj'
            if _download_remote_file(cdn_url, local_cache, '.obj'):
                kind = 'solid_obj' if is_solidmodel else 'local'
                self._queue_pending(req_id, (kind, str(local_cache)))
            else:
                self._queue_pending(req_id, ('cdn', cdn_url))
        elif ext == '.mesh':
            if not is_solidmodel:
                self._queue_pending(req_id, ('cdn', cdn_url))
                log_buffer.log('CDN', f'Queued direct .mesh redirect for {aid}')
            else:
                local_cache = APP_CACHE_DIR / f'{url_hash}.mesh'
                obj = (
                    _try_mesh_to_obj(local_cache, f'SolidModel CDN {aid}')
                    if _download_remote_file(cdn_url, local_cache, '.mesh')
                    else None
                )
                if obj:
                    self._queue_pending(req_id, ('solid', str(obj)))
                else:
                    self._queue_pending(req_id, ('cdn', cdn_url))
        elif ext == '.bin':
            local_cache = APP_CACHE_DIR / f'{url_hash}.bin'
            downloaded = _download_remote_file(cdn_url, local_cache, '.bin')
            if downloaded and _is_csgmdl_bin(local_cache):
                obj = _try_bin_to_obj(local_cache, f'CDN {aid}')
                if obj:
                    kind = 'solid' if is_solidmodel else 'local'
                    self._queue_pending(req_id, (kind, str(obj)))
                else:
                    log_buffer.log('CDN', f'{aid}: CSGMDL conversion failed, redirecting to CDN')
                    self._queue_pending(req_id, ('cdn', cdn_url))
            elif downloaded:
                kind = 'solid' if is_solidmodel else 'local'
                self._queue_pending(req_id, (kind, str(local_cache)))
            else:
                self._queue_pending(req_id, ('cdn', cdn_url))
        elif is_texpack and ext != '.ktx2':
            local_cache = APP_CACHE_DIR / f'{url_hash}{ext}'
            if _download_remote_file(cdn_url, local_cache, 'CDN TexPack Map'):
                log_buffer.log(
                    'TexPackTrace',
                    f'Downloaded CDN TexturePack map for local conversion aid={aid} file={local_cache.name}',
                )
                self._route_local(
                    req_id,
                    aid,
                    str(local_cache),
                    is_solidmodel=is_solidmodel,
                    is_texpack=True,
                    map_index=map_index,
                )
            else:
                log_buffer.log(
                    'TexPackTrace',
                    f'CDN TexturePack map download failed for aid={aid}; falling back to CDN redirect',
                )
                self._queue_pending(req_id, ('cdn', cdn_url))
                log_buffer.log('CDN', f'Queued CDN redirect for {aid}')
        else:
            self._queue_pending(req_id, ('cdn', cdn_url))
            log_buffer.log('CDN', f'Queued CDN redirect for {aid}')

    def _route_local(
        self,
        req_id: str,
        aid: object,
        local_path: str,
        *,
        is_solidmodel: bool,
        is_texpack: bool = False,
        source_key: object | None = None,
        map_index: int | None = None,
    ) -> None:
        path = Path(local_path)
        ext = path.suffix.lower()
        original_path = path
        mipmap_mode = _mipmap_mode(map_index)
        if is_texpack:
            log_buffer.log(
                'TexPackTrace',
                f'Queue local TexturePack route req={req_id} aid={aid} key={source_key} '
                f'slot={_texpack_slot_label(map_index)} input={path.name} ext={ext or "none"}',
            )

        # Isolate KTX2 explicit conversion only to TexturePack image replacements
        if is_texpack and ext not in {'.ktx2', '.ktx'}:
            try:
                converted_path = _get_or_create_ktx2_from_image(
                    path,
                    mipmap_mode=mipmap_mode,
                )
            except _BEST_EFFORT_ERRORS as exc:
                log_buffer.log('Local', f'Failed to convert {path.name} to KTX2: {exc}')
                log_buffer.log(
                    'TexPackTrace',
                    f'Local TexturePack conversion failed for {path.name}: {exc}',
                )
            else:
                converted_path = self._normalize_rgba8_ktx2(
                    converted_path,
                    mipmap_mode=mipmap_mode,
                )
                local_path = str(converted_path)
                path = converted_path
                ext = path.suffix.lower()
                log_buffer.log(
                    'TexPackTrace',
                    f'Local TexturePack conversion selected output={path.name} '
                    f'from={original_path.name} slot={_texpack_slot_label(map_index)}',
                )
        elif is_texpack and ext == '.ktx2':
            normalized = self._normalize_rgba8_ktx2(
                path,
                mipmap_mode=mipmap_mode,
            )
            if normalized != path:
                local_path = str(normalized)
                path = normalized
                ext = path.suffix.lower()
                log_buffer.log(
                    'TexPackTrace',
                    f'Local TexturePack RGBA8 KTX2 normalized output={path.name} '
                    f'from={original_path.name} slot={_texpack_slot_label(map_index)}',
                )

        def _log_local_queued(label: str = 'Queued local') -> None:
            details: list[str] = []
            if source_key is not None:
                details.append(f'key={source_key}')
            if map_index is not None:
                details.append(f'slot={map_index}')
            if is_texpack:
                details.append(f'file={path.name}')
                if path != original_path:
                    details.append(f'from={original_path.name}')
            suffix = f' ({", ".join(details)})' if details else ''
            log_buffer.log('Local', f'{label} for {aid}{suffix}')

        if is_solidmodel:
            if ext == '.obj':
                self._queue_pending(req_id, ('solid_obj', local_path))
            elif ext == '.mesh':
                obj = _try_mesh_to_obj(path, f'SolidModel {aid}')
                val = ('solid', str(obj)) if obj else ('local', local_path)
                self._queue_pending(req_id, val)
            elif ext == '.bin':
                # Only try conversion if it's actually a CSGMDL
                if _is_csgmdl_bin(path):
                    obj = _try_bin_to_obj(path, f'SolidModel {aid}')
                    val = ('solid', str(obj)) if obj else ('local', local_path)
                else:
                    # Not a CSGMDL, serve as-is
                    val = ('local', local_path)
                self._queue_pending(req_id, val)
            elif ext == '.rbxmx':
                obj = _try_rbxmx_to_obj(path, f'SolidModel {aid}')
                val = ('solid', str(obj)) if obj else ('local', local_path)
                self._queue_pending(req_id, val)
            else:
                self._queue_pending(req_id, ('local', local_path))
        elif ext == '.bin':
            # Only try conversion if it's actually a CSGMDL
            if _is_csgmdl_bin(path):
                obj = _try_bin_to_obj(path, f'Mesh {aid}')
                if obj:
                    self._queue_pending(req_id, ('local', str(obj)))
                else:
                    _log_local_queued('Failed to convert CSGMDL; serving .bin as-is')
                    self._queue_pending(req_id, ('local', local_path))
            else:
                # Not a CSGMDL, serve as-is
                _log_local_queued('Queued local .bin (not CSGMDL)')
                self._queue_pending(req_id, ('local', local_path))
        else:
            self._queue_pending(req_id, ('local', local_path))
            _log_local_queued()

    def _build_orm_composite(
        self,
        parent_id: int | str,
        channel_pngs: dict[str, str | None],
        *,
        normal_source: str | int | None = None,
    ) -> str | None:
        """Build (or retrieve from cache) a composite ORM KTX2 from per-channel PNGs.

        *parent_id* is the TexturePack asset ID.  *channel_pngs* maps channel
        name (``metalness``, ``roughness``, ``emissive``, ``height``) to local
        PNG file paths.  The baseline ORM KTX2 from the persistent per-slot
        TexturePack cache is used if available so unspecified channels retain
        their CDN values.
        """
        try:
            return self._build_orm_composite_impl(
                parent_id,
                channel_pngs,
                normal_source=normal_source,
            )
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log('ORM', f'Composite failed for pack {parent_id}: {exc}')
            return None

    def _build_orm_composite_impl(
        self,
        parent_id: int | str,
        channel_pngs: dict[str, str | None],
        *,
        normal_source: str | int | None = None,
    ) -> str | None:
        # Resolve CDN URLs to local cached files before compositing.
        # On download failure the channel is omitted so the baseline KTX2
        # value shows through, as if the user never replaced that channel.
        resolved: dict[str, str | None] = {}
        for ch, val in channel_pngs.items():
            if val is not None and (
                str(val).startswith('http://') or str(val).startswith('https://')
            ):
                url_hash = hashlib.md5(val.encode(), usedforsecurity=False).hexdigest()[:16]
                ext = Path(urlparse(val).path).suffix.lower() or '.png'
                cdn_cache = APP_CACHE_DIR / 'orm_cdn_cache' / f'{url_hash}{ext}'
                cdn_cache.parent.mkdir(parents=True, exist_ok=True)
                if not cdn_cache.exists() and not _download_remote_file(
                    val, cdn_cache, f'ORM channel {ch}'
                ):
                    log_buffer.log(
                        'ORM',
                        f'CDN download failed for channel {ch} — using original',
                    )
                    continue  # skip channel; baseline value preserved
                resolved[ch] = str(cdn_cache)
            else:
                resolved[ch] = val
        resolved_normal = normal_source
        if resolved_normal is not None and (
            isinstance(resolved_normal, int) or resolved_normal.isdigit()
        ):
            normal_id = int(resolved_normal)
            resolved_normal = self._predownloaded.get(normal_id)
            if resolved_normal is None:
                normal_download = APP_CACHE_DIR / 'predownloaded' / f'{normal_id}.dat'
                normal_download.parent.mkdir(parents=True, exist_ok=True)
                if not normal_download.exists():
                    scraper = self._cache_scraper
                    if scraper is not None:
                        extra_headers: dict[str, str] = {}
                        cookie = _scraper_get_roblosecurity(scraper)
                        if cookie:
                            extra_headers['Cookie'] = f'.ROBLOSECURITY={cookie};'
                        normal_data, _status = _scraper_fetch_asset_with_place_id_retry(
                            scraper,
                            str(normal_id),
                            extra_headers=extra_headers or None,
                        )
                        if normal_data:
                            normal_download.write_bytes(normal_data)
                resolved_normal = str(normal_download) if normal_download.exists() else None
                if resolved_normal is None:
                    log_buffer.log(
                        'ORM',
                        f'Normal asset {normal_id} could not be downloaded — using captured Normal baseline',
                    )

        if resolved_normal is not None and str(resolved_normal).startswith(('http://', 'https://')):
            url_hash = hashlib.md5(
                str(resolved_normal).encode(), usedforsecurity=False
            ).hexdigest()[:16]
            ext = Path(urlparse(str(resolved_normal)).path).suffix.lower() or '.png'
            normal_cache = APP_CACHE_DIR / 'orm_normal_cache' / f'{url_hash}{ext}'
            normal_cache.parent.mkdir(parents=True, exist_ok=True)
            if not normal_cache.exists() and not _download_remote_file(
                str(resolved_normal), normal_cache, 'TexturePack Normal map'
            ):
                log_buffer.log(
                    'ORM',
                    'Normal CDN download failed — using captured Normal baseline',
                )
                resolved_normal = None
            elif normal_cache.exists():
                resolved_normal = str(normal_cache)

        cache_manager = getattr(getattr(self, '_cache_scraper', None), 'cache_manager', None)
        if cache_manager is not None:
            baseline = cache_manager.get_texturepack_slot_path(parent_id, 2)
            normal_baseline = cache_manager.get_texturepack_slot_path(parent_id, 1)
        else:
            # Compatibility fallback for isolated tests/legacy callers that
            # construct TextureStripper without wiring the CacheScraper.
            baseline = APP_CACHE_DIR / 'texpack_slots' / f'{parent_id}_slot2.ktx2'
            normal_baseline = APP_CACHE_DIR / 'texpack_slots' / f'{parent_id}_slot1.ktx2'
        log_buffer.log(
            'TexPackTrace',
            f'ORM composite input pack={parent_id} baseline={baseline.name if baseline.exists() else "missing"} '
            f'normal={_file_value(resolved_normal) if resolved_normal else (normal_baseline.name if normal_baseline.exists() else "missing")} '
            f'channels={", ".join(f"{ch}={_file_value(val)}" for ch, val in sorted(resolved.items()))}',
        )
        result = _composite_orm(
            baseline=(baseline if baseline.exists() else None),
            channels={k: (Path(v) if v is not None else None) for k, v in resolved.items()},
            cache_dir=APP_CACHE_DIR,
            normal_source=(Path(resolved_normal) if resolved_normal is not None else None),
            normal_baseline=(normal_baseline if normal_baseline.exists() else None),
        )
        log_buffer.log(
            'TexPackTrace',
            f'ORM composite result pack={parent_id} output={_file_value(result)}',
        )
        return result

    def _build_texpack_request_slot_map(
        self,
        data: _JsonList,
        slot_target_ids: set[int] | None = None,
        infer_repeated_assets: bool = False,
    ) -> dict[int, int]:
        """Infer TexturePack delivery slots from the index-aligned batch request.

        The fidelity byte is not reliable for all Roblox TexturePack batch
        shapes: some requests/selected response specifiers report slot 0 for
        multiple distinct TexturePack CDN URLs. Slot-specific replacement must
        therefore prefer request-side build metadata and, when Roblox gives only
        opaque build values, a stable per-pack request order.
        """
        texpack_ids = set(slot_target_ids or ())
        asset_counts: dict[int, int] = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            aid = self._normalize_asset_id(item.get('assetId'))
            if not isinstance(aid, int):
                continue
            asset_counts[aid] = asset_counts.get(aid, 0) + 1
            if (
                item.get('assetTypeId') == 63
                or self._REVERSE.get(str(item.get('assetType', '')).lower()) == 63
            ):
                texpack_ids.add(aid)

        if infer_repeated_assets:
            for item in data:
                if not isinstance(item, dict):
                    continue
                aid = self._normalize_asset_id(item.get('assetId'))
                if not isinstance(aid, int) or aid in texpack_ids:
                    continue
                if asset_counts.get(aid, 0) > 1 and (
                    item.get('contentRepresentationPriorityList') is not None
                    or _texpack_build_key(item) is not None
                ):
                    texpack_ids.add(aid)

        if not texpack_ids:
            return {}

        result: dict[int, int] = {}
        build_slots: dict[int, dict[object, int]] = {}
        next_slot: dict[int, int] = {}
        occurrence_slot: dict[int, int] = {}

        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                continue
            aid = self._normalize_asset_id(item.get('assetId'))
            if not isinstance(aid, int) or aid not in texpack_ids:
                continue

            slot_quality = _decode_texpack_slot_quality(item)
            slot = slot_quality[0] if slot_quality is not None else None
            if slot is None:
                build_key = _texpack_build_key(item)
                if build_key is not None and asset_counts.get(aid, 0) > 1:
                    slots_for_asset = build_slots.setdefault(aid, {})
                    if build_key not in slots_for_asset:
                        raw_slot = next_slot.get(aid, 0)
                        slots_for_asset[build_key] = min(2, raw_slot)
                        next_slot[aid] = raw_slot + 1
                    slot = slots_for_asset[build_key]
                elif asset_counts.get(aid, 0) > 1:
                    raw_slot = occurrence_slot.get(aid, 0)
                    occurrence_slot[aid] = raw_slot + 1
                    slot = min(2, raw_slot)
                else:
                    continue

            result[idx] = slot

        return result

    def _should_remove(
        self, e: _JsonObject, removals: set[_ReplacementKey], map_index: int | None = None
    ) -> bool:
        if not removals:
            return False
        aid = self._normalize_asset_id(e.get('assetId'))
        if map_index is None:
            map_index = self._get_texpack_map_index(e)
        should_remove = bool(
            aid is not None
            and map_index is not None
            and (f'{aid}:{map_index}' in removals or f'TexturePack:{map_index}' in removals)
        )
        if not should_remove:
            should_remove = aid in removals
        at_id = e.get('assetTypeId')
        if not should_remove and at_id is not None:
            should_remove = at_id in removals
        at_name = e.get('assetType')
        if not should_remove and at_name:
            should_remove = (
                at_name in removals or self._REVERSE.get(str(at_name).lower()) in removals
            )
        return should_remove

    @staticmethod
    def _get_blank_ktx2_path() -> str | None:
        """Return a path to a 1x1 white RGBA KTX2 placeholder texture.

        Created on first call and cached in APP_CACHE_DIR.  Used to fill
        TexturePack slots that the user has set to "Nothing" so the rest of
        the pack keeps loading normally.
        """
        png_path = APP_CACHE_DIR / '_blank_texpack.png'
        if not png_path.exists() and not _ensure_blank_png(png_path):
            return None
        try:
            ktx_path = _get_or_create_ktx2_from_image(png_path)
            if ktx_path and ktx_path.exists():
                return str(ktx_path)
        except _BEST_EFFORT_ERRORS as exc:
            log_buffer.log('TexPack', f'Failed to convert blank placeholder to KTX2: {exc}')
        return None

    def _get_type_keys(self, e: _JsonObject) -> list[_ReplacementKey]:
        keys: list[_ReplacementKey] = []
        at_id = e.get('assetTypeId')
        if isinstance(at_id, int | str) and not isinstance(at_id, bool):
            keys.append(at_id)
        at_name = e.get('assetType')
        if isinstance(at_name, int | str) and not isinstance(at_name, bool) and at_name:
            keys.append(at_name)
            mapped = self._REVERSE.get(str(at_name).lower())
            if mapped is not None:
                keys.append(mapped)
        return keys

    @staticmethod
    def _normalize_asset_id(asset_id: object) -> _ReplacementKey | None:
        """Normalize JSON numeric-string asset IDs to ints for config matching."""
        if isinstance(asset_id, bool):
            return None
        if isinstance(asset_id, int):
            return asset_id
        if isinstance(asset_id, str) and asset_id.isdigit():
            try:
                return int(asset_id)
            except ValueError:
                return asset_id
        return asset_id if isinstance(asset_id, str) else None

    @staticmethod
    def _get_texpack_map_index(e: _JsonObject) -> int | None:
        """Return texture map fidelity slot index from the batch item.

        Roblox sends a priority list plus a requested build type.  The selected
        The representation's base64 fidelity bytes encode the TexturePack slot
        in byte 0 bits 5-6 and quality/LOD in byte 1 bits 6-7. Examples observed
        from live batches: 0040=color, 2040=normal, 4040=ORM.

        Roblox fidelity slot values (empirically verified):
          0 = Color / Albedo
          1 = Normal
          2 = ORM (combined Metalness-Roughness-Emissive-Height)

        Fleasion global indices (fixed, asset-independent):
          0 = Color       (fidelity 0, full slot)
          1 = Normal      (fidelity 1, full slot)
          2 = Metalness   (fidelity 2, ORM R channel)
          3 = Roughness   (fidelity 2, ORM G channel)
          4 = Emissive    (fidelity 2, ORM B channel)
          5 = Height      (fidelity 2, ORM A channel)

        This method returns the RAW fidelity index (0, 1, or 2).
        Global indices 2-5 are resolved via ``_global_index_channel``
        in the ORM compositor path.
        """
        slot_quality = _decode_texpack_slot_quality(e)
        if slot_quality is None:
            return None
        return slot_quality[0]
