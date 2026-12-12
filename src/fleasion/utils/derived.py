"""Files derived from source files, such as a converted texture or mesh, cached until a source changes."""

from __future__ import annotations

from hashlib import md5
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def derived_path(
    directory: Path,
    *sources: Path | None,
    tag: str = '',
    suffix: str,
    stem: str | None = None,
) -> Path:
    """Name the file derived from ``sources``, keyed on their locations, sizes and modification times.

    The key never needs the sources' contents, so they are not read here;
    libfleasion reads them only when the derived file must be made. An edited
    source gets a new name, and so does a change of ``tag``.

    Parameters
    ----------
    directory
        Where derived files of this kind are kept.
    *sources
        The files the derived one is made from, in a fixed order. ``None``
        stands for an optional input that is absent, and keys differently
        from any file in its place.
    tag
        Whatever else the derived file depends on, such as a mipmap mode or
        the version of the converter that writes it.
    suffix
        The derived file's extension, with its dot.
    stem
        The start of the derived file's name. Defaults to the first source's
        stem.

    Returns
    -------
    Path
        The derived file's path. It may not exist yet.

    Raises
    ------
    OSError
        If a source does not exist or can't be inspected.
    """
    parts = [tag]
    for source in sources:
        if source is None:
            parts.append('')
            continue
        resolved = source.resolve()
        info = resolved.stat()
        parts.append(f'{resolved}\0{info.st_size}\0{info.st_mtime_ns}')
        if stem is None:
            stem = resolved.stem

    digest = md5('\1'.join(parts).encode(), usedforsecurity=False).hexdigest()[:16]
    return directory / f'{stem or "derived"}_{digest}{suffix}'
