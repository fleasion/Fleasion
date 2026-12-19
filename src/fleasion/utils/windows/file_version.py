"""The version an executable's resources give it."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pywintypes
import win32api

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def read_file_version(path: Path) -> str:
    """Return an executable's ``FileVersion`` text, or an empty string if it has none.

    The numeric version is not used: its parts are 16 bits, too small for
    Roblox's build numbers.
    """
    # The stubs only type what it returns for the fixed, numeric version
    query = cast('Callable[[str, str], object]', win32api.GetFileVersionInfo)
    try:
        translations = cast('list[tuple[int, int]]', query(str(path), r'\VarFileInfo\Translation'))
        language, codepage = translations[0]
        block = rf'\StringFileInfo\{language:04x}{codepage:04x}\FileVersion'
        version = query(str(path), block)
    except pywintypes.error, IndexError:
        return ''
    return version if isinstance(version, str) else ''
