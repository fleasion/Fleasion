"""Nutmeg's installation and the parts of ``config.json`` that decide its prefix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from fleasion.utils.linux.client_keys import LinuxClientKey

from . import butter
from .rosemary import (
    PLAYER_BUNDLE_NAMES,
    LauncherFolders,
    RosemaryLauncher,
    RosemaryPrefix,
    desktop_entry_command,
    executable_file,
    launcher_folders,
    player_bundle,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

NUTMEG_APP_ID: Final = 'io.github.frolleks.Nutmeg'
NUTMEG_DESKTOP_ID: Final = f'{NUTMEG_APP_ID}.desktop'

_CONFIG_FILE: Final = 'nutmeg/config.json'


#
# Settings
#


def _json_object(path: Path) -> dict[str, object] | None:
    """Read a JSON object, or None when the file exists but can't be understood."""
    try:
        data: object = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except OSError, UnicodeError, ValueError:
        return None
    return cast('dict[str, object]', data) if isinstance(data, dict) else None


def _folders(home: Path, environ: Mapping[str, str], bundle: Path | None) -> LauncherFolders:
    """Return the folders of the copy that owns a Player build, or the likeliest copy."""
    native, flatpak = launcher_folders(home, environ, NUTMEG_APP_ID)
    for folders in (native, flatpak):
        found = bundle or _bundle(folders)
        if found is not None and found.is_relative_to(_bundle_root(folders).resolve()):
            return folders
    if not (native.config / 'nutmeg').is_dir() and (flatpak.config / 'nutmeg').is_dir():
        return flatpak
    return native


#
# Prefix
#


def configured_prefix(
    home: Path, environ: Mapping[str, str], bundle: Path | None = None
) -> RosemaryPrefix | None:
    """Return the prefix Nutmeg starts the Player in, or None when its settings are damaged.

    Nutmeg removes any inherited ``ROSEMARY_PREFIX``, so only its settings count.
    """
    folders = _folders(home, environ, bundle)
    settings = _json_object(folders.config / _CONFIG_FILE)
    if settings is None:
        return None

    named = settings.get('prefix_path') or ''
    if not isinstance(named, str):
        return None
    path = Path(named).expanduser() if named else folders.data / 'nutmeg/prefix'
    if not path.is_absolute():
        return None

    # A Butter bottle keeps its own settings when Nutmeg borrows its prefix
    for bottle in butter.bottles(home, environ):
        if bottle.prefix.path == path:
            return bottle.prefix

    # Older versions kept this setting among the extra variables
    host_home = settings.get('prefix_home')
    if not host_home and isinstance(extra := settings.get('extra_env'), dict):
        host_home = cast('dict[str, object]', extra).get('ROSEMARY_PREFIX_HOME')
    if host_home not in {None, '', 'host', 'prefix'}:
        return None
    return RosemaryPrefix(path, host_home == 'host')


#
# Installation
#


def _bundle_root(folders: LauncherFolders) -> Path:
    return folders.data / 'nutmeg/versions'


def _bundle(folders: LauncherFolders) -> Path | None:
    """Return the build Nutmeg recorded as current, or any complete one."""
    root = _bundle_root(folders)
    names: list[str] = []
    record = _json_object(folders.data / 'nutmeg/installed.json') or {}
    guid, arch = record.get('guid'), record.get('arch')
    if isinstance(guid, str) and isinstance(arch, str) and '/' not in guid + arch:
        names.append(f'{guid}-{arch}')
    try:
        names.extend(sorted((entry.name for entry in root.iterdir()), reverse=True))
    except OSError:
        return None

    for name in names:
        for bundle_name in reversed(PLAYER_BUNDLE_NAMES):
            if (bundle := player_bundle(root / name / bundle_name)) is not None:
                return bundle
    return None


def discover(
    home: Path, environ: Mapping[str, str], which: Callable[[str], str | None]
) -> RosemaryLauncher | None:
    """Return Nutmeg, which can download the Player itself once it is installed."""
    folders = _folders(home, environ, None)
    settings = _json_object(folders.config / _CONFIG_FILE) or {}
    chosen = settings.get('rosemary_path')
    executable = (
        executable_file(chosen)
        if isinstance(chosen, str) and chosen
        else executable_file(which('rosemary'))
    )
    bundle = _bundle(folders)
    has_desktop_entry = desktop_entry_command(home, environ, NUTMEG_DESKTOP_ID) is not None
    if bundle is None and not has_desktop_entry:
        return None
    return RosemaryLauncher(
        key=LinuxClientKey.NUTMEG,
        bundle_root=_bundle_root(folders),
        bundle=bundle,
        executable=executable,
        has_desktop_entry=has_desktop_entry,
        flatpak_config=folders.config / _CONFIG_FILE if folders.flatpak else None,
    )
