"""Windows-specific utilities."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import locale
import math
import operator
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
import winreg  # pyright: ignore[reportMissingModuleSource]
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, TypedDict, cast
from urllib.parse import parse_qs, unquote, urlparse

from defusedxml import ElementTree as DefusedElementTree
from defusedxml.common import DefusedXmlException

from fleasion.utils.cache_deletion import CacheDeletion
from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import (
    APP_CACHE_DIR,
    FFLAG_CATALOG_CACHE_FILENAME,
    LOCAL_APPDATA,
    ROBLOX_PROCESS,
    ROBLOX_STUDIO_PROCESS,
    STORAGE_DB,
    STORAGE_DB_GDK,
)
from fleasion.utils.roblox.install_dirs import load_saved_roblox_dirs
lazy from fleasion.proxy.addons.texture_stripper import reset_live_routes
lazy from fleasion.proxy.system.windows_tcp import check_hidden_player

from . import player_elevation
from .env_proxy_players import EnvProxyPlayers, PlayerProcesses, monitor_player_pid
lazy from .bloxstrap_watcher import BloxstrapProcess, capture_handoff, schedule_handoff

if TYPE_CHECKING:
    from .bloxstrap_watcher import WatcherHandoff

_CACHE_CLEANUP_SETTLE_SECONDS = 0.5
_CACHE_CLEANUP_CHECK_INTERVAL_SECONDS = 0.1
_cache_cleanup_lock = threading.Lock()

_env_proxy_gdk_activation_in_progress = False
_gdk_env_proxy_armed_package: tuple[str, str] | None = None

_COINIT_APARTMENTTHREADED = 0x2
_COINIT_CHANGED_MODE = -2147417850  # RPC_E_CHANGED_MODE
_CLSCTX_ALL = 0x17
_AO_NONE = 0
_THREAD_SUSPEND_RESUME = 0x0002
_GDK_DEBUGGER_SWITCH = '--fleasion-gdk-debugger'
_PROCESS_COMMAND_LINE_INFORMATION = 60
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_STATUS_BUFFER_TOO_SMALL = 0xC0000023
_MAX_PROCESS_COMMAND_LINE_BYTES = 1024 * 1024

# A FILETIME counts 100 ns ticks from 1601
_FILETIME_TICKS_PER_SECOND = 10_000_000
_FILETIME_UNIX_EPOCH_SECONDS = 11_644_473_600


class _CFunction(Protocol):
    argtypes: object
    restype: object

    def __call__(self, *args: object) -> int: ...


class _DynamicLibrary(Protocol):
    def __getattr__(self, name: str) -> _CFunction: ...


class _DynamicLoader(Protocol):
    def __getattr__(self, name: str) -> _DynamicLibrary: ...


class _CFunctionType(Protocol):
    def __call__(self, target: object) -> _CFunction: ...


class _CFunctionTypeFactory(Protocol):
    def __call__(self, restype: object, *argtypes: object) -> _CFunctionType: ...


class _PyWinTypes(Protocol):
    error: type[Exception]


class _Win32Con(Protocol):
    GENERIC_READ: int
    GENERIC_WRITE: int
    FILE_SHARE_DELETE: int
    OPEN_EXISTING: int


class _Win32File(Protocol):
    CreateFile: Callable[..., object]
    CloseHandle: Callable[[object], None]


pywintypes: _PyWinTypes | None = None
win32con: _Win32Con | None = None
win32file: _Win32File | None = None
if sys.platform == 'win32':
    try:
        import pywintypes as _pywintypes_module  # pyright: ignore[reportMissingImports]
        import win32con as _win32con_module  # pyright: ignore[reportMissingImports]
        import win32file as _win32file_module  # pyright: ignore[reportMissingImports]
    except ImportError:
        pass
    else:
        pywintypes = cast('_PyWinTypes', _pywintypes_module)
        win32con = cast('_Win32Con', _win32con_module)
        win32file = cast('_Win32File', _win32file_module)


class _ProcessInfo(TypedDict, total=False):
    ProcessId: int | str | None
    ExecutablePath: str | Path | None
    CommandLine: str | None


type _ProcessQuery = Callable[[], list[_ProcessInfo]]
type _LaunchArgExtractor = Callable[[str], str]
type _FallbackExePath = Callable[[], Path | None]

_CTYPES_WINDLL = 'windll'
_CTYPES_WINFUNCTYPE = 'WINFUNCTYPE'


def _missing_ctypes_attribute(name: str) -> AttributeError:
    message = f"module 'ctypes' has no attribute {name!r}"
    return AttributeError(message)


def _windll() -> _DynamicLoader:
    loader = ctypes.__dict__.get(_CTYPES_WINDLL)
    if loader is None:
        raise _missing_ctypes_attribute(_CTYPES_WINDLL)
    return cast('_DynamicLoader', loader)


def _winfunctype(restype: object, *argtypes: object) -> _CFunctionType:
    factory = ctypes.__dict__.get(_CTYPES_WINFUNCTYPE)
    if factory is None:
        raise _missing_ctypes_attribute(_CTYPES_WINFUNCTYPE)
    return cast('_CFunctionTypeFactory', factory)(restype, *argtypes)


def _create_no_window() -> int:
    return cast('int', subprocess.__dict__.get('CREATE_NO_WINDOW', 0))


def _startfile(target: str | Path) -> None:
    startfile = cast('Callable[[str | Path], None]', os.__dict__['startfile'])
    startfile(target)


class _GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', ctypes.wintypes.DWORD),
        ('Data2', ctypes.wintypes.WORD),
        ('Data3', ctypes.wintypes.WORD),
        ('Data4', ctypes.wintypes.BYTE * 8),
    ]


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ('Length', ctypes.wintypes.USHORT),
        ('MaximumLength', ctypes.wintypes.USHORT),
        ('Buffer', ctypes.c_void_p),
    ]


_UNICODE_STRING = _UnicodeString


def _guid(value: str) -> _GUID:
    parsed = uuid.UUID(value)
    data1, data2, data3 = (
        int.from_bytes(parsed.bytes_le[0:4], 'little'),
        int.from_bytes(parsed.bytes_le[4:6], 'little'),
        int.from_bytes(parsed.bytes_le[6:8], 'little'),
    )
    return _GUID(data1, data2, data3, (ctypes.wintypes.BYTE * 8).from_buffer_copy(parsed.bytes[8:]))


_CLSID_PACKAGE_DEBUG_SETTINGS = _guid('B1AEC16F-2383-4852-B0E9-8F0B1DC66B4D')
_IID_PACKAGE_DEBUG_SETTINGS = _guid('F27C3930-8029-4AD1-94E3-3DBA417810C1')
_CLSID_APPLICATION_ACTIVATION_MANAGER = _guid('45BA127D-10A8-46EA-8AB7-56EA9078943C')
_IID_APPLICATION_ACTIVATION_MANAGER = _guid('2E941141-7F97-4756-BA1D-9DECDE894A3D')


def _windows_oem_encoding() -> str:
    """Return the code page used by localized Windows console programs."""
    try:
        code_page = int(_windll().kernel32.GetOEMCP())
        if code_page > 0:
            return f'cp{code_page}'
    except AttributeError, OSError, TypeError, ValueError:
        pass
    return locale.getpreferredencoding(do_setlocale=False) or 'utf-8'


def _run_text_subprocess(
    args: list[str], *, encoding: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a trusted Windows command without a shell and decode text output."""
    return subprocess.run(
        args,
        shell=False,
        capture_output=True,
        text=True,
        encoding=encoding,
        errors='replace',
        creationflags=_create_no_window(),
        timeout=timeout,
        check=False,
    )


def _spawn_windows_process(
    args: list[str], *, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.Popen[bytes]:
    """Spawn a trusted Windows executable detached from Fleasion's stdio."""
    return subprocess.Popen(
        args,
        shell=False,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_create_no_window(),
    )


def run_cmd(args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Run a Windows command and return (return_code, combined output)."""
    result = _run_text_subprocess(args, encoding=_windows_oem_encoding(), timeout=timeout)
    output = '\n'.join(
        part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
    )
    return result.returncode, output


def run_gdk_debugger_command_line(arguments: list[str] | None = None) -> int:
    """Resume the suspended package thread used by GDK activation.

    ``IPackageDebugSettings.EnableDebugging`` starts the activated package
    suspended and invokes the configured debugger with ``-p <pid> -tid
    <thread-id>``.  This intentionally tiny debugger command is also exposed
    through the main executable so the standalone build does not need another
    shipped binary.
    """
    args = list(arguments if arguments is not None else sys.argv[1:])
    try:
        thread_id_index = next(
            index for index, value in enumerate(args) if value.casefold() in {'-tid', '--tid'}
        )
        thread_id = int(args[thread_id_index + 1])
    except StopIteration, IndexError, TypeError, ValueError:
        return 2
    if thread_id <= 0:
        return 2

    kernel32 = _windll().kernel32
    kernel32.OpenThread.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    ]
    kernel32.OpenThread.restype = ctypes.wintypes.HANDLE
    kernel32.ResumeThread.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.ResumeThread.restype = ctypes.wintypes.DWORD
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    thread_handle = kernel32.OpenThread(_THREAD_SUSPEND_RESUME, _INHERIT_HANDLE, thread_id)
    if not thread_handle:
        return 1
    try:
        previous_count = kernel32.ResumeThread(thread_handle)
        if previous_count == 0xFFFFFFFF:
            return 1
        # A debugger can be attached while another diagnostic tool has also
        # suspended the thread.  Fully resume it without looping forever.
        for _ in range(min(int(previous_count), 8)):
            if kernel32.ResumeThread(thread_handle) == 0xFFFFFFFF:
                return 1
        return 0
    finally:
        kernel32.CloseHandle(thread_handle)


def _gdk_debugger_command_line() -> str:
    """Return the command line Windows will use for the package dummy debugger."""
    if getattr(sys, 'frozen', False):
        command = [sys.executable, _GDK_DEBUGGER_SWITCH]
    else:
        command = [sys.executable, '-m', 'fleasion', _GDK_DEBUGGER_SWITCH]
    return subprocess.list2cmdline(command)


def _hresult_failed(value: int) -> bool:
    return int(value) < 0


def _format_hresult(value: int) -> str:
    return f'0x{int(value) & 0xFFFFFFFF:08X}'


def _com_method(
    interface: ctypes.c_void_p, index: int, restype: object, *argtypes: object
) -> _CFunction:
    vtable = ctypes.cast(
        interface,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
    ).contents
    function_type = _winfunctype(restype, ctypes.c_void_p, *argtypes)
    return function_type(vtable[index])


def _create_com_instance(clsid: _GUID, iid: _GUID) -> ctypes.c_void_p | None:
    ole32 = _windll().ole32
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    interface = ctypes.c_void_p()
    result = ole32.CoCreateInstance(
        ctypes.byref(clsid),
        None,
        _CLSCTX_ALL,
        ctypes.byref(iid),
        ctypes.byref(interface),
    )
    if _hresult_failed(result):
        return None
    return interface


def _release_com_instance(interface: ctypes.c_void_p | None) -> None:
    if interface:
        _com_method(interface, 2, ctypes.c_ulong)(interface)


def _package_environment_block(
    environment: dict[str, str],
) -> ctypes.Array[ctypes.c_wchar]:
    """Build the double-NUL-terminated UTF-16 block required by PZZWSTR."""
    entries = [
        f'{key}={value}'
        for key, value in sorted(environment.items())
        if '\x00' not in key and '\x00' not in value
    ]
    return ctypes.create_unicode_buffer('\x00'.join(entries) + '\x00')


# CreateToolhelp32Snapshot goes directly to the kernel and does not touch WMI.

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_INHERIT_HANDLE = False
_INVALID_HANDLE_VALUE = ctypes.wintypes.HANDLE(-1).value


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ('dwSize', ctypes.wintypes.DWORD),
        ('cntUsage', ctypes.wintypes.DWORD),
        ('th32ProcessID', ctypes.wintypes.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),  # ULONG_PTR — 8 bytes on x64
        ('th32ModuleID', ctypes.wintypes.DWORD),
        ('cntThreads', ctypes.wintypes.DWORD),
        ('th32ParentProcessID', ctypes.wintypes.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', ctypes.wintypes.DWORD),
        ('szExeFile', ctypes.c_char * 260),
    ]


def _iter_processes() -> Iterator[tuple[int, str]]:
    """Yield (pid, exe_name_lower) for every running process.

    Uses CreateToolhelp32Snapshot — no subprocess, no WMI.
    """
    k32 = _windll().kernel32
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == _INVALID_HANDLE_VALUE:
        return
    try:
        entry = _PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32)
        if k32.Process32First(snap, ctypes.byref(entry)):
            while True:
                yield (
                    entry.th32ProcessID,
                    entry.szExeFile.decode('utf-8', errors='replace').lower(),
                )
                if not k32.Process32Next(snap, ctypes.byref(entry)):
                    break
    finally:
        k32.CloseHandle(snap)


def _parent_pid_of_process(pid: int) -> int | None:
    """Read the creator PID from Windows's native process snapshot."""
    kernel32 = _windll().kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == _INVALID_HANDLE_VALUE:
        return None
    try:
        entry = _PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32)
        if kernel32.Process32First(snapshot, ctypes.byref(entry)):
            while True:
                if int(entry.th32ProcessID) == pid:
                    return int(entry.th32ParentProcessID) or None
                if not kernel32.Process32Next(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return None


def _find_pid(exe_name: str) -> int | None:
    """Return the PID of the first process matching exe_name (case-insensitive)."""
    pids = _find_pids(exe_name)
    return pids[0] if pids else None


def _find_pids(exe_name: str) -> list[int]:
    """Return all PIDs whose executable name matches *exe_name*."""
    target = exe_name.casefold()
    return [pid for pid, name in _iter_processes() if name == target]


def _describe_pids(pids: list[int]) -> str:
    """Return concise PID/path details for process diagnostics."""
    if not pids:
        return 'none'
    descriptions: list[str] = []
    for pid in pids:
        path = _query_exe_path(pid)
        descriptions.append(f'{pid} ({path or "path unavailable"})')
    return ', '.join(descriptions)


def _summarize_command_output(output: str, limit: int = 500) -> str:
    """Make command output suitable for a single persistent log line."""
    summary = ' '.join(output.split())
    if not summary:
        return '<no output>'
    if len(summary) > limit:
        return f'{summary[: limit - 3]}...'
    return summary


def _terminate_process_direct(pid: int) -> tuple[bool, str]:
    """Force-terminate *pid* using only the PROCESS_TERMINATE access right."""
    kernel32 = _windll().kernel32
    kernel32.OpenProcess.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.UINT]
    kernel32.TerminateProcess.restype = ctypes.wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, _INHERIT_HANDLE, pid)
    if not handle:
        error = int(kernel32.GetLastError())
        return False, f'OpenProcess(PROCESS_TERMINATE) failed with WinError {error}'
    try:
        if not kernel32.TerminateProcess(handle, 1):
            error = int(kernel32.GetLastError())
            return False, f'TerminateProcess failed with WinError {error}'
        return True, 'TerminateProcess issued successfully'
    finally:
        kernel32.CloseHandle(handle)


def _query_exe_path(pid: int) -> Path | None:
    """Return the full executable path for a given PID via QueryFullProcessImageNameW."""
    k32 = _windll().kernel32
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, _INHERIT_HANDLE, pid)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.wintypes.DWORD(32768)
        if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value)
        return None
    finally:
        k32.CloseHandle(handle)


def player_age_seconds(pid: int) -> float:
    """Return how long ago a Player started, or infinity when that cannot be read."""
    kernel32 = _windll().kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, _INHERIT_HANDLE, pid)
    if not handle:
        return math.inf
    try:
        created, exited, kernel, user = (ctypes.wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return math.inf
    finally:
        kernel32.CloseHandle(handle)
    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
    return time.time() - (ticks / _FILETIME_TICKS_PER_SECOND - _FILETIME_UNIX_EPOCH_SECONDS)


def _query_process_command_line_from_handle(handle: object) -> str:
    query = _windll().ntdll.NtQueryInformationProcess
    query.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.wintypes.ULONG,
        ctypes.POINTER(ctypes.wintypes.ULONG),
    ]
    query.restype = ctypes.c_long

    needed = ctypes.wintypes.ULONG(0)
    status = query(
        handle,
        _PROCESS_COMMAND_LINE_INFORMATION,
        None,
        0,
        ctypes.byref(needed),
    )
    status_code = int(status) & 0xFFFFFFFF
    minimum_size = ctypes.sizeof(_UNICODE_STRING)
    if (
        status_code not in {_STATUS_INFO_LENGTH_MISMATCH, _STATUS_BUFFER_TOO_SMALL}
        or needed.value < minimum_size
        or needed.value > _MAX_PROCESS_COMMAND_LINE_BYTES
    ):
        return ''

    buffer = ctypes.create_string_buffer(needed.value)
    status = query(
        handle,
        _PROCESS_COMMAND_LINE_INFORMATION,
        buffer,
        len(buffer),
        ctypes.byref(needed),
    )
    if int(status) < 0:
        return ''
    command_line = _UNICODE_STRING.from_buffer(buffer)
    if not command_line.Buffer or command_line.Length == 0:
        return ''
    return ctypes.string_at(command_line.Buffer, command_line.Length).decode('utf-16-le')


def _query_process_command_line(pid: int) -> str:
    """Return a process command line through the native Unicode NT API."""
    k32 = _windll().kernel32
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, _INHERIT_HANDLE, pid)
    if not handle:
        return ''
    try:
        return _query_process_command_line_from_handle(handle)
    except AttributeError, OSError, TypeError, UnicodeError, ValueError:
        return ''
    finally:
        k32.CloseHandle(handle)


_WNDENUMPROC = _winfunctype(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)


_WM_CLOSE = 0x0010


def _request_process_window_close(pid: int) -> bool:
    """Ask every top-level window owned by *pid* to close normally."""
    user32 = _windll().user32
    user32.EnumWindows.argtypes = [_WNDENUMPROC, ctypes.wintypes.LPARAM]
    user32.EnumWindows.restype = ctypes.wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.POINTER(ctypes.wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
    user32.PostMessageW.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.UINT,
        ctypes.wintypes.WPARAM,
        ctypes.wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = ctypes.wintypes.BOOL
    requested = False

    def _cb(hwnd: int, _lparam: int) -> bool:
        nonlocal requested
        window_pid = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        if window_pid.value == pid and user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
            requested = True
        return True

    user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return requested


def _pid_is_running(pid: int, exe_name: str) -> bool:
    target = exe_name.casefold()
    if not any(process_pid == pid and name == target for process_pid, name in _iter_processes()):
        return False

    # Toolhelp snapshots can still expose a process object after its threads
    # have terminated; confirm liveness through the process object's signaled
    # state so an already-dead Player is not mistaken for a running one
    try:
        kernel32 = _windll().kernel32
    except AttributeError:
        return True
    kernel32.OpenProcess.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = ctypes.wintypes.DWORD
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    handle = kernel32.OpenProcess(_SYNCHRONIZE, _INHERIT_HANDLE, pid)
    if not handle:
        # Preserve the Toolhelp result when process security prevents the
        # synchronization handle from being opened
        return True
    try:
        wait_result = int(kernel32.WaitForSingleObject(handle, 0))
        return wait_result != _WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def _find_running_pids(exe_name: str) -> list[int]:
    """Return matching PIDs whose process objects are not yet signaled."""
    return [pid for pid in _find_pids(exe_name) if _pid_is_running(pid, exe_name)]


def is_env_proxy_relaunched_player_running() -> bool:
    """Return whether the current Player is the process Fleasion relaunched."""
    owned = env_proxy_players.running_owned()
    return owned is not None and _find_pid(ROBLOX_PROCESS) == owned[0]


def _wait_for_pid_exit(
    pid: int,
    exe_name: str,
    timeout: float,
    cancel_event: threading.Event | None = None,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while _pid_is_running(pid, exe_name):
        if cancel_event is not None and cancel_event.is_set():
            return False
        if time.monotonic() >= deadline:
            return False
        # Poll tightly after taskkill; this is only process-exit detection, not
        # a grace period for Roblox to finish writing session state.
        time.sleep(0.01)
    return True


def _force_close_process_immediately(
    pid: int,
    exe_name: str,
    *,
    label: str,
    timeout: float = 8.0,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Kill the exact Player immediately, then wait only for process exit."""
    if cancel_event is not None and cancel_event.is_set():
        return False

    log_buffer.log('Launcher', f'{label} forcing exact Player exit immediately')
    try:
        returncode, output = run_cmd(['taskkill', '/F', '/PID', str(pid)])
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /F /PID {pid} returned {returncode}: '
            f'{_summarize_command_output(output)}',
        )
        if returncode == 0:
            return _wait_for_pid_exit(pid, exe_name, timeout, cancel_event)
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /PID {pid} failed with exit code {returncode}',
        )
    except subprocess.TimeoutExpired:
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /F /PID {pid} timed out after 10 seconds',
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /F /PID {pid} failed: {type(exc).__name__}',
        )

    if cancel_event is not None and cancel_event.is_set():
        return False

    try:
        direct_ok, direct_detail = _terminate_process_direct(pid)
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        log_buffer.log(
            'Launcher',
            f'{label} direct PROCESS_TERMINATE fallback failed: {type(exc).__name__}',
        )
        return False

    log_buffer.log(
        'Launcher',
        f'{label} direct PROCESS_TERMINATE fallback for PID {pid}: {direct_detail}',
    )
    if not direct_ok:
        return False
    return _wait_for_pid_exit(pid, exe_name, timeout, cancel_event)


def wait_for_roblox_window(
    timeout: float = 60.0,
    *,
    pid: int | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Wait until RobloxPlayerBeta has a visible top-level window."""
    user32 = _windll().user32
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            return False
        target_pid = pid if pid is not None else _find_pid(ROBLOX_PROCESS)
        if target_pid is not None:
            found: list[int] = []

            def _cb(
                hwnd: int,
                _lparam: int,
                *,
                target_pid: int = target_pid,
                found: list[int] = found,
            ) -> bool:
                if user32.IsWindowVisible(hwnd):
                    lp = ctypes.wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(lp))
                    if lp.value == target_pid:
                        found.append(hwnd)
                        return False
                return True

            user32.EnumWindows(_WNDENUMPROC(_cb), 0)
            if found:
                return True
        if cancel_event is None:
            time.sleep(0.25)
        elif cancel_event.wait(0.25):
            return False
    return False


def is_roblox_running() -> bool:
    """Check if Roblox is currently running."""
    return bool(_find_running_pids(ROBLOX_PROCESS))


def is_roblox_gdk_exe_path(exe_path: Path | str | None) -> bool:
    """Return whether *exe_path* is the Xbox/Store GDK Roblox client.

    The GDK client is an AppX/Xbox-launched game.  Its package launcher does
    not propagate a caller's scoped environment to the Player child, so Env
    Proxy uses package-aware activation for it instead of a direct child launch.
    """
    if not exe_path:
        return False
    normalized = str(exe_path).replace('/', '\\').casefold()
    return ('\\windowsapps\\' in normalized and 'robloxgdk' in normalized) or normalized.endswith(
        '\\xboxgames\\roblox\\content\\robloxplayerbeta.exe'
    )


def is_gdk_env_proxy_activation_in_progress() -> bool:
    """Return whether Fleasion is currently activating a GDK client with Env Proxy."""
    return _env_proxy_gdk_activation_in_progress


def _get_roblox_gdk_package_identity(exe_path: Path) -> tuple[str, str] | None:
    """Return ``(package_full_name, AUMID)`` for a packaged Roblox executable."""
    package_root = exe_path.parent
    package_full_name = package_root.name
    if not package_full_name or '__' not in package_full_name:
        return None

    package_name = package_full_name.split('_', 1)[0]
    publisher_id = package_full_name.split('__', 1)[1]
    try:
        manifest = DefusedElementTree.parse(package_root / 'AppxManifest.xml').getroot()
    except DefusedElementTree.ParseError, DefusedXmlException, OSError:
        return None
    if manifest is None:
        return None

    application_id = 'Game'
    for application in manifest.iter():
        if application.tag.rsplit('}', 1)[-1] != 'Application':
            continue
        candidate = application.attrib.get('Id')
        executable = application.attrib.get('Executable', '')
        if candidate and (candidate == 'Game' or executable.casefold() == 'gamelaunchhelper.exe'):
            application_id = candidate
            break
    return package_full_name, f'{package_name}_{publisher_id}!{application_id}'


def _find_installed_roblox_gdk_package_identity(
    *, report_diagnostics: bool = False
) -> tuple[str, str] | None:
    """Find the installed Store package before its Player process exists."""
    try:
        powershell = (
            Path(os.environ.get('SYSTEMROOT', r'C:\Windows'))
            / 'System32'
            / 'WindowsPowerShell'
            / 'v1.0'
            / 'powershell.exe'
        )
        result = _run_text_subprocess(
            [
                str(powershell),
                '-NoProfile',
                '-NonInteractive',
                '-ExecutionPolicy',
                'Bypass',
                '-Command',
                (
                    "(Get-AppxPackage -Name 'ROBLOXCorporation.RobloxGDK' | "
                    'Sort-Object Version -Descending | Select-Object -First 1 -ExpandProperty InstallLocation)'
                ),
            ],
            encoding='utf-8',
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if report_diagnostics:
            log_buffer.log(
                'Launcher',
                f'Xbox/GDK Roblox installation lookup failed: {type(exc).__name__}: {exc}',
            )
        return None
    install_location = next(
        (line.strip() for line in result.stdout.splitlines() if line.strip()),
        '',
    )
    if result.returncode != 0:
        if report_diagnostics:
            log_buffer.log(
                'Launcher',
                f'Xbox/GDK Roblox installation lookup failed with exit code {result.returncode}',
            )
        return None
    if not install_location:
        if report_diagnostics:
            log_buffer.log('Launcher', 'No GDK Roblox installation found')
        return None
    identity = _get_roblox_gdk_package_identity(Path(install_location) / ROBLOX_PROCESS)
    if identity is None and report_diagnostics:
        log_buffer.log(
            'Launcher',
            'Xbox/GDK Roblox installation found, but its package manifest could not be read',
        )
    return identity


def _enable_gdk_debugging_interface(
    debug_settings: ctypes.c_void_p,
    package_full_name: str,
    environment_block: ctypes.Array[ctypes.c_wchar],
    debugger_command_line: str,
    label: str,
) -> bool:
    enable_debugging = _com_method(
        debug_settings,
        3,
        ctypes.c_long,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
    )
    result = enable_debugging(
        debug_settings,
        package_full_name,
        debugger_command_line,
        ctypes.cast(environment_block, ctypes.c_void_p),
    )
    if _hresult_failed(result):
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation could not enable package debugging: {_format_hresult(result)}',
        )
        return False
    return True


def _disable_gdk_debugging_interface(
    debug_settings: ctypes.c_void_p, package_full_name: str, label: str
) -> bool:
    disable_debugging = _com_method(
        debug_settings,
        4,
        ctypes.c_long,
        ctypes.c_wchar_p,
    )
    result = disable_debugging(debug_settings, package_full_name)
    if _hresult_failed(result):
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK package debugging cleanup failed: {_format_hresult(result)}',
        )
        return False
    return True


def _enable_gdk_package_debugging(
    package_full_name: str,
    environment_block: ctypes.Array[ctypes.c_wchar],
    debugger_command_line: str,
    label: str,
) -> bool:
    """Arm package-aware activation and immediately release temporary COM state."""
    ole32 = _windll().ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    init_result = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    if _hresult_failed(init_result) and int(init_result) != _COINIT_CHANGED_MODE:
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation could not initialize COM: {_format_hresult(init_result)}',
        )
        return False
    com_initialized = not _hresult_failed(init_result)
    debug_settings = None
    try:
        debug_settings = _create_com_instance(
            _CLSID_PACKAGE_DEBUG_SETTINGS,
            _IID_PACKAGE_DEBUG_SETTINGS,
        )
        if debug_settings is None:
            log_buffer.log(
                'Launcher',
                f'{label} Env Proxy GDK activation could not create PackageDebugSettings',
            )
            return False
        success = _enable_gdk_debugging_interface(
            debug_settings,
            package_full_name,
            environment_block,
            debugger_command_line,
            label,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation failed while enabling package debugging: '
            f'{type(exc).__name__}: {exc}',
        )
        return False
    finally:
        _release_com_instance(debug_settings)
        if com_initialized:
            ole32.CoUninitialize()
    return success


def _disable_gdk_package_debugging(package_full_name: str, label: str) -> bool:
    """Remove package debugging after Env Proxy is no longer active."""
    ole32 = _windll().ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    init_result = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    if _hresult_failed(init_result) and int(init_result) != _COINIT_CHANGED_MODE:
        return False
    com_initialized = not _hresult_failed(init_result)
    debug_settings = None
    try:
        debug_settings = _create_com_instance(
            _CLSID_PACKAGE_DEBUG_SETTINGS,
            _IID_PACKAGE_DEBUG_SETTINGS,
        )
        if debug_settings is None:
            return False
        success = _disable_gdk_debugging_interface(debug_settings, package_full_name, label)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK package debugging cleanup failed: {type(exc).__name__}: {exc}',
        )
        return False
    finally:
        _release_com_instance(debug_settings)
        if com_initialized:
            ole32.CoUninitialize()
    return success


def is_roblox_gdk_env_proxy_armed() -> bool:
    """Return whether future Store Roblox activations inherit Env Proxy."""
    return _gdk_env_proxy_armed_package is not None


def arm_roblox_gdk_env_proxy(proxy_url: str) -> bool:
    """Arm package-aware Env Proxy before the user activates Store Roblox."""

    identity = _find_installed_roblox_gdk_package_identity(report_diagnostics=True)
    if identity is None:
        return False
    if _gdk_env_proxy_armed_package == identity:
        return True
    if _gdk_env_proxy_armed_package is not None:
        disarm_roblox_gdk_env_proxy()

    if not _enable_gdk_package_debugging(
        identity[0],
        _package_environment_block(_proxy_environment(proxy_url)),
        _gdk_debugger_command_line(),
        'Roblox',
    ):
        return False
    globals()['_gdk_env_proxy_armed_package'] = identity
    log_buffer.log(
        'Launcher',
        f'Xbox/GDK Env Proxy package activation armed before launch: {identity[1]}',
    )
    return True


def disarm_roblox_gdk_env_proxy() -> None:
    """Restore normal Store package activation after Env Proxy shuts down."""

    identity = _gdk_env_proxy_armed_package
    globals()['_gdk_env_proxy_armed_package'] = None
    if identity is not None:
        _disable_gdk_package_debugging(identity[0], 'Roblox')


def _proxy_environment(proxy_url: str) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            'ALL_PROXY': proxy_url,
            'HTTPS_PROXY': proxy_url,
            'HTTP_PROXY': proxy_url,
            'all_proxy': proxy_url,
            'https_proxy': proxy_url,
            'http_proxy': proxy_url,
            'NO_PROXY': 'localhost,127.0.0.1,::1',
            'no_proxy': 'localhost,127.0.0.1,::1',
            'FLEASION_PROXY_RELAUNCHED': '1',
        }
    )
    return environment


def _call_with_logged_exception[T](
    operation: Callable[[], T],
    *,
    category: str,
    exception_message: Callable[[Exception], str],
) -> tuple[bool, T | None]:
    try:
        return True, operation()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
        log_buffer.log(category, exception_message(exc))
        return False, None


def _run_launch_preparation(
    prepare_launch: Callable[[Path], bool],
    path: Path,
    *,
    failure_message: str,
    exception_prefix: str,
) -> bool:
    succeeded, prepared = _call_with_logged_exception(
        lambda: prepare_launch(path),
        category='Launcher',
        exception_message=lambda exc: f'{exception_prefix}: {type(exc).__name__}: {exc}',
    )
    if not succeeded:
        return False
    if not prepared:
        log_buffer.log('Launcher', failure_message)
        return False
    return True


def _prepare_gdk_launch_paths(
    prepare_launch: Callable[[Path], bool] | None,
    exe_path: Path,
    package_full_name: str,
    label: str,
) -> bool:
    if prepare_launch is None:
        return True
    if not _run_launch_preparation(
        prepare_launch,
        exe_path,
        failure_message=f'{label} Env Proxy GDK activation skipped: launch CA preparation failed',
        exception_prefix=f'{label} Env Proxy GDK launch CA preparation failed',
    ):
        return False

    seen = {str(exe_path).casefold()}
    package_exe = (
        Path(os.environ.get('PROGRAMFILES', r'C:\Program Files'))
        / 'WindowsApps'
        / package_full_name
        / ROBLOX_PROCESS
    )
    xbox_exe = Path(r'C:\XboxGames\Roblox\Content') / ROBLOX_PROCESS
    for candidate in (package_exe, xbox_exe):
        candidate_key = str(candidate).casefold()
        if not candidate.is_file() or candidate_key in seen:
            continue
        seen.add(candidate_key)
        if not _run_launch_preparation(
            prepare_launch,
            candidate,
            failure_message=f'{label} Env Proxy GDK launch CA preparation failed: {candidate}',
            exception_prefix=f'{label} Env Proxy GDK launch CA preparation failed',
        ):
            return False
    return True


def _activate_gdk_application(
    activation_manager: ctypes.c_void_p,
    app_user_model_id: str,
    launch_arg: str,
    *,
    label: str,
    original_pid: int,
    query_processes: _ProcessQuery,
    cancel_event: threading.Event | None,
) -> tuple[int, str] | None:
    activate_application = _com_method(
        activation_manager,
        3,
        ctypes.c_long,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.wintypes.DWORD),
    )
    activated_pid = ctypes.wintypes.DWORD(0)
    result = activate_application(
        activation_manager,
        app_user_model_id,
        launch_arg or None,
        _AO_NONE,
        ctypes.byref(activated_pid),
    )
    if _hresult_failed(result):
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK package activation failed: {_format_hresult(result)}',
        )
        return None

    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            return None
        for process in query_processes():
            try:
                candidate_pid = int(process.get('ProcessId') or 0)
            except TypeError, ValueError:
                continue
            candidate_path = Path(str(process.get('ExecutablePath') or ''))
            if (
                candidate_pid > 0
                and candidate_pid != original_pid
                and is_roblox_gdk_exe_path(candidate_path)
                and candidate_path.name.casefold() == ROBLOX_PROCESS.casefold()
            ):
                return candidate_pid, str(candidate_path)
        time.sleep(0.2)

    log_buffer.log(
        'Launcher',
        f'{label} Env Proxy GDK activation returned PID {activated_pid.value} but no Player process appeared',
    )
    return None


def _activate_gdk_after_debugging(
    package_full_name: str,
    app_user_model_id: str,
    *,
    label: str,
    pid: int,
    exe_path: Path,
    launch_arg: str,
    query_processes: _ProcessQuery,
    prepare_launch: Callable[[Path], bool] | None,
    cancel_event: threading.Event | None,
) -> tuple[int, str] | None:
    if not _pid_is_running(pid, ROBLOX_PROCESS):
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation continuing after the initial Player exited',
        )

    log_buffer.log(
        'Launcher',
        f'Relaunching {label} through Fleasion env proxy (Xbox/GDK package activation): {app_user_model_id}',
    )
    if not _force_close_process_immediately(
        pid,
        ROBLOX_PROCESS,
        label=label,
        timeout=8.0,
        cancel_event=cancel_event,
    ):
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation aborted: the original Player did not exit',
        )
        return None

    if not _prepare_gdk_launch_paths(prepare_launch, exe_path, package_full_name, label):
        return None

    activation_manager = _create_com_instance(
        _CLSID_APPLICATION_ACTIVATION_MANAGER,
        _IID_APPLICATION_ACTIVATION_MANAGER,
    )
    if activation_manager is None:
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation could not create ApplicationActivationManager',
        )
        return None
    try:
        return _activate_gdk_application(
            activation_manager,
            app_user_model_id,
            launch_arg,
            label=label,
            original_pid=pid,
            query_processes=query_processes,
            cancel_event=cancel_event,
        )
    finally:
        _release_com_instance(activation_manager)


def _perform_gdk_activation(
    identity: tuple[str, str],
    environment_block: ctypes.Array[ctypes.c_wchar],
    debugger_command_line: str,
    *,
    label: str,
    pid: int,
    exe_path: Path,
    launch_arg: str,
    query_processes: _ProcessQuery,
    prepare_launch: Callable[[Path], bool] | None,
    cancel_event: threading.Event | None,
) -> tuple[int, str] | None:
    package_full_name, app_user_model_id = identity
    debugging_enabled = False
    if _gdk_env_proxy_armed_package != identity:
        if not _enable_gdk_package_debugging(
            package_full_name,
            environment_block,
            debugger_command_line,
            label,
        ):
            return None
        debugging_enabled = True

    try:
        return _activate_gdk_after_debugging(
            package_full_name,
            app_user_model_id,
            label=label,
            pid=pid,
            exe_path=exe_path,
            launch_arg=launch_arg,
            query_processes=query_processes,
            prepare_launch=prepare_launch,
            cancel_event=cancel_event,
        )
    finally:
        if debugging_enabled:
            _disable_gdk_package_debugging(package_full_name, label)


env_proxy_players = EnvProxyPlayers(
    PlayerProcesses(
        running_pids=partial(_find_pids, ROBLOX_PROCESS),
        is_running=partial(_pid_is_running, exe_name=ROBLOX_PROCESS),
        parent_pid=_parent_pid_of_process,
        exe_path=_query_exe_path,
        is_package_exe=is_roblox_gdk_exe_path,
    )
)
"""The Players that Env Proxy has dealt with in this run."""


def _activate_roblox_gdk_with_proxy_env(
    proxy_url: str,
    *,
    label: str,
    pid: int,
    exe_path: Path,
    launch_arg: str,
    query_processes: _ProcessQuery,
    prepare_launch: Callable[[Path], bool] | None,
    cancel_event: threading.Event | None,
) -> tuple[int, str] | None:
    """Activate the Store package with a real package-scoped environment block."""

    identity = _get_roblox_gdk_package_identity(exe_path)
    if identity is None and is_roblox_gdk_exe_path(exe_path):
        # Xbox/GDK may expose the active executable through the user-facing
        # C:\XboxGames tree instead of its WindowsApps package root. Resolve
        # the registered package for repair/relaunch activation in that case.
        identity = _find_installed_roblox_gdk_package_identity()
    if identity is None:
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy relaunch skipped: could not read the Xbox/GDK package manifest',
        )
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None

    globals()['_env_proxy_gdk_activation_in_progress'] = True
    try:
        return _perform_gdk_activation(
            identity,
            _package_environment_block(_proxy_environment(proxy_url)),
            _gdk_debugger_command_line(),
            label=label,
            pid=pid,
            exe_path=exe_path,
            launch_arg=launch_arg,
            query_processes=query_processes,
            prepare_launch=prepare_launch,
            cancel_event=cancel_event,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        log_buffer.log(
            'Launcher',
            f'{label} Env Proxy GDK activation failed: {type(exc).__name__}: {exc}',
        )
        return None
    finally:
        globals()['_env_proxy_gdk_activation_in_progress'] = False


def get_roblox_process_identity() -> tuple[int, str] | None:
    """Return a stable-enough token for the current Player process."""
    owned = env_proxy_players.running_owned()
    if owned is not None:
        return owned
    pid = _find_pid(ROBLOX_PROCESS)
    if pid is None:
        return None
    exe_path = _query_exe_path(pid)
    return pid, str(exe_path or '')


def is_studio_running() -> bool:
    """Check if Roblox Studio is currently running."""
    return _find_pid(ROBLOX_STUDIO_PROCESS) is not None


def get_roblox_player_exe_path() -> Path | None:
    """Return the full executable path of the running RobloxPlayerBeta.exe, or None."""
    pid = _find_pid(ROBLOX_PROCESS)
    return _query_exe_path(pid) if pid is not None else None


def _query_roblox_processes(exe_name: str) -> list[_ProcessInfo]:
    """Return matching processes without spawning PowerShell or decoding paths."""
    return [
        {
            'ProcessId': pid,
            'ExecutablePath': str(_query_exe_path(pid) or ''),
            'CommandLine': _query_process_command_line(pid),
        }
        for pid in _find_pids(exe_name)
    ]


def _query_roblox_player_processes() -> list[_ProcessInfo]:
    return _query_roblox_processes('RobloxPlayerBeta.exe')


def _extract_roblox_deeplink(command_line: str, marker: str = 'roblox-player:') -> str:
    """Return a Roblox launch URI from a Windows process command line."""
    markers = (marker,)
    if marker == 'roblox-player:':
        markers = ('roblox-player:', 'roblox://', 'roblox:')
    lowered = command_line.lower()
    offsets = [lowered.find(candidate.lower()) for candidate in markers]
    offsets = [offset for offset in offsets if offset >= 0]
    if not offsets:
        return ''
    return command_line[min(offsets) :].strip().strip('"')


def _process_info_pid(process: _ProcessInfo) -> int:
    try:
        return int(process.get('ProcessId') or 0)
    except AttributeError, TypeError, ValueError:
        return 0


def _wait_for_successor_processes(
    query_processes: _ProcessQuery,
    attempted_pids: set[int],
    *,
    cancel_event: threading.Event | None,
    parent_pid: int | None = None,
    attempts: int = 16,
    interval: float = 0.05,
) -> list[_ProcessInfo]:
    """Briefly poll for a Player that replaced an already-exited launch process."""
    for attempt in range(max(1, attempts)):
        if cancel_event is not None and cancel_event.is_set():
            return []
        processes = list(query_processes())
        if parent_pid is not None:
            processes = [
                proc
                for proc in processes
                if env_proxy_players.parent_pid(_process_info_pid(proc)) == parent_pid
            ]
        if any(
            (pid := _process_info_pid(process)) > 0 and pid not in attempted_pids
            for process in processes
        ):
            return processes
        if attempt + 1 >= attempts:
            break
        if cancel_event is None:
            time.sleep(interval)
        elif cancel_event.wait(interval):
            return []
    return []


def _bloxstrap_process_snapshot() -> list[BloxstrapProcess]:
    """Inspect only running Bloxstrap.exe processes, without WMI or PowerShell."""
    processes: list[BloxstrapProcess] = []
    for pid in _find_pids('Bloxstrap.exe'):
        executable = _query_exe_path(pid)
        if executable is not None and executable.name.casefold() == 'bloxstrap.exe':
            processes.append(BloxstrapProcess(pid, executable, _query_process_command_line(pid)))
    return processes


def _capture_bloxstrap_watcher_handoff(pid: int) -> WatcherHandoff | None:
    """Capture Bloxstrap's intent before the original Player is terminated."""
    if sys.platform != 'win32':
        return None

    local_appdata = Path(LOCAL_APPDATA)
    plan = capture_handoff(
        pid,
        parent_pid=_parent_pid_of_process(pid),
        processes=_bloxstrap_process_snapshot(),
        log_dir=local_appdata / 'Roblox' / 'logs',
    )
    if plan is not None:
        log_buffer.log('Launcher', f'Bloxstrap Rich Presence handoff armed for Player PID {pid}')
    return plan


def _schedule_bloxstrap_watcher_handoff(
    plan: WatcherHandoff, replacement_pid: int, cancel_event: threading.Event | None
) -> None:
    """Wait for Bloxstrap's own watcher to exit before creating its replacement."""

    def _spawn_watcher(executable: Path, args: list[str]) -> None:
        if _is_process_elevated():
            if not _launch_with_shell_token(str(executable), arguments=args):
                msg = 'Could not launch Bloxstrap watcher under the desktop user token'
                raise OSError(msg)
        else:
            _spawn_windows_process([str(executable), *args], cwd=executable.parent)

    schedule_handoff(
        plan,
        replacement_pid,
        query_processes=_bloxstrap_process_snapshot,
        player_running=lambda pid: _pid_is_running(pid, ROBLOX_PROCESS),
        spawn=_spawn_watcher,
        cancel_event=cancel_event,
        report=lambda message: log_buffer.log('Launcher', message),
    )


def _wait_for_player_family_exit(
    pid: int, cancel_event: threading.Event | None, *, timeout: float = 2.0
) -> bool:
    """Let children of the old Player exit without touching independent launches."""
    family = {pid}
    deadline = time.monotonic() + timeout
    while survivors := env_proxy_players.surviving_children(family):
        if family == {pid}:
            log_buffer.log(
                'Launcher', f'Waiting for Player PID {pid} descendants: {sorted(survivors)}'
            )
        family.update(survivors)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            env_proxy_players.leave(survivors)
            log_buffer.log(
                'Launcher',
                f'Skipped duplicate launch for PID {pid}: Players {sorted(survivors)} '
                'still running without confirmed Env Proxy ownership',
            )
            return False
        delay = min(0.05, remaining)
        if cancel_event is None:
            time.sleep(delay)
        elif cancel_event.wait(delay):
            return False
    return True


def _observe_player_start(
    child: subprocess.Popen[bytes], cancel_event: threading.Event | None
) -> None:
    """Report the replacement process outcome independently of proxy readiness."""
    started = time.monotonic()
    visible = False
    while cancel_event is None or not cancel_event.is_set():
        code = child.poll()
        elapsed = time.monotonic() - started
        if code is not None or elapsed >= 5.0:
            outcome = (
                'still running' if code is None else f'exited with code 0x{code & 0xFFFFFFFF:08X}'
            )
            log_buffer.log(
                'Launcher',
                f'Env Proxy Player PID {child.pid} {outcome} after {elapsed:.2f}s, '
                f'visible window observed={visible}',
            )
            if not visible and (code is None or code & 0xFFFFFFFF == 0xC0000409):
                check_hidden_player(cancel_event)
            return
        if not visible:
            visible = wait_for_roblox_window(0.2, pid=child.pid, cancel_event=cancel_event)
        elif cancel_event is None:
            time.sleep(0.25)
        elif cancel_event.wait(0.25):
            return


def _relaunch_roblox_exe_with_proxy_env(
    proxy_url: str,
    *,
    label: str,
    query_processes: _ProcessQuery,
    extract_launch_arg: _LaunchArgExtractor,
    wait_pid_exe_name: str,
    fallback_exe_path: _FallbackExePath,
    force: bool = False,
    cancel_event: threading.Event | None = None,
    prepare_launch: Callable[[Path], bool] | None = None,
) -> bool:
    """Relaunch a browser/shortcut-started Roblox process with proxy environment variables."""

    selected_pid = None if force else monitor_player_pid.get()
    pending_processes = list(query_processes())
    if selected_pid is not None:
        pending_processes = [
            proc for proc in pending_processes if _process_info_pid(proc) == selected_pid
        ]
        if not pending_processes:
            log_buffer.log(
                'Launcher', f'{label} selected PID {selected_pid} exited before relaunch'
            )
            return False
    if force:
        # Repair the Player being monitored, not another one that is in a game
        monitored = env_proxy_players.running_owned()
        monitored_pid = monitored[0] if monitored is not None else None
        pending_processes.sort(key=lambda proc: _process_info_pid(proc) != monitored_pid)
    attempted_pids: set[int] = set()
    retried_after_pid_replacement = False
    relaunch_result: bool | None = None
    while pending_processes:
        proc = pending_processes.pop(0)
        pid = _process_info_pid(proc)
        command_line = str(proc.get('CommandLine') or '')
        launch_arg = extract_launch_arg(command_line)
        exe_text = str(proc.get('ExecutablePath') or '')
        exe_path = Path(exe_text) if exe_text else fallback_exe_path()
        if pid <= 0 or pid in attempted_pids or exe_path is None or not exe_path.is_file():
            continue

        # Another Player may already be in a game through the proxy
        if not force and env_proxy_players.is_handled(pid):
            continue
        attempted_pids.add(pid)
        env_proxy_players.leave({pid})

        if is_roblox_gdk_exe_path(exe_path):
            if not force:
                if is_roblox_gdk_env_proxy_armed() or is_gdk_env_proxy_activation_in_progress():
                    env_proxy_players.owned = (pid, str(exe_path))
                    log_buffer.log(
                        'Launcher',
                        f'{label} Env Proxy GDK package activation already supplied '
                        f'environment; adopting Player PID {pid} for CA monitoring',
                    )
                    relaunch_result = True
                else:
                    log_buffer.log(
                        'Launcher',
                        f'{label} Env Proxy normal GDK relaunch suppressed; '
                        'package activation must remain untouched after launch',
                    )
                    relaunch_result = False
                break
            if is_gdk_env_proxy_activation_in_progress():
                log_buffer.log(
                    'Launcher',
                    f'{label} Env Proxy GDK activation already in progress; skipping duplicate handling',
                )
                relaunch_result = False
                break
            activated_process = _activate_roblox_gdk_with_proxy_env(
                proxy_url,
                label=label,
                pid=pid,
                exe_path=exe_path,
                launch_arg=launch_arg,
                query_processes=query_processes,
                prepare_launch=prepare_launch,
                cancel_event=cancel_event,
            )
            if activated_process is not None:
                env_proxy_players.owned = activated_process
                relaunch_result = True
            else:
                relaunch_result = False
            break

        if label == 'Roblox':
            elevated = _is_process_elevated()
            player_admin = player_elevation.player_elevated(pid)
            other_players = [other for other in env_proxy_players.running_started() if other != pid]
            log_buffer.log(
                'Launcher',
                f'Elevation: Fleasion={elevated}, Player PID {pid}={player_admin}; '
                f'other live Fleasion Player PIDs={other_players}',
            )
            if player_admin and not elevated:
                log_buffer.log('Launcher', 'Leaving elevated Player running without Env Proxy')
                player_elevation.warn(exe_path, restart_failed=False)
                return False

        launch_kind = 'plain executable' if not launch_arg else 'deeplink'
        log_buffer.log(
            'Launcher',
            f'Relaunching {label} through Fleasion env proxy ({launch_kind}): {exe_path} '
            f'(PID {pid}, parent {env_proxy_players.parent_pid(pid)})',
        )
        if cancel_event is not None and cancel_event.is_set():
            relaunch_result = False
            break

        bloxstrap_handoff = None
        if label == 'Roblox':
            try:
                bloxstrap_handoff = _capture_bloxstrap_watcher_handoff(pid)
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                log_buffer.log(
                    'Launcher',
                    f'Bloxstrap watcher detection skipped: {type(exc).__name__}',
                )
        if not _force_close_process_immediately(
            pid,
            wait_pid_exe_name,
            label=label,
            timeout=8.0,
            cancel_event=cancel_event,
        ):
            if _pid_is_running(pid, wait_pid_exe_name):
                log_buffer.log(
                    'Launcher',
                    f'{label} Env Proxy relaunch stopped because Player PID {pid} is still running',
                )
                relaunch_result = False
                break

            # A plain executable launch has no one-time URI to lose; if the
            # observed Player won the race and exited before taskkill, the safe
            # action is to continue with the same executable under our proxy
            if not launch_arg:
                log_buffer.log(
                    'Launcher',
                    f'{label} Player PID {pid} exited before taskkill completed; '
                    'continuing plain executable Env Proxy relaunch',
                )
            else:
                # Deeplink targets can contain one-time credentials; briefly
                # poll for Roblox's own successor and use only that process's
                # current command line instead of replaying the stale target
                successor_processes = (
                    _wait_for_successor_processes(
                        query_processes,
                        attempted_pids,
                        cancel_event=cancel_event,
                        parent_pid=pid if selected_pid is not None else None,
                    )
                    if not retried_after_pid_replacement
                    else []
                )
                successor_pids = [
                    successor_pid
                    for successor in successor_processes
                    if (successor_pid := _process_info_pid(successor)) > 0
                    and successor_pid not in attempted_pids
                ]
                if successor_pids:
                    retried_after_pid_replacement = True
                    log_buffer.log(
                        'Launcher',
                        f'{label} Player PID {pid} exited before taskkill completed; '
                        f'rechecking successor PID(s): {", ".join(map(str, successor_pids))}',
                    )
                    pending_processes = successor_processes
                    continue
                log_buffer.log(
                    'Launcher',
                    f'{label} Env Proxy relaunch stopped after Player PID {pid} changed; '
                    'not replaying a potentially consumed launch URI',
                )
                relaunch_result = False
                break

        # Fishstrap can finish replacing the active version after the first
        # Player process appears. Repair the bundle only now, after that
        # process is gone, so the replacement starts with the current CA.
        if prepare_launch is not None and not _run_launch_preparation(
            prepare_launch,
            exe_path,
            failure_message=f'{label} Env Proxy relaunch skipped: launch CA preparation failed',
            exception_prefix=f'{label} Env Proxy launch CA preparation failed',
        ):
            relaunch_result = False
            break

        # A successful taskkill only confirms the selected PID exited
        if (
            selected_pid is not None
            and not launch_arg
            and not _wait_for_player_family_exit(pid, cancel_event)
        ):
            return False

        env = _proxy_environment(proxy_url)
        try:
            if cancel_event is not None and cancel_event.is_set():
                relaunch_result = False
                break
            args = [str(exe_path), launch_arg] if launch_arg else [str(exe_path)]
            child = _spawn_windows_process(args, cwd=exe_path.parent, env=env)
        except OSError as exc:
            log_buffer.log('Launcher', f'{label} Env Proxy relaunch failed: {exc}')
            if label == 'Roblox' and getattr(exc, 'winerror', None) == 740:
                player_elevation.warn(exe_path, restart_failed=True)
            relaunch_result = False
            break
        env_proxy_players.record_relaunch(pid, int(child.pid), str(exe_path))
        log_buffer.log('Launcher', f'{label} Env Proxy replaced PID {pid} with PID {child.pid}')
        if selected_pid is not None:
            try:
                threading.Thread(
                    target=_observe_player_start,
                    args=(child, cancel_event),
                    name='fleasion-player-start',
                    daemon=True,
                ).start()
            except RuntimeError as exc:
                log_buffer.log('Launcher', f'Could not monitor Player startup: {exc}')
        if bloxstrap_handoff is not None:
            try:
                _schedule_bloxstrap_watcher_handoff(bloxstrap_handoff, int(child.pid), cancel_event)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                log_buffer.log(
                    'Launcher',
                    f'Bloxstrap watcher handoff scheduling skipped: {type(exc).__name__}',
                )
        relaunch_result = True
        break

    if relaunch_result is None:
        log_buffer.log(
            'Launcher', f'{label} Env Proxy relaunch skipped: no {label} executable found'
        )
    return relaunch_result is True


def relaunch_roblox_with_proxy_env(
    proxy_url: str,
    *,
    force: bool = False,
    cancel_event: threading.Event | None = None,
    prepare_launch: Callable[[Path], bool] | None = None,
) -> bool:
    """Relaunch a browser-started Roblox Player process with proxy environment variables."""
    return _relaunch_roblox_exe_with_proxy_env(
        proxy_url,
        label='Roblox',
        query_processes=_query_roblox_player_processes,
        extract_launch_arg=lambda cmd: _extract_roblox_deeplink(cmd, 'roblox-player:'),
        wait_pid_exe_name=ROBLOX_PROCESS,
        fallback_exe_path=get_roblox_player_exe_path,
        force=force,
        cancel_event=cancel_event,
        prepare_launch=prepare_launch,
    )


def get_roblox_studio_exe_path() -> Path | None:
    """Return the full executable path of the running RobloxStudioBeta.exe, or None."""
    pid = _find_pid(ROBLOX_STUDIO_PROCESS)
    return _query_exe_path(pid) if pid is not None else None


def terminate_roblox() -> bool:
    """Terminate Roblox if it is running. Return True when that termination completes."""
    pids = _find_running_pids(ROBLOX_PROCESS)
    if not pids:
        return False

    log_buffer.log(
        'Launcher',
        f'Cache termination starting: elevated={_is_process_elevated()}; '
        f'Roblox PID(s)={_describe_pids(pids)}',
    )

    for pid in pids:
        if not _pid_is_running(pid, ROBLOX_PROCESS):
            log_buffer.log('Launcher', f'Roblox PID {pid} exited before taskkill ran')
            continue

        taskkill_failed = False
        try:
            returncode, output = run_cmd(['taskkill', '/F', '/PID', str(pid)])
        except subprocess.TimeoutExpired:
            log_buffer.log(
                'Launcher',
                f'taskkill /F /PID {pid} timed out after 10 seconds',
            )
            taskkill_failed = True
        except OSError as exc:
            log_buffer.log(
                'Launcher',
                f'taskkill /F /PID {pid} could not start: {type(exc).__name__}: {exc}',
            )
            taskkill_failed = True
        else:
            log_buffer.log(
                'Launcher',
                f'taskkill /F /PID {pid} returned {returncode}: '
                f'{_summarize_command_output(output)}',
            )
            taskkill_failed = returncode != 0

        if _wait_for_pid_exit(pid, ROBLOX_PROCESS, timeout=5.0):
            if taskkill_failed:
                log_buffer.log(
                    'Launcher',
                    f'Roblox PID {pid} exited despite taskkill not reporting success',
                )
            continue

        log_buffer.log(
            'Launcher',
            f'Roblox PID {pid} remained after taskkill /F; '
            f'current details={_describe_pids(_find_pids(ROBLOX_PROCESS))}',
        )

        # Independently retry the exact PID through Win32 while requesting only
        # PROCESS_TERMINATE, the sole documented right required by
        # TerminateProcess.  This may succeed when taskkill's own access checks
        # fail, and remains a forced-kill path rather than a graceful behavior
        # change.
        direct_ok, direct_detail = _terminate_process_direct(pid)
        log_buffer.log(
            'Launcher',
            f'Roblox PID {pid} direct PROCESS_TERMINATE fallback: {direct_detail}',
        )
        if direct_ok and _wait_for_pid_exit(pid, ROBLOX_PROCESS, timeout=5.0):
            log_buffer.log(
                'Launcher',
                f'Roblox PID {pid} exited after direct PROCESS_TERMINATE fallback',
            )
            continue

        # If even termination-only access is denied, retain the previous
        # top-level-window close as a final non-handle fallback.  Headless or
        # already-half-terminated Players legitimately have no window here.
        if _request_process_window_close(pid):
            log_buffer.log(
                'Launcher',
                f'Roblox PID {pid} received WM_CLOSE fallback after forced termination failed',
            )
            if _wait_for_pid_exit(pid, ROBLOX_PROCESS, timeout=5.0):
                log_buffer.log('Launcher', f'Roblox PID {pid} exited after WM_CLOSE fallback')
        else:
            log_buffer.log(
                'Launcher',
                f'Roblox PID {pid} has no top-level window available for WM_CLOSE fallback',
            )

    remaining_pids = _find_running_pids(ROBLOX_PROCESS)
    if remaining_pids:
        log_buffer.log(
            'Launcher',
            f'Cache termination left Roblox running: {_describe_pids(remaining_pids)}',
        )
        return False
    return True


def close_roblox_for_env_lifecycle() -> bool:
    """Close the Env-owned Player."""
    owned = env_proxy_players.owned
    pid = owned[0] if owned is not None else _find_pid(ROBLOX_PROCESS)
    if pid is None or not _close_env_proxy_player(pid):
        return False
    env_proxy_players.owned = None
    return True


def close_other_env_proxy_players() -> None:
    """Close the Players that Env Proxy started besides the owned one."""
    owned = env_proxy_players.running_owned()
    for pid in env_proxy_players.running_started():
        if owned is None or pid != owned[0]:
            _close_env_proxy_player(pid)


def _close_env_proxy_player(pid: int) -> bool:
    """Close one Player normally, with an immediate exact-PID fallback."""
    exe_path = _query_exe_path(pid)
    if is_roblox_gdk_exe_path(exe_path):
        log_buffer.log(
            'Launcher',
            'Env Proxy lifecycle closing the owned Xbox/GDK Roblox client '
            'with the immediate exact-PID path',
        )

    if _request_process_window_close(pid) and _wait_for_pid_exit(
        pid,
        ROBLOX_PROCESS,
        20.0,
    ):
        return True

    return _force_close_process_immediately(
        pid,
        ROBLOX_PROCESS,
        label='Roblox',
    )


def wait_for_roblox_exit(timeout: float = 10.0) -> bool:
    """Wait for Roblox to exit. Returns True if it exited before timeout."""
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if not _find_running_pids(ROBLOX_PROCESS):
            return True
        time.sleep(0.5)
    remaining_pids = _find_running_pids(ROBLOX_PROCESS)
    if remaining_pids:
        log_buffer.log(
            'Launcher',
            f'Roblox exit wait timed out after {timeout:g} seconds; '
            f'remaining PID(s)={_describe_pids(remaining_pids)}',
        )
    return False


def _clear_read_only(path: Path) -> None:
    """Clear the read-only attribute on an existing path."""
    if not path.exists():
        return
    current_mode = path.stat().st_mode
    if current_mode & stat.S_IWRITE:
        return
    path.chmod(current_mode | stat.S_IWRITE)


def _rmtree_clear_readonly_retry(func: Callable[..., object], path: str, _exc_info: object) -> None:
    """Allow shutil.rmtree() to retry after clearing a read-only attribute."""
    target = Path(path)
    _clear_read_only(target)
    func(path)


def _unlock_db_file_with_pywin32(db_path: Path) -> None:
    errors = pywintypes
    constants = win32con
    files = win32file
    if errors is None or constants is None or files is None:
        msg = 'pywin32 file APIs are unavailable'
        raise ImportError(msg)

    try:
        handle = files.CreateFile(
            str(db_path),
            constants.GENERIC_READ | constants.GENERIC_WRITE,
            constants.FILE_SHARE_DELETE,
            None,
            constants.OPEN_EXISTING,
            0,
            None,
        )
        files.CloseHandle(handle)
    except errors.error:
        pass

    _clear_read_only(db_path)
    db_path.unlink()


class _AutomaticCacheCleanupInterruptedError(RuntimeError):
    pass


def _check_cache_cleanup_idle(automatic: bool) -> None:
    if automatic and is_roblox_running():
        raise _AutomaticCacheCleanupInterruptedError


def _delete_db_file(
    db_path: Path, messages: list[str], label: str = 'Storage database', *, automatic: bool = False
) -> bool:
    """Delete a rbx-storage.db file, unlocking it if needed, and return whether it is gone."""
    if not db_path.exists():
        messages.append(f'{label} not found')
        return True
    try:
        _check_cache_cleanup_idle(automatic)
        _clear_read_only(db_path)
        db_path.unlink()
    except PermissionError:
        _check_cache_cleanup_idle(automatic)
        messages.append(f'{label}: Permission denied - attempting to unlock...')
        try:
            _unlock_db_file_with_pywin32(db_path)
        except ImportError:
            messages.append(f'{label}: Failed: pywin32 not available for unlock')
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            messages.append(f'{label}: Failed to unlock: {exc}')
        else:
            messages.append(f'{label}: unlocked and deleted successfully')
            return True
        return False
    except OSError as exc:
        messages.append(f'{label}: Failed: {exc}')
        return False

    messages.append(f'{label} deleted successfully')
    return True


def _delete_cache_file(
    path: Path, messages: list[str], label: str, *, automatic: bool = False
) -> bool:
    """Delete a cache file, and return whether it is gone."""
    if not path.exists():
        return True
    try:
        _check_cache_cleanup_idle(automatic)
        _clear_read_only(path)
        path.unlink()
    except OSError as exc:
        messages.append(f'{label}: Failed: {exc}')
        return False

    messages.append(f'{label} deleted successfully')
    return True


def _delete_storage_family(
    db_path: Path, messages: list[str], suffix: str = '', *, automatic: bool = False
) -> bool:
    """Delete a Roblox RbxStorage database and its file cache, and return whether all is gone."""
    label_suffix = f' ({suffix})' if suffix else ''
    _check_cache_cleanup_idle(automatic)
    complete = _delete_db_file(
        db_path, messages, f'Storage database{label_suffix}', automatic=automatic
    )
    for companion_suffix, companion_label in (
        ('-wal', 'Storage database WAL'),
        ('-shm', 'Storage database shared memory'),
        ('-journal', 'Storage database journal'),
    ):
        complete &= _delete_cache_file(
            Path(f'{db_path}{companion_suffix}'),
            messages,
            f'{companion_label}{label_suffix}',
            automatic=automatic,
        )
    complete &= _delete_cache_file(
        db_path.parent / 'rbx-storage.id',
        messages,
        f'Storage identifier{label_suffix}',
        automatic=automatic,
    )

    for folder_name, folder_label in (
        ('rbx-storage', 'Storage folder'),
        ('rbx-storage-sc', 'Session storage folder'),
    ):
        folder = db_path.parent / folder_name
        if not folder.exists():
            if folder_name == 'rbx-storage':
                messages.append(f'{folder_label}{label_suffix} not found')
            continue
        try:
            _check_cache_cleanup_idle(automatic)
            cast('Callable[..., None]', shutil.rmtree)(folder, onerror=_rmtree_clear_readonly_retry)
            messages.append(f'{folder_label}{label_suffix} deleted successfully')
        except OSError as exc:
            messages.append(f'Failed to delete {folder_label.lower()}{label_suffix}: {exc}')
            complete = False
    return complete


_CACHE_STORAGE_SUCCESS_LABELS = {
    'Storage database': 'database',
    'Storage database WAL': 'database WAL',
    'Storage database shared memory': 'database shared memory',
    'Storage database journal': 'database journal',
    'Storage identifier': 'identifier',
    'Storage folder': 'folder',
    'Session storage folder': 'session storage folder',
}


def _cache_storage_success_label(message: str) -> str | None:
    """Return a short label for a routine storage-deletion success message."""
    suffix = ' deleted successfully'
    if not message.endswith(suffix):
        return None
    label = message.removesuffix(suffix)
    is_gdk = label.endswith(' (GDK)')
    if is_gdk:
        label = label.removesuffix(' (GDK)')
    if compact_label := _CACHE_STORAGE_SUCCESS_LABELS.get(label):
        return f'GDK {compact_label}' if is_gdk else compact_label
    return None


def _summarize_cache_messages(messages: list[str]) -> list[str]:
    """Combine routine cache-cleanup statuses without hiding failures."""
    summary: list[str] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if (
            message == 'Roblox is running, terminating...'
            and index + 1 < len(messages)
            and messages[index + 1] == 'Roblox terminated successfully'
        ):
            summary.append('Roblox was running; terminated successfully')
            index += 2
            continue

        if compact_label := _cache_storage_success_label(message):
            labels = [compact_label]
            index += 1
            while index < len(messages):
                next_label = _cache_storage_success_label(messages[index])
                if next_label is None:
                    break
                labels.append(next_label)
                index += 1
            if len(labels) == 1:
                summary.append(message)
            else:
                summary.append(f'Roblox cache storage deleted successfully ({", ".join(labels)})')
            continue

        if message == 'Storage database (GDK) not found':
            missing_gdk_storage = [message]
            index += 1
            while index < len(messages) and messages[index] in {
                'Storage database (GDK) not found',
                'Storage folder (GDK) not found',
            }:
                missing_gdk_storage.append(messages[index])
                index += 1
            if len(missing_gdk_storage) == 1:
                summary.append(message)
            else:
                summary.append('Microsoft Store / GDK cache storage not found')
            continue

        summary.append(message)
        index += 1
    return summary


def _delete_app_cache_contents(app_cache_dir: Path, *, automatic: bool = False) -> None:
    preserve = {app_cache_dir / 'predownloaded', app_cache_dir / FFLAG_CATALOG_CACHE_FILENAME}
    next_check = 0.0
    for child in app_cache_dir.iterdir():
        if child in preserve:
            continue
        is_dir = child.is_dir()
        # Bound process scans for large flat asset caches, but check before each tree
        if automatic and (is_dir or time.monotonic() >= next_check):
            _check_cache_cleanup_idle(automatic)
            next_check = time.monotonic() + _CACHE_CLEANUP_CHECK_INTERVAL_SECONDS
        if is_dir:
            cast('Callable[..., None]', shutil.rmtree)(child, onerror=_rmtree_clear_readonly_retry)
        else:
            _clear_read_only(child)
            child.unlink()


def _reset_live_replacement_routes() -> dict[str, int]:
    return reset_live_routes('cache clear')


def delete_cache(*, terminate_running: bool = True) -> CacheDeletion:
    """Serialize cache deletion, optionally refusing to interrupt a running Player."""
    with _cache_cleanup_lock:
        return _delete_cache_locked(terminate_running=terminate_running)


def _delete_cache_locked(*, terminate_running: bool) -> CacheDeletion:
    messages: list[str] = []

    if is_roblox_running():
        if not terminate_running:
            return CacheDeletion(
                ['Roblox started or is still running; automatic cache deletion skipped'],
                complete=False,
            )
        messages.append('Roblox is running, terminating...')
        if not terminate_roblox():
            messages.extend(
                ['Roblox termination failed (taskkill did not succeed)', 'Cache deletion aborted']
            )
            return CacheDeletion(messages, complete=False)
        if wait_for_roblox_exit():
            messages.append('Roblox terminated successfully')
        else:
            messages.extend(
                ['Roblox termination timed out (process still running)', 'Cache deletion aborted']
            )
            return CacheDeletion(messages, complete=False)
    else:
        messages.append('Roblox was closed')

    automatic = not terminate_running
    try:
        if automatic:
            # Confirm that the sampled exit persists before touching the cache
            time.sleep(_CACHE_CLEANUP_SETTLE_SECONDS)
            _check_cache_cleanup_idle(automatic)
        complete = _delete_closed_player_cache(messages, automatic=automatic)
    except _AutomaticCacheCleanupInterruptedError:
        messages.append('Roblox started during automatic cache deletion; remaining cleanup skipped')
        complete = False
    return CacheDeletion(_summarize_cache_messages(messages), complete)


def _delete_closed_player_cache(messages: list[str], *, automatic: bool) -> bool:
    """Delete the caches of a closed Player, and return whether all of them are gone."""
    # Routes are request-derived state, not reusable cache.  Clear them before
    # deleting disk data so an old batch response cannot immediately repopulate
    # Roblox's fresh cache with a disabled config's replacement.
    routes_reset, route_counts = _call_with_logged_exception(
        _reset_live_replacement_routes,
        category='Cache',
        exception_message=lambda exc: f'Could not clear live replacement routes: {exc}',
    )
    if routes_reset and route_counts is not None and any(route_counts.values()):
        messages.append('Fleasion replacement routes cleared successfully')

    # Delete the complete standard and Microsoft Store/GDK cache families.
    complete = _delete_storage_family(Path(STORAGE_DB), messages, automatic=automatic)
    if Path(STORAGE_DB_GDK) != Path(STORAGE_DB) and Path(STORAGE_DB_GDK).parent.exists():
        complete &= _delete_storage_family(
            Path(STORAGE_DB_GDK), messages, 'GDK', automatic=automatic
        )

    # Delete Fleasion APP_CACHE_DIR (preserve predownloaded assets only)
    _check_cache_cleanup_idle(automatic)
    if APP_CACHE_DIR.exists():
        try:
            _delete_app_cache_contents(APP_CACHE_DIR, automatic=automatic)
        except PermissionError:
            messages.append('Failed to delete obj cache: Permission denied')
            complete = False
        except OSError as e:
            messages.append(f'Failed to delete obj cache: {e}')
            complete = False
        else:
            messages.append('Fleasion obj cache deleted successfully')
    return complete


def _is_process_elevated() -> bool:
    """Return True when the current process is running elevated on Windows."""
    if not hasattr(ctypes, 'windll'):
        return False
    try:
        return bool(_windll().shell32.IsUserAnAdmin())
    except AttributeError, OSError:
        return False


_TOKEN_ASSIGN_PRIMARY = 0x0001
_TOKEN_DUPLICATE = 0x0002
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_ADJUST_SESSIONID = 0x0100
_SECURITY_IMPERSONATION = 2
_TOKEN_PRIMARY = 1
_STARTF_USESHOWWINDOW = 0x00000001
_SW_SHOWNORMAL = 1
_LOGON_WITH_PROFILE = 0x00000001


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ('cb', ctypes.wintypes.DWORD),
        ('lpReserved', ctypes.wintypes.LPWSTR),
        ('lpDesktop', ctypes.wintypes.LPWSTR),
        ('lpTitle', ctypes.wintypes.LPWSTR),
        ('dwX', ctypes.wintypes.DWORD),
        ('dwY', ctypes.wintypes.DWORD),
        ('dwXSize', ctypes.wintypes.DWORD),
        ('dwYSize', ctypes.wintypes.DWORD),
        ('dwXCountChars', ctypes.wintypes.DWORD),
        ('dwYCountChars', ctypes.wintypes.DWORD),
        ('dwFillAttribute', ctypes.wintypes.DWORD),
        ('dwFlags', ctypes.wintypes.DWORD),
        ('wShowWindow', ctypes.wintypes.WORD),
        ('cbReserved2', ctypes.wintypes.WORD),
        ('lpReserved2', ctypes.POINTER(ctypes.c_ubyte)),
        ('hStdInput', ctypes.wintypes.HANDLE),
        ('hStdOutput', ctypes.wintypes.HANDLE),
        ('hStdError', ctypes.wintypes.HANDLE),
    ]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ('hProcess', ctypes.wintypes.HANDLE),
        ('hThread', ctypes.wintypes.HANDLE),
        ('dwProcessId', ctypes.wintypes.DWORD),
        ('dwThreadId', ctypes.wintypes.DWORD),
    ]


_PROCESS_INFORMATION = _ProcessInformation


def _close_handle(handle: object) -> None:
    """Close a Win32 handle if it is valid."""
    raw = getattr(handle, 'value', handle)
    if raw:
        _windll().kernel32.CloseHandle(raw)


_PRIVATE_LAUNCH_KEYS: Final = frozenset({'linkCode', 'accessCode'})
"""Launch values that let anyone who reads them join a private server."""


def _is_roblox_launch_uri(target_str: str) -> bool:
    """Return True when target looks like a Roblox protocol URI."""
    lowered = target_str.lower()
    return lowered.startswith(('roblox://', 'roblox-player:', 'roblox:'))


def _extract_exe_from_command(command: str) -> Path | None:
    """Extract executable path from a shell/open command string."""
    command = (command or '').replace('\x00', '').strip()
    if not command:
        return None
    match = re.match(r'(.+?\.exe)(?:["\s]|$)', command, re.IGNORECASE)
    if match:
        exe_path = match.group(1).strip('"')
    else:
        try:
            parts = shlex.split(command, posix=False)
        except ValueError:
            parts = []
        exe_path = parts[0].strip('"') if parts else command.split()[0]
    if not exe_path:
        return None
    return Path(exe_path)


def _is_roblox_player_exe_path(path: Path) -> bool:
    """Return True only for the Roblox player executable, never installers."""
    return path.name.lower() == ROBLOX_PROCESS.lower()


def _scan_for_player_exes(root: Path, max_depth: int) -> list[Path]:
    """Return Roblox player executables found under a root folder."""
    results: list[Path] = []
    seen: set[str] = set()

    def _add(path: Path) -> None:
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        results.append(path)

    def _has_player(path: Path) -> bool:
        return (path / ROBLOX_PROCESS).is_file()

    if root.is_dir() and _has_player(root):
        _add(root / ROBLOX_PROCESS)

    def _recurse(path: Path, depth: int) -> None:
        try:
            entries = list(os.scandir(path))
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir():
                continue
            entry_path = Path(entry.path)
            if _has_player(entry_path):
                _add(entry_path / ROBLOX_PROCESS)
            if depth < max_depth:
                _recurse(entry_path, depth + 1)

    if root.is_dir():
        _recurse(root, 0)
    return results


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _resolve_roblox_player_exe_for_launch(*, quiet: bool = False) -> Path | None:
    """Resolve best Roblox executable path for URI launches with fallbacks."""
    candidates_by_path: dict[str, tuple[int, float, Path, str]] = {}
    diagnostics: list[str] = []

    def _add(path: Path, priority: int, source: str) -> bool:
        if not _is_roblox_player_exe_path(path):
            diagnostics.append(
                f'{source}: ignored {path} (expected executable name {ROBLOX_PROCESS})'
            )
            return False
        try:
            is_file = path.is_file()
        except (OSError, ValueError) as exc:
            diagnostics.append(f'{source}: could not inspect {path}: {exc}')
            return False
        if not is_file:
            diagnostics.append(f'{source}: candidate is missing or not a file: {path}')
            return False
        key = str(path).lower()
        candidate = (priority, _safe_mtime(path), path, source)
        existing = candidates_by_path.get(key)
        if existing is not None and (existing[0], existing[1]) >= (
            candidate[0],
            candidate[1],
        ):
            return True
        candidates_by_path[key] = candidate
        return True

    # 1) Running client path. Useful for custom installs, but do not let a stale
    # running version outrank the current LocalAppData install.
    running_exe = get_roblox_player_exe_path()
    if running_exe is not None:
        _add(running_exe, 250, 'running Roblox process')
    else:
        diagnostics.append('running Roblox process: no executable path found')

    # 2) Registry shell/open command (lowest confidence; can be stale). Custom
    # launchers/bootstrapper installs may register their launcher rather than
    # RobloxPlayerBeta.exe, so mirror install discovery and search nearby too.
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Classes\roblox-player\shell\open\command',
        ) as key:
            command, _ = winreg.QueryValueEx(key, '')
    except (OSError, ValueError) as exc:
        diagnostics.append(f'roblox-player protocol: registry lookup unavailable ({exc})')
    else:
        exe_path = _extract_exe_from_command(cast('str', command))
        if exe_path is None:
            diagnostics.append('roblox-player protocol: command did not contain an executable')
        else:
            direct_added = _add(exe_path, 200, 'roblox-player protocol executable')
            nearby = _scan_for_player_exes(exe_path.parent, 2)
            for nearby_exe in nearby:
                _add(nearby_exe, 200, 'roblox-player protocol nearby scan')
            if nearby:
                diagnostics.append(
                    f'roblox-player protocol nearby scan: found {len(nearby)} player executable(s) '
                    f'under {exe_path.parent}'
                )
            elif not direct_added:
                diagnostics.append(
                    f'roblox-player protocol nearby scan: found no {ROBLOX_PROCESS} under '
                    f'{exe_path.parent}'
                )

    # 3) %LocalAppData%\Roblox\Versions. Use the app-wide resolved LocalAppData
    # path so launches honor --fleasion-user-localappdata and the same user-path
    # selection as the rest of Fleasion.
    local_versions = LOCAL_APPDATA / 'Roblox' / 'Versions'
    local_candidates = _scan_for_player_exes(local_versions, 1)
    for exe_path in local_candidates:
        _add(exe_path, 260, 'LocalAppData Roblox\\Versions scan')
    diagnostics.append(
        f'LocalAppData Roblox\\Versions scan: found {len(local_candidates)} player executable(s) '
        f'under {local_versions}'
    )

    # 4) C:\Program Files (x86)\Roblox\Versions
    pf_versions = Path(r'C:\Program Files (x86)\Roblox\Versions')
    pf_candidates = _scan_for_player_exes(pf_versions, 2)
    for exe_path in pf_candidates:
        _add(exe_path, 240, 'Program Files Roblox\\Versions scan')
    diagnostics.append(
        f'Program Files Roblox\\Versions scan: found {len(pf_candidates)} player executable(s) '
        f'under {pf_versions}'
    )

    # 5) Previously discovered install directories. These are validated when
    # loaded and are especially useful for non-standard/bootstrapper installs.
    saved_dirs = load_saved_roblox_dirs()
    for saved_dir in saved_dirs:
        _add(saved_dir / ROBLOX_PROCESS, 180, 'saved Roblox directory')
    diagnostics.append(f'saved Roblox directories: loaded {len(saved_dirs)} valid path(s)')

    if not candidates_by_path:
        if not quiet:
            log_buffer.log('Launcher', 'Roblox executable resolution failed; resolver diagnostics:')
            for detail in diagnostics:
                log_buffer.log('Launcher', f'  {detail}')
        return None
    candidates = list(candidates_by_path.values())
    candidates.sort(key=operator.itemgetter(0, 1), reverse=True)
    selected = candidates[0]
    if not quiet:
        log_buffer.log('Launcher', f'Roblox executable resolved via {selected[3]}: {selected[2]}')
    return selected[2]


def resolve_roblox_player_exe_for_launch(*, quiet: bool = False) -> Path | None:
    """Return the Player executable launches use, without logging the search when quiet."""
    return _resolve_roblox_player_exe_for_launch(quiet=quiet)


def _merge_launch_query_metadata(
    metadata: dict[str, str], target: str, keys: tuple[str, ...]
) -> None:
    try:
        query = parse_qs(urlparse(target).query)
    except ValueError:
        return
    for key in keys:
        if key in metadata:
            continue
        values = query.get(key)
        if values and values[0]:
            metadata[key] = values[0]


def _extract_launch_metadata(target_str: str) -> dict[str, str]:
    """Extract place/game identifiers from Roblox launch targets for diagnostics."""
    if not _is_roblox_launch_uri(target_str):
        return {}

    metadata: dict[str, str] = {}
    keys = ('placeId', 'gameId', 'linkCode', 'accessCode')

    # Direct URI query parsing (roblox://...)
    _merge_launch_query_metadata(metadata, target_str, keys)

    # Direct key=value scans (covers non-standard forms too)
    for key in keys:
        if key in metadata:
            continue
        m = re.search(rf'{re.escape(key)}=([^&+]+)', target_str, re.IGNORECASE)
        if m:
            metadata[key] = m.group(1)

    # roblox-player URI embeds encoded PlaceLauncher URL in placelauncherurl
    if 'placelauncherurl:' in target_str:
        encoded_url = target_str.split('placelauncherurl:', 1)[1].split('+', 1)[0]
        decoded_url = unquote(encoded_url)
        _merge_launch_query_metadata(metadata, decoded_url, keys)

    return metadata


def _format_launch_metadata(metadata: dict[str, str]) -> str:
    """Format launch metadata for concise logs, without private server codes."""
    if not metadata:
        return 'no identifiers parsed'
    ordered = ('placeId', 'gameId', 'linkCode', 'accessCode')
    return ', '.join(
        f'{key}={"present" if key in _PRIVATE_LAUNCH_KEYS else metadata[key]}'
        for key in ordered
        if key in metadata
    )


def _launch_error_for_log(exc: OSError) -> str:
    """Describe a launch error without its file name, which is the whole launch link."""
    return f'{type(exc).__name__}: {exc.strerror or "unknown error"}'


def _launch_roblox_uri_direct(target_str: str) -> bool:
    """Launch Roblox URI by executing resolved RobloxPlayerBeta.exe directly."""
    exe_path = _resolve_roblox_player_exe_for_launch()
    if exe_path is None:
        log_buffer.log(
            'Launcher',
            'Direct Roblox URI launch skipped: no Roblox executable resolved',
        )
        return False
    try:
        _spawn_windows_process([str(exe_path), target_str], cwd=exe_path.parent)
        metadata = _extract_launch_metadata(target_str)
        log_buffer.log(
            'Launcher',
            f'Direct Roblox launch via {exe_path} ({_format_launch_metadata(metadata)})',
        )
    except OSError as exc:
        log_buffer.log('Launcher', f'Direct Roblox launch failed via {exe_path}: {exc}')
        return False
    return True


def _build_launch_command(
    target_str: str,
    prefer_direct_roblox_uri: bool = False,
) -> tuple[str, str | None]:
    """Build command line + cwd for token-based process creation."""
    is_uri = '://' in target_str or target_str.startswith(('roblox-player:', 'roblox:'))
    if is_uri:
        if prefer_direct_roblox_uri and _is_roblox_launch_uri(target_str):
            exe_path = _resolve_roblox_player_exe_for_launch()
            if exe_path is not None:
                metadata = _extract_launch_metadata(target_str)
                log_buffer.log(
                    'Launcher',
                    f'Using direct executable for Roblox URI launch: {exe_path} ({_format_launch_metadata(metadata)})',
                )
                return f'"{exe_path}" "{target_str}"', str(exe_path.parent)
            log_buffer.log(
                'Launcher',
                'Roblox URI executable resolution failed; using protocol fallback',
            )
        system_root = Path(os.environ.get('SYSTEMROOT', r'C:\Windows'))
        rundll = system_root / 'System32' / 'rundll32.exe'
        cmdline = f'"{rundll}" url.dll,FileProtocolHandler "{target_str}"'
        return cmdline, None

    target_path = Path(target_str)
    if target_path.is_dir():
        system_root = Path(os.environ.get('SYSTEMROOT', r'C:\Windows'))
        explorer = system_root / 'explorer.exe'
        return f'"{explorer}" "{target_str}"', str(target_path)

    cwd = str(target_path.parent) if target_path.exists() else None
    return f'"{target_str}"', cwd


def _open_shell_process_for_launch(
    user32: _DynamicLibrary, kernel32: _DynamicLibrary
) -> object | None:
    shell_hwnd = user32.GetShellWindow()
    if not shell_hwnd:
        log_buffer.log('Launcher', 'Could not get shell window for unelevated launch')
        return None

    shell_pid = ctypes.wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(shell_hwnd, ctypes.byref(shell_pid))
    if not shell_pid.value:
        log_buffer.log('Launcher', 'Could not resolve shell process id for unelevated launch')
        return None

    shell_process = kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION,
        _INHERIT_HANDLE,
        shell_pid.value,
    )
    if not shell_process:
        err = kernel32.GetLastError()
        log_buffer.log('Launcher', f'OpenProcess(shell) failed: WinError {err}')
        return None
    return shell_process


def _launch_with_shell_token(
    target_str: str,
    prefer_direct_roblox_uri: bool = False,
    *,
    arguments: list[str] | None = None,
) -> bool:
    """Launch target with the desktop shell's primary token (non-elevated)."""
    user32 = _windll().user32
    kernel32 = _windll().kernel32
    advapi32 = _windll().advapi32

    advapi32.OpenProcessToken.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = ctypes.wintypes.BOOL

    advapi32.DuplicateTokenEx.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.wintypes.HANDLE),
    ]
    advapi32.DuplicateTokenEx.restype = ctypes.wintypes.BOOL

    advapi32.CreateProcessWithTokenW.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.LPWSTR,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    advapi32.CreateProcessWithTokenW.restype = ctypes.wintypes.BOOL

    shell_process = _open_shell_process_for_launch(user32, kernel32)
    if shell_process is None:
        return False

    shell_token = ctypes.wintypes.HANDLE()
    primary_token = ctypes.wintypes.HANDLE()
    proc_info = _PROCESS_INFORMATION()
    try:
        open_access = _TOKEN_DUPLICATE | _TOKEN_ASSIGN_PRIMARY | _TOKEN_QUERY
        if not advapi32.OpenProcessToken(shell_process, open_access, ctypes.byref(shell_token)):
            err = kernel32.GetLastError()
            log_buffer.log('Launcher', f'OpenProcessToken(shell) failed: WinError {err}')
            return False

        dup_access = (
            _TOKEN_ASSIGN_PRIMARY
            | _TOKEN_DUPLICATE
            | _TOKEN_QUERY
            | _TOKEN_ADJUST_DEFAULT
            | _TOKEN_ADJUST_SESSIONID
        )
        if not advapi32.DuplicateTokenEx(
            shell_token,
            dup_access,
            None,
            _SECURITY_IMPERSONATION,
            _TOKEN_PRIMARY,
            ctypes.byref(primary_token),
        ):
            err = kernel32.GetLastError()
            log_buffer.log('Launcher', f'DuplicateTokenEx(shell) failed: WinError {err}')
            return False

        cmdline, cwd = _build_launch_command(
            target_str,
            prefer_direct_roblox_uri=prefer_direct_roblox_uri,
        )
        if arguments:
            cmdline = f'{cmdline} {subprocess.list2cmdline(arguments)}'
        startup = _STARTUPINFOW()
        startup.cb = ctypes.sizeof(_STARTUPINFOW)
        startup.dwFlags = _STARTF_USESHOWWINDOW
        startup.wShowWindow = _SW_SHOWNORMAL

        cmd_buf = ctypes.create_unicode_buffer(cmdline)
        created = advapi32.CreateProcessWithTokenW(
            primary_token,
            _LOGON_WITH_PROFILE,
            None,
            cmd_buf,
            0,
            None,
            cwd,
            ctypes.byref(startup),
            ctypes.byref(proc_info),
        )
        if not created:
            err = kernel32.GetLastError()
            log_buffer.log('Launcher', f'CreateProcessWithTokenW failed: WinError {err}')
            return False

        return True
    finally:
        _close_handle(proc_info.hThread)
        _close_handle(proc_info.hProcess)
        _close_handle(primary_token)
        _close_handle(shell_token)
        _close_handle(shell_process)


def _launch_roblox_uri_as_standard_user(target_str: str) -> bool:
    """Dispatch once to the registered launcher, falling back only on dispatch errors.

    A successful protocol dispatch launches the bootstrapper (often Bloxstrap),
    not necessarily RobloxPlayerBeta.exe. Bloxstrap can take longer than six
    seconds to initialize. Treating that delay as an error launches a second,
    untracked Roblox Player directly and breaks Bloxstrap integrations.
    """
    if _is_process_elevated():
        if _launch_with_shell_token(target_str, prefer_direct_roblox_uri=False):
            log_buffer.log(
                'Launcher',
                'Roblox protocol dispatched via desktop shell token; '
                'Player startup is owned by the registered launcher',
            )
            return True

        log_buffer.log(
            'Launcher',
            'Roblox protocol dispatch failed; falling back to direct executable launch',
        )
        if _launch_with_shell_token(target_str, prefer_direct_roblox_uri=True):
            log_buffer.log('Launcher', 'Direct Roblox executable dispatched via shell token')
            return True
        log_buffer.log('Launcher', 'Direct executable fallback via shell token failed')
        return False

    try:
        _startfile(target_str)
    except OSError as exc:
        log_buffer.log(
            'Launcher', f'Protocol launch via os.startfile failed: {_launch_error_for_log(exc)}'
        )
    else:
        log_buffer.log(
            'Launcher',
            'Roblox protocol dispatched via os.startfile; '
            'Player startup is owned by the registered launcher',
        )
        return True

    log_buffer.log(
        'Launcher',
        'Roblox protocol dispatch failed; falling back to direct executable launch',
    )
    if _launch_roblox_uri_direct(target_str):
        log_buffer.log('Launcher', 'Direct Roblox executable dispatched')
        return True
    log_buffer.log('Launcher', 'Direct executable fallback failed')
    return False


def launch_as_standard_user(target: str | Path) -> bool:
    """Launch a URI/path as a standard user when Fleasion is elevated."""
    target_str = str(target).strip()
    if not target_str:
        log_buffer.log('Launcher', 'Launch aborted: empty target')
        return False

    is_roblox_uri = _is_roblox_launch_uri(target_str)
    launch_meta = _extract_launch_metadata(target_str) if is_roblox_uri else {}
    if is_roblox_uri:
        log_buffer.log(
            'Launcher',
            f'Launch request (Roblox URI): {_format_launch_metadata(launch_meta)}',
        )
        return _launch_roblox_uri_as_standard_user(target_str)

    log_buffer.log('Launcher', f'Launch request (path): {target_str}')

    # os.startfile inherits the current process token. If Fleasion is elevated,
    # using it here would reintroduce the exact admin-inheritance bug.
    if _is_process_elevated():
        launched = _launch_with_shell_token(target_str, prefer_direct_roblox_uri=False)
        if launched:
            log_buffer.log('Launcher', 'Launch succeeded via shell token')
            return True
        log_buffer.log(
            'Launcher',
            f'Elevated shell launch failed, falling back to os.startfile: {target_str}',
        )

    try:
        _startfile(target_str)
        log_buffer.log('Launcher', 'Launch succeeded via os.startfile')
    except OSError as exc:
        log_buffer.log('Launcher', f'Fallback launch failed: {exc}')
        return False
    return True


def open_folder(path: Path) -> None:
    """Open a folder in Windows Explorer."""
    path.mkdir(parents=True, exist_ok=True)
    if _is_process_elevated() and launch_as_standard_user(path):
        return
    _startfile(path)


def show_message_box(title: str, message: str, icon: int = 0x40) -> None:
    """Show a Windows message box."""
    _windll().user32.MessageBoxW(0, message, title, icon)
