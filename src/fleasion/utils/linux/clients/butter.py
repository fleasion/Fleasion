"""Rosemary runners and bottles managed by Butter, which other launchers can borrow."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from .rosemary import LauncherFolders, RosemaryPrefix, executable_file, launcher_folders

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

BUTTER_APP_ID: Final = 'io.github.microlift.butter'


@dataclass(frozen=True, slots=True)
class ButterBottle:
    name: str
    prefix: RosemaryPrefix


def _folders(home: Path, environ: Mapping[str, str]) -> tuple[LauncherFolders, LauncherFolders]:
    return launcher_folders(home, environ, BUTTER_APP_ID)


def _manifests(root: Path, filename: str) -> Iterator[tuple[Path, dict[str, object]]]:
    """Read every manifest in a folder, skipping the hidden ones Butter is still unpacking."""
    try:
        entries = sorted(entry for entry in root.iterdir() if not entry.name.startswith('.'))
    except OSError:
        return
    for entry in entries:
        try:
            data = tomllib.loads((entry / filename).read_text(encoding='utf-8'))
        except OSError, UnicodeError, ValueError:
            continue
        yield entry, cast('dict[str, object]', data)


def runner_executable(name: str, home: Path, environ: Mapping[str, str]) -> Path | None:
    """Return the Rosemary program of the runner with this display name."""
    for folders in _folders(home, environ):
        for folder, manifest in _manifests(folders.data / 'butter/runners', 'runner.toml'):
            relative = manifest.get('executable')
            if manifest.get('name') != name or not isinstance(relative, str):
                continue
            if (executable := executable_file(folder / relative)) is not None:
                return executable
    return None


def _prefix(folder: Path, manifest: dict[str, object]) -> Path:
    """Return the prefix a bottle names, or the one beside its manifest."""
    named = manifest.get('prefix')
    return Path(named) if isinstance(named, str) and named else folder / 'prefix'


def bottles(home: Path, environ: Mapping[str, str]) -> tuple[ButterBottle, ...]:
    """Return every bottle that runs its programs in a prefix."""
    return tuple(
        ButterBottle(
            name if isinstance(name := manifest.get('name'), str) and name else folder.name,
            RosemaryPrefix(_prefix(folder, manifest), manifest.get('prefix_home') == 'host'),
        )
        for folders in _folders(home, environ)
        for folder, manifest in _manifests(folders.data / 'butter/bottles', 'bottle.toml')
        if manifest.get('unprefixed') is not True
    )
