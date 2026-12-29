"""Windows Player elevation checks and user-initiated file properties."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING

from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from pathlib import Path

_warnings: SimpleQueue[tuple[Path, bool]] = SimpleQueue()
_TOKEN_ELEVATION = 20
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_SHOP_FILEPATH = 2


def _library(name: str) -> ctypes.CDLL:
    if TYPE_CHECKING:
        return ctypes.CDLL(name)
    return ctypes.WinDLL(name)


def player_elevated(pid: int) -> bool | None:
    """Return None if Windows cannot tell us the Player's elevation."""
    kernel = _library('kernel32.dll')
    api = _library('advapi32.dll')
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    api.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    api.OpenProcessToken.restype = wintypes.BOOL
    api.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    api.GetTokenInformation.restype = wintypes.BOOL
    process = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not process:
        return None
    token = wintypes.HANDLE()
    try:
        if not api.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        elevated = wintypes.DWORD()
        size = wintypes.DWORD()
        if not api.GetTokenInformation(
            token,
            _TOKEN_ELEVATION,
            ctypes.byref(elevated),
            ctypes.sizeof(elevated),
            ctypes.byref(size),
        ):
            return None
        return bool(elevated.value)
    finally:
        if token.value:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)


def warn(path: Path, *, restart_failed: bool) -> None:
    _warnings.put((path, restart_failed))


def take_warning() -> tuple[Path, bool] | None:
    try:
        return _warnings.get_nowait()
    except Empty:
        return None


def open_properties(path: Path, parent: int | None, page: str) -> bool:
    """Request Compatibility first, then let Windows choose its default page."""
    try:
        show = _library('shell32.dll').SHObjectProperties
        show.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR]
        show.restype = wintypes.BOOL
        return any(show(parent, _SHOP_FILEPATH, str(path), tab) for tab in (page, None))
    except (AttributeError, OSError) as exc:
        log_buffer.log('Launcher', f'Could not open Player properties: {exc}')
        return False
