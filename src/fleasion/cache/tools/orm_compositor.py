"""ORM slot KTX2 compositor for per-channel PNG replacement.

Reads a captured baseline ORM KTX/KTX2 (including Roblox BC and ETC2 variants),
substitutes individual channels with R-channel values from user-supplied PNG
files, and writes an uncompressed RGBA32 KTX2 which Roblox accepts as a
TexturePack slot replacement. Roughness mips can additionally use the matching
Normal map for Roblox-style normal-variance/specular-AA broadening. Decoding,
resizing and mip generation are done by ``libfleasion.texture``.

Channel map (empirically confirmed):
  R = Metalness  (R-channel of source PNG, 0 = non-metallic)
  G = Roughness  (R-channel of source PNG, 255 = fully rough)
  B = Emissive   (R-channel of source PNG, 0 = none)
  A = Height     (R-channel of source PNG, 128 = neutral)
"""

from __future__ import annotations

import contextlib
import hashlib
import struct
from typing import TYPE_CHECKING

lazy from PIL import Image

from fleasion.utils import log_buffer
from fleasion.utils.paths import APP_CACHE_DIR
from libfleasion import texture

if TYPE_CHECKING:
    from pathlib import Path

_CHANNEL_MAP: dict[str, int] = {
    'metalness': 0,
    'roughness': 1,
    'emissive': 2,
    'height': 3,
}
# Values used when a channel is explicitly "removed" (set to None path).
# metalness=0 (non-metallic), roughness=0 (fully smooth), emissive=0 (off),
# height=128 (neutral displacement).
_CHANNEL_ZERO: dict[str, int] = {
    'metalness': 0,
    'roughness': 0,
    'emissive': 0,
    'height': 128,
}

_ORM_COMPOSITOR_CACHE_VERSION = b'orm-mips-v2-normal-variance'

type _Image = tuple[bytes, int, int]


def _load_channel_array(png_path: Path, width: int, height: int) -> tuple[bytes, bool]:
    """The R channel of an image, or its only channel, resized to the ORM size."""
    with Image.open(png_path) as image:
        channel = image if image.mode == 'L' else image.getchannel('R')
        pixels = channel.tobytes()
        size = channel.size
    resized = size != (width, height)
    if resized:
        pixels = texture.resize_gray8(pixels, *size, width, height)
    return pixels, resized


def composite_orm(
    baseline: Path | None,
    channels: dict[str, Path | None],
    cache_dir: Path = APP_CACHE_DIR,
    *,
    normal_source: Path | None = None,
    normal_baseline: Path | None = None,
) -> str | None:
    """Composite a new ORM KTX2 from a baseline slot file plus per-channel PNG overrides.

    Parameters
    ----------
    baseline:
        Path to an existing ``{parent_id}_slot{N}.ktx2`` (BC1 or BC3,
        zstd-compressed level data).  May be ``None`` if the Roblox CDN has
        not yet delivered the slot — sensible defaults are used in that case.
    channels:
        Mapping of channel name to source PNG path (or ``None`` to remove /
        zero out that channel).  Valid names: ``metalness``, ``roughness``,
        ``emissive``, ``height``.  A ``None`` value sets the channel to its
        "removed" default (metalness=0, roughness=0, emissive=0, height=128).
        The **R-channel** of each non-None PNG is extracted.
    cache_dir:
        Root of the Fleasion cache directory.
    normal_source:
        Optional replacement Normal map.  When supplied, its vectors drive the
        roughness normal-variance/specular-AA mip adjustment.
    normal_baseline:
        Original captured Normal slot used when ``normal_source`` is absent.

    Returns
    -------
    str or None
        Absolute path to the output ``.ktx2`` file, or ``None`` on failure.
    """

    # Cache key: inputs + compositor algorithm version
    h = hashlib.md5(usedforsecurity=False)
    h.update(_ORM_COMPOSITOR_CACHE_VERSION)
    if baseline and baseline.exists():
        h.update(baseline.name.encode())
        with contextlib.suppress(OSError):
            h.update(struct.pack('<Q', int(baseline.stat().st_mtime * 1e9)))
    for normal_path in (normal_source, normal_baseline):
        if normal_path and normal_path.exists():
            h.update(normal_path.name.encode())
            with contextlib.suppress(OSError):
                h.update(struct.pack('<Q', int(normal_path.stat().st_mtime * 1e9)))
    for name in sorted(channels):
        p = channels[name]
        h.update(name.encode())
        if p is None:
            h.update(b'\xff')  # sentinel for "remove"
        elif p.exists():
            with contextlib.suppress(OSError):
                h.update(struct.pack('<Q', int(p.stat().st_mtime * 1e9)))
    cache_key = h.hexdigest()[:16]

    out_dir = cache_dir / 'orm_composites'
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f'{cache_key}.ktx2'

    if out_path.exists():
        log_buffer.log('TexPackTrace', f'ORM compositor cache hit: output={out_path.name}')
        return str(out_path)

    # Decode baseline or synthesise defaults
    width = height = 512
    rgba: bytearray | None = None

    if baseline and baseline.exists():
        try:
            log_buffer.log('TexPackTrace', f'ORM compositor decoding baseline={baseline.name}')
            pixels, width, height = _decode_texture_rgba(baseline)
            rgba = bytearray(pixels)
            log_buffer.log('TexPackTrace', f'ORM compositor baseline decoded: {width}x{height}')
        except (OSError, ValueError) as exc:
            log_buffer.log('ORM', f'Baseline decode failed ({baseline.name}): {exc}')
            log_buffer.log(
                'TexPackTrace',
                f'ORM compositor baseline decode failed: baseline={baseline.name} error={exc}',
            )

    if rgba is None:
        # Default: non-metallic (R=0), fully-rough (G=255), no-emissive (B=0),
        # neutral height (A=128).
        rgba = bytearray(width * height * 4)
        rgba[1::4] = b'\xff' * (width * height)
        rgba[3::4] = b'\x80' * (width * height)
        log_buffer.log(
            'TexPackTrace',
            f'ORM compositor using synthesized default baseline: {width}x{height}',
        )

    # Apply per-channel PNG overrides
    applied: list[str] = []
    for ch_name, png_path in channels.items():
        ch_idx = _CHANNEL_MAP.get(ch_name.lower())
        if ch_idx is None:
            log_buffer.log('ORM', f'Unknown channel "{ch_name}" — valid: {list(_CHANNEL_MAP)}')
            continue
        if png_path is None:
            # "Remove" / zero-out: set channel to its neutral default value.
            value = _CHANNEL_ZERO.get(ch_name.lower(), 0)
            rgba[ch_idx::4] = bytes((value,)) * (width * height)
            applied.append(f'{ch_name}=zero')
            log_buffer.log(
                'TexPackTrace',
                f'ORM compositor channel {ch_name}: remove/default value applied',
            )
            continue
        if not png_path.exists():
            log_buffer.log('ORM', f'Channel PNG not found: {png_path}')
            log_buffer.log(
                'TexPackTrace',
                f'ORM compositor channel {ch_name}: missing file={png_path}',
            )
            continue
        try:
            r_arr, resized = _load_channel_array(png_path, width, height)
        except (OSError, ValueError) as exc:
            log_buffer.log('ORM', f'Failed to apply channel "{ch_name}": {exc}')
            log_buffer.log(
                'TexPackTrace',
                f'ORM compositor channel {ch_name}: failed file={png_path.name} error={exc}',
            )
            continue
        if resized:
            log_buffer.log(
                'TexPackTrace',
                f'ORM compositor channel {ch_name}: resized source to {width}x{height} '
                f'file={png_path.name}',
            )
        rgba[ch_idx::4] = r_arr
        applied.append(ch_name)
        log_buffer.log(
            'TexPackTrace',
            f'ORM compositor channel {ch_name}: applied file={png_path.name}',
        )

    if not applied:
        log_buffer.log('ORM', 'No channels were applied — skipping composite')
        return None

    # Prefer a replacement Normal map when one exists; otherwise use the
    # original captured Normal slot. Roughness mip filtering can still fall
    # back to ordinary linear filtering when neither input is available.
    normal_rgba: bytes | None = None
    normal_path = normal_source if normal_source and normal_source.exists() else normal_baseline
    if normal_path and normal_path.exists():
        try:
            normal_rgba, normal_width, normal_height = _decode_texture_rgba(normal_path)
            if (normal_width, normal_height) != (width, height):
                normal_rgba = texture.resize_rgba8(
                    normal_rgba, normal_width, normal_height, width, height
                )
            log_buffer.log(
                'TexPackTrace',
                f'ORM compositor roughness variance source={normal_path.name}',
            )
        except (OSError, ValueError) as exc:
            log_buffer.log('ORM', f'Normal decode failed ({normal_path.name}): {exc}')
            normal_rgba = None

    # Write uncompressed RGBA32 KTX2
    try:
        levels = texture.orm_mip_chain(bytes(rgba), width, height, normal_rgba=normal_rgba)
        texture.encode_rgba8_ktx2(levels, width, height, out=out_path)
        log_buffer.log(
            'ORM',
            f'Composited [{", ".join(applied)}] → {out_path.name} ({width}×{height})',
        )
        return str(out_path)
    except (OSError, ValueError) as exc:
        log_buffer.log('ORM', f'KTX2 write failed: {exc}')
        with contextlib.suppress(OSError):
            out_path.unlink(missing_ok=True)
        return None


def _decode_texture_rgba(path: Path) -> _Image:
    """Decode a normal image or supported KTX/KTX2 base level to RGBA8."""
    decoded = texture.decode_texture_slot(path)
    if decoded is not None:
        return decoded

    with Image.open(path) as image:
        rgba = image.convert('RGBA')
        return rgba.tobytes(), rgba.width, rgba.height
