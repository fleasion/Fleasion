"""Installed Roblox Player builds: Fleasion's own, plus those Roblox and bootstrappers keep.

Fleasion pins only builds in its own versions folder. Roblox's launcher and the
bootstrappers delete the builds they no longer serve, so a pin to one of their
folders would break on their next update.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import LOCAL_APPDATA, ROBLOX_VERSIONS_DIR
from fleasion.utils.roblox.install_dirs import load_saved_roblox_dirs, save_saved_roblox_dirs
lazy from fleasion.utils.windows.file_version import read_file_version

from .deployment import normalise_version_hash
from .installer import WINDOWS_PLAYER_EXE, read_metadata

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence


VERSION_MANAGEMENT_SUPPORTED: Final = sys.platform == 'win32'
"""Whether this platform can download and pin Player builds.

The setup CDN publishes package manifests for Windows builds only. macOS
builds are single signed app bundles, and Linux runs Roblox through Sober,
which updates itself.
"""


class VersionSource(StrEnum):
    """Who installed a build."""

    FLEASION = 'fleasion'
    ROBLOX = 'roblox'
    BLOXSTRAP = 'bloxstrap'
    FISHSTRAP = 'fishstrap'
    OTHER = 'other'
    """Another launcher's build that Fleasion found while looking for Roblox."""


class PinSettings(Protocol):
    """The configuration a pin is read from; `ConfigManager` provides it."""

    @property
    def roblox_version_pin_enabled(self) -> bool: ...

    @property
    def roblox_version_pinned(self) -> str: ...


@dataclass(frozen=True, slots=True)
class InstalledVersion:
    """A Player build on disk."""

    version_hash: str
    """Its ``version-<hash>`` folder name."""

    path: Path
    """Its folder, which holds the Player executable."""

    source: VersionSource
    """Who installed it."""

    version: str = ''
    """Its dotted file version, or empty when it is unknown."""

    downloaded_at: datetime | None = None
    """When it was downloaded, or None when that is unknown."""

    @property
    def managed(self) -> bool:
        """Whether Fleasion installed it, and so may pin or remove it."""
        return self.source is VersionSource.FLEASION

    @property
    def player_exe(self) -> Path:
        """The Player executable inside it."""
        return self.path / WINDOWS_PLAYER_EXE


def default_version_roots() -> dict[VersionSource, tuple[Path, ...]]:
    """The folders where Roblox and the common bootstrappers keep their builds."""
    if not VERSION_MANAGEMENT_SUPPORTED:
        return {}
    program_files = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)'))
    return {
        VersionSource.ROBLOX: (
            LOCAL_APPDATA / 'Roblox' / 'Versions',
            program_files / 'Roblox' / 'Versions',
        ),
        VersionSource.BLOXSTRAP: (LOCAL_APPDATA / 'Bloxstrap' / 'Versions',),
        VersionSource.FISHSTRAP: (LOCAL_APPDATA / 'Fishstrap' / 'Versions',),
        # Other bootstrappers let users move their builds; Fleasion's saved
        # Roblox folders find those wherever they are
        VersionSource.OTHER: tuple(sorted({path.parent for path in load_saved_roblox_dirs()})),
    }


def _player_version(exe: Path) -> str:
    """Return the version in a Player executable, dotted, or an empty string."""
    if not VERSION_MANAGEMENT_SUPPORTED:
        return ''
    # Roblox writes it as "0, 751, 0, 7511591"
    return read_file_version(exe).replace(', ', '.')


def _downloaded_at(exe: Path, recorded: str | None) -> datetime | None:
    """When a build was downloaded: as Fleasion recorded it, else when its Player was created."""
    if recorded:
        try:
            return datetime.fromisoformat(recorded)
        except ValueError as exc:
            log_buffer.log('Versions', f'Ignoring the install date of {exe.parent}: {exc}')
    if sys.platform != 'win32':
        return None
    try:
        return datetime.fromtimestamp(exe.stat().st_birthtime, UTC)
    except OSError as exc:
        log_buffer.log('Versions', f'Could not read when {exe} was created: {exc}')
        return None


def _scan_root(
    root: Path, source: VersionSource, read_version: Callable[[Path], str]
) -> list[InstalledVersion]:
    found: list[InstalledVersion] = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return found
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        version_hash = normalise_version_hash(entry.name)
        path = Path(entry.path)
        if version_hash is None or not (path / WINDOWS_PLAYER_EXE).is_file():
            continue
        metadata = read_metadata(path)
        exe = path / WINDOWS_PLAYER_EXE
        version = metadata.get('version') or read_version(exe)
        downloaded_at = _downloaded_at(exe, metadata.get('installed_at'))
        found.append(InstalledVersion(version_hash, path, source, version, downloaded_at))
    return found


def list_installed_versions(
    *,
    managed_root: Path = ROBLOX_VERSIONS_DIR,
    other_roots: Mapping[VersionSource, Sequence[Path]] | None = None,
    read_version: Callable[[Path], str] = _player_version,
) -> list[InstalledVersion]:
    """Every Player build found, Fleasion's own first, each folder once."""
    roots: list[tuple[VersionSource, Path]] = [(VersionSource.FLEASION, managed_root)]
    others = default_version_roots() if other_roots is None else other_roots
    roots.extend((source, root) for source, paths in others.items() for root in paths)

    found: list[InstalledVersion] = []
    seen: set[str] = set()
    for source, root in roots:
        for version in sorted(
            _scan_root(root, source, read_version), key=lambda item: item.version_hash
        ):
            key = os.path.normcase(str(version.path))
            if key in seen:
                continue
            seen.add(key)
            found.append(version)
    return found


def find_installed(
    versions: Iterable[InstalledVersion], version_hash: str, *, managed_only: bool = False
) -> InstalledVersion | None:
    """The first installed copy of a build, optionally only Fleasion's own."""
    canonical = normalise_version_hash(version_hash)
    if canonical is None:
        return None
    for version in versions:
        if version.version_hash == canonical and (version.managed or not managed_only):
            return version
    return None


def managed_player_exe(version_hash: str, *, root: Path = ROBLOX_VERSIONS_DIR) -> Path | None:
    """The Player executable of a build Fleasion installed, if it is complete."""
    canonical = normalise_version_hash(version_hash)
    if canonical is None:
        return None
    directory = root / canonical
    exe = directory / WINDOWS_PLAYER_EXE
    if exe.is_file() and (directory / 'AppSettings.xml').is_file():
        return exe
    return None


def pinned_player_exe(
    settings: PinSettings | None, *, root: Path = ROBLOX_VERSIONS_DIR
) -> Path | None:
    """The Player Fleasion launches in place of the launcher's, or None when nothing is pinned.

    A pin to a build that is missing logs why and launches nothing in its
    place, so Roblox still starts with the launcher's own build.
    """
    if not VERSION_MANAGEMENT_SUPPORTED or settings is None:
        return None
    try:
        enabled = settings.roblox_version_pin_enabled
        pinned = settings.roblox_version_pinned
    except AttributeError:
        return None
    if not enabled or not pinned:
        return None
    exe = managed_player_exe(pinned, root=root)
    if exe is None:
        log_buffer.log(
            'Versions',
            f'Pinned Roblox {pinned} is not installed; using the launcher’s version',
        )
    return exe


def register_for_modifications(version_dir: Path) -> None:
    """Make Modifications and FastFlags apply to a build Fleasion installed."""
    save_saved_roblox_dirs([*load_saved_roblox_dirs(), version_dir])


def unregister_for_modifications(version_dir: Path) -> None:
    """Stop applying Modifications to a build, before it is removed."""
    key = os.path.normcase(str(version_dir))
    save_saved_roblox_dirs(
        path for path in load_saved_roblox_dirs() if os.path.normcase(str(path)) != key
    )


def remove_managed_version(version_hash: str, *, root: Path = ROBLOX_VERSIONS_DIR) -> Path:
    """Delete a build Fleasion installed and return the folder it occupied.

    Raises
    ------
    ValueError
        The hash is malformed, or names no build Fleasion installed.
    OSError
        The folder could not be deleted, as while Roblox runs from it.
    """
    canonical = normalise_version_hash(version_hash)
    if canonical is None:
        msg = f'Invalid version hash: {version_hash!r}'
        raise ValueError(msg)
    directory = root / canonical
    if not directory.is_dir():
        msg = f'{canonical} is not installed'
        raise ValueError(msg)
    doomed = root / f'.{canonical}.removed'
    shutil.rmtree(doomed, ignore_errors=True)
    # While Roblox runs from the folder this fails outright, where deleting it
    # file by file would stop halfway and leave a broken build that looks installed
    directory.rename(doomed)
    unregister_for_modifications(directory)
    shutil.rmtree(doomed, ignore_errors=True)
    log_buffer.log('Versions', f'Removed Roblox {canonical} from {directory}')
    return directory
