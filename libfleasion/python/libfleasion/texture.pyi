"""Roblox textures: decoding KTX and KTX2, and writing RGBA8 KTX2 files with Roblox-style mip chains.

Images are tightly packed 8-bit RGBA bytes, row by row from the top, passed
with their width and height. Everything reproduces Fleasion's former Python
tools bit for bit, including their Pillow resampling and NumPy float32
arithmetic. Every function that does real work releases the GIL.

Every reader takes the data itself or an ``os.PathLike`` such as a
``pathlib.Path``, which Rust opens and reads itself, and reads a texture as
Roblox delivers it: after a CDN metadata header, compressed with Zstandard or
gzip, or neither. A path that can't be read raises the matching ``OSError``.
Every encoder can write its result to an ``out`` path instead of returning
it.
"""

from os import PathLike
from typing import ClassVar, Final, final, overload

__all__ = [
    'KTX1_MAGIC',
    'KTX2_MAGIC',
    'MipmapMode',
    'RGBA8_MIPS_VERSION',
    'VK_FORMAT_R8G8B8A8_UNORM',
    'TextureError',
    'decode_ktx',
    'decode_texture_slot',
    'encode_png',
    'encode_rgba8_ktx2',
    'ktx_to_png',
    'mipmap_mode_for_texture_name',
    'orm_mip_chain',
    'read_rgba8_ktx2_levels',
    'resize_gray8',
    'resize_rgba8',
    'rgba8_ktx2',
    'rgba8_mip_chain',
    'strip_ktx_prefix',
]

type _Image = tuple[bytes, int, int]

type _Levels = tuple[list[bytes], int, int]

type _Path = str | PathLike[str]

type _Source = bytes | bytearray | PathLike[str]

KTX1_MAGIC: Final[bytes]
"""The identifier that opens every KTX 1 file."""

KTX2_MAGIC: Final[bytes]
"""The identifier that opens every KTX 2 file."""

RGBA8_MIPS_VERSION: Final[bytes]
"""Names the way `rgba8_ktx2` filters and lays out a file.

It changes whenever the bytes written for the same image would, so caches of
converted files can be keyed on it.
"""

VK_FORMAT_R8G8B8A8_UNORM: Final[int]
"""The Vulkan format of the uncompressed RGBA8 KTX2 files written here."""

@final
class MipmapMode:
    """How a texture's mips are filtered.

    Members compare equal only to themselves and are hashable. ``str(mode)``
    is ``'color'``, ``'linear'`` or ``'normal'``.
    """

    COLOR: ClassVar[MipmapMode]
    """RGB filtered bilinearly in gamma-2 linear space, alpha linearly, level by level."""

    LINEAR: ClassVar[MipmapMode]
    """Packed linear data, such as ORM or heightmaps: every channel box-filtered."""

    NORMAL: ClassVar[MipmapMode]
    """A tangent-space normal map: vectors resampled from the base and renormalized."""

    def __eq__(self, other: object, /) -> bool: ...
    def __hash__(self) -> int: ...

class TextureError(ValueError):
    """A texture is not KTX, is in a format nothing here decodes, or is malformed."""

def strip_ktx_prefix(data: bytes) -> bytes | None:
    """Remove the short wrapper some Roblox textures carry before their KTX magic.

    Parameters
    ----------
    data
        The texture as downloaded or cached.

    Returns
    -------
    bytes or None
        The data from the KTX or KTX2 magic, or `None` if neither starts in
        the first 76 bytes. A KTX 1 magic wins over a KTX2 one.
    """

def decode_ktx(source: _Source) -> _Image:
    """Decode a KTX or KTX2 texture's base level to RGBA.

    KTX 1 holds ETC1, ETC2 or EAC data. KTX2 is read as uncompressed RGBA8,
    then as raw or Zstandard-supercompressed ETC2, then as Basis through
    native libktx. libktx is loaded on first use: the ``ktx.dll`` bundled
    beside libfleasion on Windows, or the system's libktx 4 elsewhere.

    Parameters
    ----------
    source
        The texture as data or a path, possibly after a short wrapper.

    Returns
    -------
    _Image
        The pixels, width and height.

    Raises
    ------
    TextureError
        If the data is not KTX, its format is unsupported, or it is malformed.
        A Basis texture is unsupported without libktx.
    """

@overload
def ktx_to_png(source: _Source, *, out: None = None) -> bytes:
    """Decode a KTX or KTX2 texture's base level to a PNG, as `decode_ktx` reads it.

    With `out`, the PNG is written there, creating missing directories, and
    None is returned.

    Raises
    ------
    TextureError
        If the texture cannot be decoded.
    """

@overload
def ktx_to_png(source: _Source, *, out: _Path) -> None: ...
def decode_texture_slot(source: _Source) -> _Image | None:
    """Decode a TexturePack slot texture's base level to RGBA.

    A KTX2 texture is first tried as BC1 or BC3, raw or Zstandard
    supercompressed, then as anything `decode_ktx` reads.

    Returns
    -------
    _Image or None
        The pixels, width and height, or `None` when the data is not KTX at
        all, so it may be an ordinary image.

    Raises
    ------
    TextureError
        If the data is KTX but cannot be decoded.
    """

@overload
def encode_png(rgba: bytes, width: int, height: int, *, out: None = None) -> bytes:
    """Encode RGBA pixels as a PNG.

    With `out`, the PNG is written there, creating missing directories, and
    None is returned.

    Raises
    ------
    TextureError
        If the pixels do not fit the size.
    """

@overload
def encode_png(rgba: bytes, width: int, height: int, *, out: _Path) -> None: ...
def mipmap_mode_for_texture_name(name: str | PathLike[str]) -> MipmapMode:
    """Choose a texture's mipmap mode from its path or name.

    Parameters
    ----------
    name
        The path or name, with either kind of slash.

    Returns
    -------
    MipmapMode
        `MipmapMode.NORMAL` for normal maps, `MipmapMode.LINEAR` for
        roughness, metalness, specular, ORM and heightmaps, and
        `MipmapMode.COLOR` otherwise.
    """

def rgba8_mip_chain(
    rgba: bytes, width: int, height: int, *, mipmap_mode: MipmapMode = ...
) -> list[bytes]:
    """Generate a full RGBA8 mip chain, including the base level, filtered by `mipmap_mode`.

    Returns
    -------
    list[bytes]
        Level 0 first, down to 1x1.

    Raises
    ------
    TextureError
        If the pixels do not fit the size.
    """

def orm_mip_chain(
    rgba: bytes,
    width: int,
    height: int,
    *,
    normal_rgba: bytes | None = None,
    roughness_variance_scale: float = 1.0,
) -> list[bytes]:
    """Generate a full mip chain for a packed material (ORM) texture.

    Metalness (R), emissive (B) and height (A) are box-filtered level by
    level. Roughness (G) is filtered in squared space and broadened by the
    variance of the matching normal level, read as RGB or as Roblox's DXT5nm
    packing.

    Parameters
    ----------
    rgba
        The base level.
    width
        Its width.
    height
        Its height.
    normal_rgba
        A normal map of the same size, which broadens roughness.
    roughness_variance_scale
        How strongly normal variance broadens roughness, non-negative.

    Returns
    -------
    list[bytes]
        Level 0 first, down to 1x1.

    Raises
    ------
    TextureError
        If an image does not fit the size, or the scale is negative.
    """

@overload
def encode_rgba8_ktx2(levels: list[bytes], width: int, height: int, *, out: None = None) -> bytes:
    """Write an uncompressed RGBA8 KTX2 file holding the given levels unchanged.

    Parameters
    ----------
    levels
        Level 0 first, each the exact RGBA size of its mip, no more than a
        full chain.
    width
        The base width.
    height
        The base height.
    out
        A path to write the file to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The file, with payloads stored smallest level first, or None once it
        is written to `out`.

    Raises
    ------
    TextureError
        If the levels do not fit the size.
    """

@overload
def encode_rgba8_ktx2(levels: list[bytes], width: int, height: int, *, out: _Path) -> None: ...
@overload
def rgba8_ktx2(
    rgba: bytes,
    width: int,
    height: int,
    *,
    mipmap_mode: MipmapMode = ...,
    out: None = None,
) -> bytes:
    """Write an uncompressed RGBA8 KTX2 file of an image and its full mip chain.

    The chain is filtered as `rgba8_mip_chain` filters it. With `out`, the
    file is written there, creating missing directories, and None is
    returned.

    Raises
    ------
    TextureError
        If the pixels do not fit the size.
    """

@overload
def rgba8_ktx2(
    rgba: bytes,
    width: int,
    height: int,
    *,
    mipmap_mode: MipmapMode = ...,
    out: _Path,
) -> None: ...
def read_rgba8_ktx2_levels(source: _Source) -> _Levels | None:
    """Read the levels of an uncompressed RGBA8 KTX2 file.

    Returns
    -------
    tuple[list[bytes], int, int] or None
        The levels, level 0 first, then the width and height, or `None` for
        any other kind of file.
    """

def resize_gray8(pixels: bytes, width: int, height: int, new_width: int, new_height: int) -> bytes:
    """Resize an 8-bit gray image bilinearly, exactly as Pillow resizes a mode ``L`` image.

    Raises
    ------
    TextureError
        If the pixels do not fit the size, or a new side is zero.
    """

def resize_rgba8(pixels: bytes, width: int, height: int, new_width: int, new_height: int) -> bytes:
    """Resize an RGBA image bilinearly, exactly as Pillow resizes a mode ``RGBA`` image.

    Pillow resizes RGBA with premultiplied alpha, and so does this.

    Raises
    ------
    TextureError
        If the pixels do not fit the size, or a new side is zero.
    """
