"""Cache FileMesh v2 replacements generated from local OBJ files."""

from __future__ import annotations

import logging
from hashlib import md5
from pathlib import Path

from fleasion.utils import LOCAL_APPDATA
from libfleasion import mesh

log = logging.getLogger(__name__)

CONVERTED_MESHES_DIR = LOCAL_APPDATA / 'FleasionNT' / 'Temp' / 'ConvertedMeshes'


def get_or_create_mesh_from_obj(obj_path: str | Path) -> Path:
    """Cache a FileMesh beside other conversions, disambiguating equal filenames by path."""
    source = Path(obj_path).resolve()
    digest = md5(str(source).encode(), usedforsecurity=False).hexdigest()
    cached = CONVERTED_MESHES_DIR / f'{source.stem}_{digest}.mesh'
    if cached.exists() and cached.stat().st_mtime_ns >= source.stat().st_mtime_ns:
        return cached

    log.info('Converting OBJ to FileMesh v2: %s -> %s', source, cached)
    mesh.from_obj(source, out=cached)
    return cached
