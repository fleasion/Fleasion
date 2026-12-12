"""What kind of asset some data is, from the magic numbers and structure at its start.

`classify` takes the data itself or an ``os.PathLike`` such as a
``pathlib.Path``, and reads only the start of a file, so it costs the same for
any size of file, except for a Roblox document: telling a place from a model
reads on, through a binary document's chunks up to its instance lists, or an
XML document's elements until an instance tells. It never fails: data or a file it can't read or recognize
is `AssetKind.UNKNOWN`. It releases the GIL.
"""

from enum import Enum

from ._types import Source as _Source

__all__ = ['AssetKind', 'classify']

class AssetKind(Enum):
    """The kinds of asset Fleasion meets, as their bytes show them.

    Each value is the kind's name in lowercase, which ``str()`` also gives.
    """

    PNG = 'png'
    """A PNG image."""

    JPEG = 'jpeg'
    """A JPEG image."""

    GIF = 'gif'
    """A GIF image."""

    WEBP = 'webp'
    """A WebP image."""

    KTX1 = 'ktx1'
    """A KTX texture."""

    KTX2 = 'ktx2'
    """A KTX2 texture."""

    MESH = 'mesh'
    """A Roblox FileMesh."""

    RBXM = 'rbxm'
    """A binary Roblox model."""

    RBXMX = 'rbxmx'
    """An XML Roblox model."""

    RBXL = 'rbxl'
    """A binary Roblox place."""

    RBXLX = 'rbxlx'
    """An XML Roblox place."""

    TEXTURE_PACK = 'texture_pack'
    """A TexturePack, naming a material's maps."""

    OBJ = 'obj'
    """A Wavefront OBJ model."""

    OGG = 'ogg'
    """Ogg audio, usually Vorbis."""

    MP3 = 'mp3'
    """MP3 audio."""

    FLAC = 'flac'
    """FLAC audio."""

    WAV = 'wav'
    """WAV audio."""

    TTF = 'ttf'
    """A TrueType font."""

    OTF = 'otf'
    """An OpenType font with CFF outlines."""

    TTC = 'ttc'
    """A TrueType font collection."""

    JSON = 'json'
    """A JSON document."""

    GZIP = 'gzip'
    """gzip-compressed data, only when not unwrapping."""

    ZSTD = 'zstd'
    """Zstandard-compressed data, only when not unwrapping."""

    UNKNOWN = 'unknown'
    """Anything else."""

    @property
    def extension(self) -> str:
        """The usual file extension for the kind, with its dot, such as ``.png``, or ``.bin`` when unknown."""
    @property
    def is_image(self) -> bool:
        """Whether the kind is an image: a picture format or a KTX texture."""
    @property
    def is_texture(self) -> bool:
        """Whether the kind is a KTX or KTX2 texture."""
    @property
    def is_audio(self) -> bool:
        """Whether the kind is audio."""
    @property
    def is_font(self) -> bool:
        """Whether the kind is a font."""
    @property
    def is_document(self) -> bool:
        """Whether the kind is a Roblox document: a model or place, binary or XML."""
    @property
    def is_place(self) -> bool:
        """Whether the kind is a Roblox place, binary or XML."""

def classify(source: _Source, *, unwrap: bool = True) -> AssetKind:
    """Tell what kind of asset some data or a file is.

    Parameters
    ----------
    source
        The asset, as data or a path.
    unwrap
        Look at the payload after any CDN metadata header and Zstandard or
        gzip wrapper, as Roblox delivers assets. Without it, compressed data
        is `AssetKind.GZIP` or `AssetKind.ZSTD`.

    Returns
    -------
    AssetKind
        The kind, or `AssetKind.UNKNOWN` if the data or file is unreadable or
        unrecognized. A JSON document longer than the start read is judged
        by that start.
    """
