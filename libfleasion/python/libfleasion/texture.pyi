"""Roblox textures: decoding KTX and KTX2, and writing RGBA8 KTX2 files with Roblox-style mip chains.

Images are tightly packed 8-bit RGBA bytes, row by row from the top, passed
with their width and height. Everything reproduces Fleasion's former Python
tools bit for bit, including their Pillow resampling and NumPy float32
arithmetic. Every function that does real work releases the GIL.
"""

from os import PathLike
from typing import Final, Literal, Self, final

__all__ = [
    'KTX1_MAGIC',
    'KTX2_MAGIC',
    'Libktx',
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
    'rgba8_mip_chain',
    'strip_ktx_prefix',
]

type _MipmapMode = Literal['color', 'linear', 'normal']

type _Image = tuple[bytes, int, int]

KTX1_MAGIC: Final[bytes]
"""The identifier that opens every KTX 1 file."""

KTX2_MAGIC: Final[bytes]
"""The identifier that opens every KTX 2 file."""

class TextureError(ValueError):
    """A texture is not KTX, is in a format nothing here decodes, or is malformed."""

@final
class Libktx:
    """A loaded native libktx 4.x, which transcodes Basis KTX2 textures."""

    def __new__(cls, path: str | PathLike[str]) -> Self:
        """Load libktx from a path Fleasion trusts, such as its bundled ``ktx.dll``.

        Loading runs the library's own code, and its struct layout is trusted
        to be libktx 4.x's on a 64-bit build.

        Parameters
        ----------
        path
            The library file.

        Raises
        ------
        OSError
            If the library cannot be loaded or lacks a function transcoding needs.
        """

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

def decode_ktx(data: bytes, *, libktx: Libktx | None = None) -> _Image:
    """Decode a KTX or KTX2 texture's base level to RGBA.

    KTX 1 holds ETC1, ETC2 or EAC data. KTX2 is read as uncompressed RGBA8,
    then as raw or Zstandard-supercompressed ETC2, then as Basis through
    `libktx`.

    Parameters
    ----------
    data
        The texture, possibly after a short wrapper.
    libktx
        Transcodes Basis textures, when given.

    Returns
    -------
    _Image
        The pixels, width and height.

    Raises
    ------
    TextureError
        If the data is not KTX, its format is unsupported, or it is malformed.
    """

def ktx_to_png(data: bytes, *, libktx: Libktx | None = None) -> bytes:
    """Decode a KTX or KTX2 texture's base level to a PNG, as `decode_ktx` reads it.

    Raises
    ------
    TextureError
        If the texture cannot be decoded.
    """

def decode_texture_slot(data: bytes, *, libktx: Libktx | None = None) -> _Image | None:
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

def encode_png(rgba: bytes, width: int, height: int) -> bytes:
    """Encode RGBA pixels as a PNG.

    Raises
    ------
    TextureError
        If the pixels do not fit the size.
    """

def mipmap_mode_for_texture_name(name: str) -> _MipmapMode:
    """Choose a texture's mipmap mode from its path or name.

    Parameters
    ----------
    name
        The path or name, with either kind of slash.

    Returns
    -------
    _MipmapMode
        ``'normal'`` for normal maps, ``'linear'`` for roughness, metalness,
        specular, ORM and heightmaps, ``'color'`` otherwise.
    """

def rgba8_mip_chain(
    rgba: bytes, width: int, height: int, *, mipmap_mode: _MipmapMode = 'color'
) -> list[bytes]:
    """Generate a full RGBA8 mip chain, including the base level.

    ``'color'`` filters RGB bilinearly in gamma-2 linear space and alpha
    linearly, level by level. ``'linear'`` box-filters every channel level by
    level. ``'normal'`` resamples each level's vectors from the base,
    renormalizes them, and filters alpha bilinearly.

    Returns
    -------
    list[bytes]
        Level 0 first, down to 1x1.

    Raises
    ------
    TextureError
        If the pixels do not fit the size.
    ValueError
        If the mode is unknown.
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

def encode_rgba8_ktx2(levels: list[bytes], width: int, height: int) -> bytes:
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

    Returns
    -------
    bytes
        The file, with payloads stored smallest level first.

    Raises
    ------
    TextureError
        If the levels do not fit the size.
    """

def read_rgba8_ktx2_levels(data: bytes) -> tuple[list[bytes], int, int] | None:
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
