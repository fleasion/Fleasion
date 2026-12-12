"""Roblox textures: decoding KTX, KTX2 and ordinary images, and writing RGBA8 KTX2 files with Roblox-style mip chains.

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

from collections.abc import Mapping
from enum import Enum
from os import PathLike
from typing import ClassVar, Final, final, overload

__all__ = [
    'DEFAULT_ORM_SIZE',
    'KTX1_MAGIC',
    'KTX2_MAGIC',
    'ORM_MIPS_VERSION',
    'RGBA8_MIPS_VERSION',
    'VK_FORMAT_R8G8B8A8_UNORM',
    'Ktx2Info',
    'MipmapMode',
    'TextureError',
    'TextureMap',
    'TexturePack',
    'TexturePackEntry',
    'composite_orm',
    'decode_image',
    'decode_ktx',
    'decode_texture_slot',
    'encode_png',
    'encode_rgba8_ktx2',
    'image_to_ktx2',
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

DEFAULT_ORM_SIZE: Final[int]
"""The width and height of an ORM composite made without a baseline."""

KTX1_MAGIC: Final[bytes]
"""The identifier that opens every KTX 1 file."""

KTX2_MAGIC: Final[bytes]
"""The identifier that opens every KTX 2 file."""

ORM_MIPS_VERSION: Final[bytes]
"""Names the way `orm_mip_chain` and `composite_orm` filter an ORM texture.

It changes whenever the bytes written for the same inputs would, so caches
of composites can be keyed on it.
"""

RGBA8_MIPS_VERSION: Final[bytes]
"""Names the way `rgba8_ktx2` filters and lays out a file.

It changes whenever the bytes written for the same image would, so caches of
converted files can be keyed on it.
"""

VK_FORMAT_R8G8B8A8_UNORM: Final[int]
"""The Vulkan format of the uncompressed RGBA8 KTX2 files written here."""

class MipmapMode(Enum):
    """How a texture's mips are filtered.

    Each value is the mode's name in lowercase, which ``str()`` also gives.
    """

    COLOR = 'color'
    """RGB filtered bilinearly in gamma-2 linear space, alpha linearly, level by level."""

    LINEAR = 'linear'
    """Packed linear data, such as ORM or heightmaps: every channel box-filtered."""

    NORMAL = 'normal'
    """A tangent-space normal map: vectors resampled from the base and renormalized."""

class TextureMap(Enum):
    """A map of a TexturePack, by Fleasion's fixed global index.

    Replacement IDs such as ``123:3`` use the index, whatever order the XML
    lists maps in, and members are listed in index order. Each value is the
    map's name in lowercase, as TexturePack XML spells it, which ``str()``
    also gives.
    """

    COLOR = 'color'
    """The color, or albedo, map: index 0, a texture of its own."""

    NORMAL = 'normal'
    """The normal map: index 1, a texture of its own."""

    METALNESS = 'metalness'
    """Metalness: index 2, the red channel of the packed ORM texture."""

    ROUGHNESS = 'roughness'
    """Roughness: index 3, the green channel of the packed ORM texture."""

    EMISSIVE = 'emissive'
    """Emissive: index 4, the blue channel of the packed ORM texture."""

    HEIGHT = 'height'
    """Height: index 5, the alpha channel of the packed ORM texture."""

    @property
    def index(self) -> int:
        """The map's global index."""
    @property
    def orm_channel(self) -> int | None:
        """The ORM channel the map is stored in, 0 to 3, or None for the color and normal maps."""
    @staticmethod
    def from_index(index: int) -> TextureMap | None:
        """Find the map with a global index."""

@final
class TexturePackEntry:
    """One map element of a TexturePack.

    Compares equal to another entry with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @property
    def tag(self) -> str:
        """The element's name, in lowercase without a namespace, such as ``color`` or ``orm``."""
    @property
    def map(self) -> TextureMap:
        """The map the element names."""
    @property
    def asset_id(self) -> int | None:
        """The asset ID of the map's texture, or None if it has none."""
    @property
    def slot(self) -> int:
        """The element's position among the pack's maps, which Roblox's texture requests number their slots by."""
    @property
    def is_channel(self) -> bool:
        """Whether the element is one channel of the packed ORM texture; an ``orm`` element is the whole texture."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class TexturePack:
    """A TexturePack: its format version and its maps, in document order.

    Compares equal to another pack with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @staticmethod
    def read(source: _Source) -> TexturePack:
        """Read a TexturePack, as Roblox delivers it.

        Parameters
        ----------
        source
            The TexturePack XML, as data or a path.

        Raises
        ------
        OSError
            If the path can't be read.
        TextureError
            If the data is not a TexturePack.
        """
    @property
    def version(self) -> int | None:
        """The ``texturepack_version`` the pack declares, if any."""
    @property
    def entries(self) -> list[TexturePackEntry]:
        """The map elements, in document order."""
    def asset_id(self, map: TextureMap) -> int | None:  # ruff: ignore[builtin-argument-shadowing] - the pack's own word for it
        """Get the asset ID of the first element naming a map, or None."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class Ktx2Info:
    """What a KTX2 file's header says about it, and Roblox's ``packIndex`` entry.

    Compares equal to another with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @staticmethod
    def read(source: _Source) -> Ktx2Info:
        """Read the header of a KTX2 file, as Roblox delivers it.

        Raises
        ------
        OSError
            If the path can't be read.
        TextureError
            If the data is not KTX2.
        """
    @property
    def width(self) -> int:
        """The width of level 0, in pixels."""
    @property
    def height(self) -> int:
        """The height of level 0, in pixels."""
    @property
    def level_count(self) -> int:
        """The number of mip levels; 0 asks a reader to generate them."""
    @property
    def vk_format(self) -> int:
        """The Vulkan format of the pixels, or 0 for Basis."""
    @property
    def supercompression(self) -> int:
        """The supercompression scheme: 0 for none, 1 for BasisLZ, 2 for Zstandard."""
    @property
    def pack_index(self) -> int | None:
        """The pack of mip levels a TexturePack slot response holds, from its ``packIndex`` key."""
    def __eq__(self, other: object, /) -> bool: ...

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

def decode_image(source: _Source) -> _Image:
    """Decode an image to RGBA.

    KTX and KTX2 textures decode their base level as `decode_texture_slot`
    decodes it. Anything else is read as PNG, JPEG, GIF, WebP, BMP or TGA,
    the first frame of an animation only. TGA has no magic, so only a path
    ending in ``.tga`` is read as one.

    Parameters
    ----------
    source
        The image as data or a path, possibly wrapped as Roblox delivers it.

    Returns
    -------
    _Image
        The pixels, width and height.

    Raises
    ------
    TextureError
        If the data is in no format this decodes, is malformed, or has more
        pixels than Pillow would allow.
    """

@overload
def image_to_ktx2(
    source: _Source,
    *,
    mipmap_mode: MipmapMode = ...,
    out: None = None,
) -> bytes:
    """Convert an image to an uncompressed RGBA8 KTX2 file with its full mip chain.

    The image is decoded as `decode_image` decodes it, and the chain is
    filtered as `rgba8_mip_chain` filters it. With `out`, the file is written
    there, creating missing directories, and None is returned.

    Raises
    ------
    TextureError
        If the image cannot be decoded.
    """

@overload
def image_to_ktx2(
    source: _Source,
    *,
    mipmap_mode: MipmapMode = ...,
    out: _Path,
) -> None: ...
@overload
def composite_orm(
    maps: Mapping[TextureMap, _Source | None],
    *,
    baseline: _Source | None = None,
    normal: _Source | None = None,
    out: None = None,
) -> bytes:
    """Composite a TexturePack's packed ORM texture into an uncompressed RGBA8 KTX2 file.

    The texture starts from `baseline`, or from a `DEFAULT_ORM_SIZE` square
    that is not metallic, fully rough, not emissive and at neutral height
    when there is no baseline or it does not decode. Each map then replaces
    its channel: metalness in red, roughness in green, emissive in blue and
    height in alpha. The mip chain is built as `orm_mip_chain` builds it.
    With `out`, the file is written there, creating missing directories, and
    None is returned.

    Parameters
    ----------
    maps
        Each map's image, whose red channel, or only channel, is resized
        bilinearly to the baseline's size, or `None` to clear the map:
        metalness, roughness and emissive to 0, and height to 128.
    baseline
        The captured ORM slot texture.
    normal
        The replacement or captured normal map, which broadens the roughness
        mips by its variance. One that does not decode is ignored.

    Raises
    ------
    TextureError
        If `maps` is empty, holds the color or normal map, or holds an image
        that cannot be decoded.
    """

@overload
def composite_orm(
    maps: Mapping[TextureMap, _Source | None],
    *,
    baseline: _Source | None = None,
    normal: _Source | None = None,
    out: _Path,
) -> None: ...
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
