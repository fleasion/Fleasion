"""Registry and discovery for supported Linux Roblox clients.

Sober, Mocktail, Nightcap, Nightcap Mac and Cordial support Flatpak metadata and app-scoped
proxy settings. All but Sober can also be installed natively, with their folders
in the user's XDG ones.

Quadra, Nutmeg and Stud each start their own copy of macOS Roblox through
Rosemary, so each one is a client with its own bundle and prefix. A bundle none
of them manages, found running or set by the user, belongs to the plain
Rosemary client.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict, Unpack

from fleasion.utils.formats.json_types import as_json_object
from libfleasion import keyscan

from .client_keys import ROSEMARY_CLIENT_KEYS, LinuxClientKey, LinuxClientRuntime
from .clients import nutmeg, quadra
from .clients.rosemary import (
    RosemaryLauncher,
    RosemaryPrefix,
    desktop_entry_command,
    executable_file,
    launcher_folders,
    player_bundle,
    prefix_from_environment,
    process_prefix,
)
from .clients.stud import (
    STUD_APP_ID,
    StudSource,
    discover_running_stud_source,
    discover_stud_sources,
    stud_data_root_for_bundle,
)
from .flatpak_cli import flatpak_app_installed
from .proc_table import ProcEntry, proc_entries, process_executable, runs_executable

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Iterable,
        Mapping,
        Sequence,
    )


class CommandRunner(Protocol):
    def __call__(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        capture_output: bool,
        text: Literal[True],
        timeout: float,
    ) -> subprocess.CompletedProcess[str]: ...


class _QueryHandlerKwargs(TypedDict, total=False):
    home: str | Path | None
    environ: Mapping[str, str] | None
    which: Callable[[str], str | None] | None
    run: CommandRunner | None


def _command_runner(run: CommandRunner | None) -> CommandRunner:
    if run is None:
        return subprocess.run
    return run


ROBLOX_URI_SCHEMES = (
    'x-scheme-handler/roblox',
    'x-scheme-handler/roblox-player',
)


def _resolved(path: str | Path) -> Path:
    try:
        return Path(path).expanduser().resolve(strict=False)
    except OSError:
        return Path(path).expanduser().absolute()


def _is_within(path: str | Path, root: str | Path) -> bool:
    try:
        _resolved(path).relative_to(_resolved(root))
    except ValueError:
        return False
    return True


def _home_path(home: str | Path | None, environ: Mapping[str, str]) -> Path:
    if home is not None:
        return _resolved(home)
    configured = environ.get('HOME', '').strip()
    return _resolved(configured) if configured else _resolved(Path.home())


@dataclass(frozen=True, slots=True)
class LinuxClientDescriptor:
    """Static identity and capabilities for one Linux client."""

    key: LinuxClientKey
    display_name: str
    app_id: str
    desktop_ids: tuple[str, ...]
    xdg_namespace: str
    process_names: tuple[str, ...]
    engine_process_names: tuple[str, ...]
    cgroup_marker: str
    config_filename: str
    resource_relative_paths: tuple[Path, ...]
    storage_db_relative_path: Path | None = None
    cache_storage_relative_path: Path | None = None
    proxy_environment_names: tuple[str, ...] = ()
    proxy_passthrough_hosts: frozenset[str] = frozenset()
    clientsettings_route_delay_seconds: float = 0.0
    runtime: LinuxClientRuntime = LinuxClientRuntime.FLATPAK

    @property
    def desktop_id(self) -> str:
        return self.desktop_ids[0] if self.desktop_ids else ''

    def paths(
        self,
        *,
        home: str | Path | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> LinuxClientPaths:
        """Resolve the host-visible native or Flatpak paths for this descriptor."""
        environment = os.environ if environ is None else environ
        resolved_home = _home_path(home, environment)
        native, sandbox = launcher_folders(resolved_home, environment, self.app_id)
        folders = native if self.runtime is LinuxClientRuntime.NATIVE else sandbox
        config_root = folders.config / self.xdg_namespace
        own_data = folders.data / self.xdg_namespace
        data_root = (
            own_data / 'android' / 'data'
            if self.key in {LinuxClientKey.MOCKTAIL, LinuxClientKey.NIGHTCAP}
            else own_data
        )
        cache_root = folders.cache / self.xdg_namespace
        return LinuxClientPaths(
            client=self,
            home=resolved_home,
            flatpak_root=folders.data.parent if folders.flatpak else own_data,
            config_root=config_root,
            data_root=data_root,
            cache_root=cache_root,
            config_file=config_root / self.config_filename,
            resource_roots=(
                (own_data / 'asset_overlay',)
                if self.key is LinuxClientKey.NIGHTCAP
                else (config_root / 'overlay',)
                if self.key is LinuxClientKey.CORDIAL
                else tuple(data_root / relative for relative in self.resource_relative_paths)
            ),
            storage_db=(
                data_root / self.storage_db_relative_path
                if self.storage_db_relative_path is not None
                else None
            ),
            cache_storage_dir=(
                cache_root / self.cache_storage_relative_path
                if self.cache_storage_relative_path is not None
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class LinuxClientPaths:
    """Host-visible paths for one concrete Linux client installation."""

    client: LinuxClientDescriptor
    home: Path
    flatpak_root: Path
    config_root: Path
    data_root: Path
    cache_root: Path
    config_file: Path
    resource_roots: tuple[Path, ...]
    storage_db: Path | None
    cache_storage_dir: Path | None

    def existing_resource_roots(self) -> tuple[Path, ...]:
        return tuple(root for root in self.resource_roots if root.is_dir())

    def owns_resource_path(self, path: str | Path) -> bool:
        return any(_is_within(path, root) for root in self.resource_roots)


@dataclass(frozen=True, slots=True)
class LinuxClientInstallation:
    """A detected descriptor paired with its launcher and resolved paths."""

    client: LinuxClientDescriptor
    paths: LinuxClientPaths
    executable: Path | None
    app_bundle: Path | None = None
    desktop_launcher: bool = False
    stud_command: tuple[str, ...] = ()

    running_prefix: RosemaryPrefix | None = None
    """Prefix the running Player was started with, whatever the settings say now."""

    prefix_override: Path | None = None
    """Prefix the user chose in Fleasion, which outranks the launcher's own."""

    flatpak_config: Path | None = None
    """The launcher's settings file, only when it runs from a Flatpak."""

    @property
    def key(self) -> LinuxClientKey:
        return self.client.key

    @property
    def display_name(self) -> str:
        return self.client.display_name

    @property
    def quadra_launcher(self) -> bool:
        return self.key is LinuxClientKey.QUADRA

    @property
    def stud_managed(self) -> bool:
        return self.key is LinuxClientKey.STUD

    @property
    def app_id(self) -> str:
        return self.client.app_id

    @property
    def desktop_id(self) -> str:
        return self.client.desktop_id

    def launch_command(  # ruff: ignore[too-many-return-statements]
        self, uri: str | None = None, *, require_inherited_environment: bool = False
    ) -> list[str] | None:
        if self.client.runtime is LinuxClientRuntime.ROSEMARY:
            if self.stud_managed:
                if not self.stud_command:
                    return None
                # Stud owns updates, its prefix and its running Rosemary child
                return [*self.stud_command, uri] if uri else [*self.stud_command, '--roblox']
            # gtk-launch may activate the desktop handler through D-Bus, where
            # Fleasion's per-launch proxy variables are not inherited. Quadra
            # and Nutmeg also get them from their launch wrapper, so Nutmeg can
            # still use it when there is nothing to start directly. Quadra
            # always does, as it applies its own settings and mods
            startable = self.executable is not None and self.app_bundle is not None
            if self.quadra_launcher or (
                self.desktop_launcher and not (require_inherited_environment and startable)
            ):
                launcher = shutil.which('gtk-launch')
                if launcher is not None and self.desktop_launcher:
                    command = [launcher, self.desktop_id.removesuffix('.desktop')]
                    if uri:
                        command.append(uri)
                    return command
            if self.executable is None or self.app_bundle is None:
                return None
            command = [str(self.executable), 'run', str(self.app_bundle)]
        elif self.client.runtime is LinuxClientRuntime.NATIVE:
            if self.executable is None:
                return None
            command = [str(self.executable)]
        else:
            if self.executable is None:
                return None
            command = [str(self.executable), 'run', self.app_id]
        if not uri and self.key is LinuxClientKey.NIGHTCAP_MAC:
            # Without a link it opens its own launcher rather than Roblox
            command.append('--play')
        if uri:
            if self.client.runtime is LinuxClientRuntime.ROSEMARY:
                command.extend(('-protocolString', uri))
            elif self.client.runtime is LinuxClientRuntime.NATIVE:
                if self.key is LinuxClientKey.CORDIAL:
                    command.append(uri)
                else:
                    command.extend(('--launch-uri', uri))
            else:
                command.append(uri)
        return command


SOBER_CLIENT = LinuxClientDescriptor(
    key=LinuxClientKey.SOBER,
    display_name='Sober',
    app_id='org.vinegarhq.Sober',
    desktop_ids=('org.vinegarhq.Sober.desktop',),
    xdg_namespace='sober',
    process_names=('sober', 'Sober', 'org.vinegarhq.Sober'),
    engine_process_names=('Main',),
    cgroup_marker='app-flatpak-org.vinegarhq.Sober',
    config_filename='config.json',
    resource_relative_paths=(Path('asset_overlay'), Path('exe')),
    storage_db_relative_path=Path('appData/rbx-storage.db'),
    cache_storage_relative_path=Path('rbx-storage'),
    proxy_environment_names=(
        'ALL_PROXY',
        'HTTPS_PROXY',
        'HTTP_PROXY',
        'all_proxy',
        'https_proxy',
        'http_proxy',
        'NO_PROXY',
        'no_proxy',
    ),
    proxy_passthrough_hosts=frozenset({'sober.vinegarhq.org', 'raw.githubusercontent.com'}),
    clientsettings_route_delay_seconds=30.0,
)

MOCKTAIL_CLIENT = LinuxClientDescriptor(
    key=LinuxClientKey.MOCKTAIL,
    display_name='Mocktail',
    app_id='space.bigrat.mocktail',
    desktop_ids=('space.bigrat.mocktail.desktop',),
    xdg_namespace='mocktail',
    process_names=('mocktail',),
    engine_process_names=('Main',),
    cgroup_marker='app-flatpak-space.bigrat.mocktail',
    config_filename='config.yaml',
    # Payloads are managed/versioned by Mocktail and must not be edited as
    # though they were Sober's writable asset overlay.
    resource_relative_paths=(),
    storage_db_relative_path=Path('files/appData/rbx-storage.db'),
    cache_storage_relative_path=Path('android/rbx-storage'),
    proxy_environment_names=(
        'ALL_PROXY',
        'HTTPS_PROXY',
        'HTTP_PROXY',
        'all_proxy',
        'https_proxy',
        'http_proxy',
        'NO_PROXY',
        'no_proxy',
    ),
)


NIGHTCAP_CLIENT = LinuxClientDescriptor(
    key=LinuxClientKey.NIGHTCAP,
    display_name='Nightcap',
    app_id='io.github.CoderDayton.nightcap',
    desktop_ids=('io.github.CoderDayton.nightcap.desktop',),
    xdg_namespace='mocktail',
    process_names=('mocktail',),
    engine_process_names=('Main',),
    cgroup_marker='app-flatpak-io.github.CoderDayton.nightcap',
    config_filename='config.yaml',
    resource_relative_paths=(),
    storage_db_relative_path=Path('files/appData/rbx-storage.db'),
    cache_storage_relative_path=Path('android/rbx-storage'),
    proxy_environment_names=MOCKTAIL_CLIENT.proxy_environment_names,
)

NIGHTCAP_MAC_APPIMAGE_DESKTOP_ID = 'io.github.CoderDayton.nightcap-mac.appimage.desktop'
NIGHTCAP_MAC_CLIENT = LinuxClientDescriptor(
    key=LinuxClientKey.NIGHTCAP_MAC,
    display_name='Nightcap Mac',
    app_id='io.github.CoderDayton.nightcap-mac',
    desktop_ids=('io.github.CoderDayton.nightcap-mac.desktop', NIGHTCAP_MAC_APPIMAGE_DESKTOP_ID),
    xdg_namespace='nightcap',
    process_names=('nightcap',),
    engine_process_names=('nightcap',),
    cgroup_marker='app-flatpak-io.github.CoderDayton.nightcap-mac',
    config_filename='config.yaml',
    # Laid out like the Resources folder of Roblox and read in place of it
    resource_relative_paths=(Path('mods/files'),),
    cache_storage_relative_path=Path('player/rbx-storage'),
    # These win over its own settings, which can't hold a fixed proxy and the system's at once
    proxy_environment_names=(
        'NIGHTCAP_HTTP_PROXY_SCHEME',
        'NIGHTCAP_HTTP_PROXY_HOST',
        'NIGHTCAP_HTTP_PROXY_PORT',
        'NIGHTCAP_USE_SYSTEM_PROXY',
    ),
)

CORDIAL_CLIENT = LinuxClientDescriptor(
    key=LinuxClientKey.CORDIAL,
    display_name='Cordial',
    app_id='io.github.luohoa97.Cordial',
    desktop_ids=('io.github.luohoa97.Cordial.desktop',),
    xdg_namespace='cordial',
    process_names=('cordial-run',),
    engine_process_names=('cordial-run',),
    cgroup_marker='app-flatpak-io.github.luohoa97.Cordial',
    config_filename='shell.json',
    # Cordial's game storage/flags belong to individual named profiles
    # Never treat its build store or profiles as disposable shared cache
    resource_relative_paths=(),
    proxy_environment_names=MOCKTAIL_CLIENT.proxy_environment_names,
)


def _rosemary_client(
    key: LinuxClientKey, display_name: str, app_id: str, desktop_ids: tuple[str, ...]
) -> LinuxClientDescriptor:
    return LinuxClientDescriptor(
        key=key,
        display_name=display_name,
        app_id=app_id,
        desktop_ids=desktop_ids,
        xdg_namespace=key.value,
        process_names=('rosemary',),
        engine_process_names=('rosemary',),
        cgroup_marker='',
        config_filename='',
        resource_relative_paths=(),
        runtime=LinuxClientRuntime.ROSEMARY,
    )


QUADRA_CLIENT = _rosemary_client(
    LinuxClientKey.QUADRA,
    'Quadra',
    quadra.QUADRA_APP_ID,
    # Only the link handler launches Roblox, but older versions registered others
    (
        quadra.QUADRA_LINKS_DESKTOP_ID,
        f'{quadra.QUADRA_APP_ID}.Roblox.desktop',
        f'{quadra.QUADRA_APP_ID}.desktop',
    ),
)
NUTMEG_CLIENT = _rosemary_client(
    LinuxClientKey.NUTMEG, 'Nutmeg', nutmeg.NUTMEG_APP_ID, (nutmeg.NUTMEG_DESKTOP_ID,)
)
STUD_CLIENT = _rosemary_client(
    LinuxClientKey.STUD,
    'Stud',
    STUD_APP_ID,
    (f'{STUD_APP_ID}.desktop', f'{STUD_APP_ID}.player.desktop'),
)
ROSEMARY_CLIENT = _rosemary_client(LinuxClientKey.ROSEMARY, 'Rosemary', 'rosemary', ())

LINUX_CLIENTS = (
    SOBER_CLIENT,
    QUADRA_CLIENT,
    NUTMEG_CLIENT,
    STUD_CLIENT,
    ROSEMARY_CLIENT,
    MOCKTAIL_CLIENT,
    NIGHTCAP_CLIENT,
    NIGHTCAP_MAC_CLIENT,
    CORDIAL_CLIENT,
)
LINUX_CLIENTS_BY_KEY: Mapping[str, LinuxClientDescriptor] = MappingProxyType(
    {client.key: client for client in LINUX_CLIENTS}
)


def get_linux_client(key: str) -> LinuxClientDescriptor:
    normalized = str(key).strip().casefold()
    try:
        return LINUX_CLIENTS_BY_KEY[normalized]
    except KeyError as exc:
        choices = ', '.join(LINUX_CLIENTS_BY_KEY)
        msg = f'unknown Linux client {key!r}; expected one of: {choices}'
        raise ValueError(msg) from exc


def _flatpak_probe_env(
    environ: Mapping[str, str],
    *,
    home: Path,
) -> dict[str, str]:
    """Return a host-tool environment without PyInstaller's private libraries."""
    env = dict(environ)
    env['HOME'] = str(home)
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
        try:
            bundle_path = Path(bundle_root).resolve()
            entries = [
                entry
                for entry in library_path.split(os.pathsep)
                if entry and Path(entry).resolve() != bundle_path
            ]
        except OSError:
            entries = []
        if entries:
            env['LD_LIBRARY_PATH'] = os.pathsep.join(entries)
        else:
            env.pop('LD_LIBRARY_PATH', None)
    return env


def _flatpak_info_succeeds(
    executable: str | Path | None,
    app_id: str,
    run: CommandRunner | None,
    *,
    env: Mapping[str, str],
) -> bool:
    if executable is None:
        return False

    # The Roblox monitor polls this twice a second, so reuse recent answers
    if run is None:
        return flatpak_app_installed(executable, app_id, env=env)

    try:
        result = run(
            [str(executable), 'info', app_id],
            env=dict(env),
            capture_output=True,
            text=True,
            timeout=5,
        )
    except OSError, subprocess.SubprocessError:
        return False
    return result.returncode == 0


@dataclass(frozen=True, slots=True)
class RosemarySession:
    """A running macOS Roblox Player, excluding Rosemary Studio and helpers."""

    pid: int
    bundle: Path
    launcher: Path
    start_ticks: int


def _read_rosemary_candidate_cmdline(process: Path) -> bytes | None:
    """Reject unrelated argv prefixes without reading all of their metadata."""
    with (process / 'cmdline').open('rb') as stream:
        preview = stream.read(512)
        if not preview:
            return None
        # Do not filter on comm: Rosemary's guest can rename that field
        if b'\0' in preview and preview.split(b'\0', 1)[0].rsplit(b'/', 1)[-1] != b'rosemary':
            return None
        if process.stat().st_uid != os.getuid():
            return None
        return preview + stream.read()


def _rosemary_launch_target(argv: list[str]) -> str | None:
    """Return the guest target for explicit `run` and implicit app launches."""
    if len(argv) < 2 or Path(argv[0]).name != 'rosemary':
        return None
    args = argv[2:] if argv[1] == 'run' else argv[1:]
    return next((arg for arg in args if not arg.startswith('-')), None)


def rosemary_player_bundle_from_argv(argv: list[str]) -> Path | None:
    """Resolve only a verified Player launch target, never a helper command."""
    target = _rosemary_launch_target(argv)
    return player_bundle(target) if target is not None else None


def _read_rosemary_session(process: Path) -> RosemarySession | None:
    try:
        command_line = _read_rosemary_candidate_cmdline(process)
    except OSError:
        return None
    if command_line is None:
        return None
    argv = [arg.decode('utf-8', errors='replace') for arg in command_line.split(b'\0') if arg]
    bundle = rosemary_player_bundle_from_argv(argv)
    if bundle is None:
        return None
    try:
        stat_text = (process / 'stat').read_text(encoding='utf-8')
        start_ticks = int(stat_text.rsplit(')', 1)[1].split()[19])
    except OSError, IndexError, ValueError:
        return None
    return RosemarySession(int(process.name), bundle, Path(argv[0]), start_ticks)


def read_rosemary_session(process: Path) -> RosemarySession | None:
    """Validate a single Rosemary Player process and its start generation."""
    return _read_rosemary_session(process)


def _may_be_rosemary_host(entry: ProcEntry) -> bool:
    """Apply _read_rosemary_candidate_cmdline's argv[0] filter to the shared table."""
    preview = entry.cmdline_head()
    if not preview:
        return False
    return b'\0' not in preview or preview.split(b'\0', 1)[0].rsplit(b'/', 1)[-1] == b'rosemary'


def running_rosemary_players(
    *,
    proc_root: Path = Path('/proc'),
) -> tuple[RosemarySession, ...]:
    """Read argv from real Rosemary hosts, without confusing Studio or crash helpers."""
    results = (
        session
        for entry in proc_entries(proc_root)
        if _may_be_rosemary_host(entry)
        if (session := _read_rosemary_session(entry.path)) is not None
    )
    return tuple(sorted(results, key=lambda session: session.pid))


@dataclass(frozen=True, slots=True)
class MocktailSession:
    """Native Mocktail Player process, keyed by PID and kernel start ticks."""

    pid: int
    start_ticks: int


def read_mocktail_session(  # ruff: ignore[too-many-return-statements]
    process: Path, *, executable: Path | None = None, flatpak_id: str | None = None
) -> MocktailSession | None:
    """Reject helpers, updaters, and PID reuse using /proc/exe and stat."""
    try:  # ruff: ignore[too-many-statements-in-try-clause]
        # Resolve /proc/PID/exe only for plausible Mocktail engine processes
        if (process / 'comm').read_text(encoding='utf-8').strip() != 'Main':
            return None
        if process.stat().st_uid != os.getuid():
            return None
        if process_executable(process).name != 'mocktail':
            return None
        if executable is not None and not runs_executable(process, executable):
            return None
        if flatpak_id is not None:
            cgroup = (process / 'cgroup').read_text(encoding='utf-8', errors='replace')
            if f'app-flatpak-{flatpak_id}-' not in cgroup:
                return None
        command_line = (process / 'cmdline').read_bytes()
        argv = [arg for arg in command_line.split(b'\0') if arg]
        if not argv or Path(os.fsdecode(argv[0])).name != 'mocktail':
            return None
        with (process / 'maps').open(encoding='utf-8', errors='replace') as mapped:
            if not any('libroblox.so' in line.lower() for line in mapped):
                return None
        stat_text = (process / 'stat').read_text(encoding='utf-8')
        start_ticks = int(stat_text.rsplit(')', 1)[1].split()[19])
        return MocktailSession(int(process.name), start_ticks)
    except OSError, ValueError, IndexError:
        return None


def running_mocktail_players(
    *,
    proc_root: Path = Path('/proc'),
    executable: Path | None = None,
    flatpak_id: str | None = None,
) -> tuple[MocktailSession, ...]:
    """Return only a real Mocktail Player binary, never associated helpers."""
    matches = (
        session
        for entry in proc_entries(proc_root)
        if entry.comm() == 'Main'
        if (
            session := read_mocktail_session(
                entry.path, executable=executable, flatpak_id=flatpak_id
            )
        )
        is not None
    )
    return tuple(sorted(matches, key=lambda session: session.pid))


def running_community_launchers(
    binary_name: Literal['mocktail', 'cordial-shell'],
    *,
    proc_root: Path = Path('/proc'),
    executable: Path | None = None,
    flatpak_id: str | None = None,
) -> tuple[MocktailSession, ...]:
    """Locate only the selected installation's startup launcher.

    The Roblox engine may not have mapped libroblox.so yet; detect the
    strictly verified launcher to arm automatic client switching in time.
    """
    if executable is None and flatpak_id is None:
        return ()
    sessions: list[MocktailSession] = []
    for entry in proc_entries(proc_root):
        if not entry.owned_by_current_user() or entry.comm() != binary_name:
            continue
        proc = entry.path
        try:  # ruff: ignore[too-many-statements-in-try-clause]
            if process_executable(proc).name != binary_name:
                continue
            if executable is not None and not runs_executable(proc, executable):
                continue
            cmdline = (proc / 'cmdline').read_bytes().split(b'\0')
            if not cmdline or Path(os.fsdecode(cmdline[0])).name != binary_name:
                continue
            if flatpak_id is not None:
                cgroup = (proc / 'cgroup').read_text(encoding='utf-8', errors='replace')
                if f'app-flatpak-{flatpak_id}-' not in cgroup:
                    continue
            fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
            if fields[0] in {'Z', 'X', 'x'}:
                continue
            sessions.append(MocktailSession(int(proc.name), int(fields[19])))
        except OSError, IndexError, ValueError:
            continue
    return tuple(sorted(sessions, key=lambda session: session.pid))


def _maps_macos_player(process: Path) -> bool:
    """Whether a process loaded the Player, which its launcher, tools and Studio never do."""
    with (process / 'maps').open(encoding='utf-8', errors='replace') as maps:
        return any(
            line.rstrip('\n').removesuffix(' (deleted)').endswith('/Contents/MacOS/RobloxPlayer')
            for line in maps
        )


def _is_nightcap_mac_copy(process: Path, installation: LinuxClientInstallation | None) -> bool:
    """Whether a process belongs to this copy of Nightcap Mac, Flatpak or native."""
    if installation is None:
        return True
    cgroup = (process / 'cgroup').read_text(encoding='utf-8', errors='replace')
    in_flatpak = f'{NIGHTCAP_MAC_CLIENT.cgroup_marker}-' in cgroup
    return in_flatpak == (installation.client.runtime is LinuxClientRuntime.FLATPAK)


def running_nightcap_mac_players(
    installation: LinuxClientInstallation | None = None, *, proc_root: Path = Path('/proc')
) -> tuple[MocktailSession, ...]:
    """Find the Players that Nightcap Mac runs, each inside its own `nightcap` process.

    Parameters
    ----------
    installation
        The copy whose Players to find, Flatpak or native, or None for both.
    """
    sessions: list[MocktailSession] = []
    for entry in proc_entries(proc_root):
        # Roblox renames its main thread, so only argv tells the program
        program = (entry.cmdline_head() or b'').split(b'\0', 1)[0]
        if program.rsplit(b'/', 1)[-1] != b'nightcap' or not entry.owned_by_current_user():
            continue
        try:
            if not _maps_macos_player(entry.path) or not _is_nightcap_mac_copy(
                entry.path, installation
            ):
                continue
            fields = (entry.path / 'stat').read_text(encoding='utf-8').rsplit(')', 1)[1].split()
            sessions.append(MocktailSession(entry.pid, int(fields[19])))
        except OSError, IndexError, ValueError:
            continue
    return tuple(sorted(sessions, key=lambda session: session.pid))


def nightcap_mac_player_pid() -> int | None:
    """Return the newest Player that Nightcap Mac runs, or None."""
    newest = max(
        running_nightcap_mac_players(), key=lambda session: session.start_ticks, default=None
    )
    return newest.pid if newest is not None else None


def nightcap_mac_bundle(data_root: Path) -> Path | None:
    """Return the Roblox build Nightcap Mac starts, which isn't always the newest one it has."""
    try:
        record = as_json_object(json.loads((data_root / 'current.json').read_text('utf-8'))) or {}
    except OSError, ValueError:
        return None
    payload = record.get('payload_path')
    if not isinstance(payload, str):
        return None
    bundle = player_bundle(data_root / payload / 'RobloxPlayer.app')
    return bundle if bundle is not None and _is_within(bundle, data_root / 'payloads') else None


def running_cordial_players(
    *,
    proc_root: Path = Path('/proc'),
    executable: Path | None = None,
    flatpak_id: str | None = None,
    native_only: bool = False,
) -> tuple[MocktailSession, ...]:
    """Find only Cordial engine processes, not its GTK launcher or plugins."""
    sessions: list[MocktailSession] = []
    for entry in proc_entries(proc_root):
        if not entry.owned_by_current_user() or entry.comm() not in {'cordial-run', 'Main'}:
            continue
        process = entry.path
        try:  # ruff: ignore[too-many-statements-in-try-clause]
            if process_executable(process).name != 'cordial-run':
                continue
            if executable is not None and not runs_executable(process, executable):
                continue
            argv = (process / 'cmdline').read_bytes().split(b'\0')
            if not argv or Path(os.fsdecode(argv[0])).name != 'cordial-run':
                continue
            if flatpak_id is not None or native_only:
                cgroup = (process / 'cgroup').read_text(encoding='utf-8', errors='replace')
                if native_only and 'app-flatpak-' in cgroup:
                    continue
                if flatpak_id is not None and f'app-flatpak-{flatpak_id}-' not in cgroup:
                    continue
            with (process / 'maps').open(encoding='utf-8', errors='replace') as maps:
                if not any('libroblox.so' in line.lower() for line in maps):
                    continue
            fields = (process / 'stat').read_text().rsplit(')', 1)[1].split()
            if fields[0] in {'Z', 'X', 'x'}:
                continue
            sessions.append(MocktailSession(int(process.name), int(fields[19])))
        except OSError, IndexError, ValueError:
            continue
    return tuple(sorted(sessions, key=lambda session: session.pid))


def is_cordial_build(
    bundle: Path, *, home: Path | None = None, environ: Mapping[str, str] | None = None
) -> bool:
    """Whether Cordial installed a macOS Player, which it runs through its own Rosemary."""
    return any(
        bundle.is_relative_to(
            _resolved(
                replace(CORDIAL_CLIENT, runtime=runtime).paths(home=home, environ=environ).data_root
            )
        )
        for runtime in (LinuxClientRuntime.FLATPAK, LinuxClientRuntime.NATIVE)
    )


def cordial_macos_players(
    installation: LinuxClientInstallation, *, proc_root: Path = Path('/proc')
) -> tuple[RosemarySession, ...]:
    """Return the macOS Players that Cordial runs through its own Rosemary."""
    if installation.key is not LinuxClientKey.CORDIAL:
        return ()
    builds = _resolved(installation.paths.data_root)
    return tuple(
        session
        for session in running_rosemary_players(proc_root=proc_root)
        if session.bundle.is_relative_to(builds)
    )


def cordial_macos_player_pid() -> int | None:
    """Return the newest macOS Player that Cordial runs, or None."""
    sessions = [
        session for session in running_rosemary_players() if is_cordial_build(session.bundle)
    ]
    newest = max(sessions, key=lambda session: session.start_ticks, default=None)
    return newest.pid if newest is not None else None


def running_installed_cordial_players(
    installation: LinuxClientInstallation, *, proc_root: Path = Path('/proc')
) -> tuple[MocktailSession | RosemarySession, ...]:
    """Enumerate Players belonging to this exact native or Flatpak installation."""
    return (
        *_cordial_android_players(installation, proc_root=proc_root),
        *cordial_macos_players(installation, proc_root=proc_root),
    )


def _cordial_android_players(
    installation: LinuxClientInstallation, *, proc_root: Path
) -> tuple[MocktailSession, ...]:
    if installation.key is not LinuxClientKey.CORDIAL:
        return ()
    if installation.client.runtime is LinuxClientRuntime.FLATPAK:
        return running_cordial_players(proc_root=proc_root, flatpak_id=installation.app_id)
    shell = installation.executable
    if shell is None or shell.name != 'cordial-shell':
        return ()
    engine = shell.with_name('cordial-run')
    if not engine.is_file():
        return ()
    return running_cordial_players(proc_root=proc_root, executable=engine, native_only=True)


@dataclass(frozen=True, slots=True)
class SoberSession:
    """A validated Sober process belonging to its Flatpak cgroup."""

    pid: int
    start_ticks: int


def _running_sober_sessions(*, proc_root: Path, launcher: bool | None) -> tuple[SoberSession, ...]:
    """Identify either the Roblox engine or its executable-backed Sober launcher."""
    sessions: list[SoberSession] = []
    expected_comms = {'sober', 'Main'} if launcher is None else {'sober' if launcher else 'Main'}
    for entry in proc_entries(proc_root):
        comm = entry.comm()
        if comm not in expected_comms or not entry.owned_by_current_user():
            continue
        process = entry.path
        try:  # ruff: ignore[too-many-statements-in-try-clause]
            cgroup = (process / 'cgroup').read_text(encoding='utf-8', errors='replace')
            if f'{SOBER_CLIENT.cgroup_marker}-' not in cgroup:
                continue
            # Flatpak /app paths exist inside Sober's mount namespace, not ours
            if comm == 'sober' and process_executable(process).name != 'sober':
                continue
            stat_text = (process / 'stat').read_text(encoding='utf-8')
            fields = stat_text.rsplit(')', 1)[1].split()
            if fields[0] in {'Z', 'X', 'x'}:
                continue
            start_ticks = int(fields[19])
        except OSError, ValueError, IndexError:
            continue
        sessions.append(SoberSession(int(process.name), start_ticks))
    return tuple(sorted(sessions, key=lambda session: session.pid))


def running_sober_players(*, proc_root: Path = Path('/proc')) -> tuple[SoberSession, ...]:
    """Find Sober's engine, excluding unrelated processes also named Main."""
    return _running_sober_sessions(proc_root=proc_root, launcher=False)


def running_sober_launchers(*, proc_root: Path = Path('/proc')) -> tuple[SoberSession, ...]:
    """Find Sober itself, including its pre-engine launcher window."""
    return _running_sober_sessions(proc_root=proc_root, launcher=True)


def sober_flatpak_session_identity(*, proc_root: Path = Path('/proc')) -> str | None:
    """Identify one verified Sober Flatpak scope across launcher/engine transitions.

    When several distinct Sober instances are active, refuse to infer which
    instance is owned; a broad Flatpak kill could terminate unrelated sessions.
    """
    sessions = _running_sober_sessions(proc_root=proc_root, launcher=None)
    prefix = f'{SOBER_CLIENT.cgroup_marker}-'
    scopes: set[str] = set()
    for session in sessions:
        try:
            cgroups = (proc_root / str(session.pid) / 'cgroup').read_text(
                encoding='utf-8', errors='replace'
            )
        except OSError:
            continue
        for component in cgroups.replace('\n', '/').split('/'):
            if component.startswith(prefix) and component.endswith('.scope'):
                scopes.add(component)
    return next(iter(scopes)) if len(scopes) == 1 else None


_PREFIX_HOMES = frozenset({None, '', 'host', 'prefix'})


def running_rosemary_studios(*, proc_root: Path = Path('/proc')) -> tuple[int, ...]:
    """Find Rosemary Studio guests, which may share a Player cache prefix."""
    studio_pids: list[int] = []
    for entry in proc_entries(proc_root):
        if not _may_be_rosemary_host(entry):
            continue
        process = entry.path
        try:
            argv = [
                arg.decode('utf-8', errors='replace')
                for arg in (process / 'cmdline').read_bytes().split(b'\0')
                if arg
            ]
        except OSError:
            continue
        target = _rosemary_launch_target(argv)
        if target is not None and target.endswith(
            ('/RobloxStudio.app', '/RobloxStudio.app/Contents/MacOS/RobloxStudio')
        ):
            studio_pids.append(int(process.name))
    return tuple(sorted(studio_pids))


def rosemary_prefix_configuration(
    installation: LinuxClientInstallation,
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[Path, bool] | None:
    """Resolve the selected Rosemary prefix and whether it uses the host home.

    The prefix chosen in Fleasion comes first, then the one a running Player was
    started with, then the launcher's own settings. Settings that can't be
    trusted give None rather than a guess, since caches are deleted there.
    """
    home = installation.paths.home
    environment = os.environ if environ is None else environ

    if installation.key is LinuxClientKey.STUD:
        root = (
            stud_data_root_for_bundle(installation.app_bundle) if installation.app_bundle else None
        )
        # Stud always names its own prefix, so no other choice can apply to it
        mode = environment.get('ROSEMARY_PREFIX_HOME')
        if root is None or mode not in _PREFIX_HOMES:
            return None
        return root / 'prefix', mode == 'host'

    if installation.key is LinuxClientKey.QUADRA:
        configured = quadra.configured_prefix(home, environment, installation.app_bundle)
    elif installation.key is LinuxClientKey.NUTMEG:
        configured = nutmeg.configured_prefix(home, environment, installation.app_bundle)
    else:
        configured = prefix_from_environment(home, environment)

    if (chosen := installation.prefix_override) is not None:
        host_home = configured is not None and configured.host_home
        return (chosen, host_home) if chosen.is_absolute() else None
    prefix = installation.running_prefix or configured
    return (prefix.path, prefix.host_home) if prefix is not None else None


def rosemary_guest_home(
    installation: LinuxClientInstallation,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve the selected macOS guest home without executing guest code."""
    configuration = rosemary_prefix_configuration(installation, environ=environ)
    if configuration is None:
        return None
    return RosemaryPrefix(*configuration).guest_home(installation.paths.home)


def linux_client_cookie_store(installation: LinuxClientInstallation) -> Path | None:
    """Return the file a client keeps its Roblox login in, or None when it has none we can read."""
    paths = installation.paths
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        configuration = rosemary_prefix_configuration(installation)
        if configuration is None:
            return None
        return RosemaryPrefix(*configuration).cookie_store(paths.home)
    match installation.key:
        case LinuxClientKey.SOBER:
            return paths.data_root / 'cookies'
        case LinuxClientKey.MOCKTAIL | LinuxClientKey.NIGHTCAP:
            return paths.data_root.parent.parent / 'auth' / 'roblox.cookie'
        case _:
            return None


def rosemary_player_sessions(
    installation: LinuxClientInstallation, *, proc_root: Path = Path('/proc')
) -> tuple[RosemarySession, ...]:
    """Return the running Players of one Rosemary client, never another launcher's."""
    if installation.app_bundle is None:
        return ()
    return tuple(
        session
        for session in running_rosemary_players(proc_root=proc_root)
        if session.bundle == installation.app_bundle
    )


def _stud_sources(
    sessions: Sequence[RosemarySession],
    sources: tuple[StudSource, ...],
    *,
    home: Path,
    environ: Mapping[str, str],
    which: Callable[[str], str | None],
    proc_root: Path,
) -> tuple[StudSource, ...]:
    """Add the copies of Stud that only a running Player gives away."""
    found = list(sources)
    for session in sessions:
        root = stud_data_root_for_bundle(session.bundle)
        if root is None or any(source.data_root == root for source in found):
            continue
        source = discover_running_stud_source(
            session.bundle,
            session.pid,
            home=home,
            environ=environ,
            proc_root=proc_root,
            flatpak_executable=which('flatpak'),
            flatpak_installed=any(item.flatpak for item in sources),
        )
        if source is not None:
            found.append(source)
    return tuple(found)


def _rosemary_installations(
    *,
    home: Path,
    environ: Mapping[str, str],
    which: Callable[[str], str | None],
    proc_root: Path,
    app_path: str | Path | None = None,
    binary_path: str | Path | None = None,
    stud_sources: tuple[StudSource, ...] = (),
) -> tuple[LinuxClientInstallation, ...]:
    """Detect every Rosemary launcher, then a Player none of them manages.

    Each launcher uses the build its newest running Player was started from,
    since an update can replace the current build while an older one is open.
    """
    sessions = sorted(
        (
            session
            for session in running_rosemary_players(proc_root=proc_root)
            if not is_cordial_build(session.bundle, home=home, environ=environ)
        ),
        key=lambda session: session.start_ticks,
        reverse=True,
    )
    configured_binary = executable_file(binary_path)
    configured_bundle = player_bundle(app_path) if app_path else None
    candidates = [session.bundle for session in sessions]
    if configured_bundle is not None:
        candidates.insert(0, configured_bundle)

    def install(
        client: LinuxClientDescriptor,
        bundle: Path | None,
        executable: Path | None,
        *,
        desktop_launcher: bool = False,
        stud_command: tuple[str, ...] = (),
        flatpak_config: Path | None = None,
        config_file: Path | None = None,
    ) -> LinuxClientInstallation:
        session = next((session for session in sessions if session.bundle == bundle), None)
        running = session.launcher if session is not None and session.launcher.is_file() else None
        return LinuxClientInstallation(
            client,
            replace(
                paths := client.paths(home=home, environ=environ),
                config_file=config_file or paths.config_file,
                resource_roots=(bundle / 'Contents' / 'Resources',) if bundle else (),
            ),
            configured_binary or running or executable,
            bundle,
            desktop_launcher=desktop_launcher,
            stud_command=stud_command,
            running_prefix=(
                process_prefix(proc_root / str(session.pid), home) if session is not None else None
            ),
            flatpak_config=flatpak_config,
        )

    installed: list[LinuxClientInstallation] = []
    launchers: list[RosemaryLauncher] = []
    for client, discover in ((QUADRA_CLIENT, quadra.discover), (NUTMEG_CLIENT, nutmeg.discover)):
        launcher = discover(home, environ, which)
        if launcher is None:
            continue
        launchers.append(launcher)
        in_use = next((item for item in candidates if launcher.owns(item)), None)
        startable = launcher.executable is not None or launcher.has_desktop_entry
        if in_use is None and not startable:
            continue
        installed.append(
            install(
                client,
                in_use or launcher.bundle,
                launcher.executable,
                desktop_launcher=launcher.has_desktop_entry,
                flatpak_config=launcher.flatpak_config,
            )
        )

    studs = _stud_sources(
        sessions, stud_sources, home=home, environ=environ, which=which, proc_root=proc_root
    )
    stud_bundles = [
        (source, bundle)
        for source in studs
        for bundle in (
            *(item for item in candidates if stud_data_root_for_bundle(item) == source.data_root),
            source.bundle,
        )
        if bundle is not None
    ]
    if stud_bundles:
        # A running or configured build comes before one that is only installed
        source, bundle = min(stud_bundles, key=lambda pair: pair[1] not in candidates)
        installed.append(
            install(
                STUD_CLIENT,
                bundle,
                executable_file(which('rosemary')),
                stud_command=source.command,
                config_file=source.config_root / 'config.json',
            )
        )

    unmanaged = next(
        (
            bundle
            for bundle in candidates
            if not any(launcher.owns(bundle) for launcher in launchers)
            and not any(stud_data_root_for_bundle(bundle) == source.data_root for source in studs)
        ),
        None,
    )
    if unmanaged is not None:
        fallback = executable_file(which('rosemary')) or next(
            (launcher.executable for launcher in launchers if launcher.executable), None
        )
        plain = install(ROSEMARY_CLIENT, unmanaged, fallback)
        if plain.executable is not None or unmanaged in {session.bundle for session in sessions}:
            installed.append(plain)
    return tuple(installed)


def native_nightcap_desktop(home: Path, environ: Mapping[str, str]) -> bool:
    """Tell whether a native Nightcap package owns the shared `mocktail` executable."""
    # An unset or empty list falls back to the XDG defaults
    data_dirs = [Path(root) for root in environ.get('XDG_DATA_DIRS', '').split(':') if root]
    return keyscan.native_nightcap_desktop(home, data_dirs or None)


def _native_nightcap_mac(
    home: Path, environ: Mapping[str, str], which: Callable[[str], str | None]
) -> Path | None:
    """Return Nightcap Mac's program, or the AppImage it added to the app menu."""
    if (program := executable_file(which('nightcap'))) is not None:
        return program
    command = desktop_entry_command(home, environ, NIGHTCAP_MAC_APPIMAGE_DESKTOP_ID)
    return executable_file(command[0]) if command else None


def detect_installed_clients(
    *,
    home: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    run: CommandRunner | None = None,
    proc_root: Path = Path('/proc'),
    rosemary_app_path: str | Path | None = None,
    rosemary_binary_path: str | Path | None = None,
) -> tuple[LinuxClientInstallation, ...]:
    """Detect installed Flatpak and native Linux Roblox clients."""
    environment = os.environ if environ is None else environ
    find_executable = shutil.which if which is None else which
    flatpak = find_executable('flatpak')
    detected: list[LinuxClientInstallation] = []
    resolved_home = _home_path(home, environment)
    for client in LINUX_CLIENTS:
        if client.runtime is not LinuxClientRuntime.FLATPAK:
            continue
        paths = client.paths(home=home, environ=environment)
        # Flatpak keeps ~/.var/app/<id> data after an uninstall unless the user
        # explicitly removes application data.  Treat only `flatpak info` as
        # authoritative installation evidence so stale data is never modified.
        probe_env = _flatpak_probe_env(environment, home=paths.home)
        if not _flatpak_info_succeeds(flatpak, client.app_id, run, env=probe_env):
            continue
        detected.append(
            LinuxClientInstallation(
                client=client,
                paths=paths,
                executable=Path(flatpak) if flatpak else None,
            )
        )
    mocktail_binary = find_executable('mocktail')
    if mocktail_binary:
        binary = Path(mocktail_binary)
        if binary.is_file() and os.access(binary, os.X_OK):
            owner = (
                NIGHTCAP_CLIENT
                if native_nightcap_desktop(resolved_home, environment)
                else MOCKTAIL_CLIENT
            )
            native_client = replace(owner, runtime=LinuxClientRuntime.NATIVE)
            if not any(item.key == native_client.key for item in detected):
                detected.append(
                    LinuxClientInstallation(
                        client=native_client,
                        paths=native_client.paths(home=home, environ=environment),
                        executable=binary,
                    )
                )
    if not any(item.key is LinuxClientKey.NIGHTCAP_MAC for item in detected):
        program = _native_nightcap_mac(resolved_home, environment, find_executable)
        if program is not None:
            native_mac = replace(NIGHTCAP_MAC_CLIENT, runtime=LinuxClientRuntime.NATIVE)
            detected.append(
                LinuxClientInstallation(
                    client=native_mac,
                    paths=native_mac.paths(home=home, environ=environment),
                    executable=program,
                )
            )
    # The Cordial shell, not cordial-run, is the public CLI/deep-link entry
    cordial_shell = find_executable('cordial-shell')
    if cordial_shell and not any(item.key is LinuxClientKey.CORDIAL for item in detected):
        shell = Path(cordial_shell)
        if shell.is_file() and os.access(shell, os.X_OK):
            native = replace(CORDIAL_CLIENT, runtime=LinuxClientRuntime.NATIVE)
            detected.append(
                LinuxClientInstallation(
                    client=native,
                    paths=native.paths(home=home, environ=environment),
                    executable=shell,
                )
            )
    rosemary_proc_root = (
        proc_root
        if (
            proc_root != Path('/proc')
            or environ is None
            or home is None
            or resolved_home == _home_path(None, os.environ)
        )
        else Path('/nonexistent-fleasion-test-proc')
    )
    stud_sources = discover_stud_sources(
        resolved_home,
        environment,
        find_executable,
        flatpak_installed=_flatpak_info_succeeds(
            flatpak,
            STUD_APP_ID,
            run,
            env=_flatpak_probe_env(environment, home=resolved_home),
        ),
    )
    rosemary = _rosemary_installations(
        home=resolved_home,
        environ=environment,
        which=find_executable,
        proc_root=rosemary_proc_root,
        app_path=rosemary_app_path,
        binary_path=rosemary_binary_path,
        stud_sources=stud_sources,
    )
    detected.extend(rosemary)
    return tuple(detected)


def query_default_roblox_handlers(
    *,
    home: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    run: CommandRunner | None = None,
) -> tuple[str, ...]:
    """Return successful desktop-handler answers in scheme-priority order."""
    environment = dict(os.environ if environ is None else environ)
    environment['HOME'] = str(_home_path(home, environment))
    find_executable = shutil.which if which is None else which
    xdg_mime = find_executable('xdg-mime')
    if xdg_mime is None:
        return ()
    runner = _command_runner(run)
    handlers: list[str] = []
    for scheme in ROBLOX_URI_SCHEMES:
        try:
            result = runner(
                [xdg_mime, 'query', 'default', scheme],
                env=environment,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except OSError, subprocess.SubprocessError:
            continue
        handler = result.stdout.strip() if result.returncode == 0 else ''
        if handler and handler not in handlers:
            handlers.append(handler)
    return tuple(handlers)


def query_default_roblox_handler(**kwargs: Unpack[_QueryHandlerKwargs]) -> str | None:
    handlers = query_default_roblox_handlers(**kwargs)
    return handlers[0] if handlers else None


def _running_client_sessions(
    installation: LinuxClientInstallation, proc_root: Path
) -> tuple[RosemarySession | MocktailSession | SoberSession, ...]:
    """Return the Players and launchers one client has open."""
    if installation.client.runtime is LinuxClientRuntime.ROSEMARY:
        return rosemary_player_sessions(installation, proc_root=proc_root)
    if installation.key is LinuxClientKey.SOBER:
        # The native Sober window runs before its Android Main process starts
        # It still represents the most recently opened Roblox client
        return _running_sober_sessions(proc_root=proc_root, launcher=None)
    if installation.key is LinuxClientKey.NIGHTCAP_MAC:
        return running_nightcap_mac_players(installation, proc_root=proc_root)

    # Native clients are told apart by their program and sandboxed ones by their Flatpak
    native = installation.client.runtime is LinuxClientRuntime.NATIVE
    executable = installation.executable if native else None
    flatpak_id = None if native else installation.app_id
    launcher: Literal['mocktail', 'cordial-shell']
    if installation.key is LinuxClientKey.CORDIAL:
        players = running_installed_cordial_players(installation, proc_root=proc_root)
        launcher = 'cordial-shell'
    else:
        players = running_mocktail_players(
            proc_root=proc_root, executable=executable, flatpak_id=flatpak_id
        )
        launcher = 'mocktail'
    return players + running_community_launchers(
        launcher, proc_root=proc_root, executable=executable, flatpak_id=flatpak_id
    )


def find_running_client_starts(
    installations: Iterable[LinuxClientInstallation], *, proc_root: Path = Path('/proc')
) -> dict[str, int]:
    """Return when each running client's newest process started, by client key."""
    return {
        installation.key: max(session.start_ticks for session in sessions)
        for installation in installations
        if (sessions := _running_client_sessions(installation, proc_root))
    }


def _has_saved_login(installation: LinuxClientInstallation) -> bool:
    store = linux_client_cookie_store(installation)
    try:
        return store is not None and store.stat().st_size > 0
    except OSError:
        return False


def _eligible_installations(
    selection: str, installations: tuple[LinuxClientInstallation, ...]
) -> tuple[LinuxClientInstallation, ...]:
    """Return the installations a selection allows, from which one is then chosen."""
    if selection == 'auto':
        return installations
    exact = tuple(item for item in installations if item.key == selection)
    if exact or selection != LinuxClientKey.ROSEMARY:
        return exact
    # Rosemary covered every launcher before each became its own client, and
    # saved settings still say so
    return tuple(item for item in installations if item.key in ROSEMARY_CLIENT_KEYS)


def select_linux_client(
    selection: str = 'auto',
    *,
    installed: Sequence[LinuxClientInstallation] | None = None,
    home: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    run: CommandRunner | None = None,
    proc_root: Path = Path('/proc'),
    running_client_starts: Mapping[str, int] | None = None,
    observed_running_starts: dict[str, int] | None = None,
    recent_client_key: str | None = None,
) -> LinuxClientInstallation | None:
    """Choose the client a selection means right now.

    Auto prefers the client opened last, then the one that was running most
    recently, the one that opens Roblox links, and one that is signed in.
    """
    normalized = str(selection).strip().casefold()
    if normalized != 'auto' and normalized not in LINUX_CLIENTS_BY_KEY:
        choices = ', '.join(('auto', *LINUX_CLIENTS_BY_KEY))
        msg = f'Linux client selection must be one of: {choices}'
        raise ValueError(msg)
    installations = _eligible_installations(
        normalized,
        tuple(installed)
        if installed is not None
        else detect_installed_clients(
            home=home,
            environ=environ,
            which=which,
            run=run,
            proc_root=proc_root,
        ),
    )
    if len(installations) <= 1:
        return installations[0] if installations else None

    # Another user's home says nothing about the processes running here
    current_home = home is None or _home_path(
        home, os.environ if environ is None else environ
    ) == _home_path(None, os.environ)
    if running_client_starts is None:
        inspect = current_home or proc_root != Path('/proc')
        running_client_starts = (
            find_running_client_starts(installations, proc_root=proc_root) if inspect else {}
        )

    # Keyed by plain strings since selections and start ticks arrive as text
    by_key: dict[str, LinuxClientInstallation] = {
        installation.key: installation for installation in installations
    }
    active = {key: ticks for key, ticks in running_client_starts.items() if key in by_key}
    if observed_running_starts is not None:
        # Reuse verified process presence instead of enumerating /proc twice
        observed_running_starts.update(active)

    if active:
        newest = max(active.values())
        candidates = {key for key, ticks in active.items() if ticks == newest}
    else:
        # Keep the last detected client after it exits; otherwise Auto would
        # clear the desktop handler's cache instead of the just-closed Player
        candidates = {recent_client_key} if recent_client_key in by_key else set[str]()
    if len(candidates) == 1:
        return by_key[next(iter(candidates))]

    remaining = [item for item in installations if not candidates or item.key in candidates]
    handlers = query_default_roblox_handlers(
        home=home,
        environ=environ,
        which=which,
        run=run,
    )
    for handler in handlers:
        for installation in remaining:
            if handler in installation.client.desktop_ids:
                return installation

    order = {key: index for index, key in enumerate(LINUX_CLIENTS_BY_KEY)}
    return min(
        remaining,
        key=lambda item: (not _has_saved_login(item), order.get(item.key, len(order))),
    )


def resource_root_owner(path: str | Path, home: Path) -> LinuxClientPaths | None:
    """Return the client folders a texture folder belongs to, Flatpak or native.

    This only compares paths, so it also knows clients that aren't installed.
    """
    for client in LINUX_CLIENTS:
        if client.runtime is LinuxClientRuntime.ROSEMARY:
            continue
        for runtime in (LinuxClientRuntime.FLATPAK, LinuxClientRuntime.NATIVE):
            if client.key is LinuxClientKey.SOBER and runtime is LinuxClientRuntime.NATIVE:
                continue
            paths = replace(client, runtime=runtime).paths(home=home)
            if paths.owns_resource_path(path):
                return paths
    return None


def identify_resource_owner(
    path: str | Path,
    installations: Iterable[LinuxClientInstallation],
) -> LinuxClientInstallation | None:
    """Return the registered installation which owns a resource path."""
    return next(
        (
            installation
            for installation in installations
            if installation.paths.owns_resource_path(path)
        ),
        None,
    )
