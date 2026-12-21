"""macOS Roblox update, proxy readiness, and managed Rosemary launch lifecycle."""

from __future__ import annotations

import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from fleasion.config.types import ProxyMode
from fleasion.utils.logging import log_buffer
from fleasion.utils.macos import desktop as platform_macos
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.paths import CONFIG_DIR
from fleasion.utils.roblox import auth as roblox_auth, client_ticket as roblox_client_ticket

from . import (
    diagnostics as macos_rosemary_diagnostics,
    home as macos_rosemary_home,
    installer as macos_rosemary_installer,
    memory as macos_rosemary_memory,
    update_monitor as macos_rosemary_update_monitor,
    updates as macos_rosemary_updates,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config.app_config import AppConfig
    from fleasion.proxy.master import ProxyMaster

_ROBLOX_APP = Path('/Applications/Roblox.app')
_UPDATE_TIMEOUT = 180.0
_MANAGED_PROBE_TIMEOUT = 90.0
_MANAGED_SETTLE_SECONDS = 8.0
_STABLE_STARTUP_SECONDS = 4.0
_NATIVE_RELAUNCH_DELAY = 8.0
_NATIVE_MAX_LAUNCHES = 3
_NATIVE_INSTALLER_TIMEOUT = 120
_VERSION_GUID = re.compile(r'version-[0-9a-f]{16}\Z')
_PROXY_TIMEOUT = 25.0
_STARTUP_TIMEOUT = 25.0
_LOCAL_EXCLUSIONS = 'localhost,127.0.0.1,::1'


class ManagedLaunchError(RuntimeError):
    """Roblox could not be launched through the verified managed environment."""


def _native_installer_running() -> bool:
    try:
        result = subprocess.run(
            ['/usr/bin/pgrep', '-x', 'RobloxPlayerInstaller'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=3,
        )
    except OSError, subprocess.TimeoutExpired:
        return True
    return result.returncode == 0


def _launch_native_player(app: Path) -> None:
    """Launch official Roblox in the same production channel as the managed guest."""
    try:
        result = subprocess.run(
            ['/usr/bin/open', '-a', str(app), '--args', '--channel', 'production'],
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = 'Could not open native Roblox to complete its update'
        raise ManagedLaunchError(msg) from exc
    if result.returncode:
        msg = 'The official Roblox updater could not start natively'
        raise ManagedLaunchError(msg)


def _installed_bundle_revision(app: Path) -> str | None:
    """Read the version installed on disk, without querying Roblox services."""
    try:
        with (app / 'Contents/Info.plist').open('rb') as source:
            bundle: object = plistlib.load(source)
        if not isinstance(bundle, dict):
            return None
        properties = cast('dict[str, object]', bundle)
        revision = properties.get('CFBundleVersion')
        return str(revision) if isinstance(revision, str | int) and revision else None
    except OSError, ValueError, TypeError, plistlib.InvalidFileException:
        return None


def _is_signed_installed_bundle(app: Path) -> bool:
    """Accept a new Player only if its on-disk code signature validates."""
    try:
        result = subprocess.run(
            ['/usr/bin/codesign', '--verify', '--strict', str(app)],
            capture_output=True,
            check=False,
            timeout=20,
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    else:
        return result.returncode == 0


def _run_official_native_installer(app: Path, version_guid: str, previous_revision: str) -> None:
    """Run Roblox's signed installer for the version requested by Roblox itself."""
    if not _VERSION_GUID.fullmatch(version_guid):
        msg = 'Roblox updater supplied an invalid version GUID'
        raise ManagedLaunchError(msg)
    executable = (
        app / 'Contents/MacOS/RobloxPlayerInstaller.app/Contents/MacOS/RobloxPlayerInstaller'
    )
    if not executable.is_file():
        msg = 'Official Roblox Player installer is missing'
        raise ManagedLaunchError(msg)
    try:
        verified = subprocess.run(
            ['/usr/bin/codesign', '--verify', '--strict', str(executable)],
            capture_output=True,
            check=False,
            timeout=20,
        )
        identity = subprocess.run(
            ['/usr/bin/codesign', '-dv', '--verbose=2', str(executable)],
            capture_output=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = 'Could not verify the official Roblox installer signature'
        raise ManagedLaunchError(msg) from exc
    if (
        verified.returncode != 0
        or identity.returncode != 0
        or b'TeamIdentifier=2CFABCH843' not in identity.stderr
    ):
        msg = 'Roblox installer is not signed by the expected Roblox developer'
        raise ManagedLaunchError(msg)
    log_buffer.log('Launcher', f'Starting official native Roblox installer for {version_guid}')
    try:
        installed = subprocess.run(
            [str(executable), '-VersionGuid', version_guid],
            capture_output=True,
            check=False,
            timeout=_NATIVE_INSTALLER_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = 'Official native Roblox installer failed to complete'
        raise ManagedLaunchError(msg) from exc
    if installed.returncode != 0:
        msg = (
            'Official native Roblox installer exited unsuccessfully: '
            + installed.stderr.decode(errors='replace')[-300:]
        )
        raise ManagedLaunchError(msg)
    current = _installed_bundle_revision(app)
    if current is None or current == previous_revision or not _is_signed_installed_bundle(app):
        msg = 'Official installer finished without installing a new signed Roblox build'
        raise ManagedLaunchError(msg)
    log_buffer.log(
        'Launcher', f'Official native Roblox installer installed verified build {current}'
    )


def _native_update_handoff(
    app: Path,
    *,
    announce: Callable[[str], None] | None = None,
    previous_revision: str | None = None,
    target_version_guid: str | None = None,
) -> None:
    """Let native Roblox update until its new signed Player reports no pending update."""
    if announce:
        announce('Roblox requested an update; running its native updater...')
    log_buffer.log('Launcher', 'Managed Rosemary requested an update; handing off to native Roblox')
    previous_revision = previous_revision or _installed_bundle_revision(app)
    if previous_revision is None:
        msg = 'Cannot read the installed Roblox revision before its native update'
        raise ManagedLaunchError(msg)
    # A Rosemary-launched guest can spawn a native player before the handoff
    if platform_macos.is_roblox_running() and (
        not platform_macos.terminate_roblox() or not platform_macos.wait_for_roblox_exit(10)
    ):
        msg = 'Could not close the native Roblox spawned during the update transition'
        raise ManagedLaunchError(msg)
    if target_version_guid is not None:
        _run_official_native_installer(app, target_version_guid, previous_revision)
    deadline = time.monotonic() + _UPDATE_TIMEOUT
    attempted = 0
    probe = macos_rosemary_update_monitor.PlayerLogProbe()
    installer_probe = macos_rosemary_update_monitor.NativeInstallerLogProbe()
    last_launch = 0.0
    stable_at: float | None = None
    stable_log: Path | None = None
    installer_seen = False
    update_requested = False
    while time.monotonic() < deadline:
        now = time.monotonic()
        if attempted == 0:
            _launch_native_player(app)
            attempted += 1
            last_launch = now
        logs = probe.poll()
        latest = logs[-1] if logs else None
        installer_active = _native_installer_running()
        native_running = platform_macos.is_roblox_running()
        installer_seen |= installer_active
        update_requested |= any(state.updating or state.updater_started for state in logs)
        # Successful extraction may leave /Applications/Roblox.app unchanged
        # Wait for the actual installed bundle to advance, not just this marker
        installer_seen |= installer_probe.completed()
        if (
            latest is not None
            and latest.current
            and not latest.updater_started
            and not installer_active
            and native_running
        ):
            if stable_log != latest.path:
                stable_at, stable_log = now, latest.path
            if stable_at is not None and now - stable_at >= _STABLE_STARTUP_SECONDS:
                installed_revision = _installed_bundle_revision(app)
                if (
                    installed_revision is None
                    or installed_revision == previous_revision
                    or not _is_signed_installed_bundle(app)
                ):
                    time.sleep(0.25)
                    continue
                if not platform_macos.terminate_roblox() or not platform_macos.wait_for_roblox_exit(
                    10
                ):
                    msg = 'Could not close the updated native Roblox before relaunching Rosemary'
                    raise ManagedLaunchError(msg)
                if _native_installer_running():
                    msg = 'The native Roblox installer restarted during handoff'
                    raise ManagedLaunchError(msg)
                log_buffer.log(
                    'Launcher',
                    f'Native Roblox installed verified revision {installed_revision} '
                    'and reported no pending update; relaunching Rosemary',
                )
                return
        else:
            stable_at = None
        if (
            not native_running
            and not installer_active
            and now - last_launch >= _NATIVE_RELAUNCH_DELAY
        ):
            if not (installer_seen or update_requested):
                msg = 'Native Roblox exited without showing an updater or a successful update check'
                raise ManagedLaunchError(msg)
            if attempted >= _NATIVE_MAX_LAUNCHES:
                msg = 'Native Roblox repeatedly exited during its update; refusing to retry'
                raise ManagedLaunchError(msg)
            _launch_native_player(app)
            attempted += 1
            last_launch = now
            stable_at = None
        time.sleep(0.25)
    msg = 'Native Roblox did not finish its own updater and stable startup checks'
    raise ManagedLaunchError(msg)


def _managed_updater_requested(
    session: macos_rosemary_memory.RosemarySession,
    runtime: Path,
    app: Path,
    probe: macos_rosemary_update_monitor.PlayerLogProbe,
) -> bool:
    """Act on Roblox's real update decision, not guest installer timing."""
    deadline = time.monotonic() + _MANAGED_PROBE_TIMEOUT
    current_since: float | None = None
    exited_since: float | None = None
    while time.monotonic() < deadline:
        logs = probe.poll()
        updates = [log for log in logs if log.updating or log.updater_started]
        if updates:
            log_buffer.log(
                'Launcher',
                f'Roblox reported a required update in {updates[-1].path.name}; '
                'handing off to the official native installer',
            )
            return True
        installer_running = macos_rosemary_update_monitor.managed_installer_running(runtime, app)
        if installer_running and not session.running:
            log_buffer.log('Launcher', 'Rosemary exited after launching a verified installer')
            return True
        now = time.monotonic()
        latest = logs[-1] if logs else None
        if latest is not None and latest.current and not latest.updating:
            if not session.running:
                # A finished update check remains valid if the user quits early
                return False
            if current_since is None:
                current_since = now
            if now - current_since >= _MANAGED_SETTLE_SECONDS:
                return False
        if not session.running:
            if exited_since is None:
                exited_since = now
            if now - exited_since >= 3:
                detail = (
                    ', '.join(
                        f'{entry.path.name}:current={entry.current},updating={entry.updating},'
                        f'updater_started={entry.updater_started}'
                        for entry in logs[-3:]
                    )
                    or 'no new Roblox Player log files'
                )
                log_buffer.log(
                    'Launcher',
                    f'Rosemary stopped without a recognized Roblox update decision: {detail}',
                )
                reporter = getattr(session, 'report_exit', None)
                if callable(reporter):
                    reporter()
                code = getattr(getattr(session, 'process', None), 'returncode', None)
                status = macos_rosemary_diagnostics.exit_status(code)
                msg = (
                    f'Rosemary exited before Roblox completed its update check ({status}); '
                    'see the Fleasion log for Rosemary stderr'
                )
                raise ManagedLaunchError(msg)
        time.sleep(0.25)
    msg = 'Roblox did not report an update decision through Rosemary'
    raise ManagedLaunchError(msg)


def _stop_owned_updating_guest(
    session: macos_rosemary_memory.RosemarySession,
    runtime: Path,
    app: Path,
) -> None:
    """Close only the Fleasion-managed group and the verified guest installer."""
    macos_rosemary_update_monitor.terminate_managed_installers(runtime, app)
    macos_rosemary_memory.shutdown_active_session(terminate=True)
    try:
        session.process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if session.running:
            try:
                os.killpg(session.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                session.process.wait(timeout=3)
            except subprocess.TimeoutExpired as exc:
                msg = 'Rosemary could not be stopped safely before the native update'
                raise ManagedLaunchError(msg) from exc
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        macos_rosemary_update_monitor.terminate_managed_installers(runtime, app)
        if not macos_rosemary_update_monitor.managed_installer_running(runtime, app):
            return
        time.sleep(0.1)
    msg = 'The Rosemary-launched updater is still running; refusing native handoff'
    raise ManagedLaunchError(msg)


def _proxy_environment(proxy_url: str) -> dict[str, str]:
    return {
        'HTTP_PROXY': proxy_url,
        'HTTPS_PROXY': proxy_url,
        'ALL_PROXY': proxy_url,
        'http_proxy': proxy_url,
        'https_proxy': proxy_url,
        'all_proxy': proxy_url,
        'NO_PROXY': _LOCAL_EXCLUSIONS,
        'no_proxy': _LOCAL_EXCLUSIONS,
    }


def _external_rosemary_environment() -> dict[str, str]:
    """Exclude Fleasion bundle metadata from an independent Rosemary process."""
    env = os.environ.copy()
    # The frozen application's runtime hooks must not alter external programs
    for name in tuple(env):
        if name.startswith('_PYI_') or name in {
            '__CFBundleIdentifier',
            'QT_PLUGIN_PATH',
            'QML2_IMPORT_PATH',
            'QT_QPA_PLATFORM_PLUGIN_PATH',
            'QT_QPA_FONTDIR',
            'DYLD_LIBRARY_PATH',
            'DYLD_FALLBACK_LIBRARY_PATH',
            'DYLD_INSERT_LIBRARIES',
            'DYLD_FRAMEWORK_PATH',
            'DYLD_FALLBACK_FRAMEWORK_PATH',
        }:
            env.pop(name, None)
    return env


def managed_prefix_directory() -> Path:
    """Keep the builtin-runtime guest filesystem separate from the real macOS app."""
    return CONFIG_DIR / 'runtimes' / 'rosemary' / 'prefix'


def ensure_managed_prefix(
    runtime_executable: Path, *, announce: Callable[[str], None] | None = None
) -> None:
    """Provision Rosemary's verified Darwin base before launching the player."""
    prefix = managed_prefix_directory()
    if announce:
        announce('Preparing the isolated Rosemary prefix and verified MiniDarwin base...')
    env = _external_rosemary_environment()
    env.update(
        {
            'ROSEMARY_PREFIX_SETUP': 'download',
            'ROSEMARY_OBJC': 'builtin',
            'ROSEMARY_LIBC': 'builtin',
        }
    )
    try:
        result = subprocess.run(
            [str(runtime_executable), 'prefix', 'create', str(prefix)],
            env=env,
            capture_output=True,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = 'Could not finish preparing the Rosemary prefix'
        raise ManagedLaunchError(msg) from exc
    if result.returncode:
        detail = result.stderr.decode(errors='replace')[-500:].strip()
        msg = f'Rosemary prefix preparation failed: {detail}'
        raise ManagedLaunchError(msg)
    try:
        verified = subprocess.run(
            [str(runtime_executable), 'prefix', 'verify', str(prefix)],
            env=env,
            capture_output=True,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = 'Could not verify the integrity of the managed Rosemary prefix'
        raise ManagedLaunchError(msg) from exc
    if verified.returncode:
        detail = verified.stderr.decode(errors='replace')[-500:].strip()
        msg = f'Managed Rosemary prefix failed integrity verification: {detail}'
        raise ManagedLaunchError(msg)


def _bundled_sdl3_directory() -> Path | None:
    """Find Fleasion's private SDL3 runtime, never a user's Homebrew installation."""
    if not getattr(sys, 'frozen', False):
        return None
    root = getattr(sys, '_MEIPASS', None)
    directory = Path(root) / 'rosemary-libs' if isinstance(root, str) else None
    if directory is None or not (directory / 'libSDL3.dylib').is_file():
        msg = 'Fleasion macOS package is missing its bundled SDL3 runtime; reinstall a complete Fleasion app'
        raise ManagedLaunchError(msg)
    return directory


def _rosemary_environment(
    proxy_url: str | None, *, runtime_executable: Path, framerate_cap: int = 0
) -> dict[str, str]:
    env = _external_rosemary_environment()
    sdl3_directory = _bundled_sdl3_directory()
    if sdl3_directory is not None:
        # Upstream Rosemary dlopens libSDL3.dylib by basename
        env['DYLD_LIBRARY_PATH'] = str(sdl3_directory)
    # Never inherit unrelated host proxy settings into the managed guest
    for name in (*_proxy_environment('').keys(), 'ROSEMARY_ENVIRON'):
        env.pop(name, None)
    if proxy_url is not None:
        env.update(_proxy_environment(proxy_url))
    env.update(
        {
            'ROSEMARY_OBJC': 'builtin',
            'ROSEMARY_LIBC': 'builtin',
            'ROSEMARY_PREFIX': str(managed_prefix_directory()),
            # Keep native Roblox settings, but persist cookies in private guest storage.
            'ROSEMARY_PREFIX_HOME': 'host',
            'HOME': str(macos_rosemary_home.managed_home_directory()),
            # The first-run installer consent also covers the verified MiniDarwin base.
            'ROSEMARY_PREFIX_SETUP': 'download',
            'ROSEMARY_BUNDLED': '1',
            # SDL3 normally discards the click that first focuses a guest window
            'SDL_MOUSE_FOCUS_CLICKTHROUGH': '1',
            'ROSEMARY_METAL_BACKEND': 'native',
            'ROSEMARY_VULKAN_LIBRARY': str(
                runtime_executable.parent.parent / 'lib' / 'libMoltenVK.dylib'
            ),
            **(
                {
                    'ROSEMARY_ENVIRON': '\n'.join(
                        f'{name}={value}' for name, value in _proxy_environment(proxy_url).items()
                    )
                }
                if proxy_url is not None
                else {}
            ),
        }
    )
    if framerate_cap > 60:
        env['ROSEMARY_SCREEN_REFRESH_RATE'] = str(framerate_cap)
        env['ROSEMARY_METAL_PRESENTATION_MODE'] = 'immediate'
    return env


def _check_managed_session(
    session: macos_rosemary_memory.RosemarySession,
    executable: Path,
    app: Path,
    probe: macos_rosemary_update_monitor.PlayerLogProbe,
) -> bool:
    """Probe external memory access, allowing a confirmed native updater handoff."""
    try:
        macos_rosemary_memory.verify_access(session)
    except OSError:
        if not any(log.updater_started for log in probe.poll()) and not (
            not session.running
            and macos_rosemary_update_monitor.managed_installer_running(executable, app)
        ):
            raise
    return _managed_updater_requested(session, executable, app, probe)


def _handle_exited_after_update_check(session: macos_rosemary_memory.RosemarySession) -> None:
    """Distinguish crashes and error exits from normal or forced stops."""
    code = getattr(getattr(session, 'process', None), 'returncode', None)
    status = macos_rosemary_diagnostics.exit_status(code)
    if macos_rosemary_diagnostics.is_unexpected_exit(code):
        reporter = getattr(session, 'report_exit', None)
        if callable(reporter):
            reporter()
        reason = (
            'crashed' if macos_rosemary_diagnostics.is_crash_signal(code) else 'exited unexpectedly'
        )
        msg = (
            f'Rosemary {reason} after Roblox completed its update check '
            f'({status}); see the Fleasion log for Rosemary stderr'
        )
        raise ManagedLaunchError(msg)
    if code is not None and code < 0:
        log_buffer.log(
            'Launcher',
            f'Managed macOS Roblox stopped after a completed update check ({status})',
        )
    else:
        # A player that closes normally after passing its update check did launch
        log_buffer.log('Launcher', 'Managed macOS Roblox closed after a completed update check')


def _validate_launch_uri(uri: str | None) -> None:
    """Reject external URLs and control characters before guest or host activity."""
    if uri is not None and (
        not uri.startswith(('roblox://', 'roblox-player:1+'))
        or any(char in uri for char in '\r\n\x00')
    ):
        msg = 'Managed Roblox accepts only Roblox launch protocol payloads'
        raise ManagedLaunchError(msg)


def _watch_macos_hosts_session(
    session: macos_rosemary_memory.RosemarySession,
    proxy_master: ProxyMaster,
    generation: int,
) -> None:
    """Drop system-wide hosts redirects when this owned Rosemary guest exits."""

    def _release_on_exit() -> None:
        try:
            session.process.wait()
        except (OSError, subprocess.SubprocessError) as exc:
            log_buffer.log('ProxyHelper', f'Managed Rosemary exit watcher failed: {exc}')
        finally:
            proxy_master.release_macos_managed_rosemary_hosts(generation)

    threading.Thread(
        target=_release_on_exit,
        name='FleasionMacOSHostsOnGuestExit',
        daemon=True,
    ).start()


def launch_managed(
    app_config: AppConfig,
    proxy_master: ProxyMaster | None,
    *,
    announce: Callable[[str], None] | None = None,
    launch_uri: str | None = None,
    refresh_launch_uri: Callable[[], str] | None = None,
    download_progress: Callable[[int, int | None], None] | None = None,
    framerate_cap: Callable[[], int] | None = None,
) -> macos_rosemary_memory.RosemarySession:
    """Launch in Rosemary, handing a detected updater to native Roblox once."""
    _validate_launch_uri(launch_uri)
    if refresh_launch_uri is not None and launch_uri is None:
        msg = 'Cannot refresh a missing Roblox launch URI'
        raise ManagedLaunchError(msg)
    if sys.platform != 'darwin':
        msg = 'Managed macOS Rosemary launches are only available on macOS'
        raise ManagedLaunchError(msg)
    if not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
        msg = 'Managed macOS Rosemary support is disabled until Roblox rendering works'
        raise ManagedLaunchError(msg)
    if macos_rosemary_memory.active_session() is not None:
        msg = 'Roblox is already running through Fleasion-managed Rosemary'
        raise ManagedLaunchError(msg)
    _bundled_sdl3_directory()
    if announce:
        announce('Verifying the pinned Rosemary runtime...')
    selected = macos_rosemary_updates.selected_build()
    if selected == macos_rosemary_installer.PINNED_BUILD:
        executable = (
            macos_rosemary_installer.install_pinned_runtime()
            if download_progress is None
            else macos_rosemary_installer.install_pinned_runtime(progress=download_progress)
        )
    else:
        executable = (
            macos_rosemary_installer.install_pinned_runtime(selected)
            if download_progress is None
            else macos_rosemary_installer.install_pinned_runtime(
                selected, progress=download_progress
            )
        )
    app = _ROBLOX_APP
    if not (app / 'Contents/MacOS/RobloxPlayer').is_file():
        msg = f'Roblox is not installed at {app}'
        raise ManagedLaunchError(msg)
    original_revision = _installed_bundle_revision(app)
    if original_revision is None:
        msg = 'Could not read the installed Roblox version before its managed launch'
        raise ManagedLaunchError(msg)
    ensure_managed_prefix(executable, announce=announce)
    try:
        macos_rosemary_home.prepare_managed_home()
    except OSError as exc:
        msg = 'Could not prepare private Rosemary session storage'
        raise ManagedLaunchError(msg) from exc
    if platform_macos.is_roblox_running() and (
        not platform_macos.terminate_roblox() or not platform_macos.wait_for_roblox_exit(timeout=10)
    ):
        msg = 'Native Roblox must close before Fleasion can launch it through Rosemary'
        raise ManagedLaunchError(msg)
    proxy_url: str | None = None
    managed_hosts = bool(
        app_config.settings.proxy_features_enabled
        and app_config.settings.proxy_mode is ProxyMode.HOSTS
    )
    hosts_generation: int | None = None
    if app_config.settings.proxy_features_enabled:
        if proxy_master is None:
            msg = 'The Fleasion proxy is unavailable'
            raise ManagedLaunchError(msg)
        if not managed_hosts:
            if not proxy_master.is_running:
                proxy_master.start()
            if not proxy_master.wait_for_env_proxy_ready(timeout=_PROXY_TIMEOUT):
                msg = 'Fleasion Env Proxy did not become ready; Roblox was not launched'
                raise ManagedLaunchError(msg)
            proxy_url = proxy_master.roblox_env_proxy_url()
    elif proxy_master is not None and proxy_master.is_running:
        # Proxy Features is off: stop any previous listener before launching
        proxy_master.stop()
    hosts_proxy = cast('ProxyMaster', proxy_master)
    session: macos_rosemary_memory.RosemarySession | None = None
    automatic_ticket_launch = bool(app_config.settings.macos_auth_source and launch_uri is None)
    try:
        for attempt in range(2):
            if automatic_ticket_launch:
                # Let Roblox redeem a Player ticket and create its own session
                # Do not place a web browser cookie into the Player's cookie jar
                if announce:
                    announce('Authenticating Roblox Player with the selected browser session...')
                # Any other account would sign the Player in as someone else
                cookie = roblox_auth.get_roblosecurity(
                    include_keychain_browsers=False, selected_client_only=True
                )
                if not cookie:
                    msg = 'Could not retrieve the selected Roblox browser session for launch'
                    raise ManagedLaunchError(msg)
                ticket = roblox_client_ticket.get_auth_ticket(cookie)
                if not ticket:
                    msg = 'Roblox did not issue an authentication ticket for the managed Player'
                    raise ManagedLaunchError(msg)
                try:
                    launch_uri = roblox_client_ticket.build_auth_ticket_app_uri(ticket)
                except ValueError as exc:
                    msg = 'Roblox supplied an invalid authentication ticket'
                    raise ManagedLaunchError(msg) from exc
            elif attempt and refresh_launch_uri is not None:
                launch_uri = refresh_launch_uri()
                _validate_launch_uri(launch_uri)
            if managed_hosts and hosts_generation is None:
                hosts_generation = hosts_proxy.start_for_macos_managed_rosemary()
                if not hosts_proxy.wait_for_hosts_proxy_ready(timeout=_PROXY_TIMEOUT):
                    hosts_proxy.release_macos_managed_rosemary_hosts(hosts_generation)
                    hosts_generation = None
                    msg = 'Fleasion Hosts File proxy did not become ready; Roblox was not launched'
                    raise ManagedLaunchError(msg)
            if announce:
                announce('Launching Roblox through pinned Rosemary...')
            probe = macos_rosemary_update_monitor.PlayerLogProbe()
            command = [str(executable), 'run', '--native', str(app)]
            if launch_uri is not None:
                # Pass directly to Rosemary's guest; never invoke the host URL handler
                command.extend(('-protocolString', launch_uri))
            session = macos_rosemary_memory.launch_managed_process(
                command,
                env=_rosemary_environment(
                    proxy_url,
                    runtime_executable=executable,
                    framerate_cap=framerate_cap() if framerate_cap is not None else 0,
                ),
            )
            macos_rosemary_memory.set_active_session(session)
            phase = getattr(session, 'set_phase', None)
            if callable(phase):
                phase('Roblox update check')
            try:
                update_requested = _check_managed_session(session, executable, app, probe)
            except BaseException:
                reporter = getattr(session, 'report_exit', None)
                if not session.running and callable(reporter):
                    reporter()
                _stop_owned_updating_guest(session, executable, app)
                raise
            if not update_requested and session.running and callable(phase):
                phase('gameplay')
            if not update_requested:
                if session.running:
                    log_buffer.log(
                        'Launcher',
                        f'Managed macOS Rosemary Roblox launched (PID {session.process.pid})',
                    )
                else:
                    _handle_exited_after_update_check(session)
                return session
            # Capture the official version GUID before terminating the old guest
            # The Player's own update log supplies this, not an extra version API request
            target_version_guid = next(
                (
                    entry.version_guid
                    for entry in reversed(probe.poll())
                    if entry.updating and entry.version_guid is not None
                ),
                None,
            )
            if callable(phase):
                phase('official Roblox updater handoff')
            _stop_owned_updating_guest(session, executable, app)
            if hosts_generation is not None:
                hosts_proxy.release_macos_managed_rosemary_hosts(hosts_generation)
                hosts_generation = None
            if attempt:
                msg = 'Roblox still requests an update after native installation; refusing an update loop'
                raise ManagedLaunchError(msg)
            installed_revision = _installed_bundle_revision(app)
            if (
                installed_revision is not None
                and installed_revision != original_revision
                and _is_signed_installed_bundle(app)
            ):
                log_buffer.log(
                    'Launcher',
                    f'Guest updater already installed signed Roblox revision {installed_revision}; '
                    'relaunching Rosemary without a redundant native update',
                )
                continue
            _native_update_handoff(
                app,
                announce=announce,
                previous_revision=original_revision,
                target_version_guid=target_version_guid,
            )
        msg = 'The managed Roblox update handoff exhausted its retry budget'
        raise ManagedLaunchError(msg)
    finally:
        if hosts_generation is not None:
            # Preserve the route through live gameplay; remove it after exit
            if session is not None and session.running:
                _watch_macos_hosts_session(session, hosts_proxy, hosts_generation)
            else:
                hosts_proxy.release_macos_managed_rosemary_hosts(hosts_generation)
