"""Which copies of Roblox are installed on Windows and macOS, for showing them."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

lazy from fleasion.utils.macos import desktop as platform_macos
lazy from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
lazy from fleasion.utils.windows import desktop as platform_windows

from . import install_dirs

if TYPE_CHECKING:
    from pathlib import Path, PurePath

OFFICIAL_NAME: Final = 'Roblox'
"""What a copy is called when no launcher's folder says otherwise."""


@dataclass(frozen=True, slots=True)
class InstalledRoblox:
    """One copy of the Player, named after the launcher whose folder it is in."""

    name: str
    launcher: PurePath
    """The launcher's folder, shared by every build it keeps."""

    build: PurePath
    """The build's folder, or its app bundle on macOS."""

    @classmethod
    def at(cls, build: PurePath) -> InstalledRoblox:
        # Every folder above the build, by name
        folders = {parent.name.casefold(): parent for parent in reversed(build.parents)}
        if (store := folders.get('xboxgames')) is not None:
            return cls('Microsoft Store', store, build)
        # Launchers keep their builds in <launcher>/Versions/<version>
        if (versions := folders.get('versions')) is not None:
            return cls(versions.parent.name, versions.parent, build)
        return cls(OFFICIAL_NAME, build, build)


def find_installed_roblox() -> tuple[InstalledRoblox | None, tuple[InstalledRoblox, ...]]:
    """Return the copy Fleasion's own launches start, and one build of every other launcher."""
    known = [
        folder
        for folder in install_dirs.load_saved_roblox_dirs()
        if not install_dirs.is_roblox_studio_resource_dir(folder)
    ]
    chosen: Path | None
    if sys.platform == 'darwin':
        # Builds are remembered by <app>/Contents/Resources
        known = [folder.parent.parent for folder in known]
        # Launches through Rosemary only accept the official app
        apps = platform_macos.ROBLOX_APP_CANDIDATES
        if macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            apps = apps[:1]
        chosen = next(
            (app for app in apps if (app / 'Contents/MacOS/RobloxPlayer').is_file()), None
        )
    else:
        player = platform_windows.resolve_roblox_player_exe_for_launch(quiet=True)
        chosen = player.parent if player is not None else None

    started = InstalledRoblox.at(chosen) if chosen is not None else None
    others: dict[PurePath, InstalledRoblox] = {}
    for copy in map(InstalledRoblox.at, known):
        if started is None or copy.launcher != started.launcher:
            others.setdefault(copy.launcher, copy)
    return started, tuple(others.values())
