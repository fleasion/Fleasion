"""Writing files so that a reader only ever finds them absent or complete."""

from __future__ import annotations

import os
import secrets
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path


@contextmanager
def replacing(path: Path) -> Generator[Path]:
    """Lend a new path beside a file, whose finished contents then take the file's place.

    Nothing changes at ``path`` when the block raises or writes no file. The
    extension is kept, as some writers pick their format by it.

    Parameters
    ----------
    path
        The file to create or replace.

    Yields
    ------
    Path
        Where the block writes the new contents.

    Raises
    ------
    OSError
        If the contents can't be put in place.
    """
    temporary = path.with_name(f'.{secrets.token_hex(8)}{path.suffix}')
    try:
        yield temporary
        if not temporary.exists():
            return

        # Without this a power cut can leave the new name on an empty file
        with temporary.open('r+b') as written:
            os.fsync(written.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
