"""Find installed Roblox clients and their resource directories."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TYPE_CHECKING
lazy import winreg  # pyright: ignore[reportMissingModuleSource]

if TYPE_CHECKING:
    from fleasion.utils.linux.client_registry import LinuxClientInstallation


from fleasion.utils import (
    LOCAL_APPDATA,
    ROBLOX_PROCESS,
    ROBLOX_STUDIO_PROCESS,
    get_roblox_player_exe_path,
    get_roblox_studio_exe_path,
    log_buffer,
)
from fleasion.utils.roblox.install_dirs import (
    is_roblox_studio_resource_dir,
    load_saved_roblox_dirs,
    save_saved_roblox_dirs,
)
lazy from fleasion.utils.linux import desktop as platform_linux
lazy from fleasion.utils.macos import desktop as platform_macos

from . import host_os, processes


def is_macos_studio_bundle_path(exe_path: Path) -> bool:
    if not host_os.IS_MACOS:
        return False
    resolved = Path(exe_path)
    if resolved.name == 'RobloxStudio.app':
        return True
    return any(parent.name == 'RobloxStudio.app' for parent in resolved.parents)


def find_roblox_dirs(*, include_studio: bool = True) -> list[Path]:
    """Locate Roblox resource directories, optionally including Studio.

    Methods used (combined):
      1. Main Registry   — HKCU\\Software (two levels) for REG_SZ "PlayerPath"/"StudioPath"
      2. MS Store        — C:\\XboxGames\\Roblox up to two layers deep
      3. Active Player   — HKCU\\...\\roblox-player\\open\\command (Default)
      4. Program Files   — C:\\Program Files (x86)\\Roblox\\Versions up to two layers deep
      5. Regular Roblox  — %LocalAppData%\\Roblox\\Versions one layer deep
      6. Active Studio   — HKCU\\...\\roblox-studio\\open\\command (Default)
      7. Running Process — currently running RobloxPlayerBeta/RobloxStudioBeta path
    """
    if host_os.IS_MACOS or host_os.IS_LINUX:
        found: list[Path] = []
        seen: set[str] = set()

        def _add_posix(path: Path) -> bool:
            if '\x00' in str(path):
                return False
            if host_os.IS_MACOS and 'RobloxStudio.app' in path.parts:
                return False
            if is_roblox_studio_resource_dir(path):
                return False
            try:
                key = str(path.resolve()).lower()
            except OSError, ValueError:
                key = str(path).lower()
            if key in seen:
                return False
            seen.add(key)
            found.append(path)
            return True

        resource_dirs = (
            platform_macos.find_roblox_resource_dirs(include_studio=False)
            if host_os.IS_MACOS
            else platform_linux.find_roblox_resource_dirs(include_studio=True)
        )
        for roblox_dir in resource_dirs:
            _add_posix(roblox_dir)
        for cached_dir in load_saved_roblox_dirs():
            _add_posix(cached_dir)
        save_saved_roblox_dirs(found)
        return found

    found: list[Path] = []
    seen: set[str] = set()
    discovery_sources: dict[str, set[str]] = {}

    def _add(path: Path, source: str = 'unknown') -> bool:
        if '\x00' in str(path):
            return False
        if not include_studio and is_roblox_studio_resource_dir(path):
            return False
        key = str(path)
        discovery_sources.setdefault(key, set()).add(source)
        if key not in seen:
            found.append(path)
            seen.add(key)
            return True
        return False

    def _path_is_file(path: Path) -> bool:
        # Preserve the monkeypatchable os.path.isfile discovery seam.
        is_file = vars(os.path)['isfile']
        return is_file(str(path))

    def _scan_for_exe(root: Path, max_depth: int) -> list[Path]:
        """Return all subdirs up to max_depth layers under root that contain RobloxPlayerBeta.exe or RobloxStudioBeta.exe."""
        results: list[Path] = []

        def _has_roblox_exe(path: Path) -> bool:
            try:
                return _path_is_file(path / ROBLOX_PROCESS) or _path_is_file(
                    path / ROBLOX_STUDIO_PROCESS
                )
            except OSError, ValueError:
                return False

        try:
            root_is_dir = root.is_dir()
        except OSError, ValueError:
            return results
        if root_is_dir and _has_roblox_exe(root):
            results.append(root)

        def _directory_children(path: Path) -> list[Path]:
            try:
                with os.scandir(path) as entries:
                    return [Path(entry.path) for entry in entries if entry.is_dir()]
            except OSError, ValueError:
                return []

        def _recurse(path: Path, depth: int) -> None:
            for entry_path in _directory_children(path):
                if _has_roblox_exe(entry_path):
                    results.append(entry_path)
                if depth < max_depth:
                    _recurse(entry_path, depth + 1)

        if root_is_dir:
            _recurse(root, 1)
        return results

    def _registry_subkey_names(key: winreg.HKEYType) -> list[str]:
        names: list[str] = []
        index = 0
        while True:
            try:
                name = winreg.EnumKey(key, index)
            except OSError:
                return names
            index += 1
            if '\x00' not in name:
                names.append(name)

    def _scan_registry_key_and_children(parent: winreg.HKEYType | int, name: str) -> None:
        try:
            key_context = winreg.OpenKey(parent, name)
        except OSError, ValueError:
            return
        with key_context as key:
            _check_player_path_key(key)
            for child_name in _registry_subkey_names(key):
                try:
                    child_context = winreg.OpenKey(key, child_name)
                except OSError, ValueError:
                    continue
                with child_context as child_key:
                    _check_player_path_key(child_key)

    def _scan_main_registry_player_paths() -> None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software') as software_key:
                names = _registry_subkey_names(software_key)
                for name in names:
                    _scan_registry_key_and_children(software_key, name)
        except OSError, ValueError:
            return

    def _scan_protocol_install(protocol_key: str, source: str) -> int:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, protocol_key) as key:
                command, value_type = winreg.QueryValueEx(key, '')
        except OSError, ValueError:
            return 0
        if value_type != winreg.REG_SZ or not isinstance(command, str) or not command:
            return 0
        exe_path = processes.extract_exe_from_command(command)
        if exe_path is None:
            return 0
        directories = _scan_for_exe(exe_path.parent, 2)
        for directory in directories:
            _add(directory, source)
        return len(directories)

    # 1. Main Registry Search
    # Walk HKCU\Software and one layer of subkeys; collect any "PlayerPath" value.
    t = time.perf_counter()
    reg_found = 0

    def _check_player_path_key(key: winreg.HKEYType) -> None:
        nonlocal reg_found
        for value_name, process_name in (
            ('PlayerPath', ROBLOX_PROCESS),
            ('StudioPath', ROBLOX_STUDIO_PROCESS),
        ):
            try:
                val, rtype = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            if rtype != winreg.REG_SZ or not isinstance(val, str) or not val:
                continue
            val = val.replace('\x00', '').strip()
            if not val:
                continue
            p = Path(val)
            # Path may occasionally point at the exe itself rather than the dir
            if p.name.lower() == process_name.lower():
                p = p.parent
            source = f'Registry {value_name}'
            if _path_is_file(p / process_name):
                reg_found += 1
                _add(p, source)
            else:
                for d in _scan_for_exe(p, 1):
                    reg_found += 1
                    _add(d, source)

    _scan_main_registry_player_paths()
    log_buffer.log(
        'Certificate',
        f'  Registry PlayerPath: {int((time.perf_counter() - t) * 1000)} ms ({reg_found} found)',
    )

    # 2. MS Store Version
    # C:\XboxGames\Roblox, up to two layers deep.
    t = time.perf_counter()
    xbox_found = 0
    for d in _scan_for_exe(Path(r'C:\XboxGames\Roblox'), 2):
        xbox_found += 1
        _add(d, 'XboxGames\\Roblox')
    log_buffer.log(
        'Certificate',
        f'  XboxGames\\Roblox: {int((time.perf_counter() - t) * 1000)} ms ({xbox_found} found)',
    )

    # 3. Active Roblox
    # Read HKCU\...\roblox-player\shell\open\command (Default); parse the exe
    # path and search up to two layers under its parent directory.
    t = time.perf_counter()
    active_found = _scan_protocol_install(
        r'SOFTWARE\Classes\roblox-player\shell\open\command',
        'Active Roblox protocol',
    )
    log_buffer.log(
        'Certificate',
        f'  Active Roblox (registry): {int((time.perf_counter() - t) * 1000)} ms ({active_found} found)',
    )

    # 4. Program Files (x86) Roblox
    t = time.perf_counter()
    program_files_found = 0
    for d in _scan_for_exe(Path(r'C:\Program Files (x86)\Roblox\Versions'), 2):
        program_files_found += 1
        _add(d, 'Program Files Roblox\\Versions')
    log_buffer.log(
        'Certificate',
        f'  Program Files (x86) Roblox\\Versions: {int((time.perf_counter() - t) * 1000)} ms ({program_files_found} found)',
    )

    # 5. Regular Roblox
    # %LocalAppData%\Roblox\Versions — one layer down.
    t = time.perf_counter()
    roblox_found = 0
    for d in _scan_for_exe(LOCAL_APPDATA / 'Roblox' / 'Versions', 1):
        roblox_found += 1
        _add(d, 'AppData Roblox\\Versions')
    log_buffer.log(
        'Certificate',
        f'  AppData Roblox\\Versions: {int((time.perf_counter() - t) * 1000)} ms ({roblox_found} found)',
    )

    # 6. Active Studio
    # Read HKCU\...\roblox-studio\shell\open\command (Default); parse the exe
    # path and search up to two layers under its parent directory.
    t = time.perf_counter()
    studio_found = _scan_protocol_install(
        r'SOFTWARE\Classes\roblox-studio\shell\open\command',
        'Active Studio protocol',
    )
    log_buffer.log(
        'Certificate',
        f'  Active Studio (registry): {int((time.perf_counter() - t) * 1000)} ms ({studio_found} found)',
    )

    # 7. Running process install paths
    t = time.perf_counter()
    running_found = 0
    for running_exe in (get_roblox_player_exe_path(), get_roblox_studio_exe_path()):
        if running_exe is None:
            continue
        if _add(running_exe.parent, 'Running Roblox process'):
            running_found += 1
    log_buffer.log(
        'Certificate',
        f'  Running Roblox process path: {int((time.perf_counter() - t) * 1000)} ms ({running_found} found)',
    )

    for cached_dir in load_saved_roblox_dirs():
        _add(cached_dir, 'Saved Roblox directory')

    for candidate in found:
        sources = ', '.join(sorted(discovery_sources.get(str(candidate), {'unknown'})))
        log_buffer.log(
            'Certificate', f'  Candidate Roblox install: {candidate} (sources={sources})'
        )

    return found


def selected_linux_client_installation() -> LinuxClientInstallation | None:
    """Resolve the selected Linux client without importing Linux helpers elsewhere."""
    if not host_os.IS_LINUX:
        return None
    try:
        return platform_linux.get_selected_linux_client_installation()
    except OSError, RuntimeError, ValueError:
        return None
