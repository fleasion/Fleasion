"""Managed Rosemary update decisions, native handoff and retry safety."""

from __future__ import annotations

import plistlib
import signal
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.utils.macos.rosemary import launcher
from fleasion.config.types import ProxyMode
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from fleasion.config.app_config import AppConfig
    from pathlib import Path


@pytest.fixture(autouse=True)
def enable_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher.macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', True)


def _installed_app(root: Path) -> Path:
    bundle = root / 'Roblox.app'
    executable = bundle / 'Contents/MacOS/RobloxPlayer'
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b'fixture executable')
    (bundle / 'Contents/Info.plist').write_bytes(
        plistlib.dumps({'CFBundleVersion': '7471481'})
    )
    return bundle


def test_managed_process_observes_update_event_from_new_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.macos.rosemary.update_monitor import PlayerLogProbe

    probe = PlayerLogProbe(tmp_path)
    player = tmp_path / 'test_Player_new_last.log'
    player.write_bytes(b'MacUpdateController::launchFinalizeUpdate\n')
    monkeypatch.setattr(launcher.macos_rosemary_update_monitor, 'managed_installer_running', lambda *_: False)
    session = SimpleNamespace(running=False)
    assert launcher._managed_updater_requested(session, tmp_path / 'rosemary', tmp_path, probe)


def test_managed_updater_accepts_update_required_without_finalize_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Player's updateRequired TRUE is sufficient for native handoff."""
    monitor = launcher.macos_rosemary_update_monitor
    player_probe = monitor.PlayerLogProbe(tmp_path)
    (tmp_path / 'version_Player_new_last.log').write_bytes(
        b'Update check thread: updateRequired TRUE\n'
    )
    monkeypatch.setattr(monitor, 'managed_installer_running', lambda *_args: False)
    assert launcher._managed_updater_requested(
        SimpleNamespace(running=True), tmp_path / 'rosemary', tmp_path, player_probe
    )


def test_completed_unrelated_installer_is_not_enough_without_player_update_decision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unrelated installer cannot trigger an update in an up-to-date guest."""
    monitor = launcher.macos_rosemary_update_monitor
    player_probe = monitor.PlayerLogProbe(tmp_path)
    (tmp_path / 'version_Player_new_last.log').write_bytes(
        b'Update check thread: updateRequired FALSE\n'
    )
    (tmp_path / 'RobloxPlayerInstaller_new.log').write_bytes(b'Installation succeed!\n')
    monotonic = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(monotonic)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(launcher, '_MANAGED_SETTLE_SECONDS', 2)
    monkeypatch.setattr(monitor, 'managed_installer_running', lambda *_args: False)
    assert not launcher._managed_updater_requested(
        SimpleNamespace(running=True), tmp_path / 'rosemary', tmp_path, player_probe
    )


def test_managed_process_accepts_a_stable_no_update_decision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.macos.rosemary.update_monitor import PlayerLogProbe

    probe = PlayerLogProbe(tmp_path)
    player = tmp_path / 'test_Player_new_last.log'
    player.write_bytes(b'Update check thread: updateRequired FALSE\n')
    clock = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(clock)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(launcher, '_MANAGED_SETTLE_SECONDS', 2)
    monkeypatch.setattr(launcher.macos_rosemary_update_monitor, 'managed_installer_running', lambda *_: False)
    session = SimpleNamespace(running=True)
    assert not launcher._managed_updater_requested(session, tmp_path / 'rosemary', tmp_path, probe)


def test_guest_closed_early_after_confirmed_current_update_is_not_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A guest closing after a verified current marker is not an update error."""
    from fleasion.utils.macos.rosemary.update_monitor import PlayerLogProbe

    probe = PlayerLogProbe(tmp_path)
    log = tmp_path / 'early_close_Player_new_last.log'
    log.write_bytes(b'Update check thread: updateRequired FALSE\n')
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'managed_installer_running',
        lambda *_args: False,
    )
    assert not launcher._managed_updater_requested(
        SimpleNamespace(running=False), tmp_path / 'rosemary', tmp_path,
        probe,
    )


def test_early_exit_reports_native_status_and_stderr_location(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.macos.rosemary.update_monitor import PlayerLogProbe

    reports: list[str] = []
    clock = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(clock)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(launcher.macos_rosemary_update_monitor, 'managed_installer_running', lambda *_: False)
    session = SimpleNamespace(
        running=False, process=SimpleNamespace(returncode=127),
        report_exit=lambda: reports.append('recorded'),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='exit code 127.*Fleasion log'):
        launcher._managed_updater_requested(
            session, tmp_path / 'rosemary', tmp_path, PlayerLogProbe(tmp_path)
        )
    assert reports == ['recorded']


def test_running_managed_client_leaves_background_installer_untouched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.macos.rosemary.update_monitor import PlayerLogProbe

    probe = PlayerLogProbe(tmp_path)
    (tmp_path / 'test_Player_new_last.log').write_bytes(
        b'Update check thread: updateRequired FALSE\n'
    )
    clock = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(clock)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(launcher, '_MANAGED_SETTLE_SECONDS', 2)
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'managed_installer_running', lambda *_: True
    )
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'terminate_managed_installers',
        lambda *_args: pytest.fail('normal background installer must not be terminated'),
    )
    assert not launcher._managed_updater_requested(
        SimpleNamespace(running=True), tmp_path / 'rosemary', tmp_path, probe
    )


def test_managed_exits_without_update_signal_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.macos.rosemary.update_monitor import PlayerLogProbe

    clock = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(clock)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(launcher.macos_rosemary_update_monitor, 'managed_installer_running', lambda *_: False)
    session = SimpleNamespace(running=False)
    with pytest.raises(launcher.ManagedLaunchError, match='exited before'):
        launcher._managed_updater_requested(
            session, tmp_path / 'rosemary', tmp_path, PlayerLogProbe(tmp_path)
        )


def _managed_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, list[str], object, AppConfig]:
    app = _installed_app(tmp_path)
    runtime = tmp_path / 'Rosemary/bin/rosemary'
    events: list[str] = []
    config = config_with(macos_rosemary_enabled=False, macos_auth_source='', proxy_mode=ProxyMode.ENV, proxy_features_enabled=True)
    monkeypatch.setattr(launcher.sys, 'platform', 'darwin')
    monkeypatch.setattr(launcher, '_ROBLOX_APP', app)
    monkeypatch.setattr(launcher.macos_rosemary_installer, 'install_pinned_runtime', lambda: runtime)
    monkeypatch.setattr(launcher, 'ensure_managed_prefix', lambda *_a, **_kw: events.append('prefix-ready'))
    monkeypatch.setattr(launcher.macos_rosemary_home, 'prepare_managed_home', lambda: tmp_path / 'private-home')
    monkeypatch.setattr(launcher.platform_macos, 'is_roblox_running', lambda: False)
    monkeypatch.setattr(launcher.macos_rosemary_memory, 'active_session', lambda: None)
    monkeypatch.setattr(launcher.macos_rosemary_memory, 'verify_access', lambda _session: None)
    monkeypatch.setattr(launcher.macos_rosemary_update_monitor, 'PlayerLogProbe', lambda: SimpleNamespace(poll=lambda: []))

    class Session:
        running = True
        process = SimpleNamespace(pid=2146)

    def spawn(command: list[str], *, env: dict[str, str]) -> Session:
        assert command[:4] == [str(runtime), 'run', '--native', str(app)]
        if config.settings.macos_auth_source and len(command) > 4:
            assert command[4] == '-protocolString'
            assert command[5].startswith('roblox-player:1+')
        elif len(command) > 4:
            assert command[4] == '-protocolString'
            assert command[5].startswith(('roblox://', 'roblox-player:1+'))
        assert env['ROSEMARY_OBJC'] == 'builtin'
        assert env['ROSEMARY_METAL_BACKEND'] == 'native'
        assert env['ROSEMARY_LIBC'] == 'builtin'
        assert env['ROSEMARY_OBJC'] == 'builtin'
        assert 'FLEASION_ROSEMARY_IPC_FD' not in env
        if config.settings.proxy_features_enabled and config.settings.proxy_mode == 'env':
            assert 'HTTPS_PROXY=http://127.0.0.1:58443' in env['ROSEMARY_ENVIRON']
            assert env['HTTPS_PROXY'] == 'http://127.0.0.1:58443'
        else:
            assert 'ROSEMARY_ENVIRON' not in env
            assert not (set(launcher._proxy_environment('')) & env.keys())
        events.append('managed-launch')
        return Session()

    monkeypatch.setattr(launcher.macos_rosemary_memory, 'launch_managed_process', spawn)
    monkeypatch.setattr(launcher.macos_rosemary_memory, 'set_active_session', lambda _session: events.append('registered'))
    monkeypatch.setattr(launcher, '_watch_macos_hosts_session',
                        lambda _session, _proxy, _generation: events.append('watch-guest-exit'))

    class Proxy:
        is_running = False
        generation = 0

        def start_for_macos_managed_rosemary(self) -> int:
            self.generation += 1
            events.append('hosts-activate')
            self.start()
            return self.generation

        def release_macos_managed_rosemary_hosts(self, generation: int) -> None:
            assert generation <= self.generation
            events.append('hosts-release')
            self.stop()

        def start(self) -> None:
            events.append('proxy-start')
            self.is_running = True

        def stop(self) -> None:
            events.append('proxy-stop')
            self.is_running = False

        def wait_for_env_proxy_ready(self, timeout: float) -> bool:
            assert timeout > 0
            events.append('proxy-ready')
            return True

        def wait_for_hosts_proxy_ready(self, timeout: float) -> bool:
            assert timeout > 0
            events.append('hosts-ready')
            return True

        def roblox_env_proxy_url(self) -> str:
            return 'http://127.0.0.1:58443'

    return app, events, Proxy(), config


def test_macos_launch_exchanges_browser_session_for_player_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    config.settings.macos_auth_source = 'Firefox'
    monkeypatch.setattr(
        launcher.roblox_auth, 'get_roblosecurity',
        lambda *, include_keychain_browsers, selected_client_only: (
            'test-only-synthetic-cookie' if include_keychain_browsers is False and selected_client_only else None
        ),
    )
    ticket_calls: list[str] = []

    def ticket(cookie: str) -> str:
        ticket_calls.append(cookie)
        return 'synthetic-client-ticket'

    monkeypatch.setattr(launcher.roblox_client_ticket, 'get_auth_ticket', ticket)
    assert not hasattr(launcher.macos_rosemary_home, 'seed_roblox_session')
    launcher.launch_managed(config, cast('object', proxy))
    assert ticket_calls == ['test-only-synthetic-cookie']
    assert events.index('managed-launch') > events.index('prefix-ready')


def test_macos_launch_without_token_source_uses_manual_login_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, _events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    config.settings.macos_auth_source = ''
    monkeypatch.setattr(
        launcher.roblox_auth, 'get_roblosecurity',
        lambda **_kwargs: pytest.fail('Skipped token flow must never read a browser token'),
    )
    launcher.launch_managed(config, cast('object', proxy))


def test_macos_automatic_ticket_reissued_after_native_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    config.settings.macos_auth_source = 'Chrome'
    monkeypatch.setattr(launcher.roblox_auth, 'get_roblosecurity', lambda **_kw: 'synthetic-cookie')
    tickets = iter(('one-use-ticket-1', 'one-use-ticket-2'))
    monkeypatch.setattr(launcher.roblox_client_ticket, 'get_auth_ticket', lambda _cookie: next(tickets))
    decisions = iter((True, False))
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(launcher, '_native_update_handoff', lambda *_a, **_kw: events.append('native-upgrade'))
    assert launcher.launch_managed(config, cast('object', proxy)).running
    assert events.count('managed-launch') == 2
    assert events.index('native-upgrade') < events.index('managed-launch', events.index('managed-launch') + 1)


def test_macos_automatic_ticket_failure_does_not_launch_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    config.settings.macos_auth_source = 'Chrome'
    monkeypatch.setattr(launcher.roblox_auth, 'get_roblosecurity', lambda **_kw: 'synthetic-cookie')
    monkeypatch.setattr(launcher.roblox_client_ticket, 'get_auth_ticket', lambda _cookie: None)
    with pytest.raises(launcher.ManagedLaunchError, match='authentication ticket'):
        launcher.launch_managed(config, cast('object', proxy))
    assert 'managed-launch' not in events


def test_macos_existing_browser_launch_ticket_is_preserved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    config.settings.macos_auth_source = 'Chrome'
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    monkeypatch.setattr(launcher.roblox_auth, 'get_roblosecurity',
                        lambda **_kw: pytest.fail('Do not replace the browser-provided Player ticket'))
    monkeypatch.setattr(launcher.roblox_client_ticket, 'get_auth_ticket',
                        lambda _cookie: pytest.fail('No new ticket needed for an existing URI'))
    launcher.launch_managed(
        config, cast('object', proxy),
        launch_uri='roblox-player:1+launchmode:play+gameinfo:existing-test-ticket',
    )
    assert 'managed-launch' in events


def test_disabled_proxy_still_launches_rosemary_without_interception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    config.settings.proxy_mode = ProxyMode.HOSTS
    # Unrelated host settings must never accidentally inject another proxy
    monkeypatch.setenv('HTTPS_PROXY', 'http://unrelated:1234')
    monkeypatch.setenv('http_proxy', 'http://unrelated:1234')
    monkeypatch.setenv('ROSEMARY_ENVIRON', 'HTTPS_PROXY=http://unrelated:1234')
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    result = launcher.launch_managed(config, cast('object', proxy))
    assert result.running
    assert config.settings.proxy_features_enabled is False
    assert config.settings.proxy_mode == 'hosts'
    assert events == ['prefix-ready', 'managed-launch', 'registered']


def test_player_closed_after_completed_update_check_is_not_launch_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """User closing Roblox just after startup should not show a failure dialog."""
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    already_exited = SimpleNamespace(running=False, process=SimpleNamespace(pid=4122))
    monkeypatch.setattr(
        launcher.macos_rosemary_memory, 'launch_managed_process',
        lambda *_args, **_kwargs: already_exited,
    )
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    result = launcher.launch_managed(config, cast('object', proxy))
    assert result is already_exited
    assert events == ['prefix-ready', 'registered']


def test_proxy_off_stops_old_listener_without_blocking_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    proxy.is_running = True
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    assert launcher.launch_managed(config, cast('object', proxy)).running
    assert not proxy.is_running
    assert events == ['prefix-ready', 'proxy-stop', 'managed-launch', 'registered']


def test_proxy_off_runs_without_proxy_master(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, _proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    assert launcher.launch_managed(config, None).running
    assert events == ['prefix-ready', 'managed-launch', 'registered']


def test_proxy_disabled_keeps_off_during_official_roblox_update_handoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_features_enabled = False
    config.settings.proxy_mode = ProxyMode.HOSTS
    decisions = iter((True, False))
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(
        launcher, '_stop_owned_updating_guest',
        lambda *_args: events.append('stop-guest'),
    )
    monkeypatch.setattr(
        launcher, '_native_update_handoff',
        lambda *_args, **_kwargs: events.append('native-upgrade'),
    )
    assert launcher.launch_managed(config, cast('object', proxy)).running
    assert config.settings.proxy_features_enabled is False
    assert config.settings.proxy_mode == 'hosts'
    assert events == [
        'prefix-ready', 'managed-launch', 'registered',
        'stop-guest', 'native-upgrade', 'managed-launch', 'registered',
    ]


def test_macos_hosts_mode_reuses_privileged_helper_without_env_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_mode = ProxyMode.HOSTS
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    assert launcher.launch_managed(config, cast('object', proxy)).running
    assert config.settings.proxy_mode == 'hosts'
    assert events == [
        'prefix-ready', 'hosts-activate', 'proxy-start', 'hosts-ready',
        'managed-launch', 'registered', 'watch-guest-exit',
    ]


def test_macos_hosts_mode_refuses_guest_when_helper_not_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_mode = ProxyMode.HOSTS
    monkeypatch.setattr(proxy, 'wait_for_hosts_proxy_ready', lambda timeout: False)
    with pytest.raises(launcher.ManagedLaunchError, match='Hosts File proxy did not become ready'):
        launcher.launch_managed(config, cast('object', proxy))
    assert 'managed-launch' not in events


def test_macos_hosts_proxy_is_released_after_readiness_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_mode = ProxyMode.HOSTS
    monkeypatch.setattr(proxy, 'wait_for_hosts_proxy_ready', lambda timeout: False)
    with pytest.raises(launcher.ManagedLaunchError, match='Hosts File proxy did not become ready'):
        launcher.launch_managed(config, cast('object', proxy))
    assert events == [
        'prefix-ready', 'hosts-activate', 'proxy-start', 'hosts-release', 'proxy-stop'
    ]


def test_hosts_exit_watcher_releases_after_guest_exit() -> None:
    import threading

    entered = threading.Event()
    guest_exited = threading.Event()
    cleaned = threading.Event()
    seen: list[int] = []

    def wait_for_exit() -> None:
        entered.set()
        if not guest_exited.wait(2.0):
            raise TimeoutError('test guest did not exit')

    session = SimpleNamespace(process=SimpleNamespace(wait=wait_for_exit))
    proxy = SimpleNamespace(release_macos_managed_rosemary_hosts=lambda n: (seen.append(n), cleaned.set()))
    launcher._watch_macos_hosts_session(cast('object', session), cast('object', proxy), 33)
    assert entered.wait(2.0)
    assert not cleaned.is_set()
    guest_exited.set()
    assert cleaned.wait(2.0)
    assert seen == [33]


def test_macos_hosts_proxy_released_when_guest_closes_during_probe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_mode = ProxyMode.HOSTS
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    closed = SimpleNamespace(running=False, process=SimpleNamespace(pid=2146))
    monkeypatch.setattr(launcher.macos_rosemary_memory, 'launch_managed_process',
                        lambda *_args, **_kwargs: closed)
    assert launcher.launch_managed(config, cast('object', proxy)) is closed
    assert events[-2:] == ['hosts-release', 'proxy-stop']
    assert 'watch-guest-exit' not in events


def test_macos_hosts_proxy_pauses_during_native_update_and_rearms_for_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    config.settings.proxy_mode = ProxyMode.HOSTS
    decisions = iter((True, False))
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(launcher, '_native_update_handoff', lambda *_a, **_kw: events.append('native-upgrade'))
    assert launcher.launch_managed(config, cast('object', proxy)).running
    assert events == [
        'prefix-ready',
        'hosts-activate', 'proxy-start', 'hosts-ready', 'managed-launch', 'registered',
        'stop-guest', 'hosts-release', 'proxy-stop', 'native-upgrade',
        'hosts-activate', 'proxy-start', 'hosts-ready', 'managed-launch', 'registered',
        'watch-guest-exit',
    ]


def test_proxy_enabled_requires_a_proxy_master(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, _proxy, config = _managed_fixture(monkeypatch, tmp_path)
    with pytest.raises(launcher.ManagedLaunchError, match='proxy is unavailable'):
        launcher.launch_managed(config, None)
    assert config.settings.proxy_features_enabled is True
    assert 'managed-launch' not in events


def test_no_update_launch_does_not_query_versions_or_open_native_player(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    monkeypatch.setattr(launcher, '_native_update_handoff', lambda *_a, **_kw: pytest.fail('unexpected native updater'))
    monkeypatch.setattr(
        launcher.subprocess, 'run',
        lambda command, **_kwargs: pytest.fail(f'unexpected external command: {command}'),
    )
    result = launcher.launch_managed(config, cast('object', proxy))
    assert result.running
    assert events == ['prefix-ready', 'proxy-start', 'proxy-ready', 'managed-launch', 'registered']
    assert config.settings.proxy_mode == 'env'
    assert config.settings.proxy_features_enabled


def test_update_handoff_stops_owned_guest_uses_native_and_retries_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    decisions = iter((True, False))
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(launcher, '_native_update_handoff', lambda path, **_kw: events.append('native-upgrade') if path == app else None)
    result = launcher.launch_managed(config, cast('object', proxy))
    assert result.running
    assert events == [
        'prefix-ready', 'proxy-start', 'proxy-ready',
        'managed-launch', 'registered', 'stop-guest', 'native-upgrade',
        'managed-launch', 'registered',
    ]


def test_guest_installed_signed_update_skips_redundant_native_handoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When guest updater installs first, restart Rosemary without native launch."""
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    revisions = ['7471481']
    decisions = iter((True, False))

    def managed_check(*_args: object) -> bool:
        decision = next(decisions)
        if decision:
            revisions[0] = '7491426'
        return decision

    monkeypatch.setattr(launcher, '_check_managed_session', managed_check)
    monkeypatch.setattr(launcher, '_installed_bundle_revision', lambda _app: revisions[0])
    monkeypatch.setattr(launcher, '_is_signed_installed_bundle', lambda _app: True)
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest',
                        lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(launcher, '_native_update_handoff',
                        lambda *_args, **_kwargs: pytest.fail('Guest already installed update'))
    result = launcher.launch_managed(config, cast('object', proxy))
    assert result.running
    assert events.count('managed-launch') == 2
    assert events.count('stop-guest') == 1


def test_native_handoff_retains_original_guest_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The update baseline is captured before the guest can mutate the bundle."""
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    revisions = ['7471481']
    decisions = iter((True, False))
    seen_revisions: list[str | None] = []

    def native_handoff(_app: Path, *, previous_revision: str | None = None,
                       **_kwargs: object) -> None:
        seen_revisions.append(previous_revision)
        revisions[0] = '7491426'

    monkeypatch.setattr(launcher, '_installed_bundle_revision', lambda _app: revisions[0])
    monkeypatch.setattr(launcher, '_is_signed_installed_bundle', lambda _app: True)
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest',
                        lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(launcher, '_native_update_handoff', native_handoff)
    result = launcher.launch_managed(config, cast('object', proxy))
    assert result.running
    assert seen_revisions == ['7471481']


def test_repeated_updater_aborts_without_second_native_handoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: True)
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(launcher, '_native_update_handoff', lambda *_a, **_kw: events.append('native-upgrade'))
    with pytest.raises(launcher.ManagedLaunchError, match='still requests an update'):
        launcher.launch_managed(config, cast('object', proxy))
    assert events.count('native-upgrade') == 1
    assert events.count('stop-guest') == 2


def test_native_fallback_waits_for_stable_current_client_without_version_comparison(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _installed_app(tmp_path)
    events: list[str] = []
    monkeypatch.setattr(launcher, '_launch_native_player', lambda _app: events.append('native-open'))
    monkeypatch.setattr(launcher, '_native_installer_running', lambda: False)
    monkeypatch.setattr(launcher.platform_macos, 'is_roblox_running', lambda: True)
    monkeypatch.setattr(launcher.platform_macos, 'terminate_roblox', lambda: events.append('native-close') or True)
    monkeypatch.setattr(launcher.platform_macos, 'wait_for_roblox_exit', lambda _timeout: True)
    monkeypatch.setattr(launcher, '_STABLE_STARTUP_SECONDS', 3)
    monkeypatch.setattr(
        launcher, '_installed_bundle_revision',
        lambda _app: '7491426' if 'native-open' in events else '7471481',
    )
    monkeypatch.setattr(launcher, '_is_signed_installed_bundle', lambda _app: True)
    tick = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(tick)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    current = SimpleNamespace(path=tmp_path / 'new_Player_last.log', current=True, updater_started=False, updating=False)
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'PlayerLogProbe',
        lambda: SimpleNamespace(poll=lambda: [current]),
    )
    launcher._native_update_handoff(app)
    assert events == ['native-close', 'native-open', 'native-close']


def test_native_updater_forces_the_managed_production_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Handoff must not silently switch into a user's unrelated native channel."""
    app = _installed_app(tmp_path)
    commands: list[list[str]] = []

    def record(command: list[str], **_kw: object) -> SimpleNamespace:
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launcher.subprocess, 'run', record)
    launcher._launch_native_player(app)
    assert commands == [
        ['/usr/bin/open', '-a', str(app), '--args', '--channel', 'production']
    ]


def test_native_current_marker_without_binary_upgrade_is_not_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A channel-specific 'up to date' status cannot validate the old Player."""
    app = _installed_app(tmp_path)
    current = SimpleNamespace(
        path=tmp_path / 'native_Player_new_last.log',
        current=True, updater_started=False, updating=False,
    )
    launched: list[str] = []
    monkeypatch.setattr(launcher, '_launch_native_player',
                        lambda _app: launched.append('native-open'))
    monkeypatch.setattr(launcher, '_native_installer_running', lambda: False)
    monkeypatch.setattr(launcher.platform_macos, 'is_roblox_running',
                        lambda: bool(launched))
    monkeypatch.setattr(launcher, '_UPDATE_TIMEOUT', 7)
    monkeypatch.setattr(launcher, '_STABLE_STARTUP_SECONDS', 1)
    tick = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(tick)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'PlayerLogProbe',
        lambda: SimpleNamespace(poll=lambda: [current]),
    )
    monkeypatch.setattr(launcher, '_is_signed_installed_bundle',
                        lambda _app: pytest.fail('Old bundle must not be accepted'))
    with pytest.raises(launcher.ManagedLaunchError, match='did not finish'):
        launcher._native_update_handoff(app)


def test_native_installer_extraction_is_not_bundle_update_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _installed_app(tmp_path)
    events: list[str] = []
    monkeypatch.setattr(launcher, '_launch_native_player', lambda _app: events.append('native-open'))
    monkeypatch.setattr(launcher, '_native_installer_running', lambda: False)
    monkeypatch.setattr(launcher.platform_macos, 'is_roblox_running',
                        lambda: 'native-open' in events)
    monkeypatch.setattr(launcher.platform_macos, 'terminate_roblox', lambda: events.append('native-close') or True)
    monkeypatch.setattr(launcher.platform_macos, 'wait_for_roblox_exit', lambda _timeout: True)
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'PlayerLogProbe',
        lambda: SimpleNamespace(poll=lambda: []),
    )
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'NativeInstallerLogProbe',
        lambda: SimpleNamespace(completed=lambda: True),
    )
    monkeypatch.setattr(launcher, '_UPDATE_TIMEOUT', 4)
    tick = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(tick)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    with pytest.raises(launcher.ManagedLaunchError, match='did not finish'):
        launcher._native_update_handoff(app)
    assert events == ['native-open']


def test_native_update_never_succeeds_without_confirmed_player_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _installed_app(tmp_path)
    monkeypatch.setattr(launcher, '_launch_native_player', lambda _app: None)
    monkeypatch.setattr(launcher, '_native_installer_running', lambda: True)
    monkeypatch.setattr(launcher.platform_macos, 'is_roblox_running', lambda: False)
    monkeypatch.setattr(launcher, '_UPDATE_TIMEOUT', 4)
    tick = iter(range(100))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: float(next(tick)))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'PlayerLogProbe',
        lambda: SimpleNamespace(poll=lambda: []),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='did not finish'):
        launcher._native_update_handoff(app)


def test_proxy_not_ready_never_spawns_managed_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, _events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    proxy.wait_for_env_proxy_ready = lambda timeout: False  # type: ignore[method-assign]
    monkeypatch.setattr(
        launcher.macos_rosemary_memory, 'launch_managed_process',
        lambda *_a, **_kw: pytest.fail('must not launch without proxy'),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='did not become ready'):
        launcher.launch_managed(config, cast('object', proxy))


def test_managed_launch_disabled_before_download_or_process_changes(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher.sys, 'platform', 'darwin')
    monkeypatch.setattr(launcher.macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', False)
    monkeypatch.setattr(
        launcher.macos_rosemary_installer, 'install_pinned_runtime',
        lambda: pytest.fail('disabled launch downloaded Rosemary'),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='disabled until'):
        launcher.launch_managed(cast('object', object()), cast('object', object()))


def test_prefix_provisioning_is_verified_before_any_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher, 'managed_prefix_directory', lambda: tmp_path / 'prefix')
    commands: list[list[str]] = []

    def record(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(command)
        return SimpleNamespace(returncode=0, stderr=b'')

    monkeypatch.setattr(launcher.subprocess, 'run', record)
    launcher.ensure_managed_prefix(tmp_path / 'Rosemary/bin/rosemary')
    assert commands == [
        [str(tmp_path / 'Rosemary/bin/rosemary'), 'prefix', 'create', str(tmp_path / 'prefix')],
        [str(tmp_path / 'Rosemary/bin/rosemary'), 'prefix', 'verify', str(tmp_path / 'prefix')],
    ]


def test_invalid_prefix_fails_closed_before_a_managed_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher, 'managed_prefix_directory', lambda: tmp_path / 'prefix')
    attempts = 0

    def fake_run(argv: list[str], **_kwargs: object) -> SimpleNamespace:
        nonlocal attempts
        attempts += 1
        return SimpleNamespace(returncode=0 if attempts == 1 else 1, stderr=b'changed system library')

    monkeypatch.setattr(launcher.subprocess, 'run', fake_run)
    with pytest.raises(launcher.ManagedLaunchError, match='failed integrity verification'):
        launcher.ensure_managed_prefix(tmp_path / 'Rosemary/bin/rosemary')
    assert attempts == 2


def test_targeted_uri_stays_inside_rosemary_across_native_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    target = 'roblox://experiences/start?placeId=1818'
    commands: list[list[str]] = []
    decisions = iter((True, False))
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop-guest'))
    monkeypatch.setattr(
        launcher, '_native_update_handoff',
        lambda path, **_kw: events.append('native-update') if path == app else None,
    )

    class Session:
        running = True
        process = SimpleNamespace(pid=2150)

    def spawn(command: list[str], *, env: dict[str, str]) -> Session:
        assert env['ROSEMARY_OBJC'] == 'builtin'
        commands.append(command)
        return Session()

    monkeypatch.setattr(launcher.macos_rosemary_memory, 'launch_managed_process', spawn)
    result = launcher.launch_managed(
        config, cast('object', proxy), launch_uri=target
    )
    assert result.running
    expected = [str(tmp_path / 'Rosemary/bin/rosemary'), 'run', '--native', str(app), '-protocolString', target]
    assert commands == [expected, expected]
    assert events.count('native-update') == 1


@pytest.mark.parametrize('target', [
    'https://www.roblox.com/games/1818',
    'roblox://placeId=1818\n-evil',
    'roblox-player:1+launchmode:app\x00'
])
def test_invalid_target_is_rejected_before_runtime_download(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setattr(launcher.sys, 'platform', 'darwin')
    monkeypatch.setattr(
        launcher.macos_rosemary_installer,
        'install_pinned_runtime',
        lambda: pytest.fail('invalid target must fail before downloading Rosemary'),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='only Roblox launch protocol'):
        launcher.launch_managed(
            cast('object', object()), cast('object', object()), launch_uri=target
        )


def test_expired_ticket_is_refreshed_only_after_native_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    initial = 'roblox-player:1+launchmode:play+gameinfo:initial-ticket+placelauncherurl:PLACE'
    refreshed = 'roblox-player:1+launchmode:play+gameinfo:fresh-ticket+placelauncherurl:PLACE'
    calls: list[list[str]] = []
    decisions = iter((True, False))
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop'))
    monkeypatch.setattr(
        launcher, '_native_update_handoff',
        lambda path, **_kwargs: events.append('updated') if path == app else None,
    )

    class Session:
        running = True
        process = SimpleNamespace(pid=100)

    monkeypatch.setattr(
        launcher.macos_rosemary_memory, 'launch_managed_process',
        lambda command, *, env: calls.append(command) or Session(),
    )
    refreshes: list[str] = []

    def supply_fresh_uri() -> str:
        refreshes.append('refreshed')
        return refreshed

    session = launcher.launch_managed(
        config,
        cast('object', proxy),
        launch_uri=initial,
        refresh_launch_uri=supply_fresh_uri,
    )
    assert session.running
    assert calls[0][-2:] == ['-protocolString', initial]
    assert calls[1][-2:] == ['-protocolString', refreshed]
    assert refreshes == ['refreshed']
    assert events.count('updated') == 1


def test_refreshed_uri_must_still_pass_protocol_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: True)
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: events.append('stop'))
    monkeypatch.setattr(
        launcher, '_native_update_handoff',
        lambda path, **_kwargs: events.append('updated') if path == app else None,
    )
    monkeypatch.setattr(
        launcher.macos_rosemary_memory, 'launch_managed_process',
        lambda _command, *, env: SimpleNamespace(
            running=True,
            process=SimpleNamespace(pid=245),
        ),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='only Roblox launch protocol'):
        launcher.launch_managed(
            config,
            cast('object', proxy),
            launch_uri='roblox://experiences/start?placeId=1818',
            refresh_launch_uri=lambda: 'https://attacker.example.invalid',
        )
    assert events.count('updated') == 1


def test_managed_launch_uses_consented_signed_rosemary_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A verified runtime selection is used next launch, not the old bundled pin."""
    _app, events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    selected = launcher.macos_rosemary_installer.PinnedBuild(
        'b' * 40, 'b' * 40, 'fleasion-rosemary-' + 'b' * 12,
        {'arm64': 'a' * 64, 'x86_64': 'a' * 64},
        {'arm64': 'b' * 64, 'x86_64': 'b' * 64},
    )
    expected = tmp_path / 'Rosemary/bin/rosemary'
    selected_pins: list[launcher.macos_rosemary_installer.PinnedBuild] = []
    monkeypatch.setattr(launcher.macos_rosemary_updates, 'selected_build', lambda: selected)

    def install(pin: launcher.macos_rosemary_installer.PinnedBuild) -> Path:
        selected_pins.append(pin)
        return expected

    monkeypatch.setattr(launcher.macos_rosemary_installer, 'install_pinned_runtime', install)
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: False)
    session = launcher.launch_managed(config, cast('object', proxy))
    assert session.running
    assert selected_pins == [selected]
    assert 'managed-launch' in events


def test_official_native_installer_uses_signed_roblox_binary_and_guest_guid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Run only the Apple-signed Roblox installer and verify the installed revision."""
    app = _installed_app(tmp_path)
    installer = app / 'Contents/MacOS/RobloxPlayerInstaller.app/Contents/MacOS/RobloxPlayerInstaller'
    installer.parent.mkdir(parents=True)
    installer.write_bytes(b'fixture-installer')
    commands: list[list[str]] = []

    def run_command(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(command)
        if command[0] == str(installer):
            (app / 'Contents/Info.plist').write_bytes(
                plistlib.dumps({'CFBundleVersion': '7491426'})
            )
        return SimpleNamespace(
            returncode=0,
            stderr=b'TeamIdentifier=2CFABCH843' if command[:2] == ['/usr/bin/codesign', '-dv'] else b'',
        )

    monkeypatch.setattr(launcher.subprocess, 'run', run_command)
    monkeypatch.setattr(launcher, '_is_signed_installed_bundle', lambda _app: True)
    launcher._run_official_native_installer(app, 'version-b1d67a8b6a484cff', '7471481')
    assert commands[-1] == [str(installer), '-VersionGuid', 'version-b1d67a8b6a484cff']
    assert [cmd[:2] for cmd in commands[:2]] == [
        ['/usr/bin/codesign', '--verify'], ['/usr/bin/codesign', '-dv']
    ]
    assert launcher._installed_bundle_revision(app) == '7491426'


@pytest.mark.parametrize('guid', [
    '../../incorrect',
    'version-not-a-guid',
    'version-FFFFFFFFFFFFFFFF',
    'version-b1d67a8b6a484cff --evil',
])
def test_official_native_installer_rejects_invalid_guids_without_spawning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, guid: str
) -> None:
    app = _installed_app(tmp_path)
    monkeypatch.setattr(
        launcher.subprocess, 'run',
        lambda *_args, **_kwargs: pytest.fail('No external command permitted'),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='invalid version GUID'):
        launcher._run_official_native_installer(app, guid, '7471481')


def test_official_native_installer_rejects_non_roblox_signing_team(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _installed_app(tmp_path)
    installer = app / 'Contents/MacOS/RobloxPlayerInstaller.app/Contents/MacOS/RobloxPlayerInstaller'
    installer.parent.mkdir(parents=True)
    installer.write_bytes(b'fixture-installer')
    commands: list[list[str]] = []

    def wrong_team(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(command)
        assert command[0] == '/usr/bin/codesign'
        return SimpleNamespace(returncode=0, stderr=b'TeamIdentifier=WRONGTEAM')

    monkeypatch.setattr(launcher.subprocess, 'run', wrong_team)
    with pytest.raises(launcher.ManagedLaunchError, match='expected Roblox developer'):
        launcher._run_official_native_installer(app, 'version-b1d67a8b6a484cff', '7471481')
    assert len(commands) == 2


def test_official_native_installer_rejects_no_install_even_with_exit_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _installed_app(tmp_path)
    installer = app / 'Contents/MacOS/RobloxPlayerInstaller.app/Contents/MacOS/RobloxPlayerInstaller'
    installer.parent.mkdir(parents=True)
    installer.write_bytes(b'fixture-installer')
    monkeypatch.setattr(
        launcher.subprocess, 'run',
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stderr=b'TeamIdentifier=2CFABCH843'),
    )
    with pytest.raises(launcher.ManagedLaunchError, match='without installing'):
        launcher._run_official_native_installer(app, 'version-b1d67a8b6a484cff', '7471481')


def test_managed_handoff_forwards_signed_version_guid_from_player_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, _events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    decisions = iter((True, False))
    seen_guids: list[str | None] = []
    fake_log = SimpleNamespace(updating=True, version_guid='version-b1d67a8b6a484cff')
    monkeypatch.setattr(
        launcher.macos_rosemary_update_monitor, 'PlayerLogProbe',
        lambda: SimpleNamespace(poll=lambda: [fake_log]),
    )
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_args: next(decisions))
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', lambda *_args: None)

    def fake_handoff(_app: Path, *, target_version_guid: str | None = None,
                     **_kwargs: object) -> None:
        seen_guids.append(target_version_guid)

    monkeypatch.setattr(launcher, '_native_update_handoff', fake_handoff)
    assert launcher.launch_managed(config, cast('object', proxy)).running
    assert seen_guids == ['version-b1d67a8b6a484cff']


def test_managed_launch_applies_latest_framerate_to_each_spawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.proxy.master import ProxyMaster

    _app, _events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    spawn = launcher.macos_rosemary_memory.launch_managed_process
    captured: list[tuple[str, str]] = []
    caps = iter((240, 144))
    decisions = iter((True, False))

    def record(command: list[str], *, env: dict[str, str]) -> launcher.macos_rosemary_memory.RosemarySession:
        captured.append((env['ROSEMARY_SCREEN_REFRESH_RATE'], env['ROSEMARY_METAL_PRESENTATION_MODE']))
        return spawn(command, env=env)

    def check(*_args: object) -> bool:
        return next(decisions)

    def ignore(*_args: object, **_kwargs: object) -> None:
        pass

    monkeypatch.setattr(launcher.macos_rosemary_memory, 'launch_managed_process', record)
    monkeypatch.setattr(launcher, '_check_managed_session', check)
    monkeypatch.setattr(launcher, '_stop_owned_updating_guest', ignore)
    monkeypatch.setattr(launcher, '_native_update_handoff', ignore)
    assert launcher.launch_managed(
        config, cast('ProxyMaster', proxy), framerate_cap=lambda: next(caps)
    ).running
    assert captured == [('240', 'immediate'), ('144', 'immediate')]


@pytest.mark.parametrize(
    ('returncode', 'expected_match'),
    [
        (-signal.SIGABRT, r'crashed after Roblox completed its update check \(signal 6 \(SIGABRT\)\)'),
        (1, r'exited unexpectedly after Roblox completed its update check \(exit code 1\)'),
    ],
)
def test_launch_managed_reports_crash_or_error_after_update_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, returncode: int, expected_match: str
) -> None:
    _app, _events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    reports: list[str] = []
    session = SimpleNamespace(
        running=False,
        process=SimpleNamespace(pid=4321, returncode=returncode),
        set_phase=lambda _phase: None,
        report_exit=lambda: reports.append('reported'),
    )
    monkeypatch.setattr(
        launcher.macos_rosemary_memory, 'launch_managed_process', lambda *_a, **_kw: session
    )
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_a: False)
    with pytest.raises(launcher.ManagedLaunchError, match=expected_match):
        launcher.launch_managed(config, cast('object', proxy))
    assert reports == ['reported']


@pytest.mark.parametrize(
    ('returncode', 'expected_log'),
    [
        (0, 'closed after a completed update check'),
        (-signal.SIGTERM, 'stopped after a completed update check (signal 15 (SIGTERM))'),
        (-signal.SIGKILL, 'stopped after a completed update check (signal 9 (SIGKILL))'),
    ],
)
def test_launch_managed_allows_normal_and_forced_exit_after_update_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, returncode: int, expected_log: str
) -> None:
    _app, _events, proxy, config = _managed_fixture(monkeypatch, tmp_path)
    logs: list[str] = []
    reports: list[str] = []
    session = SimpleNamespace(
        running=False,
        process=SimpleNamespace(pid=4321, returncode=returncode),
        set_phase=lambda _phase: None,
        report_exit=lambda: reports.append('reported'),
    )
    monkeypatch.setattr(
        launcher.macos_rosemary_memory, 'launch_managed_process', lambda *_a, **_kw: session
    )
    monkeypatch.setattr(launcher, '_check_managed_session', lambda *_a: False)
    monkeypatch.setattr(launcher.log_buffer, 'log', lambda _cat, msg: logs.append(msg))
    assert launcher.launch_managed(config, cast('object', proxy)) is session
    assert reports == []
    assert any(expected_log in line for line in logs)
