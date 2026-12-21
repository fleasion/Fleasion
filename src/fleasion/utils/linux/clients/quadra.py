"""Quadra's installation and the parts of ``config.toml`` that decide its prefix.

``prefix`` holds a name rather than a path. ``Quadra`` and ``Rosemary default``
are built in, and any other name is a folder the user created in Quadra. The
default one is left to Rosemary, so ``ROSEMARY_PREFIX`` still applies to it.
"""

from __future__ import annotations

import re
import tomllib
from typing import TYPE_CHECKING, Final, cast

from fleasion.utils.linux.client_keys import LinuxClientKey

from . import butter
from .rosemary import (
    PLAYER_BUNDLE_NAMES,
    LauncherFolders,
    RosemaryLauncher,
    RosemaryPrefix,
    default_prefix_folder,
    desktop_entry_command,
    executable_file,
    launcher_folders,
    player_bundle,
    prefix_from_environment,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

QUADRA_APP_ID: Final = 'org.quadrahq.Quadra'
QUADRA_LINKS_DESKTOP_ID: Final = f'{QUADRA_APP_ID}.RobloxLinks.desktop'

_OWN_RUNNER: Final = 'Quadra'
_SYSTEM_RUNNER: Final = 'System'
_OWN_PREFIX: Final = 'Quadra'
_ROSEMARY_PREFIX: Final = 'Rosemary default'
_CONFIG_FILE: Final = 'quadra/config.toml'


#
# Settings
#


def _settings(folders: LauncherFolders) -> dict[str, object]:
    """Read Quadra's settings, which it replaces with its defaults when unreadable."""
    try:
        data = tomllib.loads((folders.config / _CONFIG_FILE).read_text(encoding='utf-8'))
    except OSError, UnicodeError, ValueError:
        return {}
    return cast('dict[str, object]', data)


def _text(settings: dict[str, object], name: str, default: str) -> str:
    value = settings.get(name)
    return value if isinstance(value, str) and value else default


def _user_variables(settings: dict[str, object]) -> dict[str, str]:
    """Return the variables the user switched on in Quadra, where later ones win."""
    entries = settings.get('environment_variables')
    variables: dict[str, str] = {}
    for entry in cast('list[object]', entries) if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        fields = cast('dict[str, object]', entry)
        name, value = fields.get('name'), fields.get('value')
        if isinstance(name, str) and isinstance(value, str) and fields.get('enabled') is True:
            variables[name] = value
    return variables


def _folders(home: Path, environ: Mapping[str, str], bundle: Path | None) -> LauncherFolders:
    """Return the folders of the copy that owns a Player build, or the likeliest copy."""
    native, flatpak = launcher_folders(home, environ, QUADRA_APP_ID)
    for folders in (native, flatpak):
        found = bundle or _bundle(folders)
        if found is not None and found.is_relative_to(_bundle_root(folders).resolve()):
            return folders
    return native


#
# Prefix
#


def _named_prefix(folders: LauncherFolders, name: str) -> Path | None:
    """Return the folder of a prefix the user created, refusing names Quadra refuses."""
    if name.startswith('.') or '/' in name or not name.isprintable():
        return None
    folder = folders.data / 'quadra/prefixes' / name
    return folder if folder.is_dir() else None


def configured_prefix(
    home: Path, environ: Mapping[str, str], bundle: Path | None = None
) -> RosemaryPrefix | None:
    """Return the prefix Quadra starts the Player in.

    Parameters
    ----------
    home
        The user's home folder.
    environ
        The variables Quadra is assumed to inherit.
    bundle
        The Player build in use, which tells the native copy from the Flatpak.
    """
    folders = _folders(home, environ, bundle)
    settings = _settings(folders)
    name = _text(settings, 'prefix', _OWN_PREFIX)

    variables = dict(environ)
    if name == _ROSEMARY_PREFIX:
        variables['XDG_DATA_HOME'] = str(folders.data)
    else:
        # Quadra goes back to its own prefix when the chosen one was deleted
        named = None if name == _OWN_PREFIX else _named_prefix(folders, name)
        variables['ROSEMARY_PREFIX'] = str(named or folders.data / 'quadra/prefix')
    variables.update(_user_variables(settings))
    return prefix_from_environment(home, variables)


def prefixes(home: Path, environ: Mapping[str, str]) -> tuple[tuple[str, RosemaryPrefix], ...]:
    """Return every prefix Quadra offers by name, whether or not it is selected."""
    found: list[tuple[str, RosemaryPrefix]] = []
    for folders in launcher_folders(home, environ, QUADRA_APP_ID):
        found += [
            (_OWN_PREFIX, RosemaryPrefix(folders.data / 'quadra/prefix')),
            (_ROSEMARY_PREFIX, RosemaryPrefix(default_prefix_folder(folders.data))),
        ]
        try:
            names = sorted(entry.name for entry in (folders.data / 'quadra/prefixes').iterdir())
        except OSError:
            continue
        found.extend(
            (name, RosemaryPrefix(folder))
            for name in names
            if (folder := _named_prefix(folders, name)) is not None
        )
    return tuple(found)


#
# Installation
#


def _bundle_root(folders: LauncherFolders) -> Path:
    return folders.data / 'quadra/roblox'


def _bundle(folders: LauncherFolders) -> Path | None:
    for name in PLAYER_BUNDLE_NAMES:
        if (bundle := player_bundle(_bundle_root(folders) / name)) is not None:
            return bundle
    return None


def _version_key(folder: Path) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r'\d+', folder.name))


def _own_executable(folders: LauncherFolders, version: str | None) -> Path | None:
    """Return the Rosemary build Quadra downloaded, the newest one unless pinned."""
    root = folders.data / 'quadra/rosemary'
    if version is not None:
        return executable_file(root / version / 'Rosemary/bin/rosemary')
    try:
        builds = sorted(root.iterdir(), key=_version_key, reverse=True)
    except OSError:
        return None
    return next(
        (found for build in builds if (found := executable_file(build / 'Rosemary/bin/rosemary'))),
        None,
    )


def _executable(
    folders: LauncherFolders,
    home: Path,
    environ: Mapping[str, str],
    which: Callable[[str], str | None],
) -> Path | None:
    """Return the Rosemary program of the selected runner, which is stored by display name."""
    settings = _settings(folders)
    runner = _text(settings, 'runner', _OWN_RUNNER)
    if runner == _OWN_RUNNER:
        return _own_executable(folders, None)
    if runner == _SYSTEM_RUNNER:
        return executable_file(which('rosemary'))
    if runner.startswith('Custom ('):
        return executable_file(_text(settings, 'custom_runner_path', ''))
    if runner.startswith('Butter: '):
        return butter.runner_executable(runner.removeprefix('Butter: '), home, environ)
    if runner.startswith(f'{_OWN_RUNNER} ') and '/' not in runner:
        return _own_executable(folders, runner.removeprefix(f'{_OWN_RUNNER} '))
    return None


def discover(
    home: Path, environ: Mapping[str, str], which: Callable[[str], str | None]
) -> RosemaryLauncher | None:
    """Return Quadra once it has downloaded a Player build."""
    folders = _folders(home, environ, None)
    bundle = _bundle(folders)
    if bundle is None:
        return None
    command = desktop_entry_command(home, environ, QUADRA_LINKS_DESKTOP_ID)
    return RosemaryLauncher(
        key=LinuxClientKey.QUADRA,
        bundle_root=_bundle_root(folders),
        bundle=bundle,
        executable=_executable(folders, home, environ, which),
        has_desktop_entry=command is not None and '--roblox' in command,
        flatpak_config=folders.config / _CONFIG_FILE if folders.flatpak else None,
    )
