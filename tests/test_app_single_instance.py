import os
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, TypedDict, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QByteArray, QEvent, QSharedMemory, QUrl
from PySide6.QtWidgets import QApplication, QComboBox

from tests.proxy_fakes import linux_session
from fleasion import __version__
from fleasion.app import kill_other_fleasion_instances
from fleasion.app import compatibility as compatibility_module
from fleasion.app import core as core_module
from fleasion.app.dialogs import hosts as dialogs_hosts_module
from fleasion.app.dialogs import permissions as dialogs_permissions_module
from fleasion.app.dialogs import proxy as dialogs_proxy_module
from fleasion.app.dialogs import startup as dialogs_startup_module
from fleasion.app import elevation as elevation_module
from fleasion.app import repairs as repairs_module
from fleasion.app import restart as restart_module
from fleasion.app import restart_handoff as restart_handoff_module
from fleasion.app import roblox_launch as roblox_launch_module
from fleasion.app import single_instance as single_instance_module
from fleasion.app import process_control as process_control_module
from fleasion.app import roblox_monitor as roblox_monitor_module
from fleasion.proxy.system import hosts_file, processes
from fleasion.utils.macos import proxy_helper as macos_proxy_helper
from fleasion.config.settings import Settings
from fleasion.config.types import ProxyMode, UpstreamMode
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.proxy.system import host_os
from tests.config_fakes import config_with


class _ArgsCallback[ResultT](Protocol):
    def __call__(self, *args: object) -> ResultT: ...


class _KwargsCallback[ResultT](Protocol):
    def __call__(self, **kwargs: object) -> ResultT: ...


class _ArgsKwargsCallback[ResultT](Protocol):
    def __call__(self, *args: object, **kwargs: object) -> ResultT: ...


class _ParentPathsKwargsCallback[ResultT](Protocol):
    def __call__(self, parent: object, paths: list[Path], **kwargs: object) -> ResultT: ...


class _EnabledConfigKwargsCallback[ResultT](Protocol):
    def __call__(self, enabled: bool, config_dir: Path, **kwargs: object) -> ResultT: ...


class _ValuesKwargsCallback[ResultT](Protocol):
    def __call__(self, values: list[Path], **kwargs: object) -> ResultT: ...


class _CleanupTokenKwargsCallback[ResultT](Protocol):
    def __call__(self, token: str, /, **kwargs: object) -> ResultT: ...


class _HandoffKwargsCallback[ResultT](Protocol):
    def __call__(self, handoff_token: str, child_pid: int, **kwargs: object) -> ResultT: ...


class _VisibleOwner(Protocol):
    visible: bool


class _Signal0(Protocol):
    def connect(self, callback: Callable[[], None]) -> object: ...

    def disconnect(self, callback: Callable[[], None]) -> object: ...


class _SignalStr(Protocol):
    def connect(self, callback: Callable[[str], None]) -> object: ...


class _RobloxUrlEventFilterAdapter(Protocol):
    roblox_uri_received: _SignalStr

    def eventFilter(self, watched: object | None, event: object) -> bool: ...

    def start(self) -> None: ...


class _ProxyErrorInvokerAdapter(Protocol):
    retry_proxy: _Signal0

    def handle_proxy_error(self, code: str, details: object) -> None: ...


class _SingleInstanceStateAdapter(Protocol):
    shared_memory: object | None
    control_server: object | None
    app: object | None
    tray: object | None


class _ShowRobloxPermissionFailure(Protocol):
    def __call__(
        self,
        parent: object | None,
        denied_dirs: Iterable[Path],
        mod_manager: object | None = None,
        *,
        on_repaired: Callable[[], None] | None = None,
        failure_text: str | None = None,
    ) -> None: ...


class _ShowRunOnBootFailure(Protocol):
    def __call__(
        self,
        parent: object | None,
        proxy_mode: str | None = None,
        *,
        enabled: bool = True,
    ) -> bool: ...


class _RepairAutostartOnce(Protocol):
    def __call__(self, requesting_user_sid: str | None = None, *, enabled: bool = True) -> int: ...


class _PollPermissionRepair(Protocol):
    def __call__(
        self,
        mod_manager: object | None,
        deadline: float,
        *,
        on_repaired: Callable[[], None] | None = None,
    ) -> None: ...


class _ArmWindowsGdkProxy(Protocol):
    def __call__(self, proxy_master: object, timeout: float = 15.0) -> bool: ...


class _RunPrivilegedHostsCleanup(Protocol):
    def __call__(self, parent: object | None = None) -> bool: ...


class _RelaunchCompletionAdapter(TypedDict, total=False):
    wait_result: int
    exit_code_read: bool
    exit_code: int | None


class _RestartHandoffPath(Protocol):
    def __call__(self, token: str, phase: str = 'ready') -> Path | None: ...


class _RunRestartHandoffParent(Protocol):
    def __call__(
        self,
        token: str,
        launcher_pid: int,
        *,
        is_launcher_alive: Callable[[], bool],
        terminate_launcher: Callable[[], None],
    ) -> bool: ...


class _AbortRestartChild(Protocol):
    def __call__(
        self,
        token: str,
        parent_pid: int,
        application_pid: int | None,
        *,
        is_launcher_alive: Callable[[], bool],
        terminate_launcher: Callable[[], None],
        timeout: float = 10.0,
    ) -> bool: ...


class _WaitForRestartMarker(Protocol):
    def __call__(
        self,
        token: str,
        phase: str,
        *,
        is_launcher_alive: Callable[[], bool],
        expected_value: int | None = None,
        timeout: float = 15.0,
    ) -> int | None: ...


class _RobloxExitMonitorFactory(Protocol):
    def __call__(
        self,
        app_config: object,
        proxy_master: object | None = None,
        mod_manager: object | None = None,
        env_lifecycle: object | None = None,
    ) -> roblox_monitor_module.RobloxExitMonitor: ...


def _private_attr(target: object, name: str) -> object:
    return getattr(target, name)


_handle_single_instance_command = cast(
    'Callable[[object, object], None]', _private_attr(single_instance_module, 'handle_single_instance_command')
)
_linux_hosts_nix_snippet = cast(
    'Callable[[object], str]', _private_attr(dialogs_hosts_module, 'linux_hosts_nix_snippet')
)
_looks_like_fleasion_gui_command = cast(
    'Callable[[str], bool]',
    _private_attr(process_control_module, '_looks_like_fleasion_gui_command'),
)
_manual_upstream_credentials_missing = cast(
    'Callable[[object], bool]', _private_attr(dialogs_proxy_module, 'manual_upstream_credentials_missing')
)
_repair_autostart_once = cast(
    '_RepairAutostartOnce', _private_attr(repairs_module, 'repair_autostart_once')
)
_repair_roblox_permissions_once = cast(
    'Callable[[str | None], int]', _private_attr(repairs_module, 'repair_roblox_permissions_once')
)
_repair_windows_firewall_once = cast(
    'Callable[[], int]', _private_attr(repairs_module, 'repair_windows_firewall_once')
)
_RobloxUrlEventFilter = cast(
    'Callable[[], _RobloxUrlEventFilterAdapter]', _private_attr(roblox_launch_module, 'RobloxUrlEventFilter')
)
_run_privileged_hosts_cleanup = cast(
    '_RunPrivilegedHostsCleanup', _private_attr(repairs_module, 'run_privileged_hosts_cleanup')
)
_should_reclaim_stale_single_instance = cast(
    'Callable[[QSharedMemory.SharedMemoryError], bool]',
    _private_attr(single_instance_module, 'should_reclaim_stale_single_instance'),
)
_should_sync_autostart_on_launch = cast(
    'Callable[[bool], bool]', _private_attr(dialogs_startup_module, 'should_sync_autostart_on_launch')
)
_show_env_proxy_stale_hosts_dialog = cast(
    'Callable[[], bool]', _private_attr(dialogs_hosts_module, 'show_env_proxy_stale_hosts_dialog')
)
_show_roblox_permission_failure = cast(
    '_ShowRobloxPermissionFailure', _private_attr(dialogs_permissions_module, 'show_roblox_permission_failure')
)
_show_run_on_boot_failure = cast(
    '_ShowRunOnBootFailure', dialogs_startup_module.show_run_on_boot_failure
)
_show_windows_upstream_firewall_dialog = cast(
    'Callable[[object], None]', _private_attr(dialogs_permissions_module, 'show_windows_upstream_firewall_dialog')
)
_windows_ca_permission_denied_dirs = cast(
    'Callable[[object], list[Path]]',
    _private_attr(dialogs_proxy_module, 'windows_ca_permission_denied_dirs'),
)
_prepare_env_proxy_migration = cast(
    'Callable[[object], bool]', _private_attr(dialogs_startup_module, 'prepare_env_proxy_migration')
)
_ProxyErrorInvoker = cast(
    'Callable[[], _ProxyErrorInvokerAdapter]', _private_attr(dialogs_proxy_module, 'ProxyErrorInvoker')
)
_poll_roblox_permission_repair = cast(
    '_PollPermissionRepair', _private_attr(dialogs_permissions_module, 'poll_roblox_permission_repair')
)
_append_windows_requesting_user_args = cast(
    'Callable[[list[str]], bool]', _private_attr(elevation_module, 'append_windows_requesting_user_args')
)
_HOSTS_CLEANUP_NOT_ADMIN_EXIT = cast(
    'int', _private_attr(repairs_module, 'HOSTS_CLEANUP_NOT_ADMIN_EXIT')
)
_HOSTS_CLEANUP_WRITE_FAILED_EXIT = cast(
    'int', _private_attr(repairs_module, 'HOSTS_CLEANUP_WRITE_FAILED_EXIT')
)
_HOSTS_CLEANUP_UNEXPECTED_EXIT = cast(
    'int', _private_attr(repairs_module, 'HOSTS_CLEANUP_UNEXPECTED_EXIT')
)
_cleanup_hosts_once = cast('Callable[[], int]', _private_attr(repairs_module, 'cleanup_hosts_once'))
_launch_roblox_uri_for_instance = cast(
    'Callable[[object, str], bool]', _private_attr(roblox_launch_module, 'launch_roblox_uri_for_instance')
)
_arm_windows_gdk_env_proxy_when_ready = cast(
    '_ArmWindowsGdkProxy', roblox_launch_module.arm_windows_gdk_env_proxy_when_ready
)
_restart_handoff_path = cast(
    '_RestartHandoffPath', _private_attr(restart_handoff_module, 'restart_handoff_path')
)
_join_restart_handoff = cast(
    'Callable[[str, int], bool]', _private_attr(restart_handoff_module, 'join_restart_handoff')
)
_wait_for_restart_release = cast(
    'Callable[[str, int], bool]', _private_attr(restart_handoff_module, 'wait_for_restart_release')
)
_run_restart_handoff_parent = cast(
    '_RunRestartHandoffParent', _private_attr(restart_handoff_module, 'run_restart_handoff_parent')
)
_resume_single_instance_after_handoff_failure = cast(
    'Callable[[], bool]', _private_attr(restart_handoff_module, 'resume_single_instance_after_handoff_failure')
)
_abort_restart_child_and_wait = cast(
    '_AbortRestartChild', _private_attr(restart_handoff_module, 'abort_restart_child_and_wait')
)
_wait_for_restart_marker = cast(
    '_WaitForRestartMarker', _private_attr(restart_handoff_module, 'wait_for_restart_marker')
)
_write_restart_handoff_marker = cast(
    'Callable[[str, str, int], bool]', _private_attr(restart_handoff_module, 'write_restart_handoff_marker')
)
_strip_restart_handoff_args = cast(
    'Callable[[list[str]], list[str]]', _private_attr(restart_handoff_module, 'strip_restart_handoff_args')
)
_ROBLOX_EXIT_MONITOR_FACTORY = cast(
    '_RobloxExitMonitorFactory', roblox_monitor_module.RobloxExitMonitor
)
_SINGLE_INSTANCE_STATE = cast(
    '_SingleInstanceStateAdapter', _private_attr(single_instance_module, 'single_instance_state')
)


def _single_instance_control_server() -> object | None:
    return _SINGLE_INSTANCE_STATE.control_server


def _monitor_studio_signal(monitor: object) -> _Signal0:
    return cast('_Signal0', _private_attr(monitor, '_studio_detected'))


def _monitor_on_studio_detected(monitor: object) -> Callable[[], None]:
    return cast('Callable[[], None]', _private_attr(monitor, '_on_studio_detected'))


def _check_roblox_status_locked(monitor: object) -> None:
    cast('Callable[[], None]', _private_attr(monitor, '_check_roblox_status_locked'))()


def _monitor_studio_was_running(monitor: object) -> bool:
    return cast('bool', _private_attr(monitor, '_studio_was_running'))


def _monitor_suppresses_next_player_exit_cache_delete(monitor: object) -> bool:
    return cast('bool', _private_attr(monitor, '_suppress_next_player_exit_cache_delete'))


def _handle_macos_uri_interception(monitor: object, launch: object, target: str) -> None:
    callback = cast(
        'Callable[[object, str], None]', _private_attr(monitor, '_handle_macos_uri_interception')
    )
    callback(launch, target)


def _int_list_callback(callback: Callable[[], list[int]]) -> Callable[[], list[int]]:
    return callback


def _object_callback[ResultT](
    callback: Callable[[object], ResultT],
) -> Callable[[object], ResultT]:
    return callback


def _path_callback[ResultT](
    callback: Callable[[Path], ResultT],
) -> Callable[[Path], ResultT]:
    return callback


def _str_callback[ResultT](
    callback: Callable[[str], ResultT],
) -> Callable[[str], ResultT]:
    return callback


def _int_callback[ResultT](
    callback: Callable[[int], ResultT],
) -> Callable[[int], ResultT]:
    return callback


def _bool_callback[ResultT](
    callback: Callable[[bool], ResultT],
) -> Callable[[bool], ResultT]:
    return callback


def _float_callback[ResultT](
    callback: Callable[[float], ResultT],
) -> Callable[[float], ResultT]:
    return callback


def _details_callback[ResultT](
    callback: Callable[[dict[str, object]], ResultT],
) -> Callable[[dict[str, object]], ResultT]:
    return callback


def _callable_callback[ResultT](
    callback: Callable[[Callable[..., object]], ResultT],
) -> Callable[[Callable[..., object]], ResultT]:
    return callback


def _two_object_callback[ResultT](
    callback: Callable[[object, object], ResultT],
) -> Callable[[object, object], ResultT]:
    return callback


def _result_path_callback[ResultT](
    callback: Callable[[object, Path], ResultT],
) -> Callable[[object, Path], ResultT]:
    return callback


def _paths_config_callback[ResultT](
    callback: Callable[[list[Path], Path], ResultT],
) -> Callable[[list[Path], Path], ResultT]:
    return callback


def _marker_callback[ResultT](
    callback: Callable[[str, str, int], ResultT],
) -> Callable[[str, str, int], ResultT]:
    return callback


def _args_callback[ResultT](callback: _ArgsCallback[ResultT]) -> _ArgsCallback[ResultT]:
    return callback


def _kwargs_callback[ResultT](
    callback: _KwargsCallback[ResultT],
) -> _KwargsCallback[ResultT]:
    return callback


def _args_kwargs_callback[ResultT](
    callback: _ArgsKwargsCallback[ResultT],
) -> _ArgsKwargsCallback[ResultT]:
    return callback


def _parent_paths_kwargs_callback[ResultT](
    callback: _ParentPathsKwargsCallback[ResultT],
) -> _ParentPathsKwargsCallback[ResultT]:
    return callback


def _enabled_config_kwargs_callback[ResultT](
    callback: _EnabledConfigKwargsCallback[ResultT],
) -> _EnabledConfigKwargsCallback[ResultT]:
    return callback


def _values_kwargs_callback[ResultT](
    callback: _ValuesKwargsCallback[ResultT],
) -> _ValuesKwargsCallback[ResultT]:
    return callback


def _cleanup_token_kwargs_callback[ResultT](
    callback: _CleanupTokenKwargsCallback[ResultT],
) -> _CleanupTokenKwargsCallback[ResultT]:
    return callback


def _handoff_kwargs_callback[ResultT](
    callback: _HandoffKwargsCallback[ResultT],
) -> _HandoffKwargsCallback[ResultT]:
    return callback


def _visible_owner_callback[ResultT](
    callback: Callable[[_VisibleOwner], ResultT],
) -> Callable[[_VisibleOwner], ResultT]:
    return callback


def test_macos_fleasion_process_matching_accepts_real_launch_forms() -> None:
    assert _looks_like_fleasion_gui_command(
        f'/Applications/Fleasion.app/Contents/MacOS/Fleasion-v{__version__} --no-dashboard'
    )
    assert _looks_like_fleasion_gui_command('/project/.venv/bin/Fleasion')
    assert _looks_like_fleasion_gui_command('/usr/bin/python3 -m Fleasion')
    assert _looks_like_fleasion_gui_command(
        '/project/.venv/bin/python /project/.venv/bin/fleasion'
    )


def test_macos_fleasion_process_matching_rejects_unrelated_commands() -> None:
    assert not _looks_like_fleasion_gui_command(
        "/bin/zsh -c tail '/Users/test/Library/Application Support/FleasionNT/logs/fleasion.log'"
    )
    assert not _looks_like_fleasion_gui_command(
        f"/bin/zsh -c ps -axo command | rg 'Fleasion-v{__version__}|fleasion'"
    )
    assert not _looks_like_fleasion_gui_command('/usr/bin/python3 /tmp/not-fleasion.py')


def test_process_matching_rejects_shell_wrappers_and_incidental_paths() -> None:
    from fleasion.app.process_control import _parse_posix_fleasion_pids  # pyright: ignore[reportPrivateUsage]

    wrapper = (
        '/bin/bash -c cd /home/spencer/Source-Code/Fleasion && nohup '
        '/home/spencer/Source-Code/Fleasion/.venv/bin/fleasion '
        '>/tmp/fleasion-restart.log 2>&1 </dev/null & sleep 3'
    )
    gui = '/home/spencer/Source-Code/Fleasion/.venv/bin/python /home/spencer/Source-Code/Fleasion/.venv/bin/fleasion'
    assert not _looks_like_fleasion_gui_command(wrapper)
    assert not _looks_like_fleasion_gui_command('uv run fleasion')
    assert not _looks_like_fleasion_gui_command('python -c "import fleasion; print(1)"')
    assert not _looks_like_fleasion_gui_command('python /tmp/check.py fleasion')
    assert not _looks_like_fleasion_gui_command('python /tmp/fleasion-helper.py')
    assert _looks_like_fleasion_gui_command(gui)
    assert _parse_posix_fleasion_pids(f'101 1 {wrapper}\n102 101 {gui}', set()) == [102]
    assert _parse_posix_fleasion_pids(f'101 1 {wrapper}\n102 101 {gui}', {102}) == []


def test_process_matching_powershell_uses_executable_not_path_mention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from fleasion.app.process_control import _parse_powershell_fleasion_pids  # pyright: ignore[reportPrivateUsage]

    rows = [
        {'ProcessId': 101, 'CommandLine': 'python -c "print(fleasion)"'},
        {'ProcessId': 102, 'CommandLine': 'C:\\Python314\\python.exe C:\\venv\\Scripts\\fleasion'},
    ]
    monkeypatch.setattr(process_control_module.sys, 'platform', 'win32')
    assert _parse_powershell_fleasion_pids(json.dumps(rows), set()) == [102]


def test_fleasion_process_matching_rejects_linux_proxy_helper_commands() -> None:
    assert not _looks_like_fleasion_gui_command(
        '/opt/Fleasion/Fleasion --linux-proxy-helper --backend-port 8443'
    )
    assert not _looks_like_fleasion_gui_command(
        '/usr/bin/python3 -m fleasion --linux-proxy-helper --backend-port 8443'
    )
    assert not _looks_like_fleasion_gui_command(
        '/usr/bin/python3 /project/src/fleasion/linux_proxy_helper_daemon.py --backend-port 8443'
    )


def test_stale_single_instance_can_be_reclaimed_on_linux_without_gui_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(single_instance_module.sys, 'platform', 'linux')
    monkeypatch.setattr(single_instance_module, '_other_fleasion_pids', _int_list_callback(list))

    assert _should_reclaim_stale_single_instance(QSharedMemory.SharedMemoryError.AlreadyExists)


def test_stale_single_instance_not_reclaimed_on_linux_with_gui_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(single_instance_module.sys, 'platform', 'linux')
    monkeypatch.setattr(single_instance_module, '_other_fleasion_pids', lambda: [1234])

    assert not _should_reclaim_stale_single_instance(QSharedMemory.SharedMemoryError.AlreadyExists)


def test_kill_other_instances_prefers_graceful_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []

    monkeypatch.setattr(
        process_control_module, 'request_other_fleasion_instances_exit', lambda: True
    )
    monkeypatch.setattr(process_control_module, 'other_fleasion_pids', lambda: [1234])
    monkeypatch.setattr(
        process_control_module.subprocess,
        'run',
        _args_kwargs_callback(lambda *args, **kwargs: calls.append((args, kwargs))),
    )

    kill_other_fleasion_instances()

    assert calls == []


def test_single_instance_quit_command_exits_tray() -> None:
    class _SocketStub:
        def readAll(self) -> QByteArray:
            return QByteArray(b'quit\n')

    class _TrayStub:
        def __init__(self) -> None:
            self.exit_calls = 0

        def exit_app(self) -> None:
            self.exit_calls += 1

    tray = _TrayStub()

    _handle_single_instance_command(_SocketStub(), tray)

    assert tray.exit_calls == 1


def test_single_instance_preserve_command_keeps_env_player() -> None:
    class _SocketStub:
        def readAll(self) -> QByteArray:
            return QByteArray(b'quit-preserve-env-player\n')

    class _TrayStub:
        def __init__(self) -> None:
            self.exit_kwargs: list[dict[str, object]] = []

        def exit_app(self, **kwargs: object) -> None:
            self.exit_kwargs.append(kwargs)

    tray = _TrayStub()

    _handle_single_instance_command(_SocketStub(), tray)

    assert tray.exit_kwargs == [{'preserve_roblox': True}]


def test_roblox_url_event_filter_queues_until_application_is_ready() -> None:
    received: list[str] = []
    event_filter = _RobloxUrlEventFilter()
    event_filter.roblox_uri_received.connect(received.append)

    class _Event:
        def type(self) -> QEvent.Type:
            return QEvent.Type.FileOpen

        def url(self) -> QUrl:
            return QUrl('roblox://experiences/start?placeId=1')

    assert event_filter.eventFilter(None, _Event()) is False
    assert received == []
    event_filter.start()
    assert received == ['roblox://experiences/start?placeId=1']


def test_single_instance_launch_command_preserves_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Callable[..., object], tuple[object, ...]]] = []
    monkeypatch.setattr(
        single_instance_module, 'run_in_thread',
        _callable_callback(
            lambda function: _args_callback(lambda *args: calls.append((function, args)))
        ),
    )

    class _SocketStub:
        def readAll(self) -> QByteArray:
            return QByteArray(b'launch-roblox\nroblox://experiences/start?placeId=1\n')

    class _TrayStub:
        app_config = type(
            'Config', (), {'proxy_mode': ProxyMode.HOSTS, 'proxy_features_enabled': False}
        )()
        proxy_master = None

    _handle_single_instance_command(_SocketStub(), _TrayStub())

    assert len(calls) == 1
    assert calls[0][1][1] == 'roblox://experiences/start?placeId=1'


def test_autostart_resync_includes_linux_normal_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dialogs_startup_module.sys, 'platform', 'linux')
    monkeypatch.setattr(dialogs_startup_module, 'is_admin', lambda: False)

    assert _should_sync_autostart_on_launch(True)
    monkeypatch.setattr(dialogs_startup_module, 'is_admin', lambda: True)
    assert _should_sync_autostart_on_launch(True)
    assert not _should_sync_autostart_on_launch(False)


def test_autostart_resync_runs_without_admin_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dialogs_startup_module.sys, 'platform', 'win32')
    monkeypatch.setattr(dialogs_startup_module, 'is_admin', lambda: False)

    assert _should_sync_autostart_on_launch(True)


def test_env_proxy_migration_silently_updates_legacy_users_once() -> None:
    config = config_with(
        proxy_mode=ProxyMode.HOSTS,
        first_time_setup_complete=True,
        env_proxy_migration_v1_complete=False,
    )

    assert _prepare_env_proxy_migration(config) is True
    assert config.settings.proxy_mode == 'env'
    assert config.state.env_proxy_migration_v1_complete is True

    config.settings.proxy_mode = ProxyMode.HOSTS
    assert _prepare_env_proxy_migration(config) is False
    assert config.settings.proxy_mode == 'hosts'


def test_env_proxy_migration_uses_first_time_guide_for_new_users() -> None:
    config = config_with(
        proxy_mode=ProxyMode.HOSTS,
        first_time_setup_complete=False,
        env_proxy_migration_v1_complete=False,
    )

    assert _prepare_env_proxy_migration(config) is False
    assert config.settings.proxy_mode == 'env'
    assert config.state.env_proxy_migration_v1_complete is True


def test_completed_env_proxy_migration_preserves_hosts_choice() -> None:
    config = config_with(
        proxy_mode=ProxyMode.HOSTS,
        first_time_setup_complete=True,
        env_proxy_migration_v1_complete=True,
    )

    assert _prepare_env_proxy_migration(config) is False
    assert config.settings.proxy_mode == 'hosts'


def test_run_on_boot_failure_can_launch_one_time_admin_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected: list[str] = []
    monkeypatch.setattr(dialogs_startup_module.sys, 'platform', 'win32')

    class _MessageBox:
        class Icon:
            Warning = object()
            Information = object()

        class ButtonRole:
            AcceptRole = object()
            RejectRole = object()

        class StandardButton:
            Ok = object()

        def __init__(self, _parent: object) -> None:
            self._buttons: list[tuple[str, object]] = []

        def setWindowTitle(self, _title: object) -> None:
            pass

        def setIcon(self, _icon: object) -> None:
            pass

        def setText(self, text: str) -> None:
            selected.append(text)

        def setWindowIcon(self, _icon: object) -> None:
            pass

        def setStandardButtons(self, _buttons: object) -> None:
            pass

        def addButton(self, text: str, _role: object) -> object:
            button = object()
            self._buttons.append((text, button))
            if text == 'Repair Now (Recommended)':
                self._clicked = button
            return button

        def setDefaultButton(self, _button: object) -> None:
            pass

        def exec(self) -> None:
            pass

        def clickedButton(self) -> object | None:
            return self._clicked

    relaunches: list[dict[str, object]] = []
    monkeypatch.setattr(dialogs_startup_module, 'QMessageBox', _MessageBox)
    monkeypatch.setattr(
        dialogs_startup_module, 'relaunch_as_admin',
        _kwargs_callback(lambda **kwargs: relaunches.append(kwargs) or True),
    )

    _show_run_on_boot_failure(None)

    assert 'confirms whether it worked' in selected[0]
    assert 'It worked' in selected[1]
    assert 'do not need to run the repair again' in selected[1]
    assert relaunches == [
        {
            'extra_args': '--repair-autostart',
            'parent_hwnd': None,
            'wait_for_completion': True,
        }
    ]


def test_nonwindows_run_on_boot_failure_never_offers_admin_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []

    class _MessageBox:
        class Icon:
            Warning = object()

        class StandardButton:
            Ok = object()

        def __init__(self, _parent: object) -> None:
            pass

        def setWindowTitle(self, _title: object) -> None:
            pass

        def setIcon(self, _icon: object) -> None:
            pass

        def setText(self, text: str) -> None:
            calls.append(('text', text))

        def setWindowIcon(self, _icon: object) -> None:
            pass

        def setStandardButtons(self, button: object) -> None:
            calls.append(('buttons', button))

        def exec(self) -> None:
            pass

    monkeypatch.setattr(dialogs_startup_module.sys, 'platform', 'darwin')
    monkeypatch.setattr(dialogs_startup_module, 'QMessageBox', _MessageBox)
    monkeypatch.setattr(
        dialogs_startup_module, 'relaunch_as_admin',
        _kwargs_callback(lambda **_kwargs: calls.append(('relaunch', True))),
    )

    _show_run_on_boot_failure(None)

    assert any(
        'Check the application log' in cast('str', value) for kind, value in calls if kind == 'text'
    )
    assert not any(kind == 'relaunch' for kind, _value in calls)


def test_nonwindows_permission_failure_does_not_offer_windows_acl(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(dialogs_permissions_module.sys, 'platform', 'darwin')
    monkeypatch.setattr(
        dialogs_permissions_module, 'QMessageBox',
        _args_callback(
            lambda *_args: (_ for _ in ()).throw(AssertionError('Windows dialog opened'))
        ),
    )

    _show_roblox_permission_failure(None, [tmp_path])


def test_windows_ca_permission_failure_extracts_install_for_acl_repair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install = tmp_path / 'Roblox' / 'Versions' / 'version-test'
    ca_file = install / 'ssl' / 'cacert.pem'
    monkeypatch.setattr(dialogs_proxy_module.sys, 'platform', 'win32')

    denied = _windows_ca_permission_denied_dirs(
        {
            'failed': [
                {
                    'resource_dir': str(install),
                    'ca_file': str(ca_file),
                    'error': "[Errno 13] Permission denied: 'cacert.pem'",
                },
                {
                    'resource_dir': str(tmp_path / 'unhealthy'),
                    'error': 'cacert.pem was not launch-healthy after direct patch',
                },
            ]
        }
    )

    assert denied == [install]


def test_windows_ca_permission_failure_offers_acl_and_retries_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install = tmp_path / 'Roblox' / 'Versions' / 'version-test'
    offered: list[tuple[object, list[Path], dict[str, object]]] = []
    retries: list[bool | None] = []
    monkeypatch.setattr(dialogs_proxy_module.sys, 'platform', 'win32')
    monkeypatch.setattr(dialogs_proxy_module, 'visible_parent_widget', lambda: 'parent')
    monkeypatch.setattr(
        dialogs_proxy_module, 'show_roblox_permission_failure',
        _parent_paths_kwargs_callback(
            lambda parent, paths, **kwargs: offered.append((parent, paths, kwargs))
        ),
    )

    invoker = _ProxyErrorInvoker()
    invoker.retry_proxy.connect(lambda: retries.append(True))
    invoker.handle_proxy_error(
        'roblox_ca_patch_failed',
        {'failed': [{'resource_dir': str(install), 'error': '[WinError 5] Access is denied'}]},
    )

    assert offered[0][0] == 'parent'
    assert offered[0][1] == [install]
    assert 'cacert.pem for Env Proxy' in cast('str', offered[0][2]['failure_text'])
    cast('Callable[[], None]', offered[0][2]['on_repaired'])()
    assert retries == [True]


def test_windows_ca_nonpermission_failure_keeps_diagnostic_dialog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install = tmp_path / 'Roblox' / 'Versions' / 'version-test'
    shown: list[dict[str, object]] = []
    monkeypatch.setattr(dialogs_proxy_module.sys, 'platform', 'win32')
    monkeypatch.setattr(
        dialogs_proxy_module, 'show_roblox_ca_patch_failed_dialog',
        _details_callback(lambda details: shown.append(details)),
    )
    monkeypatch.setattr(
        dialogs_proxy_module, 'show_roblox_permission_failure',
        _args_kwargs_callback(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('ACL repair offered'))
        ),
    )
    details = {
        'failed': [
            {
                'resource_dir': str(install),
                'error': 'cacert.pem was not launch-healthy after direct patch',
            }
        ]
    }

    _ProxyErrorInvoker().handle_proxy_error('roblox_ca_patch_failed', details)

    assert shown == [details]


def test_hosts_capacity_error_does_not_retry_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[dict[str, object]] = []
    retries: list[bool | None] = []
    monkeypatch.setattr(
        dialogs_proxy_module, 'show_hosts_capacity_dialog',
        _details_callback(lambda details: shown.append(details)),
    )

    invoker = _ProxyErrorInvoker()
    invoker.retry_proxy.connect(lambda: retries.append(True))
    invoker.handle_proxy_error(
        'hosts_entries_would_exceed_limit',
        {'hosts_size_bytes': 600_000},
    )

    assert shown == [{'hosts_size_bytes': 600_000}]
    assert retries == []


def test_successful_permission_repair_runs_proxy_retry_callback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.windows import permissions as windows_permissions

    callbacks: list[bool] = []
    monkeypatch.setattr(dialogs_permissions_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(
        windows_permissions,
        'read_repair_result',
        _path_callback(lambda _path: {'ok': True, 'granted': ['version-test']}),
    )
    monkeypatch.setattr(
        windows_permissions, 'clear_pending_repair', _path_callback(lambda _path: None)
    )
    monkeypatch.setattr(
        windows_permissions, 'clear_repair_result', _path_callback(lambda _path: None)
    )

    _poll_roblox_permission_repair(
        None,
        deadline=10.0,
        on_repaired=lambda: callbacks.append(True),
    )

    assert callbacks == [True]


def test_permission_repair_poll_times_out_and_cleans_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fleasion.utils.windows import permissions as windows_permissions

    cleared: list[object] = []
    warnings: list[object] = []
    monkeypatch.setattr(dialogs_permissions_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(dialogs_permissions_module.time, 'monotonic', lambda: 20.0)
    monkeypatch.setattr(
        windows_permissions, 'read_repair_result', _path_callback(lambda _path: None)
    )
    monkeypatch.setattr(
        windows_permissions,
        'clear_pending_repair',
        _path_callback(lambda path: cleared.append(('pending', path))),
    )
    monkeypatch.setattr(
        windows_permissions,
        'clear_repair_result',
        _path_callback(lambda path: cleared.append(('result', path))),
    )
    monkeypatch.setattr(
        dialogs_permissions_module.QMessageBox,
        'warning',
        _args_callback(lambda *args: warnings.append(args)),
    )

    _poll_roblox_permission_repair(object(), deadline=10.0)

    assert cleared == [('pending', tmp_path), ('result', tmp_path)]
    assert len(warnings) == 1


def test_repair_autostart_once_syncs_only_from_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[object] = []

    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: True)
    monkeypatch.setattr(
        repairs_module.SettingsFile, 'read_preferences',
        staticmethod(lambda _path: Settings(proxy_mode=ProxyMode.ENV)),
    )
    monkeypatch.setattr(
        repairs_module, 'log_buffer',
        type('Log', (), {'log': staticmethod(_args_callback(lambda *args: None))})(),
    )
    monkeypatch.setattr(repairs_module, 'CONFIG_DIR', tmp_path)

    from fleasion.utils.integration import autostart
    from fleasion.utils.windows import permissions as windows_permissions

    monkeypatch.setattr(
        windows_permissions,
        'windows_user_id_from_sid',
        _str_callback(lambda sid: 'TestDomain\\OriginalUser' if sid == 'S-1-5-21-1234' else ''),
    )

    monkeypatch.setattr(
        autostart,
        'sync_autostart',
        _enabled_config_kwargs_callback(
            lambda enabled, config_dir, **kwargs: (
                calls.append((enabled, config_dir, kwargs)) or True
            )
        ),
    )

    assert _repair_autostart_once('S-1-5-21-1234') == 0
    assert calls == [
        (
            True,
            tmp_path,
            {
                'windows_user_id': 'TestDomain\\OriginalUser',
                'proxy_mode': ProxyMode.ENV,
            },
        )
    ]


def test_repair_autostart_once_can_remove_legacy_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[object] = []

    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: True)
    monkeypatch.setattr(
        repairs_module.SettingsFile, 'read_preferences',
        staticmethod(lambda _path: Settings(proxy_mode=ProxyMode.ENV)),
    )
    monkeypatch.setattr(
        repairs_module, 'log_buffer',
        type('Log', (), {'log': staticmethod(_args_callback(lambda *args: None))})(),
    )
    monkeypatch.setattr(repairs_module, 'CONFIG_DIR', tmp_path)

    from fleasion.utils.integration import autostart

    monkeypatch.setattr(
        autostart,
        'sync_autostart',
        _enabled_config_kwargs_callback(
            lambda enabled, config_dir, **kwargs: (
                calls.append((enabled, config_dir, kwargs)) or True
            )
        ),
    )

    assert _repair_autostart_once(enabled=False) == 0
    assert calls == [
        (
            False,
            tmp_path,
            {'windows_user_id': None, 'proxy_mode': ProxyMode.ENV},
        )
    ]


def test_windows_elevation_carries_original_desktop_sid(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleasion.utils.windows import permissions as windows_permissions

    monkeypatch.setattr(elevation_module.sys, 'platform', 'win32')
    monkeypatch.setattr(
        windows_permissions,
        'current_windows_user_identity',
        lambda: ('S-1-5-21-1234', r'DesktopDomain\OriginalUser'),
    )
    args = ['--repair-autostart']

    assert _append_windows_requesting_user_args(args)

    assert args == [
        '--repair-autostart',
        '--fleasion-requesting-user-sid=S-1-5-21-1234',
    ]


def test_roblox_permission_prompt_requests_targeted_elevation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    selected: list[str] = []
    relaunches: list[dict[str, object]] = []
    monkeypatch.setattr(dialogs_permissions_module.sys, 'platform', 'win32')

    class _MessageBox:
        class Icon:
            Warning = object()

        class ButtonRole:
            AcceptRole = object()
            RejectRole = object()

        def __init__(self, _parent: object) -> None:
            self._clicked = None

        def setWindowTitle(self, _title: object) -> None:
            pass

        def setIcon(self, _icon: object) -> None:
            pass

        def setText(self, text: str) -> None:
            selected.append(text)

        def setWindowIcon(self, _icon: object) -> None:
            pass

        def addButton(self, text: str, _role: object) -> object:
            button = object()
            if text.startswith('Grant access'):
                self._clicked = button
            return button

        def setDefaultButton(self, _button: object) -> None:
            pass

        def exec(self) -> None:
            pass

        def clickedButton(self) -> object | None:
            return self._clicked

    monkeypatch.setattr(dialogs_permissions_module, 'QMessageBox', _MessageBox)
    monkeypatch.setattr(dialogs_permissions_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(
        dialogs_permissions_module, 'relaunch_as_admin',
        _kwargs_callback(lambda **kwargs: relaunches.append(kwargs) or True),
    )

    from fleasion.utils.windows import permissions as windows_permissions

    pending: list[object] = []
    monkeypatch.setattr(
        windows_permissions,
        'write_pending_repair',
        _paths_config_callback(lambda paths, config_dir: pending.extend(paths) or True),
    )
    monkeypatch.setattr(
        windows_permissions, 'clear_repair_result', _path_callback(lambda _path: None)
    )

    _show_roblox_permission_failure(None, [tmp_path / 'Roblox' / 'version-old'])

    assert 'current Windows account' in selected[0]
    assert pending == [tmp_path / 'Roblox' / 'version-old']
    assert relaunches == [{'extra_args': '--repair-roblox-permissions', 'parent_hwnd': None}]


def test_repair_roblox_permissions_once_writes_result_and_clears_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: True)
    monkeypatch.setattr(repairs_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(
        repairs_module, 'log_buffer',
        type('Log', (), {'log': staticmethod(_args_callback(lambda *args: None))})(),
    )

    from fleasion.utils.windows import permissions as windows_permissions

    paths = [tmp_path / 'Roblox' / 'version-old']
    monkeypatch.setattr(
        windows_permissions, 'read_pending_repair', _path_callback(lambda _path: paths)
    )
    monkeypatch.setattr(
        windows_permissions,
        'grant_current_user_modify_access',
        _values_kwargs_callback(
            lambda values, **kwargs: {
                'ok': kwargs.get('user_sid') == 'S-1-5-21-1234',
                'granted': [str(values[0])],
                'failed': [],
            }
        ),
    )
    results: list[object] = []
    monkeypatch.setattr(
        windows_permissions,
        'write_repair_result',
        _result_path_callback(lambda result, _path: results.append(result)),
    )
    cleared: list[object] = []
    monkeypatch.setattr(
        windows_permissions,
        'clear_pending_repair',
        _path_callback(lambda path: cleared.append(path)),
    )

    assert _repair_roblox_permissions_once('S-1-5-21-1234') == 0
    assert results == [{'ok': True, 'granted': [str(paths[0])], 'failed': []}]
    assert cleared == [tmp_path]


def test_repair_windows_firewall_once_writes_result_and_clears_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: True)
    monkeypatch.setattr(repairs_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(
        repairs_module, 'log_buffer',
        type('Log', (), {'log': staticmethod(_args_callback(lambda *args: None))})(),
    )

    from fleasion.utils.windows import firewall as windows_firewall

    monkeypatch.setattr(windows_firewall, 'read_pending_repair', _path_callback(lambda _path: True))
    monkeypatch.setattr(
        windows_firewall,
        'install_fleasion_firewall_rules',
        lambda: {'ok': True, 'rules': ['in', 'out'], 'failed': []},
    )
    results: list[object] = []
    monkeypatch.setattr(
        windows_firewall,
        'write_repair_result',
        _result_path_callback(lambda result, _path: results.append(result)),
    )
    cleared: list[object] = []
    monkeypatch.setattr(
        windows_firewall,
        'clear_pending_repair',
        _path_callback(lambda path: cleared.append(path)),
    )

    assert _repair_windows_firewall_once() == 0
    assert results == [{'ok': True, 'rules': ['in', 'out'], 'failed': []}]
    assert cleared == [tmp_path]


def test_privileged_hosts_cleanup_uses_pkexec_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(repairs_module.sys, 'platform', 'linux')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: False)
    monkeypatch.setattr(
        'fleasion.utils.linux.proxy_helper.cleanup_hosts_with_pkexec',
        lambda: calls.append(True) or True,
    )

    assert _run_privileged_hosts_cleanup() is True
    assert calls == [True]


def test_privileged_hosts_cleanup_waits_for_windows_elevated_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    parent = object()
    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: False)
    monkeypatch.setattr(
        repairs_module, 'window_handle',
        _object_callback(lambda widget: 123 if widget is parent else None),
    )

    def _relaunch(**kwargs: object) -> bool:
        completion = cast('_RelaunchCompletionAdapter', kwargs.pop('completion'))
        assert completion == {}
        completion.update({'wait_result': 0, 'exit_code_read': True, 'exit_code': 0})
        calls.append(kwargs)
        return True

    monkeypatch.setattr(repairs_module, 'relaunch_as_admin', _relaunch)

    assert _run_privileged_hosts_cleanup(parent) is True
    assert calls == [
        {
            'extra_args': '--cleanup-hosts',
            'parent_hwnd': 123,
            'wait_for_completion': True,
            'wait_timeout_ms': 15 * 60 * 1000,
        }
    ]


def test_privileged_hosts_cleanup_logs_known_elevated_child_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logs: list[tuple[object, ...]] = []
    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: False)
    monkeypatch.setattr(repairs_module, 'window_handle', _object_callback(lambda _widget: None))

    def _relaunch(**kwargs: object) -> bool:
        completion = cast('_RelaunchCompletionAdapter', kwargs['completion'])
        completion['exit_code'] = _HOSTS_CLEANUP_NOT_ADMIN_EXIT
        return False

    monkeypatch.setattr(repairs_module, 'relaunch_as_admin', _relaunch)
    monkeypatch.setattr(
        repairs_module.log_buffer, 'log', _args_callback(lambda *args: logs.append(args))
    )

    assert _run_privileged_hosts_cleanup() is False
    assert any('did not receive an administrator token' in cast('str', entry[1]) for entry in logs)


def test_privileged_hosts_cleanup_classifies_still_active_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logs: list[tuple[object, ...]] = []
    monkeypatch.setattr(repairs_module.sys, 'platform', 'win32')
    monkeypatch.setattr(repairs_module, 'is_admin', lambda: False)
    monkeypatch.setattr(repairs_module, 'window_handle', _object_callback(lambda _widget: None))

    def _relaunch(**kwargs: object) -> bool:
        completion = cast('_RelaunchCompletionAdapter', kwargs['completion'])
        completion.update({'wait_result': 258, 'exit_code_read': False, 'exit_code': None})
        return False

    monkeypatch.setattr(repairs_module, 'relaunch_as_admin', _relaunch)
    monkeypatch.setattr(
        repairs_module.log_buffer, 'log', _args_callback(lambda *args: logs.append(args))
    )

    assert _run_privileged_hosts_cleanup() is False
    assert any('still running' in cast('str', entry[1]) for entry in logs)
    assert not any('exit=259' in cast('str', entry[1]) for entry in logs)


def test_elevated_hosts_cleanup_reports_write_failure(monkeypatch: pytest.MonkeyPatch) -> None:

    monkeypatch.setattr(repairs_module, 'is_admin', lambda: True)

    def _remove(_hosts: object, *, error_details: dict[str, object]) -> bool:
        error_details['error'] = 'access denied by host protection'
        return False

    monkeypatch.setattr(hosts_file, 'remove_hosts_entries', _remove)

    assert _cleanup_hosts_once() == _HOSTS_CLEANUP_WRITE_FAILED_EXIT


def test_elevated_hosts_cleanup_reports_unexpected_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    monkeypatch.setattr(repairs_module, 'is_admin', lambda: True)
    monkeypatch.setattr(
        hosts_file, 'remove_hosts_entries',
        _args_kwargs_callback(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('boom'))
        ),
    )

    assert _cleanup_hosts_once() == _HOSTS_CLEANUP_UNEXPECTED_EXIT


def test_stale_env_hosts_dialog_runs_privileged_repair(monkeypatch: pytest.MonkeyPatch) -> None:

    # A live Fleasion instance in the developer's session must not redirect
    # this isolated dialog test into the unrelated proxy-owner guard.
    monkeypatch.setattr(processes, 'other_proxy_owner_alive', lambda: False)
    stale = iter([True, False])
    calls: list[tuple[_VisibleOwner, bool]] = []
    monkeypatch.setattr(
        hosts_file, 'has_stale_hosts_entries', _object_callback(lambda _hosts: next(stale))
    )
    monkeypatch.setattr(dialogs_hosts_module, 'INTERCEPT_HOSTS', frozenset({'assetdelivery.roblox.com'}))
    monkeypatch.setattr(dialogs_hosts_module, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(
        dialogs_hosts_module, 'run_privileged_hosts_cleanup',
        _visible_owner_callback(lambda owner: calls.append((owner, owner.visible)) or True),
    )

    class _MessageBox:
        class Icon:
            Warning = object()

        class ButtonRole:
            AcceptRole = object()
            RejectRole = object()

        def __init__(self, _parent: object) -> None:
            self._clicked = None

        def setWindowTitle(self, _title: object) -> None:
            pass

        def setIcon(self, _icon: object) -> None:
            pass

        def setText(self, _text: object) -> None:
            pass

        def setInformativeText(self, _text: object) -> None:
            pass

        def addButton(self, text: str, _role: object) -> object:
            button = type(
                'Button', (), {'setEnabled': _two_object_callback(lambda self, _enabled: None)}
            )()
            if text.startswith('Fix Hosts File'):
                self._clicked = button
            return button

        def setDefaultButton(self, _button: object) -> None:
            pass

        def exec(self) -> None:
            pass

        def clickedButton(self) -> object | None:
            return self._clicked

        def show(self) -> None:
            self.visible = True

        def raise_(self) -> None:
            pass

        def activateWindow(self) -> None:
            pass

        def hide(self) -> None:
            self.visible = False

    monkeypatch.setattr(dialogs_hosts_module, 'QMessageBox', _MessageBox)
    monkeypatch.setattr(dialogs_hosts_module.QApplication, 'processEvents', lambda: None)

    _show_env_proxy_stale_hosts_dialog()

    assert len(calls) == 1
    owner, was_visible = calls[0]
    assert isinstance(owner, _MessageBox)
    assert was_visible is True
    assert owner.visible is False


def test_windows_upstream_dialog_requests_targeted_firewall_repair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[object, object]] = []
    relaunches: list[dict[str, object]] = []
    monkeypatch.setattr(dialogs_permissions_module.sys, 'platform', 'win32')
    monkeypatch.setattr(dialogs_permissions_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(dialogs_permissions_module, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(dialogs_permissions_module, 'window_handle', _object_callback(lambda _widget: None))
    monkeypatch.setattr(
        dialogs_permissions_module, 'relaunch_as_admin',
        _kwargs_callback(lambda **kwargs: relaunches.append(kwargs) or True),
    )
    monkeypatch.setattr(dialogs_permissions_module.QTimer, 'singleShot', _args_callback(lambda *_args: None))
    monkeypatch.setattr(
        dialogs_permissions_module, 'log_buffer',
        type(
            'Log',
            (),
            {
                'log': staticmethod(
                    _args_callback(lambda *args: calls.append(cast('tuple[object, object]', args)))
                )
            },
        )(),
    )

    class _MessageBox:
        class Icon:
            Warning = object()

        class ButtonRole:
            AcceptRole = object()
            ActionRole = object()
            RejectRole = object()

        def __init__(self, _parent: object) -> None:
            self._clicked = None

        def setWindowTitle(self, _title: object) -> None:
            pass

        def setIcon(self, _icon: object) -> None:
            pass

        def setText(self, text: str) -> None:
            calls.append(('text', text))

        def setInformativeText(self, text: str) -> None:
            calls.append(('informative', text))

        def addButton(self, text: str, _role: object) -> object:
            button = object()
            if text == 'Allow Fleasion Through Firewall':
                self._clicked = button
            return button

        def setDefaultButton(self, _button: object) -> None:
            pass

        def exec(self) -> None:
            pass

        def clickedButton(self) -> object | None:
            return self._clicked

        def parentWidget(self) -> None:
            return None

    monkeypatch.setattr(dialogs_permissions_module, 'QMessageBox', _MessageBox)

    from fleasion.utils.windows import firewall as windows_firewall

    monkeypatch.setattr(
        windows_firewall,
        'get_fleasion_firewall_rule_status',
        lambda: {'ok': False, 'missing': ['out']},
    )
    pending: list[object] = []
    monkeypatch.setattr(
        windows_firewall,
        'write_pending_repair',
        _path_callback(lambda config_dir: pending.append(config_dir)),
    )
    monkeypatch.setattr(windows_firewall, 'clear_repair_result', _path_callback(lambda _path: None))
    monkeypatch.setattr(
        windows_firewall, 'clear_pending_repair', _path_callback(lambda _path: None)
    )

    _show_windows_upstream_firewall_dialog(
        {'host': 'assetdelivery.roblox.com', 'proxy_mode': ProxyMode.ENV}
    )

    informative = next(cast('str', value) for kind, value in calls if kind == 'informative')
    assert 'Private and Public networks' in informative
    assert 'only Fleasion program rules' in informative
    assert pending == [tmp_path]
    assert relaunches == [{'extra_args': '--repair-firewall', 'parent_hwnd': None}]


def test_windows_upstream_dialog_escalates_when_firewall_rules_already_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import webbrowser

    opened: list[str] = []
    calls: list[tuple[object, object]] = []
    monkeypatch.setattr(dialogs_permissions_module.sys, 'platform', 'win32')
    monkeypatch.setattr(dialogs_permissions_module, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(
        webbrowser,
        'open',
        _str_callback(lambda url: opened.append(url)),
    )
    monkeypatch.setattr(
        dialogs_permissions_module, 'log_buffer',
        type(
            'Log',
            (),
            {
                'log': staticmethod(
                    _args_callback(lambda *args: calls.append(cast('tuple[object, object]', args)))
                )
            },
        )(),
    )

    class _MessageBox:
        class Icon:
            Warning = object()

        class ButtonRole:
            ActionRole = object()
            RejectRole = object()

        def __init__(self, _parent: object) -> None:
            self._clicked = None

        def setWindowTitle(self, title: str) -> None:
            calls.append(('title', title))

        def setIcon(self, _icon: object) -> None:
            pass

        def setText(self, text: str) -> None:
            calls.append(('text', text))

        def setInformativeText(self, text: str) -> None:
            calls.append(('informative', text))

        def addButton(self, text: str, _role: object) -> object:
            button = object()
            if text == 'Get Help on Discord':
                self._clicked = button
            return button

        def setDefaultButton(self, _button: object) -> None:
            pass

        def exec(self) -> None:
            pass

        def clickedButton(self) -> object | None:
            return self._clicked

    monkeypatch.setattr(dialogs_permissions_module, 'QMessageBox', _MessageBox)

    from fleasion.utils.windows import firewall as windows_firewall

    monkeypatch.setattr(
        windows_firewall,
        'get_fleasion_firewall_rule_status',
        lambda: {'ok': True, 'rules': ['in', 'out'], 'missing': []},
    )
    monkeypatch.setattr(
        dialogs_permissions_module, 'relaunch_as_admin',
        _kwargs_callback(
            lambda **_kwargs: (_ for _ in ()).throw(AssertionError('repair should not repeat'))
        ),
    )

    _show_windows_upstream_firewall_dialog({'host': 'assetdelivery.roblox.com'})

    informative = next(cast('str', value) for kind, value in calls if kind == 'informative')
    assert 'already installed' in informative
    assert 'Fleasion Discord' in informative
    assert opened == ['https://discord.gg/hXyhKehEZF']


def test_env_proxy_studio_launch_is_completely_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    qt_app = QApplication.instance() or QApplication([])
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        auto_delete_cache_on_exit=False,
    )
    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(config)
    _monitor_studio_signal(monitor).disconnect(_monitor_on_studio_detected(monitor))
    notifications: list[bool] = []
    _monitor_studio_signal(monitor).connect(lambda: notifications.append(True))

    monkeypatch.setattr(roblox_monitor_module, 'is_roblox_running', lambda: False)
    monkeypatch.setattr(roblox_monitor_module, 'is_studio_running', lambda: True)
    monkeypatch.setattr(
        roblox_monitor_module,
        'get_roblox_studio_exe_path',
        lambda: (_ for _ in ()).throw(AssertionError('Env mode must not inspect Studio')),
    )

    _check_roblox_status_locked(monitor)

    assert notifications == []
    assert _monitor_studio_was_running(monitor) is True
    assert qt_app is not None


def test_windows_desktop_player_launch_uses_env_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    qt_app = QApplication.instance() or QApplication([])
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        auto_delete_cache_on_exit=False,
    )
    lifecycle_calls: list[object] = []

    class _Lifecycle:
        owns_player = False
        operation_in_progress = False

        def handle_player_launch(self, exe_path: str | Path) -> bool:
            lifecycle_calls.append(Path(exe_path))
            return True

    proxy_master = SimpleNamespace(set_roblox_player_running=_bool_callback(lambda _running: None))
    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(
        config,
        proxy_master=proxy_master,
        env_lifecycle=_Lifecycle(),
    )
    player_exe = tmp_path / 'Roblox' / 'RobloxPlayerBeta.exe'
    monkeypatch.setattr(core_module.sys, 'platform', 'win32')
    monkeypatch.setattr(roblox_monitor_module, 'is_roblox_running', lambda: True)
    monkeypatch.setattr(roblox_monitor_module, 'is_studio_running', lambda: False)
    monkeypatch.setattr(roblox_monitor_module, 'get_roblox_player_exe_path', lambda: player_exe)
    monkeypatch.setattr(
        roblox_monitor_module, 'run_in_thread', _callable_callback(lambda function: function)
    )
    monkeypatch.setattr(
        roblox_monitor_module,
        '_platform_windows',
        SimpleNamespace(
            is_roblox_gdk_env_proxy_armed=lambda: False,
            is_gdk_env_proxy_activation_in_progress=lambda: False,
            is_env_proxy_relaunched_player_running=lambda: False,
            env_proxy_players=SimpleNamespace(
                find_new=lambda: {101}, leave=_path_callback(lambda _path: None)
            ),
            is_roblox_gdk_exe_path=_path_callback(lambda _path: False),
        ),
    )

    _check_roblox_status_locked(monitor)

    assert lifecycle_calls == [player_exe]
    assert _monitor_suppresses_next_player_exit_cache_delete(monitor) is False
    assert qt_app is not None


@pytest.mark.parametrize(
    'scenario',
    [
        'missed-gap', 'observed-gap', 'gdk', 'failed', 'hosts', 'disabled',
        'failed-after-observed-gap', 'failed-after-missed-gap', 'exception-after-gap',
        'disabled-during-gap',
    ],
)
def test_windows_auto_cache_clear_on_real_player_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str
) -> None:
    from fleasion.proxy.runtime import env_lifecycle as lifecycle_module
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController

    qt_app = QApplication.instance() or QApplication([])
    config = config_with(
        proxy_mode=ProxyMode.HOSTS if scenario == 'hosts' else ProxyMode.ENV,
        proxy_features_enabled=True,
        auto_delete_cache_on_exit=scenario != 'disabled',
    )
    exe_path = tmp_path / 'RobloxPlayerBeta.exe'
    pid: int | None = None
    pending: list[Callable[[], object]] = []
    deletions: list[bool] = []
    relaunches: list[int] = []
    handled = {202}

    def new_players() -> set[int]:
        if scenario == 'gdk' or pid is None:
            return set()
        return {pid} - handled

    platform = SimpleNamespace(
        is_roblox_gdk_exe_path=_path_callback(lambda _path: scenario == 'gdk'),
        is_roblox_gdk_env_proxy_armed=lambda: True,
        is_gdk_env_proxy_activation_in_progress=lambda: False,
        is_env_proxy_relaunched_player_running=lambda: pid == 202,
        env_proxy_players=SimpleNamespace(
            was_started=_path_callback(lambda _path: False),
            find_new=new_players,
            leave=handled.update,
        ),
        player_age_seconds=_path_callback(lambda _path: 0.0),
    )
    monkeypatch.setattr(roblox_monitor_module, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_LINUX', False)
    monkeypatch.setattr(roblox_monitor_module, '_platform_windows', platform)
    monkeypatch.setattr(lifecycle_module, 'platform_windows', platform)
    monkeypatch.setattr(roblox_monitor_module, 'is_roblox_running', lambda: pid is not None)
    monkeypatch.setattr(roblox_monitor_module, 'is_studio_running', lambda: False)
    monkeypatch.setattr(roblox_monitor_module, 'get_roblox_player_exe_path', lambda: exe_path)

    def queue_thread(function: Callable[..., object]) -> Callable[..., None]:
        def enqueue(*args: object, **kwargs: object) -> None:
            pending.append(lambda: function(*args, **kwargs))

        return enqueue

    def drain_workers() -> None:
        while pending:
            pending.pop(0)()

    def delete_cache(*, terminate_running: bool = True) -> list[str]:
        deletions.append(terminate_running)
        return []

    monkeypatch.setattr(roblox_monitor_module, 'run_in_thread', queue_thread)
    monkeypatch.setattr(roblox_monitor_module, 'delete_cache', delete_cache)
    proxy = SimpleNamespace(
        set_roblox_player_running=_bool_callback(lambda _running: None),
        wait_for_env_proxy_ready=_kwargs_callback(lambda **_kwargs: True),
        ca_guard=SimpleNamespace(
            ensure=_args_kwargs_callback(lambda *_args, **_kwargs: {'success': True}),
            monitor=_args_callback(lambda *_args: {'success': True}),
            refresh_and_restart=_path_callback(lambda _path: None),
        ),
        roblox_env_proxy_url=lambda: 'http://127.0.0.1:58443',
        prepare_custom_fflags_for_player_launch=lambda: None,
        verified_sober_session_identity=lambda: None,
    )

    def relaunch(*_args: object) -> bool:
        nonlocal pid
        relaunches.append(1)
        if scenario == 'failed':
            return False
        pid = None
        if scenario in {
            'observed-gap', 'failed-after-observed-gap', 'exception-after-gap',
            'disabled-during-gap',
        }:
            _check_roblox_status_locked(monitor)
            assert not pending
            # Further closed samples during the handoff must not schedule cleanup
            _check_roblox_status_locked(monitor)
            assert not pending
        if scenario == 'disabled-during-gap':
            config.settings.auto_delete_cache_on_exit = False
            _check_roblox_status_locked(monitor)
            return False
        if scenario == 'exception-after-gap':
            raise OSError('simulated spawn failure')
        if scenario in {'failed-after-observed-gap', 'failed-after-missed-gap'}:
            return False
        pid = 202
        return True

    lifecycle_factory = cast('Callable[..., EnvProxyLifecycleController]', EnvProxyLifecycleController)
    lifecycle = lifecycle_factory(
        settings=config.settings,
        proxy_master=proxy,
        resolve_player_exe=lambda: exe_path,
        relaunch_player=relaunch,
        is_player_running=lambda: pid is not None,
        get_player_identity=lambda: (pid, str(exe_path)) if pid is not None else None,
        terminate_player=lambda: False,
        wait_for_player_exit=_float_callback(lambda _timeout: pid is None),
    )
    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(config, proxy, env_lifecycle=lifecycle)
    pid = 101
    _check_roblox_status_locked(monitor)
    drain_workers()
    _check_roblox_status_locked(monitor)
    drain_workers()
    assert len(relaunches) == (0 if scenario in {'gdk', 'hosts'} else 1)
    if scenario in {'failed-after-observed-gap', 'failed-after-missed-gap', 'exception-after-gap'}:
        assert deletions == [False]
    else:
        assert deletions == []

    # The user exits after the launch or adoption completes
    pid = None
    _check_roblox_status_locked(monitor)
    drain_workers()
    _check_roblox_status_locked(monitor)
    drain_workers()
    assert deletions == ([] if scenario in {'disabled', 'disabled-during-gap'} else [False])
    assert not lifecycle.owns_player
    assert qt_app is not None


def test_linux_browser_sober_launch_is_always_adopted_without_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qt_app = QApplication.instance() or QApplication([])
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        auto_delete_cache_on_exit=False,
    )
    lifecycle_calls: list[object] = []

    class _Lifecycle:
        owns_player = False

        def handle_player_launch(self, _exe_path: object) -> bool:
            lifecycle_calls.append('relaunch')
            return True

        def handle_adopted_player_launch(self, exe_path: str | Path) -> bool:
            lifecycle_calls.append(('adopt', Path(exe_path)))
            return True

    proxy_master = SimpleNamespace(
        set_roblox_player_running=_bool_callback(lambda _running: None),
        linux_client=linux_session(),
    )
    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(
        config,
        proxy_master=proxy_master,
        env_lifecycle=_Lifecycle(),
    )
    monkeypatch.setattr(core_module.sys, 'platform', 'linux')
    monkeypatch.setattr(roblox_monitor_module, 'is_roblox_running', lambda: True)
    monkeypatch.setattr(roblox_monitor_module, 'is_studio_running', lambda: False)
    monkeypatch.setattr(roblox_monitor_module, 'selected_linux_client_app_id', lambda: 'org.vinegarhq.Sober')
    monkeypatch.setattr(
        roblox_monitor_module, 'run_in_thread', _callable_callback(lambda function: function)
    )

    _check_roblox_status_locked(monitor)

    assert lifecycle_calls == [('adopt', Path('org.vinegarhq.Sober'))]
    assert qt_app is not None


def test_linux_auto_cache_clear_waits_and_never_requests_player_termination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = config_with(proxy_mode=ProxyMode.ENV, proxy_features_enabled=True, auto_delete_cache_on_exit=True)
    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(config)
    events: list[object] = []

    def wait(delay: float) -> None:
        events.append(('settle', delay))

    def clear_cache(*, terminate_running: bool = True) -> list[str]:
        events.append(('clear', terminate_running))
        return ['Sober started or is still running; automatic cache deletion skipped']

    monkeypatch.setattr(roblox_monitor_module.time, 'sleep', wait)
    monkeypatch.setattr(roblox_monitor_module, 'delete_cache', clear_cache)
    monitor._delete_cache_background()  # pyright: ignore[reportPrivateUsage]
    assert events == [('settle', 1.5), ('clear', False)]


def test_linux_auto_replays_new_sober_after_rosemary_with_original_uri(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.utils.linux.launch.sober_replay import SoberLaunchSnapshot

    qt_app = QApplication.instance() or QApplication([])
    config = config_with(
        proxy_mode=ProxyMode.ENV, proxy_features_enabled=True,
        linux_client='auto', auto_delete_cache_on_exit=True,
    )
    calls: list[object] = []
    uri = 'roblox-player:1+gameinfo:private-one-use-ticket'
    snapshot = SoberLaunchSnapshot(
        'app-flatpak-org.vinegarhq.Sober-new.scope', 321, 500, (uri,), Path.home(),
    )

    class _Proxy:
        is_running = True
        linux_client = linux_session(LinuxClientKey.ROSEMARY)

        def wait_for_env_proxy_ready(self, timeout: float = 15.0) -> bool:
            calls.append(('ready', timeout))
            return True

        def stop(self) -> None:
            calls.append('stop')
            self.is_running = False

        def start(self) -> None:
            calls.append('start')
            self.is_running = True
            self.linux_client.key = LinuxClientKey.SOBER
            self.linux_client.env_proxy_override_key = LinuxClientKey.SOBER

        def rearm_custom_fflag_delivery_for_player_launch(self) -> None:
            calls.append('rearm_flags')

        def set_roblox_player_running(self, running: bool) -> None:
            calls.append(('running', running))

    class _Lifecycle:
        operation_in_progress = False

        def note_unexpected_player_exit(self) -> None:
            calls.append('release_old_owner')

        def handle_adopted_player_launch(self, exe_path: Path) -> bool:
            calls.append(('adopt', exe_path))
            return True

    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(config)
    proxy = _Proxy()
    monkeypatch.setattr(monitor, '_proxy_master', proxy)
    monkeypatch.setattr(monitor, 'env_lifecycle', _Lifecycle())
    monkeypatch.setattr(monitor, '_sober_preexisting_scope', None)
    monkeypatch.setattr(monitor, '_sober_preexisting_ambiguous', False)
    monkeypatch.setattr(roblox_monitor_module, 'capture_sober_launch', lambda: snapshot)
    monkeypatch.setattr(
        roblox_monitor_module, 'replay_sober_launch',
        lambda capture: calls.append(('replay', capture)) or True,
    )
    selected_client = {'key': LinuxClientKey.SOBER}

    def selected_installation() -> SimpleNamespace:
        key = selected_client['key']
        return SimpleNamespace(key=key, display_name=key.capitalize())

    monkeypatch.setattr(
        roblox_monitor_module, 'get_selected_linux_client_installation', selected_installation,
    )
    monkeypatch.setattr(roblox_monitor_module, 'is_linux_client_running', lambda _client: True)
    monkeypatch.setattr(roblox_monitor_module, 'is_studio_running', lambda: False)
    monkeypatch.setattr(
        roblox_monitor_module, 'selected_linux_client_app_id', lambda: 'org.vinegarhq.Sober',
    )
    monkeypatch.setattr(roblox_monitor_module, 'run_in_thread', lambda action: action)

    # The first poll captures and relaunches without adopting the old process
    _check_roblox_status_locked(monitor)
    assert calls.index('stop') < calls.index('start') < calls.index(('replay', snapshot))
    assert 'rearm_flags' in calls
    assert ('adopt', Path('org.vinegarhq.Sober')) not in calls
    assert not monitor.was_running

    # While Sober is restarting, a still-running Rosemary must not retake Auto
    selected_client['key'] = LinuxClientKey.ROSEMARY
    _check_roblox_status_locked(monitor)
    assert proxy.linux_client.key == 'sober'
    assert calls.count('start') == 1

    # The replacement is adopted on the next tick after it appears
    selected_client['key'] = LinuxClientKey.SOBER
    _check_roblox_status_locked(monitor)
    assert ('adopt', Path('org.vinegarhq.Sober')) in calls
    assert calls.count(('replay', snapshot)) == 1
    assert qt_app is not None


def test_linux_auto_does_not_relaunch_preexisting_sober(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.utils.linux.launch.sober_replay import SoberLaunchSnapshot

    config = config_with(
        proxy_mode=ProxyMode.ENV, proxy_features_enabled=True,
        linux_client='auto', auto_delete_cache_on_exit=False,
    )
    snapshot = SoberLaunchSnapshot(
        'app-flatpak-org.vinegarhq.Sober-existing.scope', 321, 500, (), Path.home(),
    )
    calls: list[str] = []

    class _Proxy:
        is_running = True
        linux_client = linux_session(LinuxClientKey.ROSEMARY)

        def wait_for_env_proxy_ready(self, timeout: float = 0.0) -> bool:
            return True

        def stop(self) -> None:
            calls.append('stop')

        def start(self) -> None:
            calls.append('start')
            self.linux_client.key = LinuxClientKey.SOBER
            self.linux_client.env_proxy_override_key = LinuxClientKey.SOBER

        def set_roblox_player_running(self, _running: bool) -> None:
            return None

    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(config)
    monkeypatch.setattr(monitor, '_proxy_master', _Proxy())
    monkeypatch.setattr(monitor, '_sober_preexisting_scope', snapshot.scope)
    monkeypatch.setattr(roblox_monitor_module, 'capture_sober_launch', lambda: snapshot)
    monkeypatch.setattr(roblox_monitor_module, 'replay_sober_launch', lambda _snapshot: calls.append('replay'))
    monkeypatch.setattr(
        roblox_monitor_module, 'get_selected_linux_client_installation',
        lambda: SimpleNamespace(key=LinuxClientKey.SOBER, display_name='Sober'),
    )
    monkeypatch.setattr(roblox_monitor_module, 'is_linux_client_running', lambda _client: True)
    assert monitor._sync_linux_auto_proxy_client()  # pyright: ignore[reportPrivateUsage]
    assert calls == ['stop', 'start']


def test_linux_auto_rebinds_proxy_after_sober_launch_without_killing_player(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qt_app = QApplication.instance() or QApplication([])
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        linux_client='auto',
        auto_delete_cache_on_exit=True,
    )
    calls: list[object] = []

    class _Proxy:
        is_running = True
        linux_client = linux_session(LinuxClientKey.ROSEMARY)
        ready = False

        def wait_for_env_proxy_ready(self, timeout: float = 15.0) -> bool:
            calls.append(('ready', timeout))
            return self.ready

        def stop(self) -> None:
            calls.append('stop')
            self.is_running = False

        def start(self) -> None:
            calls.append('start')
            self.linux_client.key = LinuxClientKey.SOBER
            self.is_running = True

        def set_roblox_player_running(self, running: bool) -> None:
            calls.append(('status', running))

    class _Lifecycle:
        operation_in_progress = False

        def note_unexpected_player_exit(self) -> None:
            calls.append('release_old_owner')

        def handle_adopted_player_launch(self, _path: Path) -> bool:
            calls.append('adopt')
            return True

    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(config)
    proxy = _Proxy()
    monkeypatch.setattr(monitor, '_proxy_master', proxy)
    monkeypatch.setattr(monitor, 'env_lifecycle', _Lifecycle())

    def selected() -> SimpleNamespace:
        return SimpleNamespace(key=LinuxClientKey.SOBER, display_name='Sober')

    def linux_running(_installation: object) -> bool:
        return True

    monkeypatch.setattr(
        roblox_monitor_module, 'get_selected_linux_client_installation', selected
    )
    monkeypatch.setattr(roblox_monitor_module, 'is_linux_client_running', linux_running)
    redundant_scans: list[bool] = []

    def read_running_again() -> bool:
        redundant_scans.append(True)
        return True

    monkeypatch.setattr(roblox_monitor_module, 'is_roblox_running', read_running_again)
    monkeypatch.setattr(roblox_monitor_module, 'is_studio_running', lambda: False)

    # Initial proxy has not finished arming Rosemary: do not race the startup
    _check_roblox_status_locked(monitor)
    assert calls == [('ready', 0.0)]

    # When ready, the monitor switches to the detected Sober instance
    proxy.ready = True
    _check_roblox_status_locked(monitor)
    assert calls[:5] == [
        ('ready', 0.0), ('ready', 0.0),
        'release_old_owner', 'stop', 'start',
    ]
    assert ('ready', 15.0) in calls
    assert ('status', True) in calls
    assert 'adopt' not in calls
    assert redundant_scans == []

    # The already-running Sober predates its new Flatpak proxy override
    # It is not falsely claimed as Env-proxied, and exit cache is untouched
    assert ('cache',) not in calls
    assert qt_app is not None
    calls.clear()
    _check_roblox_status_locked(monitor)
    assert calls == []
    assert redundant_scans == []

    # An explicit client choice must never be overridden by live detection
    config.settings.linux_client = 'rosemary'
    setattr(proxy.linux_client, 'key', LinuxClientKey.ROSEMARY)
    _check_roblox_status_locked(monitor)
    assert calls == []
    assert redundant_scans == [True]


def test_linux_instance_uri_uses_sober_without_env_proxy_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launches: list[object] = []
    tray = SimpleNamespace(
        app_config=config_with(proxy_mode=ProxyMode.ENV, proxy_features_enabled=True),
        proxy_master=SimpleNamespace(),
    )
    target = 'roblox://experiences/start?placeId=1'

    monkeypatch.setattr(roblox_launch_module.sys, 'platform', 'linux')
    monkeypatch.setattr(
        roblox_launch_module, 'launch_as_standard_user',
        _str_callback(lambda uri: launches.append(uri) or True),
    )

    assert _launch_roblox_uri_for_instance(tray, target)
    assert launches == [target]


def test_windows_gdk_arming_waits_for_final_proxy_port(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[object] = []

    def cleanup() -> None:
        pass

    class _Proxy:
        def wait_for_env_proxy_ready(self, timeout: float) -> bool:
            events.append(('ready', timeout))
            return True

        def roblox_env_proxy_url(self) -> str:
            events.append(('url',))
            return 'http://127.0.0.1:49152'

    monkeypatch.setitem(
        roblox_launch_module.sys.modules,
        'fleasion.utils.windows.desktop',
        SimpleNamespace(
            arm_roblox_gdk_env_proxy=_str_callback(lambda url: events.append(('arm', url)) or True),
            disarm_roblox_gdk_env_proxy=cleanup,
        ),
    )
    monkeypatch.setattr(
        roblox_launch_module.atexit,
        'register',
        _object_callback(lambda callback: events.append(('cleanup', callback))),
    )

    assert _arm_windows_gdk_env_proxy_when_ready(_Proxy(), timeout=4.0)
    assert events == [
        ('ready', 4.0),
        ('url',),
        ('arm', 'http://127.0.0.1:49152'),
        ('cleanup', cleanup),
    ]


def test_windows_gdk_arming_stops_when_proxy_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    proxy = SimpleNamespace(
        wait_for_env_proxy_ready=_float_callback(lambda timeout: False),
        roblox_env_proxy_url=lambda: (_ for _ in ()).throw(
            AssertionError('an unready proxy has no final URL')
        ),
    )

    assert not _arm_windows_gdk_env_proxy_when_ready(proxy)


def test_restart_handoff_token_cannot_select_an_arbitrary_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)

    assert _restart_handoff_path('../outside') is None
    assert _restart_handoff_path('A' * 32) is None
    assert _restart_handoff_path('0' * 32, '../ready') is None
    assert _restart_handoff_path('0' * 32, 'prepared') == (
        tmp_path / f'.restart-prepared-{"0" * 32}'
    )
    assert _restart_handoff_path('0' * 32, 'release') == (tmp_path / f'.restart-release-{"0" * 32}')
    assert _restart_handoff_path('0' * 32, 'abort') == (tmp_path / f'.restart-abort-{"0" * 32}')
    assert _restart_handoff_path('0' * 32) == (tmp_path / f'.restart-ready-{"0" * 32}')


def test_restart_child_joins_only_after_parent_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = '9' * 32
    parent_pid = 2121
    child_pid = 3131
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_handoff_module.os, 'getpid', lambda: child_pid)
    (tmp_path / f'.restart-release-{token}').write_text(str(parent_pid), encoding='utf-8')

    assert _join_restart_handoff(token, parent_pid)
    assert (tmp_path / f'.restart-prepared-{token}').read_text(encoding='utf-8') == str(child_pid)
    assert not (tmp_path / f'.restart-release-{token}').exists()


def test_restart_child_consumes_abort_before_ownership_transfer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = '5' * 32
    parent_pid = 4141
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    (tmp_path / f'.restart-abort-{token}').write_text(str(parent_pid), encoding='utf-8')

    assert not _wait_for_restart_release(token, parent_pid)
    assert not (tmp_path / f'.restart-abort-{token}').exists()


def test_restart_handoff_parent_reclaims_only_after_application_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = 'a' * 32
    launcher_pid = 4242
    application_pid = 4243
    events: list[object] = []
    state = {'attached': True}

    def wait_marker(
        _token: str,
        phase: str,
        *,
        is_launcher_alive: Callable[[], bool],
        expected_value: int | None = None,
        timeout: float = 0,
    ) -> int | None:
        assert _token == token
        assert is_launcher_alive()
        events.append(f'wait-{phase}')
        if phase == 'prepared':
            assert expected_value is None
            return application_pid
        assert expected_value == application_pid
        return None

    def suspend() -> bool:
        events.append('suspend')
        state['attached'] = False
        return True

    def resume() -> bool:
        events.append('resume')
        state['attached'] = True
        return True

    monkeypatch.setattr(restart_handoff_module, 'wait_for_restart_marker', wait_marker)
    monkeypatch.setattr(
        restart_handoff_module, 'pid_is_alive', _int_callback(lambda pid: pid == application_pid)
    )
    monkeypatch.setattr(restart_handoff_module, 'suspend_single_instance_for_handoff', suspend)
    monkeypatch.setattr(
        restart_handoff_module, 'write_restart_handoff_marker',
        _marker_callback(lambda _token, phase, value: events.append((phase, value)) or True),
    )
    monkeypatch.setattr(
        restart_handoff_module, 'abort_restart_child_and_wait',
        _args_kwargs_callback(lambda *_args, **_kwargs: events.append('abort-confirmed') or True),
    )
    monkeypatch.setattr(restart_handoff_module, 'resume_single_instance_after_handoff_failure', resume)
    monkeypatch.setattr(
        restart_handoff_module, 'cleanup_restart_handoff',
        _str_callback(lambda _token: events.append('cleanup')),
    )

    assert not _run_restart_handoff_parent(
        token,
        launcher_pid,
        is_launcher_alive=lambda: True,
        terminate_launcher=lambda: events.append('terminate-launcher'),
    )
    assert events == [
        'wait-prepared',
        'suspend',
        ('release', restart_handoff_module.os.getpid()),
        'wait-ready',
        'abort-confirmed',
        'resume',
        'cleanup',
    ]


def test_restart_handoff_reclaim_failure_is_uncertain_even_after_application_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = '4' * 32
    application_pid = 4546
    events: list[object] = []

    def wait_marker(
        _token: str,
        phase: str,
        *,
        is_launcher_alive: Callable[[], bool],
        expected_value: int | None = None,
        timeout: float = 0,
    ) -> int | None:
        assert _token == token
        assert is_launcher_alive()
        if phase == 'prepared':
            return application_pid
        assert expected_value == application_pid
        return None

    monkeypatch.setattr(restart_handoff_module, 'wait_for_restart_marker', wait_marker)
    monkeypatch.setattr(
        restart_handoff_module, 'pid_is_alive', _int_callback(lambda pid: pid == application_pid)
    )
    monkeypatch.setattr(
        restart_handoff_module, 'suspend_single_instance_for_handoff',
        lambda: events.append('suspend') or True,
    )
    monkeypatch.setattr(
        restart_handoff_module, 'write_restart_handoff_marker', _args_callback(lambda *_args: True)
    )
    monkeypatch.setattr(
        restart_handoff_module, 'abort_restart_child_and_wait',
        _args_kwargs_callback(lambda *_args, **_kwargs: events.append('abort-confirmed') or True),
    )
    monkeypatch.setattr(
        restart_handoff_module, 'resume_single_instance_after_handoff_failure',
        lambda: events.append('resume-failed') or False,
    )
    monkeypatch.setattr(restart_handoff_module, 'cleanup_restart_handoff', _str_callback(lambda _token: None))

    with pytest.raises(
        compatibility_module.RestartHandoffUncertain,
        match='could not restore single-instance ownership',
    ):
        _run_restart_handoff_parent(
            token,
            4545,
            is_launcher_alive=lambda: True,
            terminate_launcher=lambda: events.append('terminate-launcher'),
        )

    assert events == ['suspend', 'abort-confirmed', 'resume-failed']


def test_resume_single_instance_fails_when_control_server_cannot_be_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared_memory = SimpleNamespace(isAttached=lambda: True)
    monkeypatch.setattr(_SINGLE_INSTANCE_STATE, 'shared_memory', shared_memory)
    monkeypatch.setattr(_SINGLE_INSTANCE_STATE, 'app', object())
    monkeypatch.setattr(_SINGLE_INSTANCE_STATE, 'tray', object())
    monkeypatch.setattr(_SINGLE_INSTANCE_STATE, 'control_server', None)
    monkeypatch.setattr(
        restart_handoff_module, 'start_single_instance_control_server', _args_callback(lambda *_args: None)
    )

    assert not _resume_single_instance_after_handoff_failure()
    assert _single_instance_control_server() is None


def test_restart_handoff_does_not_reclaim_if_application_exit_is_unconfirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = '7' * 32
    application_pid = 5152
    events: list[object] = []

    def wait_marker(
        _token: str,
        phase: str,
        *,
        is_launcher_alive: Callable[[], bool],
        expected_value: int | None = None,
        timeout: float = 0,
    ) -> int | None:
        assert _token == token
        assert is_launcher_alive()
        if phase == 'prepared':
            return application_pid
        assert expected_value == application_pid
        return None

    monkeypatch.setattr(restart_handoff_module, 'wait_for_restart_marker', wait_marker)
    monkeypatch.setattr(
        restart_handoff_module, 'pid_is_alive', _int_callback(lambda pid: pid == application_pid)
    )
    monkeypatch.setattr(
        restart_handoff_module, 'suspend_single_instance_for_handoff',
        lambda: events.append('suspend') or True,
    )
    monkeypatch.setattr(
        restart_handoff_module, 'write_restart_handoff_marker', _args_callback(lambda *_args: True)
    )
    monkeypatch.setattr(
        restart_handoff_module, 'abort_restart_child_and_wait',
        _args_kwargs_callback(
            lambda *_args, **_kwargs: events.append('abort-unconfirmed') or False
        ),
    )
    monkeypatch.setattr(
        restart_handoff_module, 'resume_single_instance_after_handoff_failure',
        lambda: events.append('resume') or True,
    )
    monkeypatch.setattr(
        restart_handoff_module, 'cleanup_restart_handoff',
        _cleanup_token_kwargs_callback(lambda _token, **_kwargs: None),
    )

    with pytest.raises(compatibility_module.RestartHandoffUncertain):
        _run_restart_handoff_parent(
            token,
            5151,
            is_launcher_alive=lambda: True,
            terminate_launcher=lambda: events.append('terminate-launcher'),
        )
    assert events == ['suspend', 'abort-unconfirmed']


def test_abort_does_not_treat_dead_onefile_launcher_as_dead_application(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = '6' * 32
    parent_pid = 6161
    application_pid = 6163
    state = {'launcher_alive': True}
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(
        restart_handoff_module, 'pid_is_alive', _int_callback(lambda pid: pid == application_pid)
    )

    assert not _abort_restart_child_and_wait(
        token,
        parent_pid,
        application_pid,
        is_launcher_alive=lambda: state['launcher_alive'],
        terminate_launcher=lambda: state.__setitem__('launcher_alive', False),
        timeout=0.02,
    )
    assert not state['launcher_alive']
    assert (tmp_path / f'.restart-abort-{token}').read_text(encoding='utf-8') == str(parent_pid)


def test_restart_handoff_success_accepts_onefile_launcher_and_application_pids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = '8' * 32
    launcher_pid = 4343
    application_pid = 4344
    events: list[object] = []

    def wait_marker(
        _token: str,
        phase: str,
        *,
        is_launcher_alive: Callable[[], bool],
        expected_value: int | None = None,
        timeout: float = 0,
    ) -> int | None:
        assert _token == token
        assert is_launcher_alive()
        events.append(f'wait-{phase}')
        if phase == 'prepared':
            assert expected_value is None
            return application_pid
        assert expected_value == application_pid
        return application_pid

    monkeypatch.setattr(restart_handoff_module, 'wait_for_restart_marker', wait_marker)
    monkeypatch.setattr(
        restart_handoff_module, 'pid_is_alive', _int_callback(lambda pid: pid == application_pid)
    )
    monkeypatch.setattr(
        restart_handoff_module, 'suspend_single_instance_for_handoff',
        lambda: events.append('suspend') or True,
    )
    monkeypatch.setattr(
        restart_handoff_module, 'write_restart_handoff_marker',
        _marker_callback(lambda _token, phase, value: events.append((phase, value)) or True),
    )
    monkeypatch.setattr(
        restart_handoff_module, 'resume_single_instance_after_handoff_failure',
        lambda: events.append('resume') or True,
    )
    monkeypatch.setattr(
        restart_handoff_module, 'cleanup_restart_handoff',
        _str_callback(lambda _token: events.append('cleanup')),
    )

    assert _run_restart_handoff_parent(
        token,
        launcher_pid,
        is_launcher_alive=lambda: True,
        terminate_launcher=lambda: events.append('terminate-launcher'),
    )
    assert events == [
        'wait-prepared',
        'suspend',
        ('release', restart_handoff_module.os.getpid()),
        'wait-ready',
        'cleanup',
    ]


def test_restart_marker_rejects_launcher_that_dies_after_writing_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = 'b' * 32
    application_pid = 5252
    alive_checks = iter([True, False])
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    (tmp_path / f'.restart-ready-{token}').write_text(str(application_pid), encoding='utf-8')

    assert (
        _wait_for_restart_marker(
            token,
            'ready',
            is_launcher_alive=lambda: next(alive_checks),
            expected_value=application_pid,
            timeout=0.1,
        )
        is None
    )


def test_verified_restart_uses_protocol_args_without_kill_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = 'c' * 32
    launches: list[tuple[list[str], dict[str, object]]] = []
    handoffs: list[tuple[str, int]] = []

    class _Process:
        pid = 6262

        def poll(self) -> None:
            return None

    def popen(launch: list[str], **kwargs: object) -> object:
        launches.append((launch, kwargs))
        return _Process()

    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_module.secrets, 'token_hex', _int_callback(lambda _bytes: token))
    monkeypatch.setattr(restart_module.subprocess, 'Popen', popen)
    monkeypatch.setattr(
        restart_module, 'run_restart_handoff_parent',
        _handoff_kwargs_callback(
            lambda handoff_token, child_pid, **_kwargs: (
                handoffs.append((handoff_token, child_pid)) or True
            )
        ),
    )
    monkeypatch.setattr(restart_module.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(restart_module.sys, 'platform', 'linux')
    monkeypatch.setattr(
        restart_module.sys,
        'argv',
        [
            'Fleasion',
            '--restart-handoff-token',
            'd' * 32,
            '--restart-handoff-parent-pid',
            '1',
            '--kill-others',
        ],
    )
    monkeypatch.setattr(restart_module.sys, 'executable', '/tmp/Fleasion')
    monkeypatch.setattr(restart_module.os, 'getpid', lambda: 3131)
    monkeypatch.setenv('PYINSTALLER_RESET_ENVIRONMENT', 'stale-parent-value')

    assert restart_module.restart_fleasion_normally(verify_startup=True)
    assert launches[0][0] == [
        '/tmp/Fleasion',
        '--restart-handoff-token',
        token,
        '--restart-handoff-parent-pid',
        '3131',
    ]
    launch_env = cast('dict[str, str]', launches[0][1]['env'])
    assert launch_env['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
    assert restart_module.os.environ['PYINSTALLER_RESET_ENVIRONMENT'] == 'stale-parent-value'
    assert handoffs == [(token, 6262)]


def test_verified_restart_keeps_current_process_when_child_dies_before_prepared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = 'e' * 32

    class _Process:
        pid = 7272

        def poll(self) -> int:
            return 1

    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_module.secrets, 'token_hex', _int_callback(lambda _bytes: token))
    monkeypatch.setattr(
        restart_module.subprocess, 'Popen', _args_kwargs_callback(lambda *_args, **_kwargs: _Process())
    )
    monkeypatch.setattr(restart_module.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(restart_module.sys, 'platform', 'linux')
    monkeypatch.setattr(restart_module.sys, 'argv', ['Fleasion'])
    monkeypatch.setattr(restart_module.sys, 'executable', '/tmp/Fleasion')

    assert not restart_module.restart_fleasion_normally(verify_startup=True)


def test_windows_verified_hosts_restart_invokes_uac_directly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = 'f' * 32
    relaunches: list[dict[str, object]] = []
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_module.secrets, 'token_hex', _int_callback(lambda _bytes: token))
    monkeypatch.setattr(restart_module.sys, 'platform', 'win32')
    monkeypatch.setattr(restart_module.sys, 'argv', ['Fleasion'])
    monkeypatch.setattr(restart_module, 'is_admin', lambda: False)
    monkeypatch.setattr(restart_module, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(restart_module, 'window_handle', _object_callback(lambda _widget: 123))
    monkeypatch.setattr(restart_module.os, 'getpid', lambda: 8181)
    monkeypatch.setattr(
        restart_module, 'relaunch_as_admin',
        _kwargs_callback(lambda **kwargs: relaunches.append(kwargs) or True),
    )
    monkeypatch.setattr(
        restart_module.subprocess,
        'Popen',
        _args_kwargs_callback(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError('Windows hosts handoff must not spawn a non-elevated bootstrap')
            )
        ),
    )

    assert restart_module.restart_fleasion_normally(verify_startup=True, require_admin=True)
    assert relaunches == [
        {
            'extra_args': '',
            'parent_hwnd': 123,
            'restart_handoff_token': token,
            'restart_handoff_parent_pid': 8181,
        }
    ]


def test_windows_verified_hosts_restart_waits_for_final_elevated_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = '2' * 32
    parent_pid = 8282
    launcher_pid = 9291
    application_pid = 9292
    events: list[object] = []
    state = {'attached': True, 'launcher_alive': True, 'application_alive': True}
    child_release = threading.Event()

    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_module.secrets, 'token_hex', _int_callback(lambda _bytes: token))
    monkeypatch.setattr(restart_handoff_module.sys, 'platform', 'win32')
    monkeypatch.setattr(restart_handoff_module.sys, 'argv', ['Fleasion'])
    monkeypatch.setattr(restart_handoff_module.os, 'getpid', lambda: parent_pid)
    monkeypatch.setattr(restart_module, 'is_admin', lambda: False)
    monkeypatch.setattr(restart_module, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(restart_module, 'window_handle', _object_callback(lambda _widget: None))
    monkeypatch.setattr(
        restart_handoff_module, 'pid_is_alive',
        _int_callback(lambda pid: pid == application_pid and state['application_alive']),
    )

    def suspend() -> bool:
        events.append('parent-release-single-instance')
        state['attached'] = False
        return True

    monkeypatch.setattr(restart_handoff_module, 'suspend_single_instance_for_handoff', suspend)
    monkeypatch.setattr(
        _SINGLE_INSTANCE_STATE,
        'shared_memory',
        SimpleNamespace(isAttached=lambda: state['attached']),
    )
    monkeypatch.setattr(
        restart_handoff_module, 'resume_single_instance_after_handoff_failure',
        lambda: events.append('unexpected-parent-resume') or True,
    )

    def simulated_uac_relaunch(**kwargs: object) -> bool:
        assert kwargs['restart_handoff_token'] == token
        assert kwargs['restart_handoff_parent_pid'] == parent_pid

        def elevated_child() -> None:
            events.append('elevated-prepared')
            assert _write_restart_handoff_marker(token, 'prepared', application_pid)
            assert _wait_for_restart_release(token, parent_pid)
            events.append('elevated-released')
            events.append('elevated-ready')
            assert _write_restart_handoff_marker(token, 'ready', application_pid)
            child_release.wait(1.0)

        child = threading.Thread(target=elevated_child)
        child.start()
        try:
            return _run_restart_handoff_parent(
                token,
                launcher_pid,
                is_launcher_alive=lambda: state['launcher_alive'],
                terminate_launcher=lambda: state.__setitem__('launcher_alive', False),
            )
        finally:
            child_release.set()
            child.join(timeout=1.0)

    monkeypatch.setattr(restart_module, 'relaunch_as_admin', simulated_uac_relaunch)

    assert restart_module.restart_fleasion_normally(verify_startup=True, require_admin=True)
    assert events == [
        'elevated-prepared',
        'parent-release-single-instance',
        'elevated-released',
        'elevated-ready',
    ]
    assert not any(tmp_path.glob(f'.restart-*-{token}'))


def test_windows_uac_failure_keeps_parent_ownership_for_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = '1' * 32
    suspended: list[bool] = []
    monkeypatch.setattr(restart_handoff_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_module.secrets, 'token_hex', _int_callback(lambda _bytes: token))
    monkeypatch.setattr(restart_module.sys, 'platform', 'win32')
    monkeypatch.setattr(restart_module.sys, 'argv', ['Fleasion'])
    monkeypatch.setattr(restart_module, 'is_admin', lambda: False)
    monkeypatch.setattr(restart_module, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(restart_module, 'window_handle', _object_callback(lambda _widget: None))
    monkeypatch.setattr(restart_module, 'relaunch_as_admin', _kwargs_callback(lambda **_kwargs: False))
    monkeypatch.setattr(
        restart_handoff_module, 'suspend_single_instance_for_handoff',
        lambda: suspended.append(True) or True,
    )

    assert not restart_module.restart_fleasion_normally(verify_startup=True, require_admin=True)
    assert suspended == []


def test_restart_handoff_credentials_are_stripped_before_nested_relaunch() -> None:
    assert _strip_restart_handoff_args(
        [
            '--foo',
            '--restart-handoff-token',
            'a' * 32,
            '--restart-handoff-parent-pid=42',
            '--bar',
        ]
    ) == ['--foo', '--bar']


def test_env_to_hosts_live_switch_avoids_process_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleasion.gui import settings_tab

    events: list[object] = []
    proxy_master = SimpleNamespace(
        can_live_switch_to_hosts=lambda: True,
        restart_for_mode_switch=lambda: events.append('restart_proxy'),
    )
    tray = SimpleNamespace(
        proxy_master=proxy_master,
        restart_fleasion=lambda: (_ for _ in ()).throw(
            AssertionError('live hosts switch must not relaunch Fleasion')
        ),
        notify_proxy_mode_changed=lambda: events.append('notify'),
    )
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        run_on_boot=False,
    )
    tab = SimpleNamespace(
        _config=config,
        _tray=tray,
        _proxy_mode_combo=SimpleNamespace(currentData=lambda: 'hosts'),
    )

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'hosts'
    assert events == ['restart_proxy', 'notify']


def test_macos_env_to_hosts_installs_helper_before_live_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.gui import settings_tab

    events: list[object] = []
    proxy_master = SimpleNamespace(
        can_live_switch_to_hosts=lambda: True,
        restart_for_mode_switch=lambda: events.append('restart_proxy'),
    )
    tray = SimpleNamespace(
        proxy_master=proxy_master,
        restart_fleasion=lambda: (_ for _ in ()).throw(
            AssertionError('ready macOS helper should allow in-process Hosts switch')
        ),
        notify_proxy_mode_changed=lambda: events.append('notify'),
    )
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        run_on_boot=False,
    )
    tab = SimpleNamespace(
        _config=config,
        _tray=tray,
        _proxy_mode_combo=SimpleNamespace(currentData=lambda: 'hosts'),
    )
    def ensure_helper(_parent: object) -> bool:
        events.append('ensure_helper')
        return True

    monkeypatch.setattr(settings_tab.sys, 'platform', 'darwin')
    monkeypatch.setattr(settings_tab, '_ensure_macos_hosts_helper', ensure_helper)

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'hosts'
    assert events == ['ensure_helper', 'restart_proxy', 'notify']


def test_macos_env_to_hosts_cancelled_helper_install_never_enters_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.gui import settings_tab

    if QApplication.instance() is None:
        QApplication([])
    events: list[object] = []
    tray = SimpleNamespace(
        proxy_master=SimpleNamespace(
            can_live_switch_to_hosts=lambda: False,
            restart_for_mode_switch=lambda: events.append('restart_proxy'),
        ),
        restart_fleasion=lambda: events.append('restart_app') or True,
        notify_proxy_mode_changed=lambda: events.append('notify'),
    )
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        run_on_boot=False,
    )

    def ensure_helper(_parent: object) -> bool:
        return False

    combo = QComboBox()
    combo.addItem('Hosts', ProxyMode.HOSTS)
    combo.addItem('Env', ProxyMode.ENV)
    combo.setCurrentIndex(0)

    def record_change(index: int) -> None:
        events.append(('changed', index))

    combo.currentIndexChanged.connect(record_change)
    tab = SimpleNamespace(_config=config, _tray=tray, _proxy_mode_combo=combo)
    monkeypatch.setattr(settings_tab.sys, 'platform', 'darwin')
    monkeypatch.setattr(settings_tab, '_ensure_macos_hosts_helper', ensure_helper)

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'env'
    assert combo.currentData() == ProxyMode.ENV
    assert events == []


def test_env_to_hosts_with_proxy_disabled_only_persists_mode() -> None:
    from fleasion.gui import settings_tab

    events: list[object] = []
    proxy_master = SimpleNamespace(
        can_live_switch_to_hosts=lambda: False,
        restart_for_mode_switch=lambda: events.append('restart_proxy'),
    )
    tray = SimpleNamespace(
        proxy_master=proxy_master,
        restart_fleasion=lambda: events.append('restart_app') or True,
        notify_proxy_mode_changed=lambda: events.append('notify'),
    )
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=False,
        run_on_boot=False,
    )
    tab = SimpleNamespace(
        _config=config,
        _tray=tray,
        _proxy_mode_combo=SimpleNamespace(currentData=lambda: 'hosts'),
    )

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'hosts'
    assert events == ['notify']


@pytest.mark.parametrize('platform', ['win32', 'linux', 'darwin'])
@pytest.mark.parametrize('new_mode', ['hosts', 'env'])
@pytest.mark.parametrize('raises', [False, True])
def test_proxy_mode_autostart_failure_message_is_platform_neutral(
    monkeypatch: pytest.MonkeyPatch, platform: str, new_mode: str, raises: bool
) -> None:
    from fleasion.gui import settings_tab

    warnings: list[object] = []
    sync_modes: list[str] = []
    config = config_with(
        proxy_mode=ProxyMode.ENV if new_mode == 'hosts' else ProxyMode.HOSTS,
        proxy_features_enabled=False,
        run_on_boot=True,
    )
    tab = SimpleNamespace(
        _config=config,
        _tray=None,
        _proxy_mode_combo=SimpleNamespace(currentData=lambda: new_mode),
    )

    def sync_autostart(_enabled: bool, _config_dir: Path, *, proxy_mode: str) -> bool:
        sync_modes.append(proxy_mode)
        if raises:
            msg = 'simulated autostart failure'
            raise OSError(msg)
        return False

    monkeypatch.setattr(settings_tab.sys, 'platform', platform)
    monkeypatch.setattr(settings_tab, 'sync_autostart', sync_autostart)
    monkeypatch.setattr(
        settings_tab,
        'EnvProxyWarningDialog',
        _object_callback(lambda _parent: SimpleNamespace(exec=lambda: None)),
    )
    monkeypatch.setattr(
        settings_tab.QMessageBox,
        'warning',
        _args_callback(lambda *_args: warnings.append((_args[1], _args[2]))),
    )

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == new_mode
    assert sync_modes == [new_mode]
    assert warnings == [(
        'Run on Boot Update Failed',
        'Proxy mode changed, but Run on Boot could not be updated.\n\n'
        'Check the application log for details.',
    )]


def test_env_to_hosts_failed_replacement_rolls_back_mode_and_autostart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.gui import settings_tab

    sync_modes: list[str] = []
    warnings: list[object] = []
    proxy_master = SimpleNamespace(can_live_switch_to_hosts=lambda: False)
    tray = SimpleNamespace(
        proxy_master=proxy_master,
        restart_fleasion=lambda: False,
        notify_proxy_mode_changed=lambda: (_ for _ in ()).throw(
            AssertionError('failed switch must not be announced as active')
        ),
    )
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        run_on_boot=True,
    )
    combo = SimpleNamespace(currentData=lambda: 'hosts')
    tab = SimpleNamespace(_config=config, _tray=tray, _proxy_mode_combo=combo)

    def _sync_autostart(_enabled: bool, _config_dir: Path, *, proxy_mode: str) -> bool:
        sync_modes.append(proxy_mode)
        return True

    monkeypatch.setattr(settings_tab, 'sync_autostart', _sync_autostart)
    monkeypatch.setattr(
        settings_tab.QMessageBox,
        'warning',
        _args_callback(lambda *_args: warnings.append(_args[1])),
    )

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'env'
    assert sync_modes == ['hosts', 'env']
    assert warnings == ['Proxy Mode Change Failed']


def test_env_to_hosts_uncertain_replacement_does_not_reclaim_or_rewrite_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.gui import settings_tab

    sync_modes: list[str] = []
    criticals: list[object] = []
    proxy_master = SimpleNamespace(can_live_switch_to_hosts=lambda: False)
    tray = SimpleNamespace(
        proxy_master=proxy_master,
        restart_fleasion=lambda: None,
        notify_proxy_mode_changed=lambda: (_ for _ in ()).throw(
            AssertionError('uncertain switch must not be announced as active')
        ),
    )
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        run_on_boot=True,
    )
    combo = SimpleNamespace(currentData=lambda: 'hosts')
    tab = SimpleNamespace(_config=config, _tray=tray, _proxy_mode_combo=combo)

    def _sync_autostart(_enabled: bool, _config_dir: Path, *, proxy_mode: str) -> bool:
        sync_modes.append(proxy_mode)
        return True

    monkeypatch.setattr(settings_tab, 'sync_autostart', _sync_autostart)
    monkeypatch.setattr(
        settings_tab.QMessageBox,
        'critical',
        _args_callback(lambda *_args: criticals.append(_args[1])),
    )

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'hosts'
    assert sync_modes == ['hosts']
    assert criticals == ['Proxy Mode Change Incomplete']


def test_windows_hosts_to_env_live_switch_rearms_gdk_after_proxy_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.gui import settings_tab

    events: list[object] = []
    proxy_master = SimpleNamespace(
        restart_for_mode_switch=lambda: events.append('restart_proxy'),
    )
    monitor = SimpleNamespace(
        relaunch_running_players=lambda: events.append('relaunch_players'),
    )
    tray = SimpleNamespace(
        proxy_master=proxy_master,
        roblox_monitor=monitor,
        notify_proxy_mode_changed=lambda: events.append('notify'),
    )
    config = config_with(
        proxy_mode=ProxyMode.HOSTS,
        proxy_features_enabled=True,
        run_on_boot=False,
    )
    tab = SimpleNamespace(
        _config=config,
        _tray=tray,
        _proxy_mode_combo=SimpleNamespace(currentData=lambda: 'env'),
    )
    monkeypatch.setattr(settings_tab.sys, 'platform', 'win32')
    monkeypatch.setattr(
        settings_tab,
        'EnvProxyWarningDialog',
        _object_callback(lambda _parent: SimpleNamespace(exec=lambda: events.append('dialog'))),
    )
    monkeypatch.setattr(
        settings_tab, 'run_in_thread', _callable_callback(lambda function: function)
    )
    monkeypatch.setattr(
        settings_tab,
        'arm_windows_gdk_env_proxy_when_ready',
        _object_callback(lambda proxy: events.append(('arm_gdk', proxy)) or True),
    )

    cast(
        'Callable[[object], None]',
        _private_attr(settings_tab.SettingsTab, '_on_proxy_mode_changed'),
    )(tab)

    assert config.settings.proxy_mode == 'env'
    assert events == [
        'dialog',
        'restart_proxy',
        ('arm_gdk', proxy_master),
        'relaunch_players',
        'notify',
    ]


def test_macos_uri_watcher_handoff_passes_target_to_special_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    qt_app = QApplication.instance() or QApplication([])

    monkeypatch.setattr(core_module.sys, 'platform', 'darwin')
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        auto_delete_cache_on_exit=False,
    )
    lifecycle_calls: list[object] = []

    class _Lifecycle:
        owns_player = False
        operation_in_progress = False

        def handle_intercepted_player_launch(self, *args: object) -> None:
            lifecycle_calls.append(args)

    class _Interceptor:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def start(self) -> bool:
            return True

        def stop(self) -> None:
            return None

    proxy_master = SimpleNamespace(
        set_roblox_player_running=_bool_callback(lambda _running: None),
        wait_for_env_proxy_ready=_float_callback(lambda timeout=0.0: True),
    )
    monkeypatch.setattr(roblox_monitor_module, '_MacOSRobloxUriInterceptor', _Interceptor)
    monitor = _ROBLOX_EXIT_MONITOR_FACTORY(
        config, proxy_master=proxy_master, env_lifecycle=_Lifecycle()
    )
    _monitor_studio_signal(monitor).disconnect(_monitor_on_studio_detected(monitor))
    target = 'roblox-player:1+launchmode:play+placeId:6484006319'
    launch = SimpleNamespace(
        pid=123,
        executable_path=tmp_path / 'Roblox.app' / 'Contents' / 'MacOS' / 'RobloxPlayer',
    )

    _handle_macos_uri_interception(monitor, launch, target)

    assert lifecycle_calls == [(Path(launch.executable_path), target)]
    assert qt_app is not None


def test_linux_hosts_nix_snippet_default_includes_profile_api_host() -> None:
    snippet = _linux_hosts_nix_snippet({})

    assert '127.0.0.1 apis.roblox.com' in snippet


def test_manual_upstream_credentials_missing_only_for_empty_selected_manual_mode() -> None:
    config = config_with(upstream_transport_mode=UpstreamMode.HTTP_CONNECT)

    settings = config.settings
    assert _manual_upstream_credentials_missing(settings) is True
    settings.upstream_http_connect_username = 'proxy-user'
    assert _manual_upstream_credentials_missing(settings) is False
    settings.upstream_transport_mode = UpstreamMode.AUTO
    settings.upstream_http_connect_username = ''
    assert _manual_upstream_credentials_missing(settings) is False


def test_macos_relay_failure_retry_action_restarts_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    retries: list[bool | None] = []
    invoker = _ProxyErrorInvoker()
    invoker.retry_proxy.connect(lambda: retries.append(None))
    monkeypatch.setattr(
        dialogs_proxy_module, 'show_macos_relay_failed_dialog',
        _details_callback(lambda _details: 'retry'),
    )

    invoker.handle_proxy_error('macos_relay_failed', {'attempts': 3})

    assert retries == [None]


def test_macos_relay_failure_reinstall_action_replaces_helper_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retries: list[bool | None] = []
    installs: list[None] = []
    invoker = _ProxyErrorInvoker()
    invoker.retry_proxy.connect(lambda: retries.append(None))
    monkeypatch.setattr(
        dialogs_proxy_module, 'show_macos_relay_failed_dialog',
        _details_callback(lambda _details: 'reinstall'),
    )
    monkeypatch.setattr(
        macos_proxy_helper,
        'install_helper',
        lambda: installs.append(None) or (True, ''),
    )

    invoker.handle_proxy_error('macos_relay_failed', {'attempts': 3})

    assert installs == [None]
    assert retries == [None]
