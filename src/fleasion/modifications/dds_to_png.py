"""DDS / Roblox .tex preview converter.

Converts DDS `.tex` and `.dds` files to PNG bytes for display in the
Modifications preview panel.  Pillow's built-in DDS loader is used, which
supports all common compression formats: DXT1, DXT3, DXT5, BC4, BC5, BC6H,
BC7, and uncompressed — so any valid DDS texture should decode correctly.
"""

from __future__ import annotations

import io

lazy from PIL import Image

lazy from libfleasion import texture


def tex_to_png_bytes(data: bytes) -> bytes | None:
    """Convert a Roblox .tex / .dds file to PNG bytes for preview.

    Strips any non-standard header prefix before the DDS magic if present,
    then hands off to Pillow's built-in DDS loader.

    Returns PNG bytes or ``None`` on failure.
    """
    # DDS magic: b'DDS ' (0x44445320)
    dds_magic = b'DDS '

    working = data

    # Find the DDS magic and strip everything before it.
    idx = working.find(dds_magic)
    if idx > 0:
        working = working[idx:]
    elif idx < 0:
        # No DDS magic at all — not a format we can handle
        return None

    try:
        img = Image.open(io.BytesIO(working))
        buf = io.BytesIO()
        img.convert('RGBA').save(buf, format='PNG')
        return buf.getvalue()
    except OSError, ValueError:
        return None


def decode_texture(data: bytes) -> texture.RgbaImage:
    """Decode any image a Roblox texture file may hold: DDS, KTX or an ordinary image.

    Raises
    ------
    OSError, RuntimeError, ValueError
        If the data is no such image, or is damaged.
    """
    try:
        return texture.decode_image(data)
    except texture.TextureError:
        # libfleasion reads no DDS, and Roblox may put a header before one
        start = data.find(b'DDS ')
        if start < 0:
            raise
    with Image.open(io.BytesIO(data[start:])) as image:
        return texture.RgbaImage(image.width, image.height, image.convert('RGBA').tobytes())
