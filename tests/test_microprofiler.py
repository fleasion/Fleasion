import ctypes
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from fleasion.utils.windows import microprofiler
from fleasion.utils.windows.microprofiler import start_microprofiler
from tests.windows_desktop import load_windows_desktop


def _kernel32() -> object:
    callback = cast('Callable[[], object]', microprofiler.__dict__['_kernel32'])
    return callback()


def _psapi() -> object:
    callback = cast('Callable[[], object]', microprofiler.__dict__['_psapi'])
    return callback()


class _FakeWindowsFunction:
    def __init__(self) -> None:
        self.argtypes = None
        self.restype = None


def test_windows_api_signatures_use_pointer_sized_handles(monkeypatch: pytest.MonkeyPatch) -> None:
    names = (
        'CreateToolhelp32Snapshot',
        'Thread32First',
        'Thread32Next',
        'OpenThread',
        'GetThreadTimes',
        'GetProcessTimes',
        'CloseHandle',
        'GetCurrentProcess',
    )
    kernel32 = SimpleNamespace(**{name: _FakeWindowsFunction() for name in names})
    monkeypatch.setattr(
        microprofiler.ctypes,
        'windll',
        SimpleNamespace(kernel32=kernel32),
        raising=False,
    )

    result = _kernel32()

    assert result is kernel32
    assert kernel32.CreateToolhelp32Snapshot.argtypes == [
        microprofiler.wintypes.DWORD,
        microprofiler.wintypes.DWORD,
    ]
    assert kernel32.Thread32First.argtypes[0] is microprofiler.wintypes.HANDLE
    assert kernel32.OpenThread.argtypes[-1] is microprofiler.wintypes.DWORD
    assert kernel32.CloseHandle.argtypes == [microprofiler.wintypes.HANDLE]
    assert kernel32.GetCurrentProcess.argtypes == []


def test_memory_api_signature_uses_pointer_sized_process_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    psapi = SimpleNamespace(GetProcessMemoryInfo=_FakeWindowsFunction())
    monkeypatch.setattr(
        microprofiler.ctypes,
        'windll',
        SimpleNamespace(psapi=psapi),
        raising=False,
    )

    result = _psapi()

    assert result is psapi
    assert psapi.GetProcessMemoryInfo.argtypes[0] is microprofiler.wintypes.HANDLE
    assert psapi.GetProcessMemoryInfo.argtypes[-1] is microprofiler.wintypes.DWORD


@pytest.mark.skipif(sys.platform == 'win32', reason='Stands in for kernel32 with libc')
def test_player_age_can_be_read_while_profiling(monkeypatch: pytest.MonkeyPatch) -> None:
    libc = ctypes.CDLL(None)

    class Kernel32:
        """Real ctypes functions, so arguments are checked as they are on Windows."""

        def __getattr__(self, name: str) -> object:
            # It ignores its arguments and returns something other than zero
            function = libc['getpid']
            setattr(self, name, function)
            return function

    # Every caller shares one kernel32 object, declarations included
    windll = SimpleNamespace(kernel32=Kernel32())
    monkeypatch.setattr(ctypes, 'windll', windll, raising=False)
    desktop = load_windows_desktop(monkeypatch)
    _kernel32()

    assert desktop.player_age_seconds(1234) > 0


def test_microprofiler_disabled_is_inert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('fleasion.utils.windows.microprofiler.sys.platform', 'win32')

    assert start_microprofiler(enabled=False) is None


def test_microprofiler_is_inert_outside_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('fleasion.utils.windows.microprofiler.sys.platform', 'linux')

    assert start_microprofiler(enabled=True) is None


def test_output_falls_back_to_the_logs_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file where the executable's folder should be can't hold the output
    blocked = tmp_path / 'blocked'
    blocked.touch()
    monkeypatch.setattr(microprofiler.sys, 'executable', str(blocked / 'Fleasion.exe'))
    monkeypatch.setattr(microprofiler, 'LOGS_DIR', tmp_path / 'logs')

    path = microprofiler._output_path()  # pyright: ignore[reportPrivateUsage]

    assert path.parent == tmp_path / 'logs'
    assert path.parent.is_dir()
