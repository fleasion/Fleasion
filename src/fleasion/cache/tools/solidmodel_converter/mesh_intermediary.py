"""Cache editable OBJ files for mesh and SolidModel replacements."""

from __future__ import annotations

from hashlib import md5
from typing import TYPE_CHECKING, Literal

from fleasion.utils import APP_CACHE_DIR, log_buffer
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

    # The cache entry is only written once a conversion succeeds
    log_buffer.log('Intermediary', f'Converting .{kind} → OBJ: {source.name}')
    if kind == 'mesh':
        mesh.to_obj(source, out=cached)
        return cached

    # Binary assets keep their surface on a root, while XML exports may nest operations
    if kind == 'bin' and rbx.classify(source) != rbx.DocumentKind.RBXM:
        msg = f'Expected a binary RBXM in {source}'
        raise ValueError(msg)
    csg.intermediary(rbx.Document.read(source), roots_only=kind == 'bin', out=cached)
    return cached
