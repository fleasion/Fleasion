"""Keep Fleasion's CA in the cacert.pem bundle of a launching Roblox client.

Roblox and its bootstrappers may rewrite ssl/cacert.pem after the first
process is seen, so a single "already patched" check at launch is not enough.
The guard watches the bundle through the launch window and repairs it, then
restarts Roblox once if the client loaded a bundle without the CA.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.proxy.startup import proxy_certs
from fleasion.proxy.system import host_os, roblox_ca, roblox_installs
from fleasion.utils import (
    launch_as_standard_user,
    log_buffer,
    terminate_roblox,
    wait_for_roblox_exit,
    wait_for_roblox_window,
)
from fleasion.utils.security.certs import get_ca_pem
lazy from fleasion.utils.linux import desktop as platform_linux
lazy from fleasion.utils.macos import desktop as platform_macos

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.proxy.system.host_os import ErrorDetails
    from fleasion.proxy.system.roblox_ca import CacertInspection

# Consecutive unhealthy samples that count as a broken bundle rather than churn
_UNHEALTHY_SAMPLES = 2

# Launch timing for the restart after a repair
_WINDOW_TIMEOUT_SECONDS = 60.0
_EXIT_TIMEOUT_SECONDS = 15.0
_RESTART_GRACE_SECONDS = 2.0

# Result returned when the TLS splice transport makes the CA irrelevant
_SPLICE_RESULT: ErrorDetails = {'success': True, 'healthy': True, 'changed': False, 'splice': True}


class RobloxCaGuard:
    """Inspect, repair and watch the CA bundle Roblox loads at launch.

    Parameters
    ----------
    splice_active
        Whether the TLS splice transport is in use, which needs no CA.
    refresh_hosts
        Re-resolves upstream IPs and re-installs hosts entries during a repair.
    """

    def __init__(
        self, splice_active: Callable[[], bool], refresh_hosts: Callable[[], None]
    ) -> None:
        self._splice_active = splice_active
        self._refresh_hosts = refresh_hosts
        self._refresh_lock = threading.Lock()
        self._last_refresh_by_exe: dict[Path, tuple[float, str]] = {}

    #
    # Inspection
    #

    @staticmethod
    def target(exe_path: Path) -> tuple[Path, str] | None:
        """Return the bundle a client loads and the PEM it must contain, if any."""
        ca_cert_path = proxy_certs.current_proxy_ca_dir() / 'ca.crt'
        if not ca_cert_path.exists():
            return None
        exe_path = Path(exe_path)
        if roblox_installs.is_macos_studio_bundle_path(exe_path):
            return None
        ca_pem = get_ca_pem(ca_cert_path)
        if host_os.IS_MACOS:
            roblox_dir = platform_macos.resource_root_from_executable(exe_path) or exe_path.parent
        elif host_os.IS_LINUX:
            dirs = platform_linux.find_roblox_resource_dirs(include_studio=False)
            roblox_dir = dirs[0] if dirs else exe_path.parent
        else:
            roblox_dir = exe_path.parent
        return roblox_dir / 'ssl' / 'cacert.pem', ca_pem

    def inspect(self, exe_path: Path, reason: str) -> CacertInspection:
        target = self.target(exe_path)
        if target is None:
            return {'healthy': False, 'error': 'Roblox CA target is unavailable'}
        ca_file, ca_pem = target
        return roblox_ca.log_cacert_state(ca_file, ca_pem, reason)

    #
    # Env Proxy launches
    #

    def ensure(self, exe_path: Path, *, settle: bool = False) -> ErrorDetails:
        """Settle, directly repair, and fully verify Player's CA bundle."""
        if self._splice_active():
            return dict(_SPLICE_RESULT)
        if settle:
            time.sleep(roblox_ca.CACERT_LAUNCH_SETTLE_SECONDS)
        name = Path(exe_path).name
        before = self.inspect(
            exe_path, f'Env Proxy cacert.pem before launch preparation for {name}'
        )
        if not before.get('healthy'):
            roblox_ca.check_and_patch_running_roblox_ca(Path(exe_path))
        after = self.inspect(exe_path, f'Env Proxy cacert.pem after launch preparation for {name}')
        return {
            'success': bool(after.get('healthy')),
            'healthy': bool(after.get('healthy')),
            'changed': before.get('sha256') != after.get('sha256'),
            'path': after.get('path'),
            'error': after.get('error'),
            'state': after,
        }

    def monitor(
        self,
        exe_path: Path,
        cancel_event: threading.Event,
        *,
        duration: float = roblox_ca.CACERT_LAUNCH_POLL_SECONDS,
    ) -> ErrorDetails:
        """Require CA health for the complete post-launch observation window."""
        if self._splice_active():
            return dict(_SPLICE_RESULT)
        deadline = time.monotonic() + max(0.0, duration)
        unhealthy_samples = 0
        last_state: CacertInspection = {}
        while time.monotonic() < deadline:
            if cancel_event.is_set():
                return {'success': False, 'cancelled': True, 'state': last_state}
            last_state = self.inspect(
                exe_path, f'Env Proxy post-launch cacert.pem health for {Path(exe_path).name}'
            )

            # One unhealthy sample can be a rewrite in progress
            unhealthy_samples = 0 if last_state.get('healthy') else unhealthy_samples + 1
            if unhealthy_samples >= _UNHEALTHY_SAMPLES:
                return {
                    'success': False,
                    'healthy': False,
                    'path': last_state.get('path'),
                    'error': last_state.get('error') or 'cacert.pem became unhealthy',
                    'state': last_state,
                }
            cancel_event.wait(roblox_ca.CACERT_LAUNCH_POLL_INTERVAL_SECONDS)
        return {
            'success': bool(last_state.get('healthy')),
            'healthy': bool(last_state.get('healthy')),
            'path': last_state.get('path'),
            'error': last_state.get('error'),
            'state': last_state,
        }

    #
    # Hosts mode launches
    #

    def refresh_and_restart(self, exe_path: Path) -> None:
        """Validate launch-time Roblox CA state, repair it, and restart once if needed.

        Records the initial state, waits briefly for launch file churn to
        settle, then polls the active bundle. If the bundle is overwritten or
        incomplete, it patches certs, refreshes hosts and upstream IPs, and
        restarts Roblox exactly once for that launch window.
        """
        if self._splice_active():
            return
        exe_path = Path(exe_path)
        if roblox_installs.is_macos_studio_bundle_path(exe_path):
            log_buffer.log(
                'Certificate', f'Skipping macOS Roblox Studio CA refresh for {exe_path.name}'
            )
            return
        target = self.target(exe_path)
        if target is None:
            return

        # One launch window at a time; later triggers for the same launch are noise
        if not self._refresh_lock.acquire(blocking=False):
            log_buffer.log(
                'Certificate',
                f'Roblox launch CA refresh already in progress for {exe_path.parent.name}; '
                'skipping duplicate trigger',
            )
            return
        try:
            self._watch_launch(exe_path, *target)
        finally:
            self._refresh_lock.release()

    def _watch_launch(self, exe_path: Path, ca_file: Path, ca_pem: str) -> None:
        """Poll the bundle through the launch window and repair it if it stays broken."""
        folder = exe_path.parent.name
        initial_state = roblox_ca.log_cacert_state(
            ca_file, ca_pem, f'Roblox launch initial cacert.pem state for {folder}'
        )
        initial_sha = str(initial_state.get('sha256') or '')
        if self._recently_repaired(exe_path, initial_sha):
            log_buffer.log(
                'Certificate',
                f'Roblox launch CA repair recently ran for {folder}; '
                'skipping duplicate restart because cacert.pem hash is unchanged',
            )
            return

        # Let the bootstrapper finish its own writes first
        time.sleep(roblox_ca.CACERT_LAUNCH_SETTLE_SECONDS)
        last_state = roblox_ca.log_cacert_state(
            ca_file, ca_pem, f'Roblox launch settled cacert.pem state for {folder}'
        )
        last_sha = str(last_state.get('sha256') or '')
        if last_sha != initial_sha:
            log_buffer.log(
                'Certificate',
                f'cacert.pem changed during Roblox launch for {folder}: '
                f'{initial_sha[:12] or "none"} -> {last_sha[:12] or "none"}',
            )

        # Healthy at any point ends the watch; a stable broken bundle ends it early
        deadline = time.monotonic() + roblox_ca.CACERT_LAUNCH_POLL_SECONDS
        stable_unhealthy_samples = 0
        while not last_state.get('healthy') and time.monotonic() < deadline:
            time.sleep(roblox_ca.CACERT_LAUNCH_POLL_INTERVAL_SECONDS)
            next_state = roblox_ca.log_cacert_state(
                ca_file, ca_pem, f'Roblox launch polling cacert.pem state for {folder}'
            )
            next_sha = str(next_state.get('sha256') or '')
            if next_sha and next_sha != last_sha:
                log_buffer.log(
                    'Certificate',
                    f'cacert.pem overwritten after Roblox launch for {folder}: '
                    f'{last_sha[:12] or "none"} -> {next_sha[:12]}',
                )
                stable_unhealthy_samples = 0
            else:
                stable_unhealthy_samples += 1
                if stable_unhealthy_samples >= _UNHEALTHY_SAMPLES:
                    break
            last_state, last_sha = next_state, next_sha

        if last_state.get('healthy'):
            log_buffer.log(
                'Certificate',
                f'Roblox launch detected: stable patched cert confirmed for {folder}',
            )
            return

        self._last_refresh_by_exe[exe_path] = (time.monotonic(), last_sha)
        self._repair_and_restart(exe_path, ca_pem, ca_file, 'Roblox missing or unstable CA cert')

    def _recently_repaired(self, exe_path: Path, sha: str) -> bool:
        last_refresh = self._last_refresh_by_exe.get(exe_path)
        if last_refresh is None:
            return False
        last_time, last_sha = last_refresh
        return (
            time.monotonic() - last_time < roblox_ca.CACERT_RESTART_DEDUP_SECONDS
            and sha == last_sha
        )

    def _repair_and_restart(self, exe_path: Path, ca_pem: str, ca_file: Path, reason: str) -> None:
        """Patch the bundle and refresh hosts in parallel, then restart Roblox."""
        log_buffer.log('Certificate', f'{reason} — refreshing hosts and restarting...')
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix='fleasion-cert-refresh') as pool:
            patch = pool.submit(roblox_ca.check_and_patch_running_roblox_ca, exe_path)
            refresh = pool.submit(self._refresh_hosts)
        for label, future in (('cert patch', patch), ('IP refresh', refresh)):
            if future.exception():
                log_buffer.log('Certificate', f'Error during {label}: {future.exception()}')

        roblox_ca.log_cacert_state(
            ca_file, ca_pem, f'cacert.pem before Roblox restart for {exe_path.parent.name}'
        )
        log_buffer.log(
            'Certificate',
            'Cert injected and IPs refreshed — waiting for Roblox to finish launching...',
        )
        if not wait_for_roblox_window(timeout=_WINDOW_TIMEOUT_SECONDS):
            log_buffer.log(
                'Certificate',
                'Warning: Roblox window did not appear within 60 s — restarting anyway',
            )
        time.sleep(_RESTART_GRACE_SECONDS)

        # The client only reads the bundle at startup, so it has to restart
        log_buffer.log('Certificate', 'Restarting Roblox...')
        terminate_roblox()
        if not wait_for_roblox_exit(timeout=_EXIT_TIMEOUT_SECONDS):
            log_buffer.log(
                'Certificate', 'Warning: Roblox did not exit within 15 s — skipping restart'
            )
            return
        try:
            if not launch_as_standard_user(exe_path):
                msg = 'launch failed'
                raise OSError(msg)
            log_buffer.log('Certificate', f'Roblox restarted: {exe_path.name}')
        except OSError as exc:
            log_buffer.log('Certificate', f'Failed to restart Roblox: {exc}')
