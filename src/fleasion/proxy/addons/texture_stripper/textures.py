"""TexturePack map replacements: KTX2 conversion and ORM channel composites.

A TexturePack slot must be served as KTX2. Local images are converted once
and cached, and single-level RGBA8 KTX2 files get a generated mip chain. The
ORM slot packs four channels, so per-channel rules are composited onto the
pack's captured ORM map.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

from libfleasion.texture import MipmapMode

from fleasion.proxy.assets.texpack_slots import AssetKey, normalize_asset_id
from fleasion.utils import APP_CACHE_DIR, log_buffer
lazy from libfleasion import texture

from . import converters
from .boundary import BEST_EFFORT_ERRORS
from .scraper import download_remote_file

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .scraper import CacheManagerLike

type ChannelPaths = dict[str, str | None]
type OrmOverrides = dict[AssetKey, ChannelPaths]
type NormalOverrides = dict[AssetKey, str | int | None]

# Wildcard rules for every pack use this key in place of an asset ID
WILDCARD_PACK: Final = 'TexturePack'

# Fleasion global indices 2-5 are channels of Roblox's ORM slot
ORM_CHANNEL_BY_GLOBAL_INDEX: Final[Mapping[int, str]] = {
    2: 'metalness',
    3: 'roughness',
    4: 'emissive',
    5: 'height',
}

_MIPMAP_MODES: Final[Mapping[int | None, MipmapMode]] = {
    None: MipmapMode.COLOR,
    0: MipmapMode.COLOR,
    1: MipmapMode.NORMAL,
    2: MipmapMode.LINEAR,
}


def mipmap_mode(map_index: int | None) -> MipmapMode:
    """Mip filtering for a slot: normals and ORM data must not be gamma blended."""
    return _MIPMAP_MODES.get(map_index, MipmapMode.COLOR)


def file_label(value: object) -> str:
    """Name a replacement source for logs: a file name or a shortened URL."""
    if value is None:
        return 'remove/default'
    text = str(value)
    if text.startswith(('http://', 'https://')):
        return short_label(text)
    return Path(text).name or text


def short_label(value: object, limit: int = 120) -> str:
    if value is None:
        return 'remove/default'
    text = str(value)
    return text if len(text) <= limit else text[: limit - 3] + '...'


def _is_remote(value: object) -> bool:
    return str(value).startswith(('http://', 'https://'))


#
# KTX2 conversion
#


def normalize_rgba8_ktx2(path: Path, *, mipmap_mode: MipmapMode = MipmapMode.COLOR) -> Path:
    """Give a single-level RGBA8 KTX2 a mip chain, keeping authored chains as they are."""
    try:
        return _normalized_rgba8_ktx2_path(path, mipmap_mode=mipmap_mode)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('TexPackTrace', f'RGBA8 KTX2 normalization skipped for {path.name}: {exc}')
        return path


def _normalized_rgba8_ktx2_path(path: Path, *, mipmap_mode: MipmapMode) -> Path:
    data = path.read_bytes()
    parsed = texture.read_rgba8_ktx2_levels(data)
    if parsed is None:
        return path
    levels, width, height = parsed
    if len(levels) > 1:
        return path

    digest = hashlib.md5(
        data + texture.RGBA8_MIPS_VERSION + str(mipmap_mode).encode('ascii'),
        usedforsecurity=False,
    ).hexdigest()[:16]
    out_path = APP_CACHE_DIR / f'{path.stem}_rgba8_{digest}.ktx2'
    if not out_path.exists():
        texture.rgba8_ktx2(levels[0], width, height, mipmap_mode=mipmap_mode, out=out_path)
    return out_path


def convert_texpack_local(local_path: str, map_index: int | None = None) -> str:
    """Return a KTX2 version of a local TexturePack map, or the input on failure."""
    path = Path(local_path)
    ext = path.suffix.lower()
    mode = mipmap_mode(map_index)

    # KTX files are served as they are, apart from adding a missing mip chain
    if ext == '.ktx2':
        normalized = normalize_rgba8_ktx2(path, mipmap_mode=mode)
        if normalized != path:
            log_buffer.log(
                'TexPackTrace',
                f'Normalized local RGBA8 KTX2 for Roblox: input={path.name} output={normalized.name}',
            )
            return str(normalized)
    if ext in {'.ktx2', '.ktx'}:
        log_buffer.log('TexPackTrace', f'Local TexturePack map already KTX: file={path.name}')
        return local_path

    # Anything else is an image to convert
    try:
        log_buffer.log(
            'TexPackTrace', f'Converting local TexturePack map to KTX2: input={path.name}'
        )
        converted = converters.image_to_ktx2_path(path, mipmap_mode=mode)
        converted = normalize_rgba8_ktx2(converted, mipmap_mode=mode)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Local', f'Failed to convert {path.name} to KTX2: {exc}')
        log_buffer.log(
            'TexPackTrace', f'Local TexturePack KTX2 conversion failed for {path.name}: {exc}'
        )
        return local_path
    log_buffer.log(
        'TexPackTrace',
        f'Converted local TexturePack map: input={path.name} output={converted.name}',
    )
    return str(converted)


#
# Blank placeholder
#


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


def blank_ktx2_path() -> str | None:
    """Return a 1x1 white KTX2 placeholder, created on first use.

    A removed TexturePack slot is served this placeholder. Dropping the slot
    from the batch instead breaks the whole pack in Roblox.
    """
    png_path = APP_CACHE_DIR / '_blank_texpack.png'
    if not png_path.exists() and not _ensure_blank_png(png_path):
        return None
    try:
        ktx_path = converters.image_to_ktx2_path(png_path)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('TexPack', f'Failed to convert blank placeholder to KTX2: {exc}')
        return None
    return str(ktx_path) if ktx_path.exists() else None


#
# ORM channel rules
#


def _split_slot_key(key: AssetKey) -> tuple[AssetKey, int] | None:
    """Split a ``pack:index`` rule key into its pack and global index."""
    if not isinstance(key, str) or ':' not in key:
        return None
    pack, index = key.split(':', 1)
    if not index.isdigit():
        return None
    return (int(pack) if pack.isdigit() else pack), int(index)


def channel_overrides(
    replacements: Mapping[AssetKey, int],
    cdn_replacements: Mapping[AssetKey, str],
    local_replacements: Mapping[AssetKey, str],
) -> tuple[OrmOverrides, NormalOverrides]:
    """Collect per-pack ORM channel and Normal map rules.

    Normal is a full slot of its own, but generating ORM roughness mips needs
    its vectors as an input when the same pack overrides it. ID rules seed the
    Normal sources and CDN, then local, rules win on the same key, matching
    routing specificity.
    """
    orm: OrmOverrides = {}
    normal: NormalOverrides = {}
    for key, replacement_id in replacements.items():
        split = _split_slot_key(key)
        if split is None or split[1] != 1 or normalize_asset_id(replacement_id) in {0, 1}:
            continue
        normal[split[0]] = replacement_id

    for key, value in {**cdn_replacements, **local_replacements}.items():
        split = _split_slot_key(key)
        if split is None:
            continue
        pack, index = split
        if index == 1:
            normal[pack] = value
            continue
        channel = ORM_CHANNEL_BY_GLOBAL_INDEX.get(index)
        if channel is None:
            continue

        # KTX sources such as the blank placeholder are not scalar images, so
        # they zero the channel instead
        orm.setdefault(pack, {})[channel] = (
            None if value.lower().endswith(('.ktx2', '.ktx')) else value
        )
    return orm, normal


def channels_for_pack(
    pack_id: AssetKey, orm: OrmOverrides, normal: NormalOverrides
) -> tuple[ChannelPaths, str | int | None]:
    """Merge wildcard and pack-specific ORM rules, the pack's own winning."""
    channels: ChannelPaths = {**orm.get(WILDCARD_PACK, {}), **orm.get(pack_id, {})}
    normal_source = normal.get(pack_id, normal.get(WILDCARD_PACK))
    return channels, normal_source


#
# ORM composites
#


class OrmCompositor:
    """Composite per-channel ORM rules onto a pack's captured ORM map.

    Parameters
    ----------
    local_asset
        Resolves a Roblox asset ID to a local copy, used for Normal ID rules.
    cache_manager
        Returns the cache manager holding captured TexturePack slots, if any.
    """

    def __init__(
        self,
        local_asset: Callable[[int], str | None],
        cache_manager: Callable[[], CacheManagerLike | None],
    ) -> None:
        self._local_asset = local_asset
        self._cache_manager = cache_manager

    def build(
        self,
        pack_id: AssetKey,
        channels: ChannelPaths,
        *,
        normal_source: str | int | None = None,
    ) -> str | None:
        """Return a composite ORM KTX2, or None when it cannot be built.

        Channels without a rule keep the captured baseline's values, so a
        partial override only changes the channels it names.
        """
        try:
            return self._build(pack_id, channels, normal_source)
        except BEST_EFFORT_ERRORS as exc:
            log_buffer.log('ORM', f'Composite failed for pack {pack_id}: {exc}')
            return None

    def _build(
        self, pack_id: AssetKey, channels: ChannelPaths, normal_source: str | int | None
    ) -> str | None:
        resolved = self._resolve_channels(channels)
        normal = self._resolve_normal(normal_source)
        baseline, normal_baseline = self._baselines(pack_id)
        normal_label = (
            file_label(normal)
            if normal
            else (normal_baseline.name if normal_baseline.exists() else 'missing')
        )
        log_buffer.log(
            'TexPackTrace',
            f'ORM composite input pack={pack_id} '
            f'baseline={baseline.name if baseline.exists() else "missing"} '
            f'normal={normal_label} '
            f'channels={", ".join(f"{ch}={file_label(val)}" for ch, val in sorted(resolved.items()))}',
        )
        result = converters.composite_orm(
            baseline if baseline.exists() else None,
            {name: Path(path) if path is not None else None for name, path in resolved.items()},
            cache_dir=APP_CACHE_DIR,
            normal_source=Path(normal) if normal is not None else None,
            normal_baseline=normal_baseline if normal_baseline.exists() else None,
        )
        log_buffer.log(
            'TexPackTrace', f'ORM composite result pack={pack_id} output={file_label(result)}'
        )
        return result

    def _baselines(self, pack_id: AssetKey) -> tuple[Path, Path]:
        """Captured ORM and Normal maps for the pack, which may not exist yet."""
        cache_manager = self._cache_manager()
        if cache_manager is not None:
            return (
                cache_manager.get_texturepack_slot_path(pack_id, 2),
                cache_manager.get_texturepack_slot_path(pack_id, 1),
            )

        # Without a wired scraper, fall back to the default slot cache layout
        slots = APP_CACHE_DIR / 'texpack_slots'
        return slots / f'{pack_id}_slot2.ktx2', slots / f'{pack_id}_slot1.ktx2'

    @staticmethod
    def _resolve_channels(channels: ChannelPaths) -> ChannelPaths:
        """Download CDN channel sources, dropping a channel whose download fails.

        A dropped channel keeps the baseline's value, as if it had no rule.
        """
        resolved: ChannelPaths = {}
        for channel, value in channels.items():
            if value is None or not _is_remote(value):
                resolved[channel] = value
                continue
            cached = _remote_cache_path(value, 'orm_cdn_cache')
            if not cached.exists() and not download_remote_file(
                value, cached, f'ORM channel {channel}'
            ):
                log_buffer.log('ORM', f'CDN download failed for channel {channel} — using original')
                continue
            resolved[channel] = str(cached)
        return resolved

    def _resolve_normal(self, source: str | int | None) -> str | None:
        """Resolve a Normal rule (asset ID, URL or file) to a local file."""
        if source is None:
            return None

        # An asset ID needs a local copy of that asset
        if isinstance(source, int) or source.isdigit():
            normal_id = int(source)
            local = self._local_asset(normal_id)
            if local is None:
                log_buffer.log(
                    'ORM',
                    f'Normal asset {normal_id} could not be downloaded — using captured Normal baseline',
                )
            return local

        if not _is_remote(source):
            return source

        # A URL is downloaded once into its own cache
        cached = _remote_cache_path(source, 'orm_normal_cache')
        if not cached.exists() and not download_remote_file(
            source, cached, 'TexturePack Normal map'
        ):
            log_buffer.log('ORM', 'Normal CDN download failed — using captured Normal baseline')
            return None
        return str(cached) if cached.exists() else source


def _remote_cache_path(url: str, folder: str) -> Path:
    url_hash = hashlib.md5(url.encode(), usedforsecurity=False).hexdigest()[:16]
    ext = Path(urlparse(url).path).suffix.lower() or '.png'
    path = APP_CACHE_DIR / folder / f'{url_hash}{ext}'
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
