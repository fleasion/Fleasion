"""Read a PyInstaller executable's archive and report what it is missing."""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.scripts._logger import setup_script_logging
from fleasion.version import build_artifact_version, read_project_version

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

log = logging.getLogger(__name__)

DIST = Path('dist')


@dataclass(frozen=True, slots=True)
class Archive:
    """Entry names of a PyInstaller executable.

    Attributes
    ----------
    files : frozenset[str]
        Binaries and data in the outer archive, with ``/`` separators.
    modules : frozenset[str]
        Python modules in every embedded PYZ archive.
    """

    files: frozenset[str]
    modules: frozenset[str]


def read_archive(executable: Path) -> Archive:
    """Read the entry names of a PyInstaller executable without extracting it."""
    # PyInstaller is a dev-only dependency without type information
    readers = importlib.import_module('PyInstaller.archive.readers')  # ruff: ignore[banned-api] - Untyped dev tool
    reader = readers.CArchiveReader(str(executable))
    toc: dict[str, tuple[int, int, int, int, str]] = reader.toc
    modules: set[str] = set()
    for name, (*_, typecode) in toc.items():
        # A PYZ entry holds the pure-Python modules
        if typecode == 'z':
            embedded_toc: dict[str, object] = reader.open_embedded_archive(name).toc
            modules.update(embedded_toc)
    return Archive(
        files=frozenset(name.replace('\\', '/') for name in toc),
        modules=frozenset(modules),
    )


def current_package(dist: Path, suffix: str) -> Path | None:
    """Return this version's package in ``dist``, which can also hold older ones."""
    version = build_artifact_version(read_project_version())
    path = dist / f'Fleasion-v{version}-{suffix}'
    return path if path.is_file() else None


def missing_modules(archive: Archive, modules: Iterable[str]) -> list[str]:
    """Return the modules from ``modules`` that the archive does not contain."""
    return [module for module in modules if module not in archive.modules]


def run(verify: Callable[[Path], list[str]], label: str) -> None:
    """Run a payload check on ``dist/`` and exit non-zero if it finds problems."""
    setup_script_logging()
    errors = verify(DIST)
    for error in errors:
        log.error(error)
    if errors:
        raise SystemExit(1)
    log.info('%s runtime payload OK', label)
