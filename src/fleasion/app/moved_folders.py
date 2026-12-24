"""Moving the folders older versions kept outside their place in the settings folder."""

from __future__ import annotations

import errno
import shutil
from contextlib import suppress
from typing import TYPE_CHECKING, Final

from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import (
    CONFIG_DIR,
    CONVERTED_MESHES_DIR,
    EXPORTS_DIR,
    LOCAL_APPDATA,
    SCRAPER_CACHE_DIR,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_MOVED_FOLDERS: Final[Mapping[Path, Path]] = {
    CONFIG_DIR / 'FleasionNT' / 'Cache': SCRAPER_CACHE_DIR,
    CONFIG_DIR / 'FleasionNT' / 'Exports': EXPORTS_DIR,
    LOCAL_APPDATA / 'FleasionNT' / 'Temp' / 'ConvertedMeshes': CONVERTED_MESHES_DIR,
}
"""Where each folder used to be, and where it is now."""


def move_old_folders() -> None:
    """Move what older versions stored to where it is kept now.

    An old folder is left alone when the new one already holds files.

    Raises
    ------
    OSError
        If a folder can't be moved, such as while Windows has a file in it open.
    """
    for old, new in _MOVED_FOLDERS.items():
        if not old.is_dir():
            continue
        if new.is_dir():
            if any(new.iterdir()):
                log_buffer.log('Startup', f'Left {old} alone, since {new} already holds files')
                continue

            # Windows can't rename onto a folder, even an empty one
            new.rmdir()

        new.parent.mkdir(parents=True, exist_ok=True)
        _move(old, new)
        log_buffer.log('Startup', f'Moved {old} to {new}')

        # The settings folder can be one of these, and is never empty
        with suppress(OSError):
            for parent in old.parents[:2]:
                parent.rmdir()


def _move(old: Path, new: Path) -> None:
    """Rename a folder, copying it only when it is on another drive.

    :func:`shutil.move` alone would also copy a whole folder that is in use.
    """
    try:
        old.rename(new)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.move(old, new)
