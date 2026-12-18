from __future__ import annotations

import ctypes
import ctypes.wintypes
import importlib.util
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Never, Protocol, TypedDict, cast

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


class _ProcessInfo(TypedDict, total=False):
    ProcessId: int | str | None
    ExecutablePath: str | Path | None
    CommandLine: str | None


class _CancelEvent(Protocol):
    def is_set(self) -> bool: ...


class _LogBuffer(Protocol):
    def log(self, category: str, message: str) -> None: ...


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ('Length', ctypes.wintypes.USHORT),
        ('MaximumLength', ctypes.wintypes.USHORT),
        ('Buffer', ctypes.c_void_p),
    ]


class _PlatformWindowsAdapter:
    def __init__(self, raw: types.ModuleType) -> None:
        self.raw = raw

    @property
    def process_command_line_information(self) -> int:
        return cast('int', self.raw.__dict__['_PROCESS_COMMAND_LINE_INFORMATION'])

    @property
    def process_terminate(self) -> int:
        return cast('int', self.raw.__dict__['_PROCESS_TERMINATE'])

    @property
    def synchronize(self) -> int:
        return cast('int', self.raw.__dict__['_SYNCHRONIZE'])

    @property
    def status_info_length_mismatch(self) -> int:
        return cast('int', self.raw.__dict__['_STATUS_INFO_LENGTH_MISMATCH'])

    @property
    def unicode_string_type(self) -> type[_UnicodeString]:
        return cast('type[_UnicodeString]', self.raw.__dict__['_UNICODE_STRING'])

    @property
    def env_proxy_owned_process(self) -> tuple[int, str] | None:
        return cast('tuple[int, str] | None', self.raw.__dict__['_env_proxy_owned_process'])

    @env_proxy_owned_process.setter
    def env_proxy_owned_process(self, value: tuple[int, str] | None) -> None:
        self.raw.__dict__['_env_proxy_owned_process'] = value

    @property
    def log_buffer(self) -> _LogBuffer:
        return cast('_LogBuffer', self.raw.__dict__['log_buffer'])

    def activate_roblox_gdk_with_proxy_env(
        self,
        proxy_url: str,
        *,
        label: str,
        pid: int,
        exe_path: Path,
        launch_arg: str,
        query_processes: Callable[[], list[_ProcessInfo]],
        prepare_launch: Callable[[Path], bool] | None,
        cancel_event: _CancelEvent | None,
    ) -> tuple[int, str] | None:
        function = cast(
            'Callable[..., tuple[int, str] | None]',
            self.raw.__dict__['_activate_roblox_gdk_with_proxy_env'],
        )
        return function(
            proxy_url,
            label=label,
            pid=pid,
            exe_path=exe_path,
            launch_arg=launch_arg,
            query_processes=query_processes,
            prepare_launch=prepare_launch,
            cancel_event=cancel_event,
        )

    def delete_storage_family(self, db_path: Path, messages: list[str], suffix: str = '') -> None:
        function = cast(
            'Callable[[Path, list[str], str], None]',
            self.raw.__dict__['_delete_storage_family'],
        )
        function(db_path, messages, suffix)

    def extract_exe_from_command(self, command: str) -> Path | None:
        function = cast(
            'Callable[[str], Path | None]', self.raw.__dict__['_extract_exe_from_command']
        )
        return function(command)

    def extract_roblox_deeplink(self, command_line: str, marker: str = 'roblox-player:') -> str:
        function = cast('Callable[[str, str], str]', self.raw.__dict__['_extract_roblox_deeplink'])
        return function(command_line, marker)

    def find_installed_roblox_gdk_package_identity(self) -> tuple[str, str] | None:
        function = cast(
            'Callable[[], tuple[str, str] | None]',
            self.raw.__dict__['_find_installed_roblox_gdk_package_identity'],
        )
        return function()

    def force_close_process_immediately(
        self,
        pid: int,
        exe_name: str,
        *,
        label: str,
        timeout: float = 8.0,
        cancel_event: _CancelEvent | None = None,
    ) -> bool:
        function = cast(
            'Callable[..., bool]', self.raw.__dict__['_force_close_process_immediately']
        )
        return function(
            pid,
            exe_name,
            label=label,
            timeout=timeout,
            cancel_event=cancel_event,
        )

    def get_roblox_gdk_package_identity(self, exe_path: Path) -> tuple[str, str] | None:
        function = cast(
            'Callable[[Path], tuple[str, str] | None]',
            self.raw.__dict__['_get_roblox_gdk_package_identity'],
        )
        return function(exe_path)

    def package_environment_block(
        self, environment: dict[str, str]
    ) -> ctypes.Array[ctypes.c_wchar]:
        function = cast(
            'Callable[[dict[str, str]], ctypes.Array[ctypes.c_wchar]]',
            self.raw.__dict__['_package_environment_block'],
        )
        return function(environment)

    def pid_is_running(self, pid: int, exe_name: str) -> bool:
        function = cast('Callable[[int, str], bool]', self.raw.__dict__['_pid_is_running'])
        return function(pid, exe_name)

    def query_process_command_line(self, pid: int) -> str:
        function = cast('Callable[[int], str]', self.raw.__dict__['_query_process_command_line'])
        return function(pid)

    def query_roblox_processes(self, exe_name: str) -> list[_ProcessInfo]:
        function = cast(
            'Callable[[str], list[_ProcessInfo]]', self.raw.__dict__['_query_roblox_processes']
        )
        return function(exe_name)

    def relaunch_roblox_exe_with_proxy_env(
        self,
        proxy_url: str,
        *,
        label: str,
        query_processes: Callable[[], list[_ProcessInfo]],
        extract_launch_arg: Callable[[str], str],
        wait_pid_exe_name: str,
        fallback_exe_path: Callable[[], Path | None],
        force: bool = False,
        cancel_event: _CancelEvent | None = None,
        prepare_launch: Callable[[Path], bool] | None = None,
        exe_override: Path | None = None,
    ) -> bool:
        function = cast(
            'Callable[..., bool]', self.raw.__dict__['_relaunch_roblox_exe_with_proxy_env']
        )
        return function(
            proxy_url,
            label=label,
            query_processes=query_processes,
            extract_launch_arg=extract_launch_arg,
            wait_pid_exe_name=wait_pid_exe_name,
            fallback_exe_path=fallback_exe_path,
            force=force,
            cancel_event=cancel_event,
            prepare_launch=prepare_launch,
            exe_override=exe_override,
        )

    def relaunch_roblox_with_pinned_player(
        self, pinned: Path, *, prepare_launch: Callable[[Path], bool] | None = None
    ) -> bool:
        function = cast(
            'Callable[..., bool]', self.raw.__dict__['relaunch_roblox_with_pinned_player']
        )
        return function(pinned, prepare_launch=prepare_launch)

    def pinned_launch_exe(self, observed: Path, pinned: Path | None, label: str) -> Path:
        function = cast(
            'Callable[[Path, Path | None, str], Path]', self.raw.__dict__['_pinned_launch_exe']
        )
        return function(observed, pinned, label)

    def safe_mtime(self, path: Path) -> float:
        function = cast('Callable[[Path], float]', self.raw.__dict__['_safe_mtime'])
        return function(path)

    def summarize_cache_messages(self, messages: list[str]) -> list[str]:
        function = cast(
            'Callable[[list[str]], list[str]]', self.raw.__dict__['_summarize_cache_messages']
        )
        return function(messages)

    def terminate_process_direct(self, pid: int) -> tuple[bool, str]:
        function = cast(
            'Callable[[int], tuple[bool, str]]', self.raw.__dict__['_terminate_process_direct']
        )
        return function(pid)

    def arm_roblox_gdk_env_proxy(self, proxy_url: str) -> bool:
        function = cast('Callable[[str], bool]', self.raw.__dict__['arm_roblox_gdk_env_proxy'])
        return function(proxy_url)

    def close_roblox_for_env_lifecycle(self) -> bool:
        function = cast('Callable[[], bool]', self.raw.__dict__['close_roblox_for_env_lifecycle'])
        return function()

    def delete_cache(self, *, terminate_running: bool = True) -> list[str]:
        function = cast('Callable[..., list[str]]', self.raw.__dict__['delete_cache'])
        return function(terminate_running=terminate_running)

    def is_roblox_gdk_exe_path(self, exe_path: Path | str | None) -> bool:
        function = cast(
            'Callable[[Path | str | None], bool]', self.raw.__dict__['is_roblox_gdk_exe_path']
        )
        return function(exe_path)

    def resolve_roblox_player_exe_for_launch(self) -> Path | None:
        function = cast(
            'Callable[[], Path | None]', self.raw.__dict__['resolve_roblox_player_exe_for_launch']
        )
        return function()

    def run_cmd(self, args: list[str], timeout: float = 10.0) -> tuple[int, str]:
        function = cast(
            'Callable[[list[str], float], tuple[int, str]]', self.raw.__dict__['run_cmd']
        )
        return function(args, timeout)

    def terminate_roblox(self) -> bool:
        function = cast('Callable[[], bool]', self.raw.__dict__['terminate_roblox'])
        return function()


def _returns[T](value: T) -> Callable[..., T]:
    def _stub(*_args: object, **_kwargs: object) -> T:
        return value

    return _stub


def _raises(error: BaseException) -> Callable[..., Never]:
    def _stub(*_args: object, **_kwargs: object) -> Never:
        raise error

    return _stub


def _process_info(pid: int, exe_path: Path | str, command_line: str = '') -> _ProcessInfo:
    return {
        'ProcessId': pid,
        'ExecutablePath': str(exe_path),
        'CommandLine': command_line,
    }


class _NextResult[T]:
    def __init__(self, values: Iterator[T]) -> None:
        self._values = values

    def __call__(self, *_args: object, **_kwargs: object) -> T:
        return next(self._values)


def _describe_pids(pids: list[int]) -> str:
    return ','.join(map(str, pids))


def _last_argument(command: str) -> str:
    return command.rsplit(maxsplit=1)[-1]


def _path_equals(expected: Path) -> Callable[[Path], bool]:
    def _matches(path: Path) -> bool:
        return path == expected

    return _matches


def _no_paths(*_args: object, **_kwargs: object) -> list[Path]:
    return []


class _CancelEventStub:
    def __init__(self, is_set: bool) -> None:
        self._is_set = is_set

    def is_set(self) -> bool:
        return self._is_set


class _NullLogBuffer:
    def log(self, _category: str, _message: str) -> None:
        return None


class _LogRecorder:
    def __init__(self, target: list[tuple[str, str]]) -> None:
        self._target = target

    def __call__(self, category: str, message: str) -> None:
        self._target.append((category, message))


def _load_platform_windows(
    monkeypatch: pytest.MonkeyPatch, registry_command: str | None = None
) -> _PlatformWindowsAdapter:
    source = (
        Path(__file__).resolve().parents[1] / 'src' / 'fleasion' / 'utils' / 'windows' / 'desktop.py'
    )

    paths = types.ModuleType('fleasion.utils.paths')
    paths.__dict__['APP_CACHE_DIR'] = Path('/nonexistent/fleasion-test-cache')
    paths.__dict__['FFLAG_CATALOG_CACHE_FILENAME'] = 'fflag_browser.json'
    paths.__dict__['LOCAL_APPDATA'] = ''
    paths.__dict__['ROBLOX_PROCESS'] = 'RobloxPlayerBeta.exe'
    paths.__dict__['ROBLOX_STUDIO_PROCESS'] = 'RobloxStudioBeta.exe'
    paths.__dict__['STORAGE_DB'] = ''
    paths.__dict__['STORAGE_DB_GDK'] = ''

    logging = types.ModuleType('fleasion.utils.logging')
    logging.__dict__['log_buffer'] = _NullLogBuffer()

    roblox_dirs = types.ModuleType('fleasion.utils.roblox.install_dirs')
    roblox_dirs.__dict__['load_saved_roblox_dirs'] = _returns([])

    winreg = types.ModuleType('winreg')
    winreg.__dict__['HKEY_CURRENT_USER'] = object()

    class _Key:
        def __enter__(self) -> _Key:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

    def _open_key(*_args: object, **_kwargs: object) -> _Key:
        if registry_command is None:
            raise OSError
        return _Key()

    def _query_value_ex(*_args: object, **_kwargs: object) -> tuple[str | None, int]:
        return registry_command, 1

    winreg.__dict__['OpenKey'] = _open_key
    winreg.__dict__['QueryValueEx'] = _query_value_ex

    monkeypatch.setattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, raising=False)
    monkeypatch.setitem(sys.modules, 'fleasion', types.ModuleType('fleasion'))
    monkeypatch.setitem(sys.modules, 'fleasion.utils', types.ModuleType('fleasion.utils'))
    monkeypatch.setitem(sys.modules, 'fleasion.utils.paths', paths)
    monkeypatch.setitem(sys.modules, 'fleasion.utils.logging', logging)
    monkeypatch.setitem(sys.modules, 'fleasion.utils.roblox.install_dirs', roblox_dirs)
    monkeypatch.setitem(sys.modules, 'winreg', winreg)

    module_name = 'fleasion.utils.platform_windows_under_test'
    spec = importlib.util.spec_from_file_location(module_name, source)
    if spec is None or spec.loader is None:
        msg = f'failed to load {source}'
        raise AssertionError(msg)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    return _PlatformWindowsAdapter(module)


def _touch(path: Path, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'exe')
    os.utime(path, (mtime, mtime))
    return path


def test_direct_terminate_requests_only_process_terminate_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    open_calls: list[tuple[int, bool, int]] = []
    terminate_calls: list[tuple[int, int]] = []
    close_calls: list[int] = []

    class _Function:
        def __init__(self, callback: Callable[..., int]) -> None:
            self.callback = callback
            self.argtypes: object | None = None
            self.restype: object | None = None

        def __call__(self, *args: object) -> int:
            return self.callback(*args)

    def open_process(access: int, inherit: bool, pid: int) -> int:
        open_calls.append((access, inherit, pid))
        return 123

    def terminate_process(handle: int, exit_code: int) -> int:
        terminate_calls.append((handle, exit_code))
        return 1

    def close_handle(handle: int) -> int:
        close_calls.append(handle)
        return 1

    kernel32 = SimpleNamespace(
        OpenProcess=_Function(open_process),
        TerminateProcess=_Function(terminate_process),
        CloseHandle=_Function(close_handle),
        GetLastError=_Function(_returns(0)),
    )
    monkeypatch.setattr(
        ctypes,
        'windll',
        SimpleNamespace(kernel32=kernel32),
        raising=False,
    )

    assert module.terminate_process_direct(4242) == (
        True,
        'TerminateProcess issued successfully',
    )
    assert open_calls == [(module.process_terminate, False, 4242)]
    assert terminate_calls == [(123, 1)]
    assert close_calls == [123]


def test_pid_is_running_rejects_terminated_process_object_still_in_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    open_calls: list[tuple[int, bool, int]] = []
    close_calls: list[int] = []

    class _Function:
        def __init__(self, callback: Callable[..., int]) -> None:
            self.callback = callback
            self.argtypes: object | None = None
            self.restype: object | None = None

        def __call__(self, *args: object) -> int:
            return self.callback(*args)

    def open_process(access: int, inherit: bool, pid: int) -> int:
        open_calls.append((access, inherit, pid))
        return 123

    def close_handle(handle: int) -> int:
        close_calls.append(handle)
        return 1

    kernel32 = SimpleNamespace(
        OpenProcess=_Function(open_process),
        WaitForSingleObject=_Function(_returns(0)),
        CloseHandle=_Function(close_handle),
    )
    monkeypatch.setattr(
        ctypes,
        'windll',
        SimpleNamespace(kernel32=kernel32),
        raising=False,
    )
    monkeypatch.setattr(
        module.raw,
        '_iter_processes',
        _returns(iter(((4242, 'robloxplayerbeta.exe'),))),
    )

    assert not module.pid_is_running(4242, 'RobloxPlayerBeta.exe')
    assert open_calls == [(module.synchronize, False, 4242)]
    assert close_calls == [123]


def test_run_cmd_decodes_localized_console_output_with_windows_oem_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout='Opération réussie', stderr='')

    monkeypatch.setattr(module.raw, '_windows_oem_encoding', _returns('cp850'))
    monkeypatch.setattr(subprocess, 'run', fake_run)

    assert module.run_cmd(['taskkill', '/PID', '100']) == (0, 'Opération réussie')
    assert calls[0][1]['encoding'] == 'cp850'


def test_gdk_package_lookup_allows_slow_powershell_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_platform_windows(monkeypatch)
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', fake_run)

    assert module.find_installed_roblox_gdk_package_identity() is None
    assert calls[0][1]['timeout'] == 20


def test_delete_storage_family_removes_sqlite_and_session_companions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    db_path = tmp_path / 'Roblox' / 'rbx-storage.db'
    db_path.parent.mkdir()
    for path in (
        db_path,
        Path(f'{db_path}-wal'),
        Path(f'{db_path}-shm'),
        Path(f'{db_path}-journal'),
        db_path.parent / 'rbx-storage.id',
    ):
        path.write_bytes(b'cache')
    for folder_name in ('rbx-storage', 'rbx-storage-sc'):
        folder = db_path.parent / folder_name
        folder.mkdir()
        (folder / 'entry').write_bytes(b'cache')

    messages: list[str] = []
    module.delete_storage_family(db_path, messages)

    assert not db_path.exists()
    assert not Path(f'{db_path}-wal').exists()
    assert not Path(f'{db_path}-shm').exists()
    assert not Path(f'{db_path}-journal').exists()
    assert not (db_path.parent / 'rbx-storage.id').exists()
    assert not (db_path.parent / 'rbx-storage').exists()
    assert not (db_path.parent / 'rbx-storage-sc').exists()
    assert 'Storage database deleted successfully' in messages
    assert 'Session storage folder deleted successfully' in messages


def test_cache_cleanup_messages_combine_routine_storage_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)

    messages = module.summarize_cache_messages(
        [
            'Roblox is running, terminating...',
            'Roblox terminated successfully',
            'Storage database deleted successfully',
            'Storage database WAL deleted successfully',
            'Storage database shared memory deleted successfully',
            'Storage identifier deleted successfully',
            'Storage folder deleted successfully',
            'Storage database (GDK) not found',
            'Storage folder (GDK) not found',
            'Fleasion obj cache deleted successfully',
        ]
    )

    assert messages == [
        'Roblox was running; terminated successfully',
        (
            'Roblox cache storage deleted successfully '
            '(database, database WAL, database shared memory, identifier, folder)'
        ),
        'Microsoft Store / GDK cache storage not found',
        'Fleasion obj cache deleted successfully',
    ]


def test_windows_cache_cleanup_preserves_flag_catalog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    cache_dir = tmp_path / 'cache'
    downloads = cache_dir / 'predownloaded'
    converted = cache_dir / 'converted'
    downloads.mkdir(parents=True)
    converted.mkdir()
    (downloads / 'keep.dat').write_text('keep', encoding='utf-8')
    (converted / 'remove.obj').write_text('delete', encoding='utf-8')
    catalog = cache_dir / 'fflag_browser.json'
    catalog.write_text('keep flags', encoding='utf-8')

    cleanup = cast('Callable[[Path], None]', module.raw.__dict__['_delete_app_cache_contents'])
    cleanup(cache_dir)

    assert catalog.read_text(encoding='utf-8') == 'keep flags'
    assert (downloads / 'keep.dat').exists()
    assert not converted.exists()


def test_delete_cache_resets_live_replacement_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    roblox_dir = tmp_path / 'Roblox'
    roblox_dir.mkdir()
    db_path = roblox_dir / 'rbx-storage.db'
    db_path.write_bytes(b'db')
    app_cache = tmp_path / 'FleasionCache'
    app_cache.mkdir()

    module.raw.__dict__['STORAGE_DB'] = db_path
    module.raw.__dict__['STORAGE_DB_GDK'] = db_path
    monkeypatch.setattr(module.raw, 'is_roblox_running', _returns(False))
    monkeypatch.setattr(module.raw, 'APP_CACHE_DIR', app_cache)

    proxy_pkg = types.ModuleType('fleasion.proxy')
    proxy_pkg.__path__ = []
    addons_pkg = types.ModuleType('fleasion.proxy.addons')
    addons_pkg.__path__ = []
    texture_module = types.ModuleType('fleasion.proxy.addons.texture_stripper')
    reset_reasons: list[str] = []

    def reset_live_routes(reason: str) -> dict[str, int]:
        reset_reasons.append(reason)
        return {'pending': 1}

    texture_module.__dict__['reset_live_routes'] = reset_live_routes
    monkeypatch.setitem(sys.modules, 'fleasion.proxy', proxy_pkg)
    monkeypatch.setitem(sys.modules, 'fleasion.proxy.addons', addons_pkg)
    monkeypatch.setitem(sys.modules, 'fleasion.proxy.addons.texture_stripper', texture_module)
    # An already-resolved lazy import must receive the same test replacement
    monkeypatch.setattr(module.raw, 'reset_live_routes', reset_live_routes, raising=False)

    messages = module.delete_cache(terminate_running=False)

    assert reset_reasons == ['cache clear']
    assert 'Fleasion replacement routes cleared successfully' in messages
    assert not db_path.exists()


def test_automatic_cache_cleanup_never_terminates_reopened_player(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    db_path = tmp_path / 'rbx-storage.db'
    db_path.write_bytes(b'db')
    app_cache = tmp_path / 'FleasionCache'
    app_cache.mkdir()
    cached_asset = app_cache / 'asset.obj'
    cached_asset.write_bytes(b'asset')
    monkeypatch.setattr(module.raw, 'STORAGE_DB', db_path)
    monkeypatch.setattr(module.raw, 'STORAGE_DB_GDK', db_path)
    monkeypatch.setattr(module.raw, 'APP_CACHE_DIR', app_cache)
    monkeypatch.setattr(module.raw, 'is_roblox_running', _returns(True))
    terminations: list[bool] = []
    resets: list[bool] = []

    def terminate() -> bool:
        terminations.append(True)
        return True

    def reset() -> dict[str, int]:
        resets.append(True)
        return {}

    monkeypatch.setattr(module.raw, 'terminate_roblox', terminate)
    monkeypatch.setattr(module.raw, 'wait_for_roblox_exit', _returns(True))
    monkeypatch.setattr(module.raw, '_reset_live_replacement_routes', reset)

    assert module.delete_cache(terminate_running=False) == [
        'Roblox started or is still running; automatic cache deletion skipped',
    ]
    assert terminations == resets == []
    assert db_path.exists() and cached_asset.exists()

    # Explicit manual cleanup retains its terminating behavior
    messages = module.delete_cache()
    assert terminations == resets == [True]
    assert 'Roblox was running; terminated successfully' in messages
    assert not db_path.exists() and not cached_asset.exists()


@pytest.mark.parametrize('reopen_at', ['settle', 'routes', 'desktop-db', 'gdk-db', 'never'])
def test_automatic_cleanup_stops_if_player_reopens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reopen_at: str
) -> None:
    module = _load_platform_windows(monkeypatch)
    db_path = tmp_path / 'rbx-storage.db'
    wal_path = Path(f'{db_path}-wal')
    gdk_dir = tmp_path / 'GDK'
    gdk_dir.mkdir()
    gdk_db = gdk_dir / 'rbx-storage.db'
    gdk_wal = Path(f'{gdk_db}-wal')
    app_cache = tmp_path / 'FleasionCache'
    app_cache.mkdir()
    cached_asset = app_cache / 'asset.obj'
    for path in (db_path, wal_path, gdk_db, gdk_wal, cached_asset):
        path.write_bytes(b'cache')
    running = False
    resets: list[bool] = []
    sleeps: list[float] = []
    original_delete_db = cast('Callable[..., None]', module.raw.__dict__['_delete_db_file'])

    def is_running() -> bool:
        return running

    def sleep(delay: float) -> None:
        nonlocal running
        sleeps.append(delay)
        if reopen_at == 'settle':
            running = True

    def reset() -> dict[str, int]:
        nonlocal running
        resets.append(True)
        if reopen_at == 'routes':
            running = True
        return {'pending': 1}

    def delete_db(path: Path, messages: list[str], label: str, *, automatic: bool) -> None:
        nonlocal running
        original_delete_db(path, messages, label, automatic=automatic)
        if (reopen_at == 'desktop-db' and path == db_path) or (
            reopen_at == 'gdk-db' and path == gdk_db
        ):
            running = True

    def terminate() -> bool:
        raise AssertionError('Automatic cleanup must not terminate Roblox')

    monkeypatch.setattr(module.raw, 'STORAGE_DB', db_path)
    monkeypatch.setattr(module.raw, 'STORAGE_DB_GDK', gdk_db)
    monkeypatch.setattr(module.raw, 'APP_CACHE_DIR', app_cache)
    monkeypatch.setattr(module.raw, 'is_roblox_running', is_running)
    monkeypatch.setattr(module.raw, '_reset_live_replacement_routes', reset)
    monkeypatch.setattr(module.raw, '_delete_db_file', delete_db)
    monkeypatch.setattr(module.raw, 'terminate_roblox', terminate)
    monkeypatch.setattr(module.raw, 'time', SimpleNamespace(sleep=sleep, monotonic=time.monotonic))

    messages = module.delete_cache(terminate_running=False)
    assert sleeps == [0.5]
    assert resets == ([] if reopen_at == 'settle' else [True])
    assert any('cleanup skipped' in message for message in messages) == (reopen_at != 'never')
    assert db_path.exists() == (reopen_at in {'settle', 'routes'})
    assert wal_path.exists() == (reopen_at in {'settle', 'routes', 'desktop-db'})
    assert gdk_db.exists() == (reopen_at in {'settle', 'routes', 'desktop-db'})
    assert gdk_wal.exists() == (reopen_at != 'never')
    assert cached_asset.exists() == (reopen_at != 'never')


def test_windows_manual_and_automatic_cleanup_are_serialized(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    db_path = tmp_path / 'rbx-storage.db'
    db_path.write_bytes(b'db')
    entered = threading.Event()
    release = threading.Event()
    second_started = threading.Event()
    calls: list[str] = []
    results: list[list[str]] = []
    lock = cast('threading.Lock', module.raw.__dict__['_cache_cleanup_lock'])

    def reset() -> dict[str, int]:
        calls.append('reset')
        if len(calls) == 1:
            entered.set()
            release.wait(5)
        return {}

    def automatic() -> None:
        results.append(module.delete_cache(terminate_running=False))

    def manual() -> None:
        second_started.set()
        results.append(module.delete_cache())

    monkeypatch.setattr(module.raw, 'STORAGE_DB', db_path)
    monkeypatch.setattr(module.raw, 'STORAGE_DB_GDK', db_path)
    monkeypatch.setattr(module.raw, 'APP_CACHE_DIR', tmp_path / 'absent')
    monkeypatch.setattr(module.raw, 'is_roblox_running', _returns(False))
    monkeypatch.setattr(module.raw, '_reset_live_replacement_routes', reset)
    monkeypatch.setattr(module.raw, 'time', SimpleNamespace(sleep=_returns(None), monotonic=time.monotonic))
    first = threading.Thread(target=automatic)
    second = threading.Thread(target=manual)
    first.start()
    try:
        assert entered.wait(5)
        assert lock.locked()
        second.start()
        assert second_started.wait(5)
        assert calls == ['reset']
        assert db_path.exists()
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert calls == ['reset', 'reset']
    assert len(results) == 2 and not db_path.exists()


def _skip_immediate_close_for_relaunch_test(
    monkeypatch: pytest.MonkeyPatch, module: _PlatformWindowsAdapter
) -> None:
    monkeypatch.setattr(
        module.raw,
        '_force_close_process_immediately',
        _returns(True),
    )


def test_windows_relaunch_extractor_preserves_both_roblox_uri_forms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)

    assert (
        module.extract_roblox_deeplink('RobloxPlayerBeta.exe roblox-player:1+launchmode:play')
        == 'roblox-player:1+launchmode:play'
    )
    assert (
        module.extract_roblox_deeplink('RobloxPlayerBeta.exe roblox://experiences/start?placeId=1')
        == 'roblox://experiences/start?placeId=1'
    )


def test_windows_process_query_uses_native_unicode_path_and_command_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(
        tmp_path / 'Michael Březina' / 'Roblox' / 'RobloxPlayerBeta.exe',
        3000,
    )
    command_line = f'"{exe}" roblox-player:1+launchmode:play'

    monkeypatch.setattr(module.raw, '_find_pids', _returns([123]))
    monkeypatch.setattr(module.raw, '_query_exe_path', _returns(exe))
    monkeypatch.setattr(module.raw, '_query_process_command_line', _returns(command_line))
    monkeypatch.setattr(
        subprocess,
        'run',
        _raises(AssertionError('native process discovery must not start PowerShell')),
    )

    assert module.query_roblox_processes('RobloxPlayerBeta.exe') == [
        {
            'ProcessId': 123,
            'ExecutablePath': str(exe),
            'CommandLine': command_line,
        }
    ]


def test_windows_native_command_line_query_preserves_unicode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    command_line = (
        '"C:\\Users\\Michael Březina\\RobloxPlayerBeta.exe" roblox-player:1+launchmode:play'
    )
    encoded = command_line.encode('utf-16-le')

    class _NativeQuery:
        argtypes: object | None = None
        restype: object | None = None

        def __call__(
            self,
            _handle: int,
            info_class: int,
            buffer: ctypes.Array[ctypes.c_char] | None,
            _size: int,
            needed: ctypes.c_void_p,
        ) -> int:
            assert info_class == module.process_command_line_information
            total_size = ctypes.sizeof(module.unicode_string_type) + len(encoded) + 2
            ctypes.cast(
                needed,
                ctypes.POINTER(ctypes.wintypes.ULONG),
            ).contents.value = total_size
            if buffer is None:
                return ctypes.c_long(module.status_info_length_mismatch).value

            string_address = ctypes.addressof(buffer) + ctypes.sizeof(module.unicode_string_type)
            ctypes.memmove(string_address, encoded, len(encoded))
            info = module.unicode_string_type.from_buffer(buffer)
            info.Length = len(encoded)
            info.MaximumLength = len(encoded) + 2
            info.Buffer = string_address
            return 0

    closed: list[int] = []

    def close_handle(handle: int) -> None:
        closed.append(handle)

    monkeypatch.setattr(
        ctypes,
        'windll',
        SimpleNamespace(
            kernel32=SimpleNamespace(
                OpenProcess=_returns(99),
                CloseHandle=close_handle,
            ),
            ntdll=SimpleNamespace(NtQueryInformationProcess=_NativeQuery()),
        ),
        raising=False,
    )

    assert module.query_process_command_line(123) == command_line
    assert closed == [99]


def test_gdk_arming_reports_missing_installation_precisely(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_platform_windows(monkeypatch)
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(
        subprocess,
        'run',
        _returns(SimpleNamespace(returncode=0, stdout='')),
    )
    monkeypatch.setattr(
        module.raw,
        'log_buffer',
        SimpleNamespace(log=_LogRecorder(messages)),
    )

    assert not module.arm_roblox_gdk_env_proxy('http://127.0.0.1:58443')
    assert messages == [('Launcher', 'No GDK Roblox installation found')]


def test_windows_identifies_the_store_gdk_player_path(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_platform_windows(monkeypatch)

    assert module.is_roblox_gdk_exe_path(
        r'C:\Program Files\WindowsApps\ROBLOXCorporation.'
        r'RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr\RobloxPlayerBeta.exe'
    )
    assert not module.is_roblox_gdk_exe_path(
        r'C:\Users\Sviat\AppData\Local\Roblox\Versions\version-current\RobloxPlayerBeta.exe'
    )
    assert module.is_roblox_gdk_exe_path(r'C:\XboxGames\Roblox\Content\RobloxPlayerBeta.exe')


def test_windows_reads_store_package_full_name_and_aumid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    package = (
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
    )
    exe = _touch(package / 'RobloxPlayerBeta.exe', 3000)
    (package / 'AppxManifest.xml').write_text(
        '<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10">'
        '<Applications><Application Id="Game" Executable="GameLaunchHelper.exe" />'
        '</Applications></Package>',
        encoding='utf-8',
    )

    assert module.get_roblox_gdk_package_identity(exe) == (
        'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr',
        'ROBLOXCorporation.RobloxGDK_55nm5eh3cm0pr!Game',
    )


def test_gdk_repair_activation_falls_back_to_registered_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = Path(r'C:\XboxGames\Roblox\Content\RobloxPlayerBeta.exe')
    package = (
        'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr',
        'ROBLOXCorporation.RobloxGDK_55nm5eh3cm0pr!Game',
    )
    calls: list[str] = []

    def find_package() -> tuple[str, str]:
        calls.append('lookup')
        return package

    monkeypatch.setattr(module.raw, '_get_roblox_gdk_package_identity', _returns(None))
    monkeypatch.setattr(
        module.raw,
        '_find_installed_roblox_gdk_package_identity',
        find_package,
    )

    result = module.activate_roblox_gdk_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        pid=100,
        exe_path=exe,
        launch_arg='',
        query_processes=_returns(list[_ProcessInfo]()),
        prepare_launch=None,
        cancel_event=_CancelEventStub(True),
    )
    assert result is None
    assert calls == ['lookup']


def test_forced_gdk_relaunch_receives_ca_preparation_callback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
        / 'RobloxPlayerBeta.exe',
        3000,
    )

    def prepare(_path: Path) -> bool:
        return True

    calls: list[dict[str, object]] = []

    def activate(*_args: object, **kwargs: object) -> tuple[int, str]:
        calls.append(kwargs)
        return 200, str(exe)

    monkeypatch.setattr(module.raw, '_activate_roblox_gdk_with_proxy_env', activate)

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
        force=True,
        prepare_launch=prepare,
    )
    assert calls
    assert calls[0]['prepare_launch'] is prepare


def test_windows_proxy_environment_block_is_double_nul_terminated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)

    block = module.package_environment_block({'HTTP_PROXY': 'http://127.0.0.1:1'})

    assert block.value == 'HTTP_PROXY=http://127.0.0.1:1'
    assert block[block._length_ - 1] == '\x00'
    assert block[block._length_ - 2] == '\x00'


def test_force_close_kills_immediately_before_waiting_for_process_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    events: list[tuple[str, ...] | str] = []

    def run_cmd(args: list[str]) -> tuple[int, str]:
        events.append(tuple(args))
        return 0, ''

    def wait_for_pid_exit(
        _pid: int,
        _exe_name: str,
        _timeout: float,
        _cancel_event: _CancelEvent | None = None,
    ) -> bool:
        events.append('pid_exit')
        return True

    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', wait_for_pid_exit)

    assert module.force_close_process_immediately(
        100,
        'RobloxPlayerBeta.exe',
        label='Roblox',
    )
    assert events == [
        ('taskkill', '/F', '/PID', '100'),
        'pid_exit',
    ]


def test_force_close_uses_direct_terminate_when_taskkill_is_broken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    events: list[tuple[str, ...] | tuple[str, int] | str] = []
    logs: list[tuple[str, str]] = []

    def run_cmd(args: list[str]) -> tuple[int, str]:
        events.append(tuple(args))
        return 1, 'ERROR: The specified service does not exist as an installed service.'

    def terminate_process(pid: int) -> tuple[bool, str]:
        events.append(('direct', pid))
        return True, 'TerminateProcess issued successfully'

    def wait_for_pid_exit(
        _pid: int,
        _exe_name: str,
        _timeout: float,
        _cancel_event: _CancelEvent | None = None,
    ) -> bool:
        events.append('pid_exit')
        return True

    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)
    monkeypatch.setattr(module.raw, '_terminate_process_direct', terminate_process)
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', wait_for_pid_exit)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.force_close_process_immediately(
        100,
        'RobloxPlayerBeta.exe',
        label='Roblox',
    )
    assert events == [
        ('taskkill', '/F', '/PID', '100'),
        ('direct', 100),
        'pid_exit',
    ]
    assert any('service does not exist' in message for _, message in logs)
    assert any('direct PROCESS_TERMINATE fallback' in message for _, message in logs)


def test_terminate_roblox_uses_minimal_rights_force_kill_after_taskkill_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    logs: list[tuple[str, str]] = []
    commands: list[tuple[str, ...]] = []
    direct_calls: list[int] = []
    process_snapshots: Iterator[list[int]] = iter(([100], [100], list[int]()))
    exit_results: Iterator[bool] = iter((False, True))

    def terminate_process(pid: int) -> tuple[bool, str]:
        direct_calls.append(pid)
        return True, 'TerminateProcess issued successfully'

    monkeypatch.setattr(module.raw, '_find_pids', _NextResult(process_snapshots))
    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(True))
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(True))
    monkeypatch.setattr(module.raw, '_describe_pids', _describe_pids)
    monkeypatch.setattr(module.raw, '_terminate_process_direct', terminate_process)
    monkeypatch.setattr(
        module.raw,
        '_request_process_window_close',
        _raises(AssertionError('WM_CLOSE must not run when direct force termination succeeds')),
    )
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', _NextResult(exit_results))

    def run_cmd(args: list[str]) -> tuple[int, str]:
        commands.append(tuple(args))
        return 1, 'ERROR: Access is denied.'

    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.terminate_roblox()
    assert commands == [('taskkill', '/F', '/PID', '100')]
    assert direct_calls == [100]
    assert any('returned 1' in message and 'Access is denied' in message for _, message in logs)
    assert any('direct PROCESS_TERMINATE fallback' in message for _, message in logs)
    assert any('exited after direct PROCESS_TERMINATE fallback' in message for _, message in logs)


def test_terminate_roblox_uses_window_close_after_direct_force_kill_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    logs: list[tuple[str, str]] = []
    process_snapshots: Iterator[list[int]] = iter(([100], [100], list[int]()))
    exit_results: Iterator[bool] = iter((False, True))

    monkeypatch.setattr(module.raw, '_find_pids', _NextResult(process_snapshots))
    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(True))
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(False))
    monkeypatch.setattr(module.raw, '_describe_pids', _describe_pids)
    monkeypatch.setattr(
        module.raw,
        '_terminate_process_direct',
        _returns((False, 'OpenProcess(PROCESS_TERMINATE) failed with WinError 5')),
    )
    monkeypatch.setattr(module.raw, '_request_process_window_close', _returns(True))
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', _NextResult(exit_results))
    monkeypatch.setattr(module.raw, 'run_cmd', _returns((1, 'ERROR: Access is denied.')))
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.terminate_roblox()
    assert any('WinError 5' in message for _, message in logs)
    assert any('WM_CLOSE fallback' in message for _, message in logs)
    assert any('exited after WM_CLOSE fallback' in message for _, message in logs)


def test_terminate_roblox_logs_taskkill_result_for_every_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    commands: list[tuple[str, ...]] = []
    logs: list[tuple[str, str]] = []
    process_snapshots: Iterator[list[int]] = iter(([100, 200], list[int]()))

    monkeypatch.setattr(module.raw, '_find_pids', _NextResult(process_snapshots))
    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(True))
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(False))
    monkeypatch.setattr(module.raw, '_describe_pids', _describe_pids)
    monkeypatch.setattr(
        module.raw,
        '_terminate_process_direct',
        _raises(AssertionError('direct fallback must not run after successful taskkill')),
    )
    monkeypatch.setattr(
        module.raw,
        '_request_process_window_close',
        _raises(AssertionError('WM_CLOSE fallback must not run after successful taskkill')),
    )
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', _returns(True))

    def run_cmd(args: list[str]) -> tuple[int, str]:
        commands.append(tuple(args))
        return 0, f'SUCCESS: {args[-1]}'

    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.terminate_roblox()
    assert commands == [
        ('taskkill', '/F', '/PID', '100'),
        ('taskkill', '/F', '/PID', '200'),
    ]
    assert any('PID 100 returned 0' in message for _, message in logs)
    assert any('PID 200 returned 0' in message for _, message in logs)


def test_terminate_roblox_reports_taskkill_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_platform_windows(monkeypatch)
    logs: list[tuple[str, str]] = []

    monkeypatch.setattr(module.raw, '_find_pids', _returns([100]))
    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(True))
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(True))
    monkeypatch.setattr(module.raw, '_describe_pids', _describe_pids)
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', _returns(False))
    monkeypatch.setattr(
        module.raw,
        '_terminate_process_direct',
        _returns((False, 'OpenProcess(PROCESS_TERMINATE) failed with WinError 5')),
    )
    monkeypatch.setattr(module.raw, '_request_process_window_close', _returns(False))
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    def timeout(_args: object) -> Never:
        raise subprocess.TimeoutExpired(cmd='taskkill', timeout=10)

    monkeypatch.setattr(module.raw, 'run_cmd', timeout)

    assert not module.terminate_roblox()
    assert any('timed out after 10 seconds' in message for _, message in logs)


def test_terminate_roblox_logs_taskkill_failure_output(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_platform_windows(monkeypatch)
    logs: list[tuple[str, str]] = []
    process_snapshots: Iterator[list[int]] = iter(([100], [100], [100]))

    monkeypatch.setattr(module.raw, '_find_pids', _NextResult(process_snapshots))
    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(True))
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(False))
    monkeypatch.setattr(module.raw, '_describe_pids', _describe_pids)
    monkeypatch.setattr(
        module.raw,
        '_terminate_process_direct',
        _returns((False, 'OpenProcess(PROCESS_TERMINATE) failed with WinError 5')),
    )
    monkeypatch.setattr(module.raw, '_request_process_window_close', _returns(False))
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', _returns(False))
    monkeypatch.setattr(module.raw, 'run_cmd', _returns((5, 'ERROR: Access is denied.')))
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert not module.terminate_roblox()
    assert any('returned 5' in message and 'Access is denied' in message for _, message in logs)


def test_env_proxy_relaunch_leaves_store_gdk_player_untouched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
        / 'RobloxPlayerBeta.exe',
        3000,
    )
    commands: list[list[str]] = []

    def run_cmd(args: list[str]) -> str:
        commands.append(args)
        return ''

    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)

    assert not module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert commands == []


def test_env_proxy_relaunch_adopts_armed_store_gdk_player(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
        / 'RobloxPlayerBeta.exe',
        3000,
    )
    commands: list[list[str]] = []

    def run_cmd(args: list[str]) -> str:
        commands.append(args)
        return ''

    monkeypatch.setattr(module.raw, '_gdk_env_proxy_armed_package', ('package', 'aumid'))
    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert commands == []
    assert module.env_proxy_owned_process == (100, str(exe))


def test_env_proxy_lifecycle_closes_owned_store_gdk_player(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
        / 'RobloxPlayerBeta.exe',
        3000,
    )
    module.env_proxy_owned_process = (100, str(exe))
    events: list[str] = []

    def request_window_close(_pid: int) -> bool:
        events.append('window_close')
        return True

    def wait_for_pid_exit(
        _pid: int,
        _exe_name: str,
        _timeout: float,
        _cancel_event: _CancelEvent | None = None,
    ) -> bool:
        events.append('pid_exit')
        return True

    monkeypatch.setattr(module.raw, '_query_exe_path', _returns(exe))
    monkeypatch.setattr(module.raw, '_request_process_window_close', request_window_close)
    monkeypatch.setattr(module.raw, '_wait_for_pid_exit', wait_for_pid_exit)

    assert module.close_roblox_for_env_lifecycle()
    assert events == ['window_close', 'pid_exit']
    assert module.env_proxy_owned_process is None


def test_env_proxy_relaunch_skips_gdk_even_when_helper_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    install_dir = (
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
    )
    exe = _touch(install_dir / 'RobloxPlayerBeta.exe', 3000)
    _touch(install_dir / 'GameLaunchHelper.exe', 3000)
    (install_dir / 'AppxManifest.xml').write_text(
        '<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10">'
        '<Applications><Application Id="Game" Executable="GameLaunchHelper.exe" />'
        '</Applications></Package>',
        encoding='utf-8',
    )
    commands: list[list[str]] = []

    def run_cmd(args: list[str]) -> str:
        commands.append(args)
        return ''

    monkeypatch.setattr(module.raw, 'run_cmd', run_cmd)

    assert not module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
        prepare_launch=_path_equals(exe),
    )
    assert commands == []


def test_env_proxy_relaunch_skips_the_proxy_owned_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    _skip_immediate_close_for_relaunch_test(monkeypatch, module)
    exe = _touch(tmp_path / 'Content' / 'RobloxPlayerBeta.exe', 3000)
    running_pids: set[int] = {100}
    current: dict[str, int] = {'pid': 100}
    popen_pids: Iterator[int] = iter((200,))

    monkeypatch.setattr(
        module.raw,
        '_iter_processes',
        lambda: iter([(pid, 'robloxplayerbeta.exe') for pid in running_pids]),
    )
    monkeypatch.setattr(module.raw, '_find_pid', _returns(None))
    monkeypatch.setattr(module.raw, 'run_cmd', _returns(''))

    def fake_popen(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(pid=next(popen_pids))

    def query() -> list[_ProcessInfo]:
        return [_process_info(current['pid'], exe)]

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=query,
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )

    running_pids.add(200)
    current['pid'] = 200
    assert not module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=query,
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )


def test_env_proxy_relaunch_allows_new_process_after_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    _skip_immediate_close_for_relaunch_test(monkeypatch, module)
    exe = _touch(tmp_path / 'Content' / 'RobloxPlayerBeta.exe', 3000)
    running_pids: set[int] = {100}
    current: dict[str, int] = {'pid': 100}
    popen_pids: Iterator[int] = iter((200, 300))

    monkeypatch.setattr(
        module.raw,
        '_iter_processes',
        lambda: iter([(pid, 'robloxplayerbeta.exe') for pid in running_pids]),
    )
    monkeypatch.setattr(module.raw, '_find_pid', _returns(None))
    monkeypatch.setattr(module.raw, 'run_cmd', _returns(''))

    def fake_popen(*_args: object, **_kwargs: object) -> SimpleNamespace:
        pid = next(popen_pids)
        running_pids.add(pid)
        return SimpleNamespace(pid=pid)

    def query() -> list[_ProcessInfo]:
        return [_process_info(current['pid'], exe)]

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=query,
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    running_pids.remove(200)
    current['pid'] = 100
    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=query,
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )


def test_env_proxy_relaunch_continues_plain_executable_after_pid_race(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(tmp_path / 'Content' / 'RobloxPlayerBeta.exe', 3000)
    popen_calls: list[list[str]] = []
    logs: list[tuple[str, str]] = []

    def fake_popen(args: list[str], **_kwargs: object) -> SimpleNamespace:
        popen_calls.append(args)
        return SimpleNamespace(pid=300)

    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(False))
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', _returns(False))
    monkeypatch.setattr(module.raw, '_proxy_environment', _returns(dict[str, str]()))
    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert popen_calls == [[str(exe)]]
    assert any('continuing plain executable Env Proxy relaunch' in message for _, message in logs)


def test_env_proxy_relaunch_starts_the_pinned_player_in_place_of_the_observed_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    observed = _touch(tmp_path / 'Roblox' / 'version-live' / 'RobloxPlayerBeta.exe', 3000)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    popen_calls: list[tuple[list[str], object]] = []

    def fake_popen(args: list[str], **kwargs: object) -> SimpleNamespace:
        popen_calls.append((args, kwargs.get('cwd')))
        return SimpleNamespace(pid=300)

    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(False))
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', _returns(True))
    monkeypatch.setattr(module.raw, '_capture_bloxstrap_watcher_handoff', _returns(None))
    monkeypatch.setattr(module.raw, '_proxy_environment', _returns(dict[str, str]()))
    monkeypatch.setattr(subprocess, 'Popen', fake_popen)

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, observed, 'roblox-player:1+launchmode:play')]),
        extract_launch_arg=_last_argument,
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(observed),
        exe_override=pinned,
    )
    assert popen_calls == [([str(pinned), 'roblox-player:1+launchmode:play'], str(pinned.parent))]
    assert module.env_proxy_owned_process == (300, str(pinned))


def test_pinned_player_replaces_only_an_installed_desktop_player(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    observed = _touch(tmp_path / 'Roblox' / 'version-live' / 'RobloxPlayerBeta.exe', 3000)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    store = _touch(
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
        / 'RobloxPlayerBeta.exe',
        3000,
    )
    missing = tmp_path / 'Fleasion' / 'version-gone' / 'RobloxPlayerBeta.exe'
    studio = _touch(tmp_path / 'Fleasion' / 'version-studio' / 'RobloxStudioBeta.exe', 3000)

    assert module.pinned_launch_exe(observed, pinned, 'Roblox') == pinned
    assert module.pinned_launch_exe(observed, None, 'Roblox') == observed
    assert module.pinned_launch_exe(store, pinned, 'Roblox') == store
    assert module.pinned_launch_exe(observed, missing, 'Roblox') == observed
    assert module.pinned_launch_exe(observed, studio, 'Roblox') == observed


class _PinnedSwap:
    """Fakes for a Hosts File mode swap: the running Players, closes and launches."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        module: _PlatformWindowsAdapter,
        players: list[_ProcessInfo],
        *,
        closes: bool = True,
    ) -> None:
        self.closed: list[int] = []
        self.launched: list[tuple[list[str], object]] = []

        def force_close(pid: int, *_args: object, **_kwargs: object) -> bool:
            self.closed.append(pid)
            return closes

        def fake_popen(args: list[str], **kwargs: object) -> SimpleNamespace:
            self.launched.append((args, kwargs.get('cwd')))
            return SimpleNamespace(pid=300)

        monkeypatch.setattr(module.raw, '_query_roblox_player_processes', _returns(players))
        monkeypatch.setattr(module.raw, '_force_close_process_immediately', force_close)
        monkeypatch.setattr(module.raw, '_pid_is_running', _returns(not closes))
        monkeypatch.setattr(module.raw, '_capture_bloxstrap_watcher_handoff', _returns(None))
        monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(False))
        monkeypatch.setattr(subprocess, 'Popen', fake_popen)


def test_pinned_swap_replaces_a_launcher_player_with_its_launch_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    observed = _touch(tmp_path / 'Roblox' / 'version-live' / 'RobloxPlayerBeta.exe', 3000)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    link = 'roblox-player:1+launchmode:play'
    swap = _PinnedSwap(monkeypatch, module, [_process_info(100, observed, f'"{observed}" {link}')])
    prepared: list[Path] = []

    def prepare(path: Path) -> bool:
        prepared.append(path)
        return True

    assert module.relaunch_roblox_with_pinned_player(pinned, prepare_launch=prepare)
    assert prepared == [pinned]
    assert swap.closed == [100]
    assert swap.launched == [([str(pinned), link], str(pinned.parent))]


def test_pinned_swap_under_an_elevated_fleasion_keeps_bloxstrap_rich_presence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    observed = _touch(tmp_path / 'Bloxstrap' / 'version-live' / 'RobloxPlayerBeta.exe', 3000)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    swap = _PinnedSwap(monkeypatch, module, [_process_info(100, observed, 'roblox-player:1')])
    plan = object()
    started: list[tuple[str, list[str] | None]] = []
    handoffs: list[tuple[object, int]] = []

    def start(target: str, *, arguments: list[str] | None = None) -> int:
        started.append((target, arguments))
        return 400

    def hand_over(handoff: object, pid: int, _cancel: object) -> None:
        handoffs.append((handoff, pid))

    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(True))
    monkeypatch.setattr(module.raw, '_capture_bloxstrap_watcher_handoff', _returns(plan))
    monkeypatch.setattr(module.raw, '_start_with_shell_token', start)
    monkeypatch.setattr(module.raw, '_schedule_bloxstrap_watcher_handoff', hand_over)

    assert module.relaunch_roblox_with_pinned_player(pinned)
    assert started == [(str(pinned), ['roblox-player:1'])]
    assert swap.launched == []
    assert handoffs == [(plan, 400)]


@pytest.mark.parametrize('player', ['pinned', 'store'])
def test_pinned_swap_leaves_a_pinned_or_store_player_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, player: str
) -> None:
    module = _load_platform_windows(monkeypatch)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    store = _touch(
        tmp_path
        / 'Program Files'
        / 'WindowsApps'
        / 'ROBLOXCorporation.RobloxGDK_2.733.988.0_x64__55nm5eh3cm0pr'
        / 'RobloxPlayerBeta.exe',
        3000,
    )
    running = pinned if player == 'pinned' else store
    swap = _PinnedSwap(monkeypatch, module, [_process_info(100, running, 'roblox-player:1')])

    assert not module.relaunch_roblox_with_pinned_player(pinned)
    assert swap.closed == []
    assert swap.launched == []


def test_pinned_swap_keeps_the_launcher_player_when_ca_preparation_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    observed = _touch(tmp_path / 'Roblox' / 'version-live' / 'RobloxPlayerBeta.exe', 3000)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    swap = _PinnedSwap(monkeypatch, module, [_process_info(100, observed, 'roblox-player:1')])

    assert not module.relaunch_roblox_with_pinned_player(pinned, prepare_launch=_returns(False))
    assert swap.closed == []
    assert swap.launched == []


def test_pinned_swap_does_not_replay_a_link_when_the_player_will_not_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    observed = _touch(tmp_path / 'Roblox' / 'version-live' / 'RobloxPlayerBeta.exe', 3000)
    pinned = _touch(tmp_path / 'Fleasion' / 'version-pinned' / 'RobloxPlayerBeta.exe', 3000)
    swap = _PinnedSwap(
        monkeypatch, module, [_process_info(100, observed, 'roblox-player:1')], closes=False
    )

    assert not module.relaunch_roblox_with_pinned_player(pinned)
    assert swap.closed == [100]
    assert swap.launched == []


def test_env_proxy_relaunch_rechecks_a_replacement_player_pid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(tmp_path / 'Content' / 'RobloxPlayerBeta.exe', 3000)
    snapshots: Iterator[list[_ProcessInfo]] = iter(
        (
            [_process_info(100, exe, 'RobloxPlayerBeta.exe roblox-player:stale-uri')],
            list[_ProcessInfo](),
            [_process_info(200, exe, 'RobloxPlayerBeta.exe roblox-player:successor-uri')],
        )
    )
    close_calls: list[int] = []
    popen_calls: list[list[str]] = []
    logs: list[tuple[str, str]] = []

    def force_close(pid: int, *_args: object, **_kwargs: object) -> bool:
        close_calls.append(pid)
        return pid == 200

    def fake_popen(args: list[str], **_kwargs: object) -> SimpleNamespace:
        popen_calls.append(args)
        return SimpleNamespace(pid=300)

    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(False))
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', force_close)
    monkeypatch.setattr(module.raw, '_proxy_environment', _returns(dict[str, str]()))
    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_NextResult(snapshots),
        extract_launch_arg=_last_argument,
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert close_calls == [100, 200]
    assert popen_calls == [[str(exe), 'roblox-player:successor-uri']]
    assert any('rechecking successor PID(s): 200' in message for _, message in logs)


def test_env_proxy_relaunch_does_not_replay_uri_when_no_successor_is_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(tmp_path / 'Content' / 'RobloxPlayerBeta.exe', 3000)
    snapshots: Iterator[list[_ProcessInfo]] = iter(
        (
            [_process_info(100, exe, 'RobloxPlayerBeta.exe roblox-player:one-time-uri')],
            list[_ProcessInfo](),
        )
    )
    popen_calls: list[list[str]] = []
    logs: list[tuple[str, str]] = []

    def fake_popen(args: list[str], **_kwargs: object) -> SimpleNamespace:
        popen_calls.append(args)
        return SimpleNamespace(pid=300)

    monkeypatch.setattr(module.raw, '_pid_is_running', _returns(False))
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', _returns(False))
    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert not module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=lambda: next(snapshots, list[_ProcessInfo]()),
        extract_launch_arg=_last_argument,
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert popen_calls == []
    assert any('not replaying a potentially consumed launch URI' in message for _, message in logs)


def test_roblox_uri_dispatch_does_not_retry_while_bloxstrap_is_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An accepted protocol URI must not launch another Player after six seconds."""
    module = _load_platform_windows(monkeypatch)
    uri = 'roblox://experiences/start?placeId=1234'
    calls: list[tuple[str, object]] = []
    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(module.log_buffer, 'log', _LogRecorder(logs))
    monkeypatch.setattr(
        module.raw, 'is_roblox_running',
        _raises(AssertionError('Player may not exist until Bloxstrap finishes startup')),
    )
    monkeypatch.setattr(
        module.raw, '_launch_roblox_uri_direct',
        _raises(AssertionError('must never bypass successful Bloxstrap protocol dispatch')),
    )

    def open_uri(target: str) -> None:
        calls.append(('protocol', target))

    def shell_launch(target: str, prefer_direct_roblox_uri: bool = False) -> bool:
        calls.append(('shell', prefer_direct_roblox_uri))
        assert target == uri
        assert not prefer_direct_roblox_uri
        return True

    monkeypatch.setattr(module.raw, '_startfile', open_uri)
    monkeypatch.setattr(module.raw, '_launch_with_shell_token', shell_launch)
    launch = cast('Callable[[str], bool]', module.raw.__dict__['launch_as_standard_user'])
    for elevated in (False, True):
        calls.clear()
        monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(elevated))
        assert launch(uri)
        assert calls == ([('shell', False)] if elevated else [('protocol', uri)])
    assert any('Player startup is owned by the registered launcher' in msg for _, msg in logs)
    assert not any('falling back' in msg for _, msg in logs)


def test_roblox_uri_fallback_only_after_actual_protocol_dispatch_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A genuine protocol-dispatch error still permits exactly one direct fallback."""
    module = _load_platform_windows(monkeypatch)
    uri = 'roblox-player:1+launchmode:play'
    events: list[tuple[str, object]] = []
    monkeypatch.setattr(
        module.raw, 'is_roblox_running',
        _raises(AssertionError('dispatch success is not Player process startup')),
    )
    monkeypatch.setattr(module.raw, '_startfile', _raises(OSError('no protocol handler')))

    def direct(target: str) -> bool:
        events.append(('direct', target))
        return True

    def shell_launch(target: str, prefer_direct_roblox_uri: bool = False) -> bool:
        assert target == uri
        events.append(('shell', prefer_direct_roblox_uri))
        return prefer_direct_roblox_uri

    monkeypatch.setattr(module.raw, '_launch_roblox_uri_direct', direct)
    monkeypatch.setattr(module.raw, '_launch_with_shell_token', shell_launch)
    launch = cast('Callable[[str], bool]', module.raw.__dict__['launch_as_standard_user'])
    for elevated in (False, True):
        events.clear()
        monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(elevated))
        assert launch(uri)
        assert events == (
            [('shell', False), ('shell', True)] if elevated else [('direct', uri)]
        )


def test_roblox_uri_fallback_reports_failure_when_both_dispatches_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)
    uri = 'roblox://experiences/start?placeId=1234'
    monkeypatch.setattr(module.raw, '_startfile', _raises(OSError('no handler')))
    monkeypatch.setattr(module.raw, '_launch_roblox_uri_direct', _returns(False))
    monkeypatch.setattr(module.raw, '_launch_with_shell_token', _returns(False))
    launch = cast('Callable[[str], bool]', module.raw.__dict__['launch_as_standard_user'])
    for elevated in (False, True):
        monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(elevated))
        assert not launch(uri)


def test_roblox_launch_resolver_upgrades_registry_path_when_versions_scan_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_appdata = tmp_path / 'LocalAppData'
    versions = local_appdata / 'Roblox' / 'Versions'
    current = _touch(versions / 'version-current' / 'RobloxPlayerBeta.exe', 3000)
    stale = _touch(versions / 'version-stale' / 'RobloxPlayerBeta.exe', 2000)
    registry_command = f'"{current}" %1'

    module = _load_platform_windows(monkeypatch, registry_command=registry_command)
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', _returns(None))
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', local_appdata)

    assert module.safe_mtime(current) > module.safe_mtime(stale)
    assert module.resolve_roblox_player_exe_for_launch() == current


def test_roblox_launch_resolver_finds_player_near_registered_custom_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_root = tmp_path / 'CustomBootstrapper'
    launcher = _touch(custom_root / 'Bootstrapper.exe', 4000)
    player = _touch(custom_root / 'Versions' / 'version-current' / 'RobloxPlayerBeta.exe', 3000)
    registry_command = f'"{launcher}" %1'

    module = _load_platform_windows(monkeypatch, registry_command=registry_command)
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', _returns(None))
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', tmp_path / 'EmptyLocalAppData')

    assert module.resolve_roblox_player_exe_for_launch() == player


def test_roblox_launch_resolver_logs_source_diagnostics_when_nothing_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_command = f'"{tmp_path / "MissingBootstrapper.exe"}" %1'
    module = _load_platform_windows(monkeypatch, registry_command=registry_command)
    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', _returns(None))
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', tmp_path / 'EmptyLocalAppData')
    monkeypatch.setattr(module.raw, '_scan_for_player_exes', _no_paths)
    monkeypatch.setattr(
        module.log_buffer,
        'log',
        _LogRecorder(logs),
    )

    assert module.resolve_roblox_player_exe_for_launch() is None
    messages = [message for category, message in logs if category == 'Launcher']
    assert any('resolver diagnostics' in message for message in messages)
    assert any('running Roblox process' in message for message in messages)
    assert any('roblox-player protocol' in message for message in messages)
    assert any('LocalAppData Roblox\\Versions scan' in message for message in messages)
    assert any('Program Files Roblox\\Versions scan' in message for message in messages)


def test_roblox_launch_resolver_uses_valid_saved_custom_install_as_last_resort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_dir = tmp_path / 'SavedCustomInstall'
    player = _touch(saved_dir / 'RobloxPlayerBeta.exe', 3000)
    module = _load_platform_windows(monkeypatch, registry_command=None)
    monkeypatch.setattr(module.raw, 'load_saved_roblox_dirs', _returns([saved_dir]))
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', _returns(None))
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', tmp_path / 'EmptyLocalAppData')
    monkeypatch.setattr(module.raw, '_scan_for_player_exes', _no_paths)

    assert module.resolve_roblox_player_exe_for_launch() == player


def test_roblox_launch_resolver_prefers_current_install_over_stale_running_player(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_appdata = tmp_path / 'LocalAppData'
    versions = local_appdata / 'Roblox' / 'Versions'
    current = _touch(versions / 'version-current' / 'RobloxPlayerBeta.exe', 3000)
    stale = _touch(versions / 'version-stale' / 'RobloxPlayerBeta.exe', 2000)
    registry_command = f'"{current}" %1'

    module = _load_platform_windows(monkeypatch, registry_command=registry_command)
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', lambda: stale)
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', local_appdata)

    assert module.resolve_roblox_player_exe_for_launch() == current


def test_roblox_launch_resolver_rejects_registry_installer_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installer = _touch(
        tmp_path
        / 'LocalAppData'
        / 'Roblox'
        / 'Versions'
        / 'version-current'
        / 'RobloxPlayerInstaller.exe',
        3000,
    )
    registry_command = f'"{installer}" -app -force'

    module = _load_platform_windows(monkeypatch, registry_command=registry_command)
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', _returns(None))
    monkeypatch.setattr(module.raw, '_scan_for_player_exes', _no_paths)
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', tmp_path / 'LocalAppData')

    assert module.resolve_roblox_player_exe_for_launch() is None


def test_roblox_launch_resolver_rejects_running_installer_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installer = _touch(
        tmp_path
        / 'LocalAppData'
        / 'Roblox'
        / 'Versions'
        / 'version-current'
        / 'RobloxPlayerInstaller.exe',
        3000,
    )

    module = _load_platform_windows(monkeypatch, registry_command=None)
    monkeypatch.setattr(module.raw, 'get_roblox_player_exe_path', lambda: installer)
    monkeypatch.setattr(module.raw, '_scan_for_player_exes', _no_paths)
    monkeypatch.setattr(module.raw, 'LOCAL_APPDATA', tmp_path / 'LocalAppData')

    assert module.resolve_roblox_player_exe_for_launch() is None


def test_env_proxy_has_no_automatic_firewall_rule_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_platform_windows(monkeypatch)
    assert not hasattr(module, 'install_fleasion_firewall_rules')


def test_extract_exe_from_command_fallback_has_shlex_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_platform_windows(monkeypatch)

    assert module.extract_exe_from_command('launcher --flag') == Path('launcher')


def test_env_proxy_relaunch_hands_off_only_after_replacement_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(tmp_path / 'Roblox' / 'RobloxPlayerBeta.exe', 3000)
    events: list[str] = []
    plan = object()

    def capture(pid: int) -> object:
        assert pid == 100
        events.append('capture')
        return plan

    def stop(pid: int, *_args: object, **_kwargs: object) -> bool:
        assert pid == 100
        events.append('stop')
        return True

    def prepare(path: Path) -> bool:
        assert path == exe
        events.append('prepare')
        return True

    def spawn(args: list[str], **_kwargs: object) -> SimpleNamespace:
        assert args == [str(exe)]
        events.append('spawn')
        return SimpleNamespace(pid=200)

    def schedule(received: object, replacement_pid: int, _cancel: object) -> None:
        assert received is plan and replacement_pid == 200
        events.append('schedule')

    monkeypatch.setattr(module.raw, '_capture_bloxstrap_watcher_handoff', capture)
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', stop)
    monkeypatch.setattr(module.raw, '_schedule_bloxstrap_watcher_handoff', schedule)
    monkeypatch.setattr(subprocess, 'Popen', spawn)

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
        prepare_launch=prepare,
    )
    assert events == ['capture', 'stop', 'prepare', 'spawn', 'schedule']


def test_env_proxy_relaunch_never_hands_off_without_bloxstrap_or_successful_spawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(tmp_path / 'Roblox' / 'RobloxPlayerBeta.exe', 3000)
    captures: list[int] = []

    def capture(pid: int) -> None:
        captures.append(pid)

    monkeypatch.setattr(module.raw, '_capture_bloxstrap_watcher_handoff', capture)
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', _returns(True))
    monkeypatch.setattr(
        module.raw, '_schedule_bloxstrap_watcher_handoff',
        _raises(AssertionError('Unqualified Player must not create a watcher')),
    )
    monkeypatch.setattr(subprocess, 'Popen', _returns(SimpleNamespace(pid=200)))

    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert captures == [100]


def test_bloxstrap_watcher_runs_under_desktop_token_when_fleasion_is_elevated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    bloxstrap = _touch(tmp_path / 'Bloxstrap' / 'Bloxstrap.exe', 3000)
    module_stub = types.ModuleType('fleasion.utils.windows.bloxstrap_watcher')
    events: list[tuple[str, object, object]] = []

    def schedule_handoff(_plan: object, _pid: int, **kwargs: object) -> None:
        spawn = cast('Callable[[Path, list[str]], None]', kwargs['spawn'])
        spawn(bloxstrap, ['-watcher', 'encoded-data'])

    def shell_launch(target: str, *, arguments: list[str]) -> bool:
        events.append(('desktop', target, arguments))
        return True

    module_stub.__dict__['schedule_handoff'] = schedule_handoff
    monkeypatch.setitem(sys.modules, 'fleasion.utils.windows.bloxstrap_watcher', module_stub)
    monkeypatch.setattr(module.raw, 'schedule_handoff', schedule_handoff, raising=False)
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(True))
    monkeypatch.setattr(module.raw, '_launch_with_shell_token', shell_launch)
    monkeypatch.setattr(
        module.raw, '_spawn_windows_process',
        _raises(AssertionError('elevated watcher process is unsafe')),
    )

    schedule = cast('Callable[[object, int, None], None]', module.raw.__dict__['_schedule_bloxstrap_watcher_handoff'])
    schedule(object(), 200, None)
    assert events == [('desktop', str(bloxstrap), ['-watcher', 'encoded-data'])]


def test_bloxstrap_watcher_uses_normal_process_launch_without_elevation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    bloxstrap = _touch(tmp_path / 'Bloxstrap' / 'Bloxstrap.exe', 3000)
    module_stub = types.ModuleType('fleasion.utils.windows.bloxstrap_watcher')
    launched: list[list[str]] = []

    def schedule_handoff(_plan: object, _pid: int, **kwargs: object) -> None:
        spawn = cast('Callable[[Path, list[str]], None]', kwargs['spawn'])
        spawn(bloxstrap, ['-watcher', 'encoded-data'])

    def spawn(args: list[str], **_kwargs: object) -> SimpleNamespace:
        launched.append(args)
        return SimpleNamespace(pid=999)

    module_stub.__dict__['schedule_handoff'] = schedule_handoff
    monkeypatch.setitem(sys.modules, 'fleasion.utils.windows.bloxstrap_watcher', module_stub)
    monkeypatch.setattr(module.raw, 'schedule_handoff', schedule_handoff, raising=False)
    monkeypatch.setattr(module.raw, '_is_process_elevated', _returns(False))
    monkeypatch.setattr(module.raw, '_spawn_windows_process', spawn)
    schedule = cast('Callable[[object, int, None], None]', module.raw.__dict__['_schedule_bloxstrap_watcher_handoff'])
    schedule(object(), 200, None)
    assert launched == [[str(bloxstrap), '-watcher', 'encoded-data']]


def test_bloxstrap_handoff_errors_cannot_fail_a_successful_roblox_relaunch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_platform_windows(monkeypatch)
    exe = _touch(tmp_path / 'Roblox' / 'RobloxPlayerBeta.exe', 3000)
    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(module.raw, '_force_close_process_immediately', _returns(True))
    monkeypatch.setattr(subprocess, 'Popen', _returns(SimpleNamespace(pid=200)))
    monkeypatch.setattr(module.log_buffer, 'log', _LogRecorder(logs))
    monkeypatch.setattr(module.raw, '_capture_bloxstrap_watcher_handoff', _returns(object()))
    monkeypatch.setattr(
        module.raw, '_schedule_bloxstrap_watcher_handoff',
        _raises(RuntimeError('could not start watcher worker')),
    )
    assert module.relaunch_roblox_exe_with_proxy_env(
        'http://127.0.0.1:58443',
        label='Roblox',
        query_processes=_returns([_process_info(100, exe)]),
        extract_launch_arg=_returns(''),
        wait_pid_exe_name='RobloxPlayerBeta.exe',
        fallback_exe_path=_returns(exe),
    )
    assert any('Bloxstrap watcher handoff scheduling skipped' in message for _, message in logs)
