"""Rosemary prefixes, Player bundles and what its launchers have in common.

A prefix is a folder whose ``root`` is the guest's ``/``. ``ROSEMARY_PREFIX``
names it, and Rosemary uses its own default when nothing does. Each launcher
chooses the prefix from its own settings, so the launchers are read separately
and described here with one ``RosemaryLauncher``.

Everything in this module only reads.
"""

from __future__ import annotations

import contextlib
import os
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final
lazy import pwd

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fleasion.utils.linux.client_keys import LinuxClientKey

PLAYER_BUNDLE_NAMES: Final = ('RobloxPlayer.app', 'Roblox.app')
"""What the Player's app bundle is called, newest naming first."""

PLAYER_COOKIE_FILENAME: Final = 'com.roblox.RobloxPlayer.cookies.tsv'
"""Rosemary's cookie store for the Player, named after its bundle identifier."""

_PREFIX_OFF: Final = frozenset({'off', '0'})


#
# Folders
#


def _xdg_folder(environ: Mapping[str, str], variable: str, fallback: Path) -> Path:
    """Follow an XDG variable, ignoring relative values like the spec says."""
    value = environ.get(variable, '')
    return Path(value) if value and Path(value).is_absolute() else fallback


def data_home(home: Path, environ: Mapping[str, str]) -> Path:
    return _xdg_folder(environ, 'XDG_DATA_HOME', home / '.local/share')


@dataclass(frozen=True, slots=True)
class LauncherFolders:
    """The data, config and cache folders one copy of a launcher runs with."""

    data: Path
    """The launcher's XDG data home, which holds its own folder."""

    config: Path
    """The launcher's XDG config home, which holds its own folder."""

    cache: Path
    """The launcher's XDG cache home, which holds its own folder."""

    flatpak: bool
    """Whether these are the folders of the launcher's Flatpak."""


def launcher_folders(
    home: Path, environ: Mapping[str, str], app_id: str
) -> tuple[LauncherFolders, LauncherFolders]:
    """Return a launcher's native folders, then those of its Flatpak."""
    sandbox = home / '.var/app' / app_id
    config = _xdg_folder(environ, 'XDG_CONFIG_HOME', home / '.config')
    cache = _xdg_folder(environ, 'XDG_CACHE_HOME', home / '.cache')
    return (
        LauncherFolders(data_home(home, environ), config, cache, flatpak=False),
        LauncherFolders(sandbox / 'data', sandbox / 'config', sandbox / 'cache', flatpak=True),
    )


#
# Player bundles
#


def player_bundle(value: str | Path) -> Path | None:
    """Return the verified Player bundle a path names, seen from either side of a prefix."""
    text = str(value)
    if text.startswith('/Volumes/Host/'):
        text = text.removeprefix('/Volumes/Host')
    path = Path(text).expanduser()
    if not path.is_absolute():
        return None

    for part in (path, *path.parents):
        if part.name not in PLAYER_BUNDLE_NAMES:
            continue
        executable = part / 'Contents' / 'MacOS' / 'RobloxPlayer'
        certificates = part / 'Contents' / 'Resources' / 'ssl' / 'cacert.pem'
        if path in {part, executable} and executable.is_file() and certificates.is_file():
            return part.resolve()
        return None
    return None


#
# Prefixes
#


@dataclass(frozen=True, slots=True)
class RosemaryPrefix:
    """A prefix, and whether its guest uses the host's home folder."""

    path: Path
    host_home: bool = False

    def guest_home(self, home: Path) -> Path:
        """Return the host folder that is the guest's home.

        Parameters
        ----------
        home
            The user's home folder on the host.
        """
        if self.host_home:
            return home
        users = self.path / 'root' / 'Users'

        # Rosemary names it after the account, which can differ from the home folder
        account = home.name
        with contextlib.suppress(KeyError):
            account = pwd.getpwuid(os.geteuid()).pw_name
        for name in (account, home.name):
            if (users / name).is_dir():
                return users / name

        # Nothing has run here yet, or the prefix came from another account
        try:
            others = [
                entry
                for entry in users.iterdir()
                if entry.is_dir() and entry.name != 'Shared' and not entry.name.startswith('.')
            ]
        except OSError:
            others = []
        return others[0] if len(others) == 1 else users / home.name

    def cookie_store(self, home: Path) -> Path:
        """Return where the Player running in this prefix keeps its cookies."""
        return self.guest_home(home) / 'Library' / 'Cookies' / PLAYER_COOKIE_FILENAME


def default_prefix_folder(data: Path) -> Path:
    """Return the prefix Rosemary uses when nothing names one."""
    return data / 'rosemary' / 'prefixes' / 'default'


def prefix_from_environment(home: Path, environ: Mapping[str, str]) -> RosemaryPrefix | None:
    """Return the prefix Rosemary itself would choose with these variables.

    None means the prefix is switched off or named in a way that depends on
    the working directory, so no folder can be trusted.
    """
    host_home = environ.get('ROSEMARY_PREFIX_HOME') == 'host'
    named = environ.get('ROSEMARY_PREFIX', '')
    if not named:
        return RosemaryPrefix(default_prefix_folder(data_home(home, environ)), host_home)
    if named in _PREFIX_OFF or not Path(named).is_absolute():
        return None
    return RosemaryPrefix(Path(named), host_home)


def process_prefix(process: Path, home: Path) -> RosemaryPrefix | None:
    """Return the prefix a running Player was really started with.

    Parameters
    ----------
    process
        The Player's folder in ``/proc``.
    home
        The user's home folder on the host.
    """
    try:
        raw = (process / 'environ').read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    wanted = {'ROSEMARY_PREFIX', 'ROSEMARY_PREFIX_HOME', 'XDG_DATA_HOME'}
    variables: dict[str, str] = {}
    for entry in raw.split(b'\0'):
        name, separator, value = entry.partition(b'=')
        key = os.fsdecode(name)
        if separator and key in wanted:
            variables[key] = os.fsdecode(value)
    return prefix_from_environment(home, variables)


#
# Launchers
#


@dataclass(frozen=True, slots=True)
class RosemaryLauncher:
    """One installed launcher and what it would start right now."""

    key: LinuxClientKey
    bundle_root: Path
    """Folder holding every Player build this launcher installs."""

    bundle: Path | None
    """The Player build it starts, or None before it has downloaded one."""

    executable: Path | None
    """The Rosemary program its settings choose."""

    has_desktop_entry: bool
    """Whether its Roblox link handler can start it."""

    flatpak_config: Path | None
    """Its settings file, only when it runs from a Flatpak."""

    def owns(self, bundle: Path) -> bool:
        """Tell whether a Player build was installed by this launcher."""
        return bundle.is_relative_to(self.bundle_root.resolve())


def executable_file(path: str | Path | None) -> Path | None:
    """Return the path when it names a program that can run."""
    if not path:
        return None
    candidate = Path(path).expanduser()
    return candidate if candidate.is_file() and os.access(candidate, os.X_OK) else None


def desktop_entry_command(
    home: Path, environ: Mapping[str, str], desktop_id: str
) -> tuple[str, ...] | None:
    """Return the command of an installed desktop entry whose program still exists."""
    folders = [data_home(home, environ), home / '.local/share']
    folders.extend(
        Path(root)
        for root in (environ.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share').split(':')
        if root
    )
    for folder in dict.fromkeys(folders):
        try:
            lines = (folder / 'applications' / desktop_id).read_text(encoding='utf-8').splitlines()
        except OSError, UnicodeError:
            continue
        line = next((line for line in lines if line.startswith('Exec=')), '')
        try:
            command = shlex.split(line.removeprefix('Exec='))
        except ValueError:
            continue

        # An AppImage that was moved or deleted leaves its entry behind
        if command and (not command[0].startswith('/') or Path(command[0]).is_file()):
            return tuple(command)
    return None
