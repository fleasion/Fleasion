"""Cache editable OBJ files for mesh and SolidModel replacements."""

from __future__ import annotations

import gzip
from hashlib import md5
from typing import TYPE_CHECKING, Literal

from fleasion.utils import APP_CACHE_DIR, log_buffer
from fleasion.utils.formats.zstd import ZSTD_MAGIC, zstd_decompress_frame
from libfleasion import csg, mesh, rbx

if TYPE_CHECKING:
    from pathlib import Path

type MeshFormat = Literal['mesh', 'bin', 'rbxmx']


def cached_obj(source: Path, kind: MeshFormat) -> Path:
    """Reuse a conversion until the source changes.

    CDN cache paths can lack an extension, so the caller supplies the format.
    Binary assets store the surface on a root. XML exports may nest operations.
    """
    source = source.resolve()
    digest = md5(str(source).encode(), usedforsecurity=False).hexdigest()
    cached = APP_CACHE_DIR / f'{source.stem}_{digest}.obj'
    if cached.exists() and cached.stat().st_mtime_ns >= source.stat().st_mtime_ns:
        return cached

    # Read the source only on a cache miss, since CDN assets can be large
    log_buffer.log('Intermediary', f'Converting .{kind} → OBJ: {source.name}')
    data = source.read_bytes()
    if kind == 'mesh':
        obj = mesh.to_obj(data)
    else:
        if data.startswith(ZSTD_MAGIC):
            data = zstd_decompress_frame(data, max_size=64 * 1024 * 1024)
        elif data.startswith(b'\x1f\x8b'):
            data = gzip.decompress(data)

        # Look for root operations in binary assets and allow nested operations in XML exports
        if kind == 'bin' and not data.startswith(b'<roblox!'):
            msg = f'Expected a binary RBXM in {source}'
            raise ValueError(msg)
        obj = csg.intermediary(rbx.Document.read(data), roots_only=kind == 'bin')

    # Keep the previous cache entry intact if decoding fails
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text(obj, encoding='utf-8')
    return cached
