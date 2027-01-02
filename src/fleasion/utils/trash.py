"""Deleting files so that the user can still get them back."""

from __future__ import annotations

import shutil
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QFile


def move_to_trash(path: Path) -> Path | None:
    """Move a file to the recycle bin or trash.

    Returns
    -------
    Path | None
        Where the file is now, or None if the system doesn't say.

    Raises
    ------
    OSError
        If the file can't be moved there, as on a drive without a recycle bin.
        It then stays where it is.
    """
    # The static overload returns a bool, though its stub promises a tuple
    file = QFile(str(path))
    if not file.moveToTrash():
        raise OSError(file.errorString())
    return Path(trashed) if (trashed := file.fileName()) else None


def _info_file(trashed: Path) -> Path | None:
    """The file in which Windows or a Linux desktop keeps where a trashed file came from."""
    folder = trashed.parent
    if folder.parent.name.casefold() == '$recycle.bin' and trashed.name.startswith('$R'):
        return trashed.with_name(f'$I{trashed.name[2:]}')
    if folder.name == 'files':
        return folder.with_name('info') / f'{trashed.name}.trashinfo'
    return None


def restore(trashed: Path, destination: Path) -> None:
    """Move a file out of the trash to a path that isn't taken.

    Raises
    ------
    OSError
        If the path is taken or the file can't be moved there.
    """
    if destination.exists():
        raise FileExistsError(destination)
    shutil.move(trashed, destination)

    # Without its file, this would stay in the trash as a broken entry
    if (info := _info_file(trashed)) is not None:
        with suppress(OSError):
            info.unlink()
