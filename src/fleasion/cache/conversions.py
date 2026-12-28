"""Converted copies of local files, made by libfleasion and cached until their sources change.

The proxy serves these in place of a user's replacement files: editable OBJ
intermediaries of meshes and SolidModels, FileMeshes of OBJ files, KTX2 files
of TexturePack map images and composited ORM textures. libfleasion does every
conversion and reads every source; this module only picks the conversion a
file needs from its contents and names the cached copy after the sources'
metadata with :func:`~fleasion.utils.derived.derived_path`, so a cache hit
reads nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

lazy from libfleasion.asset import AssetKind, classify

from fleasion.utils import APP_CACHE_DIR, log_buffer
from fleasion.utils.atomic_files import replacing
from fleasion.utils.derived import derived_path
from fleasion.utils.paths import CONVERTED_MESHES_DIR
lazy from libfleasion import csg, mesh, rbx, texture

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from libfleasion.texture import MipmapMode, TextureMap

ORM_COMPOSITES_DIR: Final = APP_CACHE_DIR / 'orm_composites'
"""Where composited ORM textures are kept."""

_FILE_MESH_VERSION: Final = 'mesh-v2-rounded-colors'
"""Names what libfleasion makes of an OBJ file. Changing it converts every OBJ again."""

_ORM_BASELINE_VERSION: Final = 'baseline-v2-full-size-level'
"""Names how libfleasion decodes a captured ORM slot. Changing it composites every texture again."""


#
# Meshes
#


def obj_intermediary(source: Path) -> Path:
    """Return an editable OBJ of a FileMesh or SolidModel, converting it on first use.

    A binary SolidModel keeps its surface on a root, while an XML export may
    nest its operations, so only an XML document is searched throughout.

    Parameters
    ----------
    source
        A FileMesh, or a binary or XML SolidModel document, as Roblox
        delivers it or as exported.

    Returns
    -------
    Path
        The cached OBJ.

    Raises
    ------
    ValueError
        If the file is neither a FileMesh nor a Roblox document, or the
        conversion fails.
    OSError
        If the file can't be read or the OBJ can't be written.
    """
    out = derived_path(APP_CACHE_DIR, source, suffix='.obj')
    if out.exists():
        return out

    # The cache entry is only written once a conversion succeeds
    kind = classify(source)
    log_buffer.log('Intermediary', f'Converting {kind} → OBJ: {source.name}')
    with replacing(out) as partial:
        match kind:
            case AssetKind.MESH:
                mesh.to_obj(source, out=partial)
            case AssetKind.RBXM | AssetKind.RBXMX | AssetKind.RBXL | AssetKind.RBXLX:
                document = rbx.Document.read(source)
                csg.mesh_intermediary(
                    document, roots_only=kind in {AssetKind.RBXM, AssetKind.RBXL}, out=partial
                )
            case _:
                msg = f'{source.name} is {kind}, not a mesh or SolidModel'
                raise ValueError(msg)
    return out


def mesh_from_obj(source: Path) -> Path:
    """Return a FileMesh v2 of an OBJ file, converting it on first use.

    Raises
    ------
    ValueError
        If the OBJ can't be converted.
    OSError
        If the OBJ can't be read or the FileMesh can't be written.
    """
    out = derived_path(CONVERTED_MESHES_DIR, source, tag=_FILE_MESH_VERSION, suffix='.mesh')
    if not out.exists():
        log_buffer.log('Intermediary', f'Converting OBJ → FileMesh v2: {source.name}')
        with replacing(out) as partial:
            mesh.obj_to_mesh(source, out=partial)
    return out


#
# Textures
#


def texture_ktx2(source: Path, mipmap_mode: MipmapMode) -> Path:
    """Return a file Roblox accepts as a TexturePack map, converting it on first use.

    KTX and KTX2 files are served as they are, except an uncompressed RGBA8
    KTX2 file of one level, which is given a mip chain. Any other image is
    converted to an RGBA8 KTX2 file with one.

    Parameters
    ----------
    source
        The map: a KTX or KTX2 texture, or a PNG, JPEG, GIF, WebP, BMP or TGA
        image.
    mipmap_mode
        How the mip chain is filtered: color maps are gamma blended, normal
        and ORM data is not.

    Returns
    -------
    Path
        ``source`` itself, or the cached KTX2 file.

    Raises
    ------
    libfleasion.texture.TextureError
        If the image can't be decoded.
    OSError
        If the image can't be read or the KTX2 file can't be written.
    """
    match classify(source):
        case AssetKind.KTX1:
            return source
        case AssetKind.KTX2:
            info = texture.Ktx2Info.read(source)
            if info.vk_format != texture.VK_FORMAT_R8G8B8A8_UNORM or info.level_count > 1:
                return source
        case _:
            pass

    version = texture.RGBA8_MIPS_VERSION.decode()
    out = derived_path(APP_CACHE_DIR, source, tag=f'{version}\0{mipmap_mode}', suffix='.ktx2')
    if not out.exists():
        with replacing(out) as partial:
            texture.image_to_ktx2(source, mipmap_mode=mipmap_mode, out=partial)
        log_buffer.log(
            'Proxy',
            f'Converted {source.name} → KTX2 ({source.stat().st_size:,} → '
            f'{out.stat().st_size:,} bytes)',
        )
    return out


def orm_composite(
    maps: Mapping[TextureMap, Path | None],
    *,
    baseline: Path | None = None,
    normal: Path | None = None,
) -> Path:
    """Return a TexturePack ORM texture with some maps replaced, compositing it on first use.

    Parameters
    ----------
    maps
        Each replaced map's image, whose red channel becomes the map, or
        ``None`` to clear it. Maps without an entry keep the baseline's.
    baseline
        The pack's captured ORM slot. Without one, or if it can't be decoded,
        the other maps are flat defaults.
    normal
        The pack's replacement or captured normal map, which broadens the
        roughness mips by its variance.

    Returns
    -------
    Path
        The cached ORM KTX2 file.

    Raises
    ------
    libfleasion.texture.TextureError
        If ``maps`` is empty or holds an image that can't be decoded.
    OSError
        If an input can't be read or the KTX2 file can't be written.
    """
    ordered = sorted(maps.items(), key=lambda item: item[0].index)
    replaced = ','.join(f'{map_}={"file" if path else "clear"}' for map_, path in ordered)
    out = derived_path(
        ORM_COMPOSITES_DIR,
        baseline,
        normal,
        *(path for _, path in ordered if path is not None),
        tag=f'{texture.ORM_MIPS_VERSION.decode()}\0{_ORM_BASELINE_VERSION}\0{replaced}',
        suffix='.ktx2',
        stem='orm',
    )
    if not out.exists():
        with replacing(out) as partial:
            texture.composite_orm(dict(maps), baseline=baseline, normal=normal, out=partial)
    return out
