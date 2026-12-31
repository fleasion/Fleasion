"""Linux desktop utilities for registered Roblox clients."""

from __future__ import annotations

import json
import os
import re
import threading

lazy from .clients import stud_relaunch
lazy from .launch import rosemary_interceptor as rosemary_launch_interceptor

try:
    import pwd
except ModuleNotFoundError:  # pragma: no cover - exercised by Windows collection
    pwd = None
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypedDict, Unpack, overload
from urllib.parse import urlsplit

from fleasion.localization import tr
from fleasion.metadata import APP_METADATA

from .client_registry import (
    CORDIAL_CLIENT,
    LINUX_CLIENTS_BY_KEY,
    MOCKTAIL_CLIENT,
    NIGHTCAP_CLIENT,
    NIGHTCAP_MAC_CLIENT,
    SOBER_CLIENT,
    LinuxClientDescriptor,
    LinuxClientInstallation,
    RosemarySession,
    cordial_macos_players,
    detect_installed_clients,
    get_linux_client,
    read_rosemary_session,
    rosemary_guest_home,
    rosemary_player_sessions,
    rosemary_prefix_configuration,
    running_community_launchers,
    running_installed_cordial_players,
    running_mocktail_players,
    running_nightcap_mac_players,
    running_rosemary_players,
    running_rosemary_studios,
    running_sober_players,
    select_linux_client,
    sober_flatpak_session_identity,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


import contextlib

from fleasion.utils.cache_deletion import CacheDeletion
from fleasion.utils.formats.json_types import as_json_object
from fleasion.utils.linux.client_keys import (
    ROSEMARY_CLIENT_KEYS,
    SOBER_SESSION_IDENTITY,
    LinuxClientKey,
    LinuxClientRuntime,
    RosemaryProxyStatus,
)
from fleasion.utils.linux.desktop_entry import entry_string, exec_argument
from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import (
    APP_CACHE_DIR,
    CONFIG_DIR,
    CONFIG_FILE,
    FFLAG_CATALOG_CACHE_FILENAME,
    USER_HOME,
    get_icon_path,
)

from .clients import (
    launch_wrapper,
    nutmeg_proxy_override,
    quadra_proxy_override,
    sober_bootstrap_keys,
)
from .clients.nutmeg import NUTMEG_APP_ID
from .clients.quadra import QUADRA_APP_ID
from .clients.rosemary import RosemaryPrefix
from .flatpak_cli import is_flatpak_command
from .proc_table import process_has_ancestor, process_pids_by_name


class DetachedPopenKwargs(TypedDict):
    stdin: int
    stdout: int
    stderr: int
    start_new_session: bool


class StandardUserPopenKwargs(DetachedPopenKwargs, total=False):
    env: dict[str, str]
    cwd: Path
    user: int
    group: int


class RunSubprocessKwargs(TypedDict, total=False):
    capture_output: bool
    text: bool
    timeout: float | None
    env: dict[str, str] | None
    encoding: str | None
    errors: str | None
    user: int | None
    group: int | None


class DesktopInstallResult(TypedDict):
    desktop_entry: str
    launcher: str
    installed_app: str | None
    installed_icon: str | None
    removed_deprecated_entries: list[str]
    sober_uri_handler_restored: bool
    roblox_uri_handler_restored: bool


@overload
def _run_subprocess(
    args: list[str],
    *,
    capture_output: bool = False,
    text: Literal[True],
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    encoding: str | None = None,
    errors: str | None = None,
    user: int | None = None,
    group: int | None = None,
) -> subprocess.CompletedProcess[str]: ...


@overload
def _run_subprocess(
    args: list[str],
    *,
    capture_output: bool = False,
    text: Literal[False] = False,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    encoding: None = None,
    errors: None = None,
    user: int | None = None,
    group: int | None = None,
) -> subprocess.CompletedProcess[bytes]: ...


@overload
def _run_subprocess(
    args: list[str],
    *,
    capture_output: bool = False,
    text: bool,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    encoding: str | None = None,
    errors: str | None = None,
    user: int | None = None,
    group: int | None = None,
) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]: ...


def _run_subprocess(
    args: list[str], **kwargs: Unpack[RunSubprocessKwargs]
) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
    if is_flatpak_command(args):
        # A terminal lets flatpak register a polkit agent, flooding polkitd
        return subprocess.run(
            args,
            check=False,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            **kwargs,
        )

    return subprocess.run(
        args,
        check=False,
        **kwargs,
    )


SOBER_APP_ID = SOBER_CLIENT.app_id
SOBER_FLATPAK_ROOT = USER_HOME / '.var' / 'app' / SOBER_APP_ID
SOBER_DATA_DIR = SOBER_FLATPAK_ROOT / 'data' / 'sober'
SOBER_CONFIG_FILE = SOBER_FLATPAK_ROOT / 'config' / 'sober' / 'config.json'
SOBER_ASSET_OVERLAY_DIR = SOBER_DATA_DIR / 'asset_overlay'
SOBER_LEGACY_EXE_DIR = SOBER_DATA_DIR / 'exe'
SOBER_CGROUP_MARKER = SOBER_CLIENT.cgroup_marker
LINUX_PROXY_OVERRIDE_STATE = CONFIG_DIR / 'linux_proxy_override.json'
LAST_AUTO_LINUX_CLIENT_STATE = CONFIG_DIR / 'last_auto_linux_client'
NUTMEG_PROXY_OVERRIDE_STATE = CONFIG_DIR / 'nutmeg_proxy_override.json'
QUADRA_PROXY_OVERRIDE_STATE = CONFIG_DIR / 'quadra_proxy_override.json'
QUADRA_CONFIG_PATH = CONFIG_DIR.parent / 'quadra/config.toml'
SOBER_NATIVE_KEYLOG_OVERRIDE_STATE = CONFIG_DIR / 'sober_native_keylog_override.json'
NUTMEG_CONFIG_PATH = CONFIG_DIR.parent / 'nutmeg/config.json'
# Sober fetches its update/feature manifest before the Roblox engine starts.
# That bootstrap client uses certificate pinning and does not trust Fleasion's
# generated CA, so these connections must remain tunneled when the Proxy tab's
# intercept-all switch is enabled. Roblox traffic is still intercepted normally.
SOBER_ENV_PROXY_PASSTHROUGH_HOSTS = SOBER_CLIENT.proxy_passthrough_hosts
PROC_ROOT = Path('/proc')
_ROBLOX_URI_SCHEMES = ('x-scheme-handler/roblox', 'x-scheme-handler/roblox-player')
_linux_client_preference: str | None = None
_last_auto_linux_client_key: str | None = None
_active_linux_proxy_client_key: str | None = None
_active_rosemary_proxy_url: str | None = None
_active_native_proxy_url: str | None = None
_rosemary_app_path: str | None = None
_rosemary_binary_path: str | None = None
_rosemary_prefix_path: str | None = None
_FLEASION_ROBLOX_URI_HANDLER_IDS = frozenset(
    {
        'fleasion.desktop',
        'fleasion-non-admin.desktop',
        'fleasion-read-only.desktop',
        'fleasion-proxy.desktop',
    }
)
DESKTOP_OPENERS = (
    ('xdg-open', ()),
    ('gio', ('open',)),
    ('kde-open5', ()),
    ('kde-open', ()),
    ('gnome-open', ()),
)
_DESKTOP_OPENER_STARTUP_TIMEOUT_SEC = 0.35

LINUX_APPLICATIONS_DIR = USER_HOME / '.local' / 'share' / 'applications'
LINUX_INSTALL_DIR = USER_HOME / '.local' / 'share' / APP_METADATA.name
LINUX_BIN_DIR = USER_HOME / '.local' / 'bin'
LINUX_DESKTOP_ENTRY_PATH = LINUX_APPLICATIONS_DIR / 'fleasion.desktop'
LINUX_LAUNCHER_PATH = LINUX_BIN_DIR / 'fleasion-launch'
LINUX_INSTALLED_APP_PATH = LINUX_INSTALL_DIR / APP_METADATA.name
LINUX_INSTALLED_ICON_PATH = LINUX_INSTALL_DIR / 'fleasionlogoHR.ico'
LINUX_DEPRECATED_DESKTOP_ENTRY_PATHS = (
    LINUX_APPLICATIONS_DIR / 'fleasion-non-admin.desktop',
    LINUX_APPLICATIONS_DIR / 'fleasion-read-only.desktop',
    LINUX_APPLICATIONS_DIR / 'fleasion-proxy.desktop',
)
OS_RELEASE_PATH = Path('/etc/os-release')
ARCH_LINUX_IDS = frozenset(
    {
        'arch',
        'cachyos',
        'endeavouros',
        'garuda',
        'manjaro',
        'steamos',
    }
)
ARCH_LINUX_GUI_PACKAGES = ('qt6-base',)


def _os_release_ids(path: Path = OS_RELEASE_PATH) -> set[str]:
    """Return normalized distro IDs from os-release."""
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return set()

    values: dict[str, str] = {}
    for line in lines:
        key, separator, value = line.partition('=')
        if not separator or key not in {'ID', 'ID_LIKE'}:
            continue
        values[key] = value.strip().strip('"').strip("'")

    return {
        distro_id.casefold()
        for value in values.values()
        for distro_id in value.split()
        if distro_id
    }


def missing_linux_gui_packages(
    *,
    os_release_path: Path = OS_RELEASE_PATH,
) -> list[str]:
    """Return missing native GUI packages on supported package-managed distros."""
    if not (_os_release_ids(os_release_path) & ARCH_LINUX_IDS):
        return []
    pacman = shutil.which('pacman')
    if pacman is None:
        return []

    missing: list[str] = []
    for package in ARCH_LINUX_GUI_PACKAGES:
        try:
            result = _run_subprocess(
                [pacman, '-Q', package],
                capture_output=True,
                text=True,
                timeout=5,
                # PyInstaller adds its Ubuntu-built shared libraries to
                # LD_LIBRARY_PATH.  pacman must instead load the Arch host
                # libraries, or an ABI/load failure looks like a missing
                # package to this check.
                env=_host_subprocess_env(),
            )
        except OSError, subprocess.SubprocessError:
            # A failed package query should not block an otherwise working
            # desktop when its package manager cannot be inspected.
            continue
        if result.returncode != 0:
            diagnostics = (result.stderr or result.stdout).strip()
            detail = f' Details: {diagnostics}' if diagnostics else ''
            log_buffer.log(
                'Linux GUI',
                f'Arch package query reports {package} as unavailable '
                f'(pacman exit {result.returncode}).{detail}',
            )
            missing.append(package)
    return missing


def run_cmd(args: list[str]) -> str:
    """Run a command and return stdout."""
    return _run_subprocess(
        args,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    ).stdout


def _normalized_linux_client_preference(value: object) -> str:
    normalized = str(value or 'auto').strip().casefold()
    return normalized if normalized == 'auto' or normalized in LINUX_CLIENTS_BY_KEY else 'auto'


def _set_linux_client_preference_state(value: str | None) -> None:
    globals()['_linux_client_preference'] = value


def set_linux_client_preference(value: str | None) -> None:
    """Set the in-process Linux client preference from ``AppConfig``."""
    _set_linux_client_preference_state(_normalized_linux_client_preference(value))


def _configured_linux_client_preference() -> str:
    if _linux_client_preference is not None:
        return _linux_client_preference
    try:
        payload: object = json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
        payload_map = as_json_object(payload)
        value = str(payload_map.get('linux_client', 'auto') if payload_map is not None else 'auto')
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        value = 'auto'
    return _normalized_linux_client_preference(value)


def set_rosemary_paths(
    app_path: str | None, binary_path: str | None, prefix_path: str | None = None
) -> None:
    """Apply configured paths without modifying installed clients."""
    globals()['_rosemary_app_path'] = app_path or None
    globals()['_rosemary_binary_path'] = binary_path or None
    globals()['_rosemary_prefix_path'] = prefix_path or None


def running_rosemary_proxy_status(proxy_url: str) -> RosemaryProxyStatus:
    """Inspect inherited proxy variables without reading or logging credentials."""
    sessions = running_rosemary_players(proc_root=PROC_ROOT)
    if not sessions:
        return RosemaryProxyStatus.NOT_RUNNING
    installation = get_selected_linux_client_installation()
    if (
        installation is not None
        and installation.client.runtime is LinuxClientRuntime.ROSEMARY
        and installation.app_bundle is not None
    ):
        sessions = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
    readable = False
    for session in sessions:
        try:
            entries = (PROC_ROOT / str(session.pid) / 'environ').read_bytes().split(b'\0')
        except OSError:
            continue
        readable = True
        variables = {
            name.decode('ascii', errors='ignore').lower(): value
            for entry in entries
            if b'=' in entry
            for name, value in (entry.split(b'=', 1),)
            if name.lower() in {b'https_proxy', b'http_proxy', b'all_proxy'}
        }
        if variables.get('https_proxy') == proxy_url.encode('ascii'):
            return RosemaryProxyStatus.CONFIGURED
        # Stud forwards guest assignments without proxying its updater
        guest_env = next(
            (
                entry.split(b'=', 1)[1]
                for entry in entries
                if entry.startswith(b'ROSEMARY_ENVIRON=')
            ),
            b'',
        )
        if any(
            line
            in {
                b'HTTPS_PROXY=' + proxy_url.encode('ascii'),
                b'https_proxy=' + proxy_url.encode('ascii'),
            }
            for line in guest_env.split(b'\n')
        ):
            return RosemaryProxyStatus.CONFIGURED
    return RosemaryProxyStatus.MISSING if readable else RosemaryProxyStatus.UNREADABLE


def linux_client_installations() -> tuple[LinuxClientInstallation, ...]:
    """Find clients by Flatpak metadata, process, desktop entry, and path."""
    installations = detect_installed_clients(
        home=USER_HOME,
        rosemary_app_path=_rosemary_app_path,
        rosemary_binary_path=_rosemary_binary_path,
    )
    if not _rosemary_prefix_path:
        return installations
    override = Path(_rosemary_prefix_path).expanduser()
    return tuple(
        _with_prefix_override(installation, override)
        if installation.client.runtime is LinuxClientRuntime.ROSEMARY
        else installation
        for installation in installations
    )


def _with_prefix_override(
    installation: LinuxClientInstallation, override: Path
) -> LinuxClientInstallation:
    """Apply the prefix chosen in Settings.

    A launcher starts Roblox in its own prefix, so it may only do the launching
    when that is the prefix the user chose.
    """
    own = rosemary_prefix_configuration(installation)
    same_prefix = own is not None and own[0].resolve() == override.resolve()
    return replace(
        installation,
        prefix_override=override,
        desktop_launcher=installation.desktop_launcher and same_prefix,
    )


def _read_recent_auto_linux_client() -> str | None:
    """Read the last verified client, never a desktop-handler guess."""
    try:
        key = LAST_AUTO_LINUX_CLIENT_STATE.read_text(encoding='utf-8').strip()
    except OSError, UnicodeError:
        return None
    return key if key in LINUX_CLIENTS_BY_KEY else None


def _write_recent_auto_linux_client(key: str) -> None:
    """Persist an observed Player atomically for the next Fleasion launch."""
    if key not in LINUX_CLIENTS_BY_KEY:
        return
    temporary: Path | None = None
    try:
        LAST_AUTO_LINUX_CLIENT_STATE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=LAST_AUTO_LINUX_CLIENT_STATE.parent,
            prefix='.last-auto-client-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(f'{key}\n')
        temporary.replace(LAST_AUTO_LINUX_CLIENT_STATE)
    except OSError as exc:
        log_buffer.log('Launcher', f'Could not retain last Auto Linux client: {exc}')
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)


# Last resolved selection and when it was resolved, for display-only callers
_recent_selection: tuple[float, LinuxClientInstallation | None] | None = None


def recent_selected_linux_client_installation(
    max_age: float = 5.0,
) -> LinuxClientInstallation | None:
    """Reuse a selection resolved within max_age seconds, for labels and other display.

    Resolving walks /proc, which is slow on the GUI thread while worker
    threads compete for the GIL. Launch and proxy decisions should call
    get_selected_linux_client_installation() for a fresh answer.
    """
    recent = _recent_selection
    if recent is not None and time.monotonic() - recent[0] < max_age:
        return recent[1]
    return get_selected_linux_client_installation()


def get_selected_linux_client_installation() -> LinuxClientInstallation | None:
    """Resolve Auto from the newest detected client without inheriting proxy ownership."""
    global _recent_selection  # ruff: ignore[global-statement]
    selected = _resolve_selected_linux_client_installation()
    _recent_selection = (time.monotonic(), selected)
    return selected


def _resolve_selected_linux_client_installation() -> LinuxClientInstallation | None:
    preference = _configured_linux_client_preference()
    installed = linux_client_installations()
    if preference != 'auto':
        return select_linux_client(preference, installed=installed)

    recent = _last_auto_linux_client_key or _read_recent_auto_linux_client()
    detected_starts: dict[str, int] = {}
    selected = select_linux_client(
        'auto',
        installed=installed,
        home=USER_HOME,
        proc_root=PROC_ROOT,
        recent_client_key=recent,
        observed_running_starts=detected_starts,
    )
    if selected is not None and (
        selected.key in detected_starts or (len(installed) <= 1 and bool(_client_pids(selected)))
    ):
        # Do not turn a fallback desktop handler into a persistent selection
        if selected.key != recent:
            _write_recent_auto_linux_client(selected.key)
        globals()['_last_auto_linux_client_key'] = selected.key
    return selected


def detect_running_linux_client_mismatch(selected_key: str) -> tuple[str, str] | None:
    """Return an explicit selection and one different verified running Player.

    Auto is intentional, and another client running alongside the selected
    Player is not a mismatch. Use the same process identification as Linux
    client management, not a process-name guess (which could include Studio).
    """
    if selected_key == 'auto' or selected_key not in LINUX_CLIENTS_BY_KEY:
        return None
    installed = linux_client_installations()
    selected = select_linux_client(selected_key, installed=installed, proc_root=PROC_ROOT)
    if selected is not None and is_roblox_running(selected):
        return None
    other_running = [
        client.key
        for client in installed
        if (selected is None or client.key != selected.key) and is_roblox_running(client)
    ]
    return (selected_key, other_running[0]) if len(other_running) == 1 else None


def selected_linux_client_key() -> str:
    selected = get_selected_linux_client_installation()
    return selected.key if selected is not None else _configured_linux_client_preference()


def recent_selected_linux_client_key() -> str:
    """selected_linux_client_key() for display, reusing a recent selection."""
    selected = recent_selected_linux_client_installation()
    return selected.key if selected is not None else _configured_linux_client_preference()


def _configured_linux_client_descriptor() -> LinuxClientDescriptor | None:
    return LINUX_CLIENTS_BY_KEY.get(_configured_linux_client_preference())


def selected_linux_client_display_name() -> str:
    selected = get_selected_linux_client_installation()
    configured = _configured_linux_client_descriptor()
    if selected is not None:
        return selected.display_name
    return (
        configured.display_name
        if configured is not None
        else tr('platform_linux.roblox_client_fallback')
    )


def selected_linux_client_app_id() -> str:
    selected = get_selected_linux_client_installation()
    configured = _configured_linux_client_descriptor()
    if selected is not None:
        return selected.app_id
    return configured.app_id if configured is not None else SOBER_APP_ID


def _process_pids(name: str) -> list[int]:
    # Detection runs several times per pass, so match names without forking pgrep
    return process_pids_by_name(name, proc_root=PROC_ROOT)


def _sober_process_start_ticks(pid: int) -> int | None:
    process_dir = PROC_ROOT / str(pid)
    try:
        cgroup = (process_dir / 'cgroup').read_text(encoding='utf-8', errors='replace')
        if SOBER_CGROUP_MARKER not in cgroup:
            return None
        stat_text = (process_dir / 'stat').read_text(encoding='utf-8', errors='replace')
        # Field 2 (comm) is parenthesized and can contain spaces. The remaining
        # fields begin at field 3, so starttime (field 22) is index 19 here.
        fields = stat_text.rsplit(')', 1)[1].split()
        return int(fields[19])
    except IndexError, OSError, ValueError:
        return None


def sober_main_process() -> tuple[int, float] | None:
    """Return the Sober Roblox engine PID and its boot-time start timestamp.

    ``Main`` is the Android/Roblox engine process created by Sober. Pairing
    the PID with the kernel start timestamp makes a close/reopen detectable
    even when the process monitor does not observe a moment with no process.
    """
    try:
        ticks_per_second = float(os.sysconf('SC_CLK_TCK'))
    except AttributeError, OSError, ValueError:
        return None
    if ticks_per_second <= 0:
        return None

    for pid in _process_pids('Main'):
        if (start_ticks := _sober_process_start_ticks(pid)) is not None:
            return pid, start_ticks / ticks_per_second
    return None


def linux_client_main_process(
    installation: LinuxClientInstallation | None = None,
) -> tuple[int, float] | None:
    installation = installation or get_selected_linux_client_installation()
    if installation is None:
        return None
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        sessions = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
        try:
            ticks_per_second = float(os.sysconf('SC_CLK_TCK'))
        except AttributeError, OSError, ValueError:
            ticks_per_second = 0
        if sessions and ticks_per_second > 0:
            session = sessions[0]
            return session.pid, session.start_ticks / ticks_per_second
    elif installation.key in {
        MOCKTAIL_CLIENT.key,
        NIGHTCAP_CLIENT.key,
        NIGHTCAP_MAC_CLIENT.key,
        CORDIAL_CLIENT.key,
    }:
        if installation.key == CORDIAL_CLIENT.key:
            sessions = running_installed_cordial_players(installation, proc_root=PROC_ROOT)
        elif installation.key == NIGHTCAP_MAC_CLIENT.key:
            sessions = running_nightcap_mac_players(installation, proc_root=PROC_ROOT)
        else:
            sessions = running_mocktail_players(
                proc_root=PROC_ROOT,
                executable=installation.executable
                if installation.client.runtime is LinuxClientRuntime.NATIVE
                else None,
                flatpak_id=installation.app_id
                if installation.client.runtime is LinuxClientRuntime.FLATPAK
                else None,
            )
        try:
            ticks_per_second = float(os.sysconf('SC_CLK_TCK'))
        except AttributeError, OSError, ValueError:
            ticks_per_second = 0
        if sessions and ticks_per_second > 0:
            return sessions[0].pid, sessions[0].start_ticks / ticks_per_second
    elif installation.key == SOBER_CLIENT.key:
        return sober_main_process()
    return None


def _client_pids(installation: LinuxClientInstallation) -> list[int]:
    """Return only selected-client PIDs, never unrelated players or Studio."""
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        return [
            session.pid for session in rosemary_player_sessions(installation, proc_root=PROC_ROOT)
        ]
    if installation.key == NIGHTCAP_MAC_CLIENT.key:
        return [
            session.pid
            for session in running_nightcap_mac_players(installation, proc_root=PROC_ROOT)
        ]
    if installation.key == CORDIAL_CLIENT.key:
        flatpak_id = (
            installation.app_id
            if installation.client.runtime is LinuxClientRuntime.FLATPAK
            else None
        )
        engines = running_installed_cordial_players(installation, proc_root=PROC_ROOT)
        launchers = running_community_launchers(
            'cordial-shell',
            proc_root=PROC_ROOT,
            executable=installation.executable
            if installation.client.runtime is LinuxClientRuntime.NATIVE
            else None,
            flatpak_id=flatpak_id,
        )
        return list(dict.fromkeys(session.pid for session in (*engines, *launchers)))
    if installation.key in {MOCKTAIL_CLIENT.key, NIGHTCAP_CLIENT.key}:
        executable = (
            installation.executable
            if installation.client.runtime is LinuxClientRuntime.NATIVE
            else None
        )
        flatpak_id = (
            installation.app_id
            if installation.client.runtime is LinuxClientRuntime.FLATPAK
            else None
        )
        engines = running_mocktail_players(
            proc_root=PROC_ROOT, executable=executable, flatpak_id=flatpak_id
        )
        launchers = running_community_launchers(
            'mocktail', proc_root=PROC_ROOT, executable=executable, flatpak_id=flatpak_id
        )
        return list(dict.fromkeys(session.pid for session in (*engines, *launchers)))
    found: list[int] = []
    seen: set[int] = set()
    for name in installation.client.process_names:
        for pid in _process_pids(name):
            if pid in seen:
                continue
            marker = installation.client.cgroup_marker
            if marker:
                try:
                    cgroup = (PROC_ROOT / str(pid) / 'cgroup').read_text(
                        encoding='utf-8', errors='replace'
                    )
                except OSError:
                    continue
                if f'{marker}-' not in cgroup:
                    continue
            seen.add(pid)
            found.append(pid)
    if installation.key == SOBER_CLIENT.key:
        # Sober's Android engine may outlive the native launcher
        found.extend(
            session.pid
            for session in running_sober_players(proc_root=PROC_ROOT)
            if session.pid not in seen
        )
    return found


def _first_client_pid(installation: LinuxClientInstallation | None = None) -> int | None:
    installation = installation or get_selected_linux_client_installation()
    if installation is None:
        return None
    pids = _client_pids(installation)
    return pids[0] if pids else None


def wait_for_roblox_window(timeout: float = 60.0) -> bool:
    """Wait until the selected Linux Roblox client is running."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_roblox_running():
            return True
        time.sleep(0.25)
    return False


def is_roblox_running(installation: LinuxClientInstallation | None = None) -> bool:
    """Check if the selected or supplied Linux Roblox client is running."""
    return _first_client_pid(installation) is not None


def get_roblox_process_identity() -> (
    tuple[str, str] | tuple[str, int, float] | tuple[str, int] | None
):
    """Return the selected Player's stable process/session generation."""
    installation = get_selected_linux_client_installation()
    if installation is None:
        return None
    if installation.key == SOBER_CLIENT.key:
        scope = sober_flatpak_session_identity(proc_root=PROC_ROOT)
        return (SOBER_SESSION_IDENTITY, scope) if scope is not None else None
    engine = linux_client_main_process(installation)
    if engine is not None:
        return 'engine', engine[0], engine[1]
    pid = _first_client_pid(installation)
    return ('launcher', pid) if pid is not None else None


def is_studio_running() -> bool:
    """Roblox Studio is not supported through Sober."""
    return False


def get_roblox_player_exe_path() -> Path | None:
    """Return the native macOS Player executable for Rosemary; None for Sober."""
    installation = get_selected_linux_client_installation()
    if installation is not None and installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        bundle = installation.app_bundle
        if bundle is not None:
            exe = bundle / 'Contents' / 'MacOS' / 'RobloxPlayer'
            return exe if exe.is_file() else None
    return None


def get_roblox_studio_exe_path() -> Path | None:
    """Roblox Studio is not supported through Sober."""
    return None


def _terminate_verified_rosemary_player(  # ruff: ignore[too-many-return-statements]
    session: RosemarySession,
) -> bool:
    """Stop one validated Player generation, escalating only through its pidfd."""
    proc = PROC_ROOT / str(session.pid)
    try:
        fd = os.pidfd_open(session.pid, 0)
    except ProcessLookupError:
        return True
    except AttributeError, OSError:
        log_buffer.log('Launcher', 'Rosemary termination needs Linux pidfd support')
        return False
    try:  # ruff: ignore[too-many-statements-in-try-clause]
        # Opening the pidfd first prevents a numeric PID reuse between the
        # identity check and the actual signal. Never signal Studio or launchd
        if proc.stat().st_uid != os.getuid() or read_rosemary_session(proc) != session:
            log_buffer.log('Launcher', 'Rosemary Player identity changed; refusing termination')
            return False
        if not hasattr(signal, 'pidfd_send_signal'):
            return False
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        if select.select([fd], [], [], 1.5)[0]:
            return True
        log_buffer.log(
            'Launcher',
            'Rosemary Player did not exit after SIGTERM; escalating verified Player to SIGKILL',
        )
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        if select.select([fd], [], [], 2.0)[0]:
            return True
        log_buffer.log('Launcher', 'Verified Rosemary Player remained alive after SIGKILL')
        return False  # ruff: ignore[try-consider-else]
    except ProcessLookupError:
        return True
    except OSError as exc:
        log_buffer.log('Launcher', f'Could not terminate verified Rosemary Player: {exc}')
        return False
    finally:
        os.close(fd)


def _terminate_rosemary_players(installation: LinuxClientInstallation) -> bool:
    """Terminate only Player sessions for the selected Nutmeg app bundle."""
    for _attempt in range(3):
        sessions = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
        if not sessions:
            return True
        if not all(_terminate_verified_rosemary_player(session) for session in sessions):
            return False
    return not _client_pids(installation)


def terminate_roblox(  # ruff: ignore[too-many-return-statements]
    installation: LinuxClientInstallation | None = None,
) -> bool:
    """Terminate only the selected or supplied Linux Roblox client."""
    installation = installation or get_selected_linux_client_installation()
    if installation is None:
        return False
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        if installation.stud_managed and installation.app_bundle is not None:
            sessions = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
            if not sessions:
                return True
            if len(sessions) != 1:
                return False
            prefix = installation.app_bundle.parent.parent.parent / 'prefix'
            return stud_relaunch.stop_stud_session(
                sessions[0],
                prefix=prefix,
                cancel=threading.Event(),
                launcher_command=installation.stud_command,
                proc_root=PROC_ROOT,
            )
        # The guest can ignore SIGTERM; signal only verified Player generations
        return _terminate_rosemary_players(installation)

    pids = _client_pids(installation)
    if not pids:
        return False

    # The guest can ignore SIGTERM, and Cordial closes the rest once it's gone
    for session in cordial_macos_players(installation, proc_root=PROC_ROOT):
        _terminate_verified_rosemary_player(session)

    # Nightcap Mac runs Studio from the same Flatpak, which this would close too
    kill_flatpak = (
        installation.client.runtime is LinuxClientRuntime.FLATPAK
        and installation.key != NIGHTCAP_MAC_CLIENT.key
    )
    flatpak = shutil.which('flatpak') if kill_flatpak else None
    if flatpak:
        try:
            result = _run_subprocess(
                [flatpak, 'kill', installation.app_id],
                env=_host_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                return True
        except OSError, subprocess.SubprocessError:
            log_buffer.log(
                'Launcher', f'Flatpak termination failed for {installation.display_name}'
            )

    signalled = False
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            signalled = True
        except ProcessLookupError:
            signalled = True
        except OSError:
            pass
    return signalled or not is_roblox_running(installation)


def wait_for_roblox_exit(
    timeout: float = 10.0, *, installation: LinuxClientInstallation | None = None
) -> bool:
    """Wait for the selected or supplied Linux client to exit."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_roblox_running(installation):
            return True
        time.sleep(0.5)
    return False


def _delete_path(path: Path, messages: list[str], label: str) -> bool:
    """Delete a file or folder, and return whether it is gone."""
    if not path.exists():
        messages.append(f'{label} already deleted')
        return True
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    except PermissionError:
        messages.append(f'Failed to delete {label.lower()}: permission denied')
        return False
    except OSError as exc:
        messages.append(f'Failed to delete {label.lower()}: {exc}')
        return False

    messages.append(f'{label} deleted successfully')
    return True


def _clear_cache_directory_contents() -> None:
    preserve = {APP_CACHE_DIR / 'predownloaded', APP_CACHE_DIR / FFLAG_CATALOG_CACHE_FILENAME}
    for child in APP_CACHE_DIR.iterdir():
        if child in preserve:
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def _clear_fleasion_obj_cache(messages: list[str]) -> bool:
    """Clear Fleasion's own cache, and return whether it is empty."""
    try:
        _clear_cache_directory_contents()
    except PermissionError:
        messages.append('Failed to delete obj cache: permission denied')
        return False
    except OSError as exc:
        messages.append(f'Failed to delete obj cache: {exc}')
        return False

    messages.append('Fleasion obj cache deleted successfully')
    return True


_DATABASE_SIDECARS: Final = ('-wal', '-shm', '-journal')
"""What SQLite adds to a database's name for the files it keeps beside it."""


def _rosemary_cache_targets(guest_home: Path | None) -> tuple[tuple[Path, str], ...] | None:
    """Resolve only the known macOS Player cache family, never the guest Library."""
    if guest_home is None:
        return None
    library = guest_home / 'Library'
    roblox = library / 'Roblox'
    if any(path.is_symlink() for path in (guest_home, library, roblox)):
        return None
    if not roblox.is_dir():
        return None

    database = roblox / 'rbx-storage.db'
    targets: list[tuple[Path, str]] = [
        (database, 'Storage database'),
        *(
            (Path(f'{database}{suffix}'), f'Storage database {suffix}')
            for suffix in _DATABASE_SIDECARS
        ),
        (roblox / 'rbx-storage.id', 'Storage identifier'),
        (roblox / 'rbx-storage', 'Storage folder'),
        (roblox / 'rbx-storage-sc', 'Session storage folder'),
    ]
    targets.extend(
        (library / 'Caches' / name, f'Player cache ({name})')
        for name in ('com.roblox.RobloxPlayer', 'com.Roblox.RobloxPlayer')
    )
    return tuple(targets)


def _nightcap_mac_home(installation: LinuxClientInstallation) -> Path:
    """Return the folder that holds the `Library` macOS Roblox uses under Nightcap Mac."""
    if installation.client.runtime is LinuxClientRuntime.FLATPAK:
        return installation.paths.flatpak_root
    return installation.paths.home


def _clear_rosemary_cache(
    guest_home: Path | None, messages: list[str], *, owner: str = 'Rosemary guest'
) -> bool:
    """Delete the guest's Player cache, and return whether all of it is gone."""
    targets = _rosemary_cache_targets(guest_home)
    if targets is None:
        messages.append(f'{owner} cache path could not be verified; no Roblox cache deleted')
        return False

    complete = True
    for path, label in targets:
        if path.is_symlink():
            messages.append(f'{label} is a symbolic link; deletion skipped')
            complete = False
        else:
            complete &= _delete_path(path, messages, label)
    return complete


def _mocktail_cache_target_is_safe(installation: LinuxClientInstallation, target: Path) -> bool:
    """Reject symlink redirects outside a selected community client's cache roots."""
    for base in (installation.paths.flatpak_root, installation.paths.cache_root):
        if not target.is_relative_to(base):
            continue
        if base.is_symlink():
            return False
        current = base
        for part in target.relative_to(base).parts:
            current /= part
            if current.is_symlink():
                return False
        return True
    return False


def _delete_client_cache_path(
    installation: LinuxClientInstallation, path: Path, messages: list[str], label: str
) -> bool:
    """Delete one of a client's cache paths, and return whether it is gone."""
    if installation.key in {
        MOCKTAIL_CLIENT.key,
        NIGHTCAP_CLIENT.key,
        NIGHTCAP_MAC_CLIENT.key,
        CORDIAL_CLIENT.key,
    } and not _mocktail_cache_target_is_safe(installation, path):
        messages.append(
            f'{label} is outside a safe {installation.display_name} storage path; deletion skipped'
        )
        return False
    return _delete_path(path, messages, label)


def _delete_storage_database(
    installation: LinuxClientInstallation, database: Path, messages: list[str], label: str
) -> bool:
    """Delete Roblox's storage database, and return whether all of it is gone."""
    complete = _delete_client_cache_path(installation, database, messages, label)
    for suffix in _DATABASE_SIDECARS:
        sidecar = Path(f'{database}{suffix}')
        if sidecar.exists():
            complete &= _delete_client_cache_path(
                installation, sidecar, messages, f'{label} {suffix}'
            )
    return complete


def _cordial_profiles(installation: LinuxClientInstallation) -> list[Path] | None:
    """Return the folders of Cordial's profiles, or None when they can't be read safely."""
    profiles = installation.paths.data_root / 'profiles'
    if profiles.is_symlink() or not profiles.is_dir():
        return None
    try:
        entries = sorted(profiles.iterdir())
    except OSError:
        return None
    return [
        profile
        for profile in entries
        if not profile.is_symlink()
        and profile.is_dir()
        and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', profile.name)
    ]


def _cordial_guest_home(installation: LinuxClientInstallation, profile: Path) -> Path | None:
    """Return the home folder of a profile's macOS Roblox, or None when it never ran."""
    prefix = profile / 'rosemary' / 'prefix'
    if not prefix.is_dir() or not _mocktail_cache_target_is_safe(installation, prefix):
        return None
    return RosemaryPrefix(prefix).guest_home(installation.paths.home)


def _clear_cordial_profile_caches(
    installation: LinuxClientInstallation,
    messages: list[str],
) -> bool:
    """Delete only the Roblox caches in Cordial's profiles, and return whether they are gone."""
    profiles = _cordial_profiles(installation)
    if profiles is None:
        messages.append('Cordial profile cache root is unavailable or unsafe; deletion skipped')
        return False

    complete = True
    for profile in profiles:
        name = f'Cordial {profile.name}'
        app_data = profile / 'data/files/appData'
        for target, label in (
            (profile / 'data/cache', 'Runtime cache'),
            (app_data / 'rbx-storage', 'Roblox asset cache'),
        ):
            complete &= _delete_client_cache_path(installation, target, messages, f'{name} {label}')
        complete &= _delete_storage_database(
            installation, app_data / 'rbx-storage.db', messages, f'{name} Storage database'
        )

        # Cordial can also run macOS Roblox, which stores everything in its own prefix
        guest_home = _cordial_guest_home(installation, profile)
        if guest_home is not None and (guest_home / 'Library/Roblox').is_dir():
            complete &= _clear_rosemary_cache(guest_home, messages)
    return complete


def delete_cache(*, terminate_running: bool = True) -> CacheDeletion:
    """Delete selected-client cache, optionally refusing to interrupt a running Player."""
    installation = get_selected_linux_client_installation()
    if installation is None:
        return CacheDeletion(
            ['Selected Linux Roblox client is not installed', 'Cache deletion aborted'],
            complete=False,
        )
    client_name = installation.display_name
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        if running_rosemary_studios(proc_root=PROC_ROOT):
            return CacheDeletion(
                [
                    'Rosemary Studio is running and may share the Player storage database',
                    'Cache deletion aborted; close Studio before clearing Rosemary Player cache',
                ],
                complete=False,
            )
        if _rosemary_cache_targets(rosemary_guest_home(installation)) is None:
            return CacheDeletion(
                [
                    'Rosemary guest cache path could not be verified',
                    'Cache deletion aborted; configure the correct Rosemary prefix',
                ],
                complete=False,
            )

    messages: list[str] = []
    if is_roblox_running(installation):
        if not terminate_running:
            return CacheDeletion(
                [f'{client_name} started or is still running; automatic cache deletion skipped'],
                complete=False,
            )
        messages.append(f'{client_name} is running, terminating...')
        terminate_roblox(installation)
        if wait_for_roblox_exit(installation=installation):
            messages.append(f'{client_name} terminated successfully')
        else:
            messages.extend([f'{client_name} termination timed out', 'Cache deletion aborted'])
            return CacheDeletion(messages, complete=False)
    else:
        messages.append(f'{client_name} was closed')

    complete = True
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        complete &= _clear_rosemary_cache(rosemary_guest_home(installation), messages)
    elif installation.key == NIGHTCAP_MAC_CLIENT.key:
        complete &= _clear_rosemary_cache(
            _nightcap_mac_home(installation), messages, owner=client_name
        )
    elif installation.key in {MOCKTAIL_CLIENT.key, NIGHTCAP_CLIENT.key}:
        # Mocktail and Nightcap keep Android storage outside appData.
        # Never remove its managed APK payloads, auth cookies or client settings.
        target = installation.paths.data_root / 'rbx-storage'
        if target.is_symlink() or installation.paths.data_root.is_symlink():
            messages.append(f'{client_name} Android storage is a symbolic link; deletion skipped')
            complete = False
        else:
            complete &= _delete_client_cache_path(
                installation, target, messages, f'{client_name} Android rbx-storage'
            )

    storage_db = installation.paths.storage_db
    storage_folder: Path | None = None
    if storage_db is not None:
        complete &= _delete_storage_database(installation, storage_db, messages, 'Storage database')

        storage_folder = storage_db.parent / 'rbx-storage'
        complete &= _delete_client_cache_path(
            installation, storage_folder, messages, 'Storage folder'
        )
    cache_storage = installation.paths.cache_storage_dir
    if cache_storage is not None and cache_storage != storage_folder:
        complete &= _delete_client_cache_path(
            installation, cache_storage, messages, 'Cache storage folder'
        )

    if installation.key == CORDIAL_CLIENT.key:
        complete &= _clear_cordial_profile_caches(installation, messages)

    if APP_CACHE_DIR.exists():
        complete &= _clear_fleasion_obj_cache(messages)

    return CacheDeletion(messages, complete)


def find_roblox_resource_dirs(include_studio: bool = True) -> list[Path]:
    """Return resource roots for only the selected Linux client."""
    del include_studio  # Roblox Studio is unsupported by the registered Linux clients.
    found: list[Path] = []
    seen: set[str] = set()

    def _add(path: Path) -> None:
        if not path.exists():
            return
        key = str(path.resolve()).lower()
        if key in seen:
            return
        seen.add(key)
        found.append(path)

    installation = get_selected_linux_client_installation()
    if installation is None:
        return found

    resource_roots = installation.paths.resource_roots
    if (
        (
            installation.client.runtime is LinuxClientRuntime.FLATPAK
            or installation.key
            in {NIGHTCAP_CLIENT.key, NIGHTCAP_MAC_CLIENT.key, CORDIAL_CLIENT.key}
        )
        and installation.paths.data_root.exists()
        and resource_roots
    ):
        resource_roots[0].mkdir(parents=True, exist_ok=True)
    for resource_root in resource_roots:
        _add(resource_root)
    return found


def is_sober_resource_dir(path: Path) -> bool:
    """Return True when *path* is one of Sober's resource roots."""
    try:
        resolved = path.resolve()
        return resolved in {
            SOBER_ASSET_OVERLAY_DIR.resolve(),
            SOBER_LEGACY_EXE_DIR.resolve(),
        }
    except OSError:
        return False


def find_linux_global_settings_dirs() -> list[Path]:
    """Return the selected client's folders that hold Roblox's settings XML."""
    installation = get_selected_linux_client_installation()
    if installation is None:
        return []
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        guest_home = rosemary_guest_home(installation)
        if guest_home is None:
            return []
        root = guest_home / 'Library' / 'Roblox'
        return [root] if root.is_dir() else []
    if installation.key == SOBER_CLIENT.key:
        # Sober stores Player settings alongside its appData storage database
        root = installation.paths.data_root
        app_data = root / 'appData'
        settings_root = next(
            (
                candidate
                for candidate in (app_data, root)
                if (candidate / 'GlobalBasicSettings_13.xml').is_file()
            ),
            None,
        )
        return [settings_root] if settings_root is not None else []
    if installation.key is LinuxClientKey.CORDIAL:
        folders: list[Path] = []
        for profile in _cordial_profiles(installation) or []:
            folders.append(profile / 'data/files/appData')
            if (guest_home := _cordial_guest_home(installation, profile)) is not None:
                folders.append(guest_home / 'Library/Roblox')
    elif installation.key is LinuxClientKey.NIGHTCAP_MAC:
        folders = [_nightcap_mac_home(installation) / 'Library/Roblox']
    else:
        folders = [installation.paths.data_root / 'files/appData']
    return [folder for folder in folders if folder.is_dir()]


def resolve_roblox_player_exe_for_launch() -> Path | None:
    """Return the selected client's Flatpak launcher path."""
    installation = get_selected_linux_client_installation()
    return installation.executable if installation is not None else None


_DETACHED_POPEN_KWARGS: DetachedPopenKwargs = {
    'stdin': subprocess.DEVNULL,
    'stdout': subprocess.DEVNULL,
    'stderr': subprocess.DEVNULL,
    'start_new_session': True,
}


def _host_subprocess_env() -> dict[str, str]:
    """Run host desktop tools without PyInstaller's private library path."""
    env = os.environ.copy()
    original_library_path = env.pop('LD_LIBRARY_PATH_ORIG', None)
    if original_library_path is not None:
        if original_library_path:
            env['LD_LIBRARY_PATH'] = original_library_path
        else:
            env.pop('LD_LIBRARY_PATH', None)
        return env

    bundle_root = getattr(sys, '_MEIPASS', None)
    library_path = env.get('LD_LIBRARY_PATH')
    if bundle_root and library_path:
        bundle_path = Path(bundle_root).resolve()
        entries = [
            entry
            for entry in library_path.split(os.pathsep)
            if entry and Path(entry).resolve() != bundle_path
        ]
        if entries:
            env['LD_LIBRARY_PATH'] = os.pathsep.join(entries)
        else:
            env.pop('LD_LIBRARY_PATH', None)
    return env


def _desktop_user_context() -> tuple[Path, int, int, str] | None:
    user_home = Path(os.environ.get('FLEASION_USER_HOME') or USER_HOME)
    if pwd is None:
        return None
    try:
        stat_result = user_home.stat()
        pw_entry = pwd.getpwuid(stat_result.st_uid)
    except KeyError, OSError:
        return None
    return user_home, stat_result.st_uid, stat_result.st_gid, pw_entry.pw_name


def _standard_user_popen(
    args: list[str], *, extra_env: dict[str, str] | None = None, cwd: Path | None = None
) -> subprocess.Popen[bytes]:
    env = _host_subprocess_env()
    if extra_env:
        env.update(extra_env)
    kwargs: StandardUserPopenKwargs = {**_DETACHED_POPEN_KWARGS, 'env': env}
    if cwd is not None:
        kwargs['cwd'] = cwd
    if os.geteuid() == 0 and (user_context := _desktop_user_context()) is not None:
        user_home, uid, gid, username = user_context
        env.update(
            {
                'HOME': str(user_home),
                'USER': username,
                'LOGNAME': username,
                'XDG_RUNTIME_DIR': f'/run/user/{uid}',
            }
        )
        kwargs['user'] = uid
        kwargs['group'] = gid
    return subprocess.Popen(
        args,
        **kwargs,
    )


@overload
def _standard_user_run(
    args: list[str],
    *,
    capture_output: bool = False,
    text: Literal[True],
    timeout: float,
) -> subprocess.CompletedProcess[str]: ...


@overload
def _standard_user_run(
    args: list[str],
    *,
    capture_output: bool = False,
    text: Literal[False] = False,
    timeout: float,
) -> subprocess.CompletedProcess[bytes]: ...


def _standard_user_run(
    args: list[str],
    *,
    capture_output: bool = False,
    text: bool = False,
    timeout: float,
) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
    """Run a host command as the desktop user, including under elevation."""
    env = _host_subprocess_env()
    user: int | None = None
    group: int | None = None
    if os.geteuid() == 0 and (user_context := _desktop_user_context()) is not None:
        user_home, user, group, username = user_context
        env.update(
            {
                'HOME': str(user_home),
                'USER': username,
                'LOGNAME': username,
                'XDG_RUNTIME_DIR': f'/run/user/{user}',
            }
        )

    return _run_subprocess(
        args,
        env=env,
        user=user,
        group=group,
        capture_output=capture_output,
        text=text,
        timeout=timeout,
    )


def _desktop_open_commands(target: str) -> Iterator[list[str]]:
    """Yield available desktop opener commands in fallback order."""
    for executable, extra_args in DESKTOP_OPENERS:
        resolved = shutil.which(executable)
        if resolved:
            yield [resolved, *extra_args, target]


def _open_with_desktop_handler(target: str, label: str) -> bool:
    opener_found = False
    for command in _desktop_open_commands(target):
        opener_found = True
        try:
            process = _standard_user_popen(command)
        except (OSError, subprocess.SubprocessError) as exc:
            log_buffer.log(
                'Launch',
                f'Failed to start {Path(command[0]).name} for {label}: {exc}',
            )
            continue

        try:
            return_code = process.wait(timeout=_DESKTOP_OPENER_STARTUP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            # Some openers remain alive while the desktop application starts. A
            # process that survives the startup window is treated as successfully
            # handed off so we do not launch the target more than once.
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            # The child process started successfully; if its status cannot be
            # observed, preserve the previous detached-launch behavior.
            log_buffer.log(
                'Launch',
                f'Could not verify {Path(command[0]).name} for {label}: {exc}',
            )
            return True

        if return_code == 0:
            return True

        log_buffer.log(
            'Launch',
            f'{Path(command[0]).name} failed to open {label} (exit {return_code}); '
            'trying another desktop opener',
        )

    if not opener_found:
        log_buffer.log('Launch', f'Cannot open {label}: no desktop opener found')
    else:
        log_buffer.log('Launch', f'Failed to open {label}: all desktop openers failed')
    return False


def _launch_target_for_log(target: str) -> str:
    """Return a useful label without exposing URI credentials or tickets."""
    # Schemes may be written in any case
    scheme = target.partition(':')[0].casefold()
    if scheme in {'roblox', 'roblox-player'}:
        return 'Roblox URI'
    if scheme in {'http', 'https'}:
        return 'URL'
    return target


def _launch_rosemary_command(installation: LinuxClientInstallation, command: list[str]) -> None:
    """Preserve launcher-owned startup while forwarding only guest proxy settings."""
    if Path(command[0]).name == 'gtk-launch':
        _standard_user_popen(command, extra_env=_guest_proxy_environment())
        return
    if installation.stud_managed:
        environment = _rosemary_proxy_environment(stud_launcher=True, installation=installation)
        if (
            len(installation.stud_command) > 1
            and installation.stud_command[1] == 'run'
            and Path(installation.stud_command[0]).name == 'flatpak'
            and 'ROSEMARY_ENVIRON' in environment
        ):
            # A Flatpak needs an explicit --env to receive host variables
            command = [
                *command[:2],
                '--env=ROSEMARY_ENVIRON=' + environment['ROSEMARY_ENVIRON'],
                *command[2:],
            ]
        _standard_user_popen(command, extra_env=environment)
        return
    _standard_user_popen(command, extra_env=_rosemary_proxy_environment(installation=installation))


def relaunch_rosemary_with_proxy_env(  # ruff: ignore[too-many-return-statements]
    proxy_url: str,
    cancel_event: threading.Event,
    source_exe_path: Path | None,
    *,
    before_launch: Callable[[], None] | None = None,
) -> bool:
    """Replay one verified direct/Quadra Player with its original launch inputs."""
    installation = get_selected_linux_client_installation()
    if _active_rosemary_proxy_url != proxy_url or cancel_event.is_set():
        return False
    if (
        installation is None
        or installation.client.runtime is not LinuxClientRuntime.ROSEMARY
        or installation.stud_managed
        or installation.app_bundle is None
    ):
        return False
    bundle = installation.app_bundle
    expected = bundle / 'Contents/MacOS/RobloxPlayer'
    if source_exe_path is not None and source_exe_path.resolve() != expected.resolve():
        return False
    sessions = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
    if len(sessions) != 1:
        log_buffer.log('Launcher', 'Rosemary replay requires exactly one verified Player')
        return False
    session = sessions[0]
    snapshot = rosemary_launch_interceptor.capture_rosemary_launch(session, proc_root=PROC_ROOT)
    if snapshot is None:
        log_buffer.log('Launcher', 'Rosemary replay refused: original launch could not be captured')
        return False
    if snapshot.env.get('FLEASION_ROSEMARY_ENV_REPLAY') == '1':
        log_buffer.log('Launcher', 'Rosemary replay refused: Player already replayed')
        return False
    if process_has_ancestor(PROC_ROOT / str(session.pid), 'quadra'):
        # Quadra would take it for a crash, lose track of Roblox and turn off new mods
        log_buffer.log(
            'Launcher',
            "Quadra started Roblox without Fleasion's launch wrapper; restart Quadra to use it",
        )
        return False
    if not rosemary_launch_interceptor.replay_rosemary_launch(
        snapshot,
        proxy_url=proxy_url,
        proxy_environment=rosemary_proxy_environment(),
        proc_root=PROC_ROOT,
        stop=cancel_event,
        before_launch=before_launch,
    ):
        return False
    # Do not assign ownership to the outgoing generation or an unproxied replacement
    deadline = time.monotonic() + 10.0
    while not cancel_event.is_set() and time.monotonic() < deadline:
        current = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
        if (
            len(current) == 1
            and current[0] != session
            and running_rosemary_proxy_status(proxy_url) == 'configured'
        ):
            return True
        cancel_event.wait(0.1)
    log_buffer.log('Launcher', 'Rosemary replay did not produce a verified proxied Player')
    return False


def relaunch_stud_with_proxy_env(  # ruff: ignore[too-many-return-statements]
    proxy_url: str,
    target: str | None,
    cancel_event: threading.Event,
    source_exe_path: Path | None,
    player_already_stopped: bool,
) -> bool:
    """Use Stud's launcher after stopping the old supervised Player generation."""
    installation = get_selected_linux_client_installation()
    if installation is None or installation.app_bundle is None or not installation.stud_managed:
        return False
    if (
        not installation.stud_command
        or _active_rosemary_proxy_url != proxy_url
        or cancel_event.is_set()
    ):
        return False
    expected = installation.app_bundle / 'Contents/MacOS/RobloxPlayer'
    if source_exe_path is not None and source_exe_path.resolve() != expected.resolve():
        return False
    try:
        # Fail before stopping anything if Stud has no Player build to start
        _rosemary_proxy_environment(stud_launcher=True, installation=installation)
    except ValueError as exc:
        log_buffer.log('Launcher', f'Stud relaunch refused: {exc}')
        return False
    sessions = rosemary_player_sessions(installation, proc_root=PROC_ROOT)
    if not player_already_stopped:
        if len(sessions) != 1:
            log_buffer.log('Launcher', 'Stud relaunch refused: exactly one Player is required')
            return False
        session = sessions[0]
        if target is None:
            # A Stud/browser launch can contain a one-use join ticket. Preserve
            # the exact URI only in memory, and never log its contents
            target = stud_relaunch.stud_player_launch_uri(session, proc_root=PROC_ROOT)
        prefix = installation.app_bundle.parent.parent.parent / 'prefix'
        if not stud_relaunch.stop_stud_session(
            session,
            prefix=prefix,
            cancel=cancel_event,
            launcher_command=installation.stud_command,
            proc_root=PROC_ROOT,
        ):
            return False
    elif sessions:
        return False
    if cancel_event.is_set():
        return False
    command = installation.launch_command(target)
    if command is None:
        return False
    _launch_rosemary_command(installation, command)
    return True


def _launch_roblox_uri(target: str) -> bool:
    installation = get_selected_linux_client_installation()
    if installation is None:
        log_buffer.log('Launch', 'Cannot launch Roblox URI: selected client not found')
        return False
    needs_inherited_proxy = installation.client.runtime is LinuxClientRuntime.ROSEMARY and bool(
        _active_rosemary_proxy_url
    )
    command = installation.launch_command(
        target, require_inherited_environment=needs_inherited_proxy
    )
    if command is None:
        log_buffer.log(
            'Launch',
            'Cannot launch Roblox URI: a native Rosemary executable and Player '
            'bundle are required for proxy-aware launching'
            if needs_inherited_proxy
            else 'Cannot launch Roblox URI: launcher not found',
        )
        return False
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        _launch_rosemary_command(installation, command)
    elif installation.client.runtime is LinuxClientRuntime.NATIVE:
        _standard_user_popen(command, extra_env=native_proxy_environment(installation))
    else:
        _standard_user_popen(command)
    return True


def _launch_selected_linux_client_target(
    installation: LinuxClientInstallation | None, target: str, path: Path
) -> bool | None:
    if installation is None:
        return None
    is_client_request = (
        target == installation.app_id
        or (installation.client.runtime == 'flatpak' and path.name == 'flatpak')
        or (
            installation.client.runtime is LinuxClientRuntime.NATIVE
            and path == installation.executable
        )
        or (
            installation.client.runtime is LinuxClientRuntime.ROSEMARY
            and installation.app_bundle is not None
            and path == installation.app_bundle / 'Contents' / 'MacOS' / 'RobloxPlayer'
        )
    )
    if not is_client_request:
        return None
    needs_inherited_proxy = installation.client.runtime is LinuxClientRuntime.ROSEMARY and bool(
        _active_rosemary_proxy_url
    )
    command = installation.launch_command(require_inherited_environment=needs_inherited_proxy)
    if command is None:
        if needs_inherited_proxy:
            log_buffer.log(
                'Launch',
                'A native Rosemary executable and Player bundle are required '
                'to inherit Fleasion proxy variables',
            )
        return False
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        _launch_rosemary_command(installation, command)
    elif installation.client.runtime is LinuxClientRuntime.NATIVE:
        _standard_user_popen(command, extra_env=native_proxy_environment(installation))
    else:
        _standard_user_popen(command)
    return True


def _launch_standard_user_target(target: str) -> bool | None:
    if target.startswith(('roblox:', 'roblox-player:')):
        return _launch_roblox_uri(target)
    if target.startswith(('http://', 'https://')):
        return _open_with_desktop_handler(target, 'URL')

    path = Path(target)
    installation = get_selected_linux_client_installation()
    launched = _launch_selected_linux_client_target(installation, target, path)
    if launched is not None:
        return launched
    if path.exists():
        return _open_with_desktop_handler(str(path), 'path')
    return None


def launch_as_standard_user(target: str | Path) -> bool:
    """Launch a URI or the selected Linux client explicitly."""
    target_str = str(target).strip()
    if not target_str:
        return False
    try:
        launched = _launch_standard_user_target(target_str)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log_buffer.log('Launch', f'Failed to launch {_launch_target_for_log(target_str)}: {exc}')
        return False
    if launched is not None:
        return launched

    log_buffer.log('Launch', f'Launch target not found: {_launch_target_for_log(target_str)}')
    return False


def _guest_proxy_lines(url: str) -> str:
    bypass = 'localhost,127.0.0.1,::1'
    names = ('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY', 'https_proxy', 'http_proxy', 'all_proxy')
    lines = [f'{name}={url}' for name in names]
    return '\n'.join((*lines, f'NO_PROXY={bypass}', f'no_proxy={bypass}'))


def _guest_proxy_environment() -> dict[str, str]:
    """Proxy settings for the Player alone, as its launcher downloads updates itself."""
    url = _active_rosemary_proxy_url
    if not url:
        return {}
    existing = os.environ.get('ROSEMARY_ENVIRON', '')
    return {'ROSEMARY_ENVIRON': f'{existing}\n{_guest_proxy_lines(url)}'.lstrip('\n')}


def _rosemary_proxy_environment(
    *,
    stud_launcher: bool = False,
    proxy_only: bool = False,
    installation: LinuxClientInstallation | None = None,
) -> dict[str, str]:
    if stud_launcher:
        selected = installation or get_selected_linux_client_installation()
        if selected is None or not selected.stud_managed or selected.app_bundle is None:
            msg = 'Stud installation has no verified Player build'
            raise ValueError(msg)
        return _guest_proxy_environment()
    launch_environment: dict[str, str] = {}
    if installation is not None:
        configuration = rosemary_prefix_configuration(installation)
        if configuration is None and installation.prefix_override is not None:
            msg = 'Rosemary prefix override must be an absolute path'
            raise ValueError(msg)
        if configuration is not None:
            prefix, host_home = configuration
            # The direct launch must use the same prefix as the settings and cache resolvers
            launch_environment['ROSEMARY_PREFIX'] = str(prefix)
            if host_home:
                launch_environment['ROSEMARY_PREFIX_HOME'] = 'host'
    proxy_url = _active_rosemary_proxy_url
    if not proxy_url:
        return launch_environment
    bypass = 'localhost,127.0.0.1,::1'
    return {
        **launch_environment,
        'HTTP_PROXY': proxy_url,
        'HTTPS_PROXY': proxy_url,
        'ALL_PROXY': proxy_url,
        'http_proxy': proxy_url,
        'https_proxy': proxy_url,
        'all_proxy': proxy_url,
        'NO_PROXY': bypass,
        'no_proxy': bypass,
        'ROSEMARY_ENVIRON': '\n'.join(
            (
                '' if proxy_only else os.environ.get('ROSEMARY_ENVIRON', ''),
                'HTTP_PROXY',
                'HTTPS_PROXY',
                'ALL_PROXY',
                'NO_PROXY',
                'http_proxy',
                'https_proxy',
                'all_proxy',
                'no_proxy',
            )
        ).lstrip('\n'),
    }


def native_proxy_environment(
    installation: LinuxClientInstallation | None = None,
) -> dict[str, str]:
    """Scoped environment for a selected native community client launch."""
    url = _active_native_proxy_url
    if not url:
        return {}
    if installation is None:
        installation = get_selected_linux_client_installation()
    if installation is None or installation.client.runtime is not LinuxClientRuntime.NATIVE:
        return {}
    return _proxy_environment_for_installation(installation, url)


def mocktail_proxy_environment() -> dict[str, str]:
    """Backward-compatible environment for Mocktail's native interceptor."""
    return native_proxy_environment()


def rosemary_proxy_environment() -> dict[str, str]:
    """Environment for a native Rosemary replay with Fleasion proxy routing."""
    return _rosemary_proxy_environment(proxy_only=True)


def _installation_for_client_key(key: str) -> LinuxClientInstallation | None:
    """Return the installation Env Proxy is armed for."""
    try:
        client = get_linux_client(key)
    except ValueError:
        return None

    # Only Sober is always a Flatpak, so the others are looked up as installed
    if client.key is not LinuxClientKey.SOBER:
        installed = next((item for item in linux_client_installations() if item.key == key), None)
        if installed is not None or client.runtime is not LinuxClientRuntime.FLATPAK:
            return installed

    flatpak = shutil.which('flatpak')
    return LinuxClientInstallation(
        client=client,
        paths=client.paths(home=USER_HOME),
        executable=Path(flatpak) if flatpak else None,
    )


def _proxy_environment_for_installation(
    installation: LinuxClientInstallation,
    proxy_url: str,
) -> dict[str, str]:
    if installation.key is LinuxClientKey.NIGHTCAP_MAC:
        address = urlsplit(proxy_url)
        values = (address.scheme, address.hostname or '', str(address.port or ''), '0')
        return dict(zip(installation.client.proxy_environment_names, values, strict=True))

    bypass = 'localhost,127.0.0.1,::1'
    return {
        name: bypass if name.casefold() == 'no_proxy' else proxy_url
        for name in installation.client.proxy_environment_names
    }


def _read_linux_proxy_override_state() -> str | None:
    try:
        if LINUX_PROXY_OVERRIDE_STATE.is_symlink():
            return None
        payload: object = json.loads(LINUX_PROXY_OVERRIDE_STATE.read_text(encoding='utf-8'))
    except OSError, UnicodeError, json.JSONDecodeError:
        return None
    payload_map = as_json_object(payload)
    client_value = payload_map.get('client') if payload_map is not None else None
    key = client_value if isinstance(client_value, str) else None
    return key if key in LINUX_CLIENTS_BY_KEY else None


def _persist_linux_proxy_override_state(key: str) -> None:
    LINUX_PROXY_OVERRIDE_STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = LINUX_PROXY_OVERRIDE_STATE.with_name(
        f'.{LINUX_PROXY_OVERRIDE_STATE.name}.{os.getpid()}.tmp'
    )
    try:
        temporary.write_text(json.dumps({'client': key}) + '\n', encoding='utf-8')
        temporary.chmod(0o600)
        temporary.replace(LINUX_PROXY_OVERRIDE_STATE)
    finally:
        temporary.unlink(missing_ok=True)


def _write_linux_proxy_override_state(key: str | None) -> None:
    try:
        if key is None:
            LINUX_PROXY_OVERRIDE_STATE.unlink(missing_ok=True)
        else:
            _persist_linux_proxy_override_state(key)
    except OSError as exc:
        log_buffer.log('Launcher', f'Could not persist Linux Env Proxy ownership: {exc}')


def _set_active_linux_proxy_client_key(value: str | None) -> None:
    globals()['_active_linux_proxy_client_key'] = value


def _flatpak_settings(native: Path, app_id: str) -> Path:
    return USER_HOME / '.var/app' / app_id / 'config' / native.parent.name / native.name


def _overridden_settings(state_path: Path, native: Path, app_id: str) -> Path:
    """Return the settings file an override was written to, native or in the launcher's Flatpak.

    The recovery record names the file, but only the two real locations are
    accepted, so a damaged record can't point the cleanup somewhere else.
    """
    sandboxed = _flatpak_settings(native, app_id)
    try:
        record = as_json_object(json.loads(state_path.read_text(encoding='utf-8'))) or {}
    except OSError, UnicodeError, ValueError:
        return native
    recorded = record.get('settings_path') or record.get('config_path')
    return sandboxed if recorded == str(sandboxed) else native


def launcher_settings_path(installation: LinuxClientInstallation) -> Path:
    """Return the settings file of a launcher that has a launch wrapper."""
    if installation.key not in {LinuxClientKey.QUADRA, LinuxClientKey.NUTMEG}:
        return installation.paths.config_file
    native = QUADRA_CONFIG_PATH if installation.quadra_launcher else NUTMEG_CONFIG_PATH
    return installation.flatpak_config or native


def wrapped_launcher_installations() -> tuple[LinuxClientInstallation, ...]:
    """Return the installed launchers that can hold Fleasion's launch wrapper."""
    return tuple(
        installation
        for installation in linux_client_installations()
        if installation.key in launch_wrapper.WRAPPED_LAUNCHERS
    )


def _clear_rosemary_launcher_overrides() -> bool:
    """Remove the proxy variables that older versions left in the launchers' settings."""
    # A record also holds the user's own values that were replaced
    cleared = nutmeg_proxy_override.clear(
        _overridden_settings(NUTMEG_PROXY_OVERRIDE_STATE, NUTMEG_CONFIG_PATH, NUTMEG_APP_ID),
        NUTMEG_PROXY_OVERRIDE_STATE,
    ) and quadra_proxy_override.clear(
        _overridden_settings(QUADRA_PROXY_OVERRIDE_STATE, QUADRA_CONFIG_PATH, QUADRA_APP_ID),
        QUADRA_PROXY_OVERRIDE_STATE,
    )

    for settings in (NUTMEG_CONFIG_PATH, _flatpak_settings(NUTMEG_CONFIG_PATH, NUTMEG_APP_ID)):
        nutmeg_proxy_override.remove_unrecorded(settings)
    for settings in (QUADRA_CONFIG_PATH, _flatpak_settings(QUADRA_CONFIG_PATH, QUADRA_APP_ID)):
        quadra_proxy_override.remove_unrecorded(settings)
    return cleared


def _publish_to_launch_wrapper(installation: LinuxClientInstallation, proxy_url: str) -> None:
    """Give the proxy to a launcher's wrapper, which is added later if it isn't there yet."""
    if installation.key not in launch_wrapper.WRAPPED_LAUNCHERS:
        return
    launch_wrapper.proxy_file.publish(
        installation.key, installation.app_id, proxy_url, _guest_proxy_lines(proxy_url)
    )
    if not launch_wrapper.is_installed(installation.key, launcher_settings_path(installation)):
        log_buffer.log(
            'Launcher', f'{installation.display_name} has no Fleasion launch wrapper yet'
        )
        launch_wrapper.pending.add(installation.key)


def set_linux_client_env_proxy_override(  # ruff: ignore[too-many-return-statements]
    proxy_url: str,
    *,
    client_key: str | None = None,
    ca_cert_path: Path | None = None,
    sober_native_keylog: bool = False,
) -> bool:
    """Arm Env Proxy for exactly one selected Linux client."""
    # Retained for call-site compatibility; registered clients currently need
    # no client-specific certificate-bundle preparation here.
    _ = ca_cert_path
    installation = (
        _installation_for_client_key(client_key)
        if client_key is not None
        else get_selected_linux_client_installation()
    )
    if installation is None:
        log_buffer.log('Launcher', 'Cannot arm Linux Env Proxy: selected client not installed')
        return False
    previous_key = _active_linux_proxy_client_key or _read_linux_proxy_override_state()
    if previous_key not in {None, installation.key} and not clear_linux_client_env_proxy_override(
        client_key=previous_key
    ):
        log_buffer.log(
            'Launcher',
            f'Refusing to arm {installation.display_name} while the prior Fleasion '
            f'override for {previous_key} could not be cleared',
        )
        return False

    if installation.client.runtime in {LinuxClientRuntime.ROSEMARY, LinuxClientRuntime.NATIVE}:
        if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
            if not _clear_rosemary_launcher_overrides():
                return False
            if installation.stud_managed and not installation.stud_command:
                log_buffer.log('Launcher', 'Stud launcher not available; cannot arm proxy')
                return False
            log_buffer.log(
                'Launcher', f'{installation.display_name} Env Proxy armed for new Player launches'
            )
            globals()['_active_rosemary_proxy_url'] = proxy_url
        else:
            globals()['_active_native_proxy_url'] = proxy_url
            log_buffer.log(
                'Launcher', f'{installation.display_name} Env Proxy armed for native launches'
            )
        _publish_to_launch_wrapper(installation, proxy_url)
        _set_active_linux_proxy_client_key(installation.key)
        return True

    proxy_env = _proxy_environment_for_installation(
        installation,
        proxy_url,
    )

    flatpak = shutil.which('flatpak')
    if not flatpak:
        log_buffer.log(
            'Launcher',
            f'Cannot arm {installation.display_name} Env Proxy: flatpak command not found',
        )
        return False
    keylog_path: Path | None = None
    if sober_native_keylog and installation.key == SOBER_CLIENT.key:
        keylog_path = _prepare_sober_keylog(flatpak)
        if keylog_path is None:
            return False
        proxy_env['SSLKEYLOGFILE'] = str(keylog_path)
    try:
        result = _standard_user_run(
            [
                flatpak,
                'override',
                '--user',
                *(f'--env={key}={value}' for key, value in proxy_env.items()),
                installation.app_id,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if keylog_path is not None:
            sober_bootstrap_keys.clear(keylog_path, SOBER_NATIVE_KEYLOG_OVERRIDE_STATE)
        log_buffer.log('Launcher', f'Could not arm {installation.display_name} Env Proxy: {exc}')
        return False
    if result.returncode != 0:
        if keylog_path is not None:
            sober_bootstrap_keys.clear(keylog_path, SOBER_NATIVE_KEYLOG_OVERRIDE_STATE)
        detail = (result.stderr or result.stdout).strip()
        log_buffer.log(
            'Launcher',
            f'Could not arm {installation.display_name} Env Proxy'
            + (f': {detail}' if detail else ''),
        )
        return False
    _publish_to_launch_wrapper(installation, proxy_url)
    _set_active_linux_proxy_client_key(installation.key)
    _write_linux_proxy_override_state(installation.key)
    log_buffer.log(
        'Launcher', f'Armed {installation.display_name} Env Proxy for normal browser launches'
    )
    return True


def clear_linux_client_env_proxy_override(  # ruff: ignore[too-many-return-statements]
    *, client_key: str | None = None
) -> bool:
    """Clear only the exact client environment names managed by Fleasion."""
    persisted_key = _read_linux_proxy_override_state()
    key = client_key or _active_linux_proxy_client_key or persisted_key
    if key is None:
        return True
    launch_wrapper.proxy_file.withdraw()
    if key in ROSEMARY_CLIENT_KEYS:
        if not _clear_rosemary_launcher_overrides():
            return False
        globals()['_active_rosemary_proxy_url'] = None
        if _active_linux_proxy_client_key == key:
            _set_active_linux_proxy_client_key(None)
        return True
    try:
        client = get_linux_client(key)
    except ValueError:
        return False

    # What was armed decides what to clear, as the client may be uninstalled by now
    native_armed = _active_linux_proxy_client_key == key and _active_native_proxy_url is not None
    if native_armed:
        globals()['_active_native_proxy_url'] = None
        _set_active_linux_proxy_client_key(None)
    if client.runtime is LinuxClientRuntime.NATIVE or (native_armed and persisted_key != key):
        return True

    names = client.proxy_environment_names
    restoration: str | None = None
    if key == LinuxClientKey.SOBER:
        try:
            restoration = sober_bootstrap_keys.restore_option(
                sober_bootstrap_keys.native_keylog_path(), SOBER_NATIVE_KEYLOG_OVERRIDE_STATE
            )
        except (ValueError, TypeError) as exc:
            log_buffer.log('Launcher', f'Cannot restore Sober TLS key-log override: {exc}')
            return False
    flatpak = shutil.which('flatpak')
    if not flatpak:
        log_buffer.log(
            'Launcher',
            f'Cannot disarm {client.display_name} Env Proxy: flatpak command not found',
        )
        return False
    try:
        result = _standard_user_run(
            [
                flatpak,
                'override',
                '--user',
                *(f'--unset-env={name}' for name in names),
                *([restoration] if restoration is not None else []),
                client.app_id,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Launcher', f'Could not disarm {client.display_name} Env Proxy: {exc}')
        return False
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        log_buffer.log(
            'Launcher',
            f'Could not disarm {client.display_name} Env Proxy' + (f': {detail}' if detail else ''),
        )
        return False
    if key == LinuxClientKey.SOBER and not sober_bootstrap_keys.clear(
        sober_bootstrap_keys.native_keylog_path(), SOBER_NATIVE_KEYLOG_OVERRIDE_STATE
    ):
        log_buffer.log('Launcher', 'Sober private TLS key log could not be cleaned up')
        return False
    if _active_linux_proxy_client_key == key:
        _set_active_linux_proxy_client_key(None)
    if _read_linux_proxy_override_state() == key:
        _write_linux_proxy_override_state(None)
    log_buffer.log('Launcher', f'Disarmed {client.display_name} Env Proxy')
    return True


def _read_sober_override(flatpak: str) -> str | None:
    """Return Flatpak's user override for Sober, or None when it can't be read."""
    try:
        result = _standard_user_run(
            [flatpak, 'override', '--user', '--show', SOBER_APP_ID],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Launcher', f'Cannot inspect Sober TLS key-log override: {exc}')
        return None
    if result.returncode != 0:
        log_buffer.log('Launcher', 'Cannot inspect Sober TLS key-log override')
        return None
    return result.stdout


def _prepare_sober_keylog(flatpak: str) -> Path | None:
    """Create Sober's private key log, remembering the user's own setting."""
    override = _read_sober_override(flatpak)
    if override is None:
        return None
    path = sober_bootstrap_keys.native_keylog_path()
    previous = sober_bootstrap_keys.previous_keylog_override(override, path)
    if not sober_bootstrap_keys.arm(path, SOBER_NATIVE_KEYLOG_OVERRIDE_STATE, previous):
        log_buffer.log('Launcher', 'Cannot prepare a private Sober TLS key log')
        return None
    return path


def _remove_unrecorded_sober_keylog() -> None:
    """Turn off a key log that an earlier Fleasion left on without a record of it."""
    flatpak = shutil.which('flatpak')
    if not flatpak or not SOBER_FLATPAK_ROOT.is_dir():
        return
    override = _read_sober_override(flatpak)
    path = sober_bootstrap_keys.native_keylog_path()
    if override is None or sober_bootstrap_keys.keylog_override(override) != str(path):
        return
    try:
        result = _standard_user_run(
            [flatpak, 'override', '--user', '--unset-env=SSLKEYLOGFILE', SOBER_APP_ID],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            log_buffer.log('Launcher', 'Could not turn off a leftover Sober TLS key log')
            return
        path.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Launcher', f'Could not turn off a leftover Sober TLS key log: {exc}')
        return
    log_buffer.log('Launcher', 'Turned off a leftover Sober TLS key log')


def arm_sober_native_keylog_override() -> bool:
    """Enable only Sober TLS key logging for Hosts File interception.

    This must not enable HTTP_PROXY or otherwise modify the client's existing
    proxy environment. Ownership of SSLKEYLOGFILE is tracked separately and
    restored on shutdown or crash recovery.
    """
    flatpak = shutil.which('flatpak')
    if not flatpak:
        log_buffer.log('Launcher', 'Cannot arm Sober TLS key logging: flatpak not found')
        return False
    keylog_path = _prepare_sober_keylog(flatpak)
    if keylog_path is None:
        return False

    try:
        result = _standard_user_run(
            [
                flatpak,
                'override',
                '--user',
                f'--env=SSLKEYLOGFILE={keylog_path}',
                SOBER_APP_ID,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        sober_bootstrap_keys.clear(keylog_path, SOBER_NATIVE_KEYLOG_OVERRIDE_STATE)
        log_buffer.log('Launcher', f'Cannot arm Sober TLS key logging: {exc}')
        return False
    if result.returncode != 0:
        sober_bootstrap_keys.clear(keylog_path, SOBER_NATIVE_KEYLOG_OVERRIDE_STATE)
        detail = (result.stderr or result.stdout).strip()
        log_buffer.log(
            'Launcher',
            'Cannot arm Sober TLS key logging' + (f': {detail}' if detail else ''),
        )
        return False
    log_buffer.log('Launcher', 'Armed Sober native TLS key logging for Hosts mode')
    return True


def clear_sober_native_keylog_override() -> bool:  # ruff: ignore[too-many-return-statements]
    """Restore only a Fleasion-owned Sober SSLKEYLOGFILE override."""
    try:
        restoration = sober_bootstrap_keys.restore_option(
            sober_bootstrap_keys.native_keylog_path(), SOBER_NATIVE_KEYLOG_OVERRIDE_STATE
        )
    except (ValueError, TypeError) as exc:
        log_buffer.log('Launcher', f'Cannot restore Sober TLS key log: {exc}')
        return False
    if restoration is None:
        return True
    flatpak = shutil.which('flatpak')
    if not flatpak:
        log_buffer.log('Launcher', 'Cannot restore Sober TLS key log: flatpak not found')
        return False
    try:
        result = _standard_user_run(
            [flatpak, 'override', '--user', restoration, SOBER_APP_ID],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Launcher', f'Cannot restore Sober TLS key log: {exc}')
        return False
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        log_buffer.log('Launcher', 'Cannot restore Sober TLS key log: ' + detail)
        return False
    keylog_path = sober_bootstrap_keys.native_keylog_path()
    if not sober_bootstrap_keys.clear(keylog_path, SOBER_NATIVE_KEYLOG_OVERRIDE_STATE):
        log_buffer.log('Launcher', f'Cannot clean private Sober TLS key log: {keylog_path}')
        return False
    log_buffer.log('Launcher', 'Restored Sober native TLS key log after Hosts mode')
    return True


def recover_stale_linux_client_env_proxy_override() -> bool:
    """Clear a persisted Env Proxy override left by an earlier Fleasion process."""
    if _active_linux_proxy_client_key is not None:
        return True
    if not _clear_rosemary_launcher_overrides():
        return False
    key = _read_linux_proxy_override_state()
    if key is not None:
        log_buffer.log('Launcher', f'Recovering stale Linux Env Proxy override for {key}')
        if not clear_linux_client_env_proxy_override(client_key=key):
            return False
    if (
        SOBER_NATIVE_KEYLOG_OVERRIDE_STATE.exists()
        or SOBER_NATIVE_KEYLOG_OVERRIDE_STATE.is_symlink()
    ):
        log_buffer.log('Launcher', 'Recovering stale Sober native TLS key-log override')
        return clear_sober_native_keylog_override()
    _remove_unrecorded_sober_keylog()
    return True


def set_sober_env_proxy_override(proxy_url: str) -> bool:
    """Backward-compatible explicit Sober override helper."""
    return set_linux_client_env_proxy_override(proxy_url, client_key=LinuxClientKey.SOBER)


def clear_sober_env_proxy_override() -> bool:
    """Backward-compatible explicit Sober override cleanup helper."""
    return clear_linux_client_env_proxy_override(client_key=LinuxClientKey.SOBER)


def _set_default_roblox_uri_handler(desktop_id: str) -> bool:
    """Set the user-session handler for Roblox URI schemes."""
    xdg_mime = shutil.which('xdg-mime')
    if not xdg_mime:
        log_buffer.log('DesktopIntegration', 'xdg-mime not found; Roblox URI handler unchanged')
        return False

    ok = True
    env = _host_subprocess_env()
    env['HOME'] = str(USER_HOME)
    for scheme in _ROBLOX_URI_SCHEMES:
        try:
            result = _run_subprocess(
                [xdg_mime, 'default', desktop_id, scheme],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log_buffer.log(
                'DesktopIntegration',
                f'Failed to set the {scheme} handler to {desktop_id}: {exc}',
            )
            ok = False
            continue
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            log_buffer.log(
                'DesktopIntegration',
                f'Failed to set the {scheme} handler to {desktop_id}'
                + (f': {detail}' if detail else ''),
            )
            ok = False
    return ok


def _restore_linux_roblox_uri_handler() -> bool:
    """Restore the selected client only when Fleasion owns a Roblox scheme."""
    xdg_mime = shutil.which('xdg-mime')
    if not xdg_mime:
        log_buffer.log('DesktopIntegration', 'xdg-mime not found; Roblox URI handler unchanged')
        return False

    env = _host_subprocess_env()
    env['HOME'] = str(USER_HOME)
    fleasion_handler_detected = False
    for scheme in _ROBLOX_URI_SCHEMES:
        try:
            result = _run_subprocess(
                [xdg_mime, 'query', 'default', scheme],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log_buffer.log('DesktopIntegration', f'Failed to query the {scheme} handler: {exc}')
            continue
        if result.returncode != 0:
            continue
        if result.stdout.strip() in _FLEASION_ROBLOX_URI_HANDLER_IDS:
            fleasion_handler_detected = True

    if not fleasion_handler_detected:
        return False
    selected = get_selected_linux_client_installation()
    if selected is None:
        log_buffer.log(
            'DesktopIntegration',
            'Roblox URI handler was not restored because no selected client is installed',
        )
        return False
    return _set_default_roblox_uri_handler(selected.desktop_id)


def restore_linux_roblox_uri_handler() -> bool:
    """Restore the selected client's Roblox URI handler when Fleasion owns it."""
    return _restore_linux_roblox_uri_handler()


def _find_project_root() -> Path | None:
    check = Path(__file__).resolve().parent
    for _ in range(8):
        if (check / 'pyproject.toml').is_file() and (check / 'src/fleasion/__main__.py').is_file():
            return check
        if check.parent == check:
            break
        check = check.parent
    return None


def _copy_linux_app_payload() -> tuple[Path | None, Path | None]:
    """Copy frozen Linux app payload into the per-user install directory.

    Source/development launches do not have a self-contained binary to copy, so
    they keep running from the checkout. Frozen builds are copied so the desktop
    entry does not point at a Downloads/tmp path that can disappear.
    """
    if not getattr(sys, 'frozen', False):
        return None, None

    source = Path(sys.executable).resolve()
    if source.is_relative_to(Path('/nix/store')):
        log_buffer.log(
            'App',
            'Linux desktop integration detected a Nix store executable; using it directly instead of copying a stale per-user binary',
        )
        return None, None

    LINUX_INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    installed_app = LINUX_INSTALLED_APP_PATH
    if source != installed_app.resolve():
        shutil.copy2(source, installed_app)
    installed_app.chmod(0o755)

    installed_icon: Path | None = None
    icon_path = get_icon_path()
    if icon_path is not None and icon_path.is_file():
        installed_icon = LINUX_INSTALLED_ICON_PATH
        if icon_path.resolve() != installed_icon.resolve():
            shutil.copy2(icon_path, installed_icon)
        installed_icon.chmod(0o644)

    return installed_app, installed_icon


def _linux_app_launch_command(
    installed_app: Path | None = None,
) -> tuple[list[str], Path | None]:
    """Return the normal-user command that a privileged wrapper should run."""
    if installed_app is not None:
        return [str(installed_app)], installed_app.parent

    if getattr(sys, 'frozen', False):
        return [sys.executable], Path(sys.executable).parent

    project = _find_project_root()
    if project is not None:
        return [sys.executable, '-m', 'fleasion'], project

    return [sys.executable, '-m', 'fleasion'], None


def _write_executable_script(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    path.chmod(0o755)


def install_desktop_entries() -> DesktopInstallResult:
    """Install the Linux desktop launcher.

    The installed application entry starts Fleasion as the interactive user.
    Linux/Sober interception starts a small pkexec helper only for /etc/hosts
    and the privileged port-443 relay, keeping the Qt GUI in the user session.
    Legacy non-admin/read-only desktop entries are removed so menus only expose
    the supported proxy-capable launcher.
    """
    installed_app, installed_icon = _copy_linux_app_payload()
    command, working_dir = _linux_app_launch_command(installed_app)
    command_literal = ' '.join(shlex.quote(part) for part in command)
    working_dir_literal = shlex.quote(str(working_dir)) if working_dir is not None else ''
    pythonpath = (
        ''
        if working_dir is None
        else f'export PYTHONPATH={shlex.quote(str(working_dir / "src"))}${{PYTHONPATH:+:$PYTHONPATH}}\n'
    )

    launcher = f"""#!/bin/sh
set -eu
export FLEASION_USER_HOME={shlex.quote(str(USER_HOME))}
{pythonpath}{f'cd {working_dir_literal}' if working_dir is not None else ':'}
exec {command_literal} "$@"
"""
    _write_executable_script(LINUX_LAUNCHER_PATH, launcher)

    icon_path = installed_icon or get_icon_path()
    icon_line = (
        f'Icon={entry_string(str(icon_path))}\n' if icon_path is not None else 'Icon=fleasion\n'
    )
    desktop_entry = (
        '[Desktop Entry]\n'
        'Type=Application\n'
        f'Name={APP_METADATA.name}\n'
        'Comment=Roblox asset interceptor and replacer for Sober\n'
        f'Exec={exec_argument(str(LINUX_LAUNCHER_PATH))}\n'
        f'{icon_line}'
        'Terminal=false\n'
        'Categories=Game;Utility;\n'
        'StartupNotify=true\n'
    )
    LINUX_APPLICATIONS_DIR.mkdir(parents=True, exist_ok=True)
    LINUX_DESKTOP_ENTRY_PATH.write_text(desktop_entry, encoding='utf-8')
    LINUX_DESKTOP_ENTRY_PATH.chmod(0o644)

    removed: list[str] = []
    for path in LINUX_DEPRECATED_DESKTOP_ENTRY_PATHS:
        if path.exists():
            path.unlink()
            removed.append(str(path))

    update_desktop = shutil.which('update-desktop-database')
    if update_desktop:
        _run_subprocess(
            [update_desktop, str(LINUX_APPLICATIONS_DIR)],
            capture_output=True,
            timeout=10,
        )

    roblox_uri_handler_restored = _restore_linux_roblox_uri_handler()

    return {
        'desktop_entry': str(LINUX_DESKTOP_ENTRY_PATH),
        'launcher': str(LINUX_LAUNCHER_PATH),
        'installed_app': str(installed_app) if installed_app is not None else None,
        'installed_icon': str(installed_icon) if installed_icon is not None else None,
        'removed_deprecated_entries': removed,
        # Keep the old result key for callers while exposing the generic name.
        'sober_uri_handler_restored': roblox_uri_handler_restored,
        'roblox_uri_handler_restored': roblox_uri_handler_restored,
    }


def open_folder(path: Path) -> bool:
    """Open a folder in the user's file manager."""
    path.mkdir(parents=True, exist_ok=True)
    return _open_with_desktop_handler(str(path), 'folder')


def show_message_box(title: str, message: str, icon: int = 0x40) -> None:
    """Show a simple Linux desktop notification/dialog when available."""
    del icon  # Linux desktop notifications do not use the Windows icon value
    zenity = shutil.which('zenity')
    if zenity is None:
        log_buffer.log('UI', f'{title}: {message}')
        return
    try:
        _run_subprocess(
            [zenity, '--info', '--title', title, '--text', message],
            timeout=10,
        )
    except OSError, subprocess.SubprocessError:
        log_buffer.log('UI', f'{title}: {message}')
