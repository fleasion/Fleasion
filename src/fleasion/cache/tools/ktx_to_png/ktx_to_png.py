"""KTX/KTX2 to PNG conversion, decoded by ``libfleasion.texture``.

KTX1:  ETC1 / ETC2 / EAC.
KTX2:  Uncompressed RGBA8, raw or Zstd-supercompressed ETC2, and BasisU or
       UASTC transcoded through native libktx when it is bundled.

Both return PNG bytes on success, or None for unsupported or malformed
textures, so the caller can fall back to the Roblox API. Never raises.

Credits
-------
The ETC1/ETC2/EAC decoder is a port of the C# implementation in BloxDump by
EmK530:
  https://github.com/EmK530/BloxDump
ktx.dll (libktx) is redistributed on Windows from the same project under its
original license.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path

from libfleasion import texture

logger = logging.getLogger(__name__)

KTX1_MAGIC = texture.KTX1_MAGIC
"""The identifier that opens every KTX 1 file."""

KTX2_MAGIC = texture.KTX2_MAGIC
"""The identifier that opens every KTX 2 file."""


def convert(data: bytes) -> bytes | None:
    """Convert KTX1 or KTX2 *data* to PNG bytes.

    Returns PNG bytes on success, or ``None`` if the format is unsupported or
    the texture is malformed. Never raises.
    """
    try:
        return texture.ktx_to_png(bytes(data), libktx=_get_ktx_dll())
    except texture.TextureError as exc:
        logger.debug('ktx_to_png: conversion failed: %s', exc)
        return None


def strip_prefixed_ktx(data: bytes) -> bytes | None:
    """Return KTX bytes with any small non-standard prefix removed.

    Roblox's Linux/Sober texture assets can carry a short wrapper before the
    actual KTX header. The decoder and preview paths need the payload starting
    at the KTX magic bytes, not the wrapper.
    """
    return texture.strip_ktx_prefix(bytes(data))


# Native libktx, for Basis textures


@dataclass
class _KtxDllCache:
    dll: texture.Libktx | None = None
    loaded: bool = False


_ktx_dll_cache = _KtxDllCache()


def _ktx_library_names() -> tuple[str, ...]:
    if sys.platform == 'darwin':
        return ('libktx.4.dylib', 'libktx.dylib')
    return ('ktx.dll',)


def _find_ktx_dll() -> str | None:
    """Locate native libktx in frozen and development environments."""
    search_dirs = [Path(__file__).parent]

    # Frozen app: trust only this process' PyInstaller extraction directory
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            search_dirs.append(Path(meipass))

    for directory in search_dirs:
        for name in _ktx_library_names():
            candidate = directory / name
            if candidate.is_file():
                return str(candidate)

    return None


def _get_ktx_dll() -> texture.Libktx | None:
    """Load the bundled libktx once, returning it or None."""
    if _ktx_dll_cache.loaded:
        return _ktx_dll_cache.dll
    _ktx_dll_cache.loaded = True

    dll_path = _find_ktx_dll()
    if not dll_path:
        logger.debug('ktx_to_png: native libktx not found, Basis KTX2 will use API fallback')
        return None

    try:
        _ktx_dll_cache.dll = texture.Libktx(dll_path)
    except OSError as exc:
        logger.debug('ktx_to_png: failed to load native libktx: %s', exc)
        return None

    logger.debug('ktx_to_png: native libktx loaded from %s', dll_path)
    return _ktx_dll_cache.dll
