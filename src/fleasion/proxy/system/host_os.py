"""The operating system the proxy runs on, and how it runs commands there.

Every system module reads the platform flags through this module, so a test
can switch platforms by patching them in one place.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

type ErrorDetails = dict[str, object]

# Platform flags
IS_WINDOWS = sys.platform == 'win32'
IS_MACOS = sys.platform == 'darwin'
IS_LINUX = sys.platform.startswith('linux')

# Where Windows lives and where temporary files go
SYSTEM_ROOT_ENV_KEY = 'System' + 'Root'
PLATFORM_TEMP_DIR: Path = (
    Path(tempfile.gettempdir())
    if IS_MACOS or IS_LINUX
    else Path(os.environ.get('TEMP', r'C:\Windows\Temp'))
)
SYSTEM_TEMP_DIR: Path = Path(os.environ.get(SYSTEM_ROOT_ENV_KEY, r'C:\Windows')) / 'Temp'
"""Windows' own temp folder, which is the same for every account."""

# Windows console tools answer in the legacy code page of the system language
COMMAND_ENCODING = 'oem' if IS_WINDOWS else 'utf-8'


#
# Windows APIs
#


class _WindowsSubprocess(Protocol):
    CREATE_NO_WINDOW: int


class _DnsApi(Protocol):
    DnsFlushResolverCache: Callable[[], int]


class _Kernel32(Protocol):
    OpenProcess: Callable[[int, bool, int], int]
    GetExitCodeProcess: Callable[[int, object], int]
    GetProcessTimes: Callable[[int, object, object, object, object], int]
    CloseHandle: Callable[[int], int]


class _Shell32(Protocol):
    IsUserAnAdmin: Callable[[], int]


class _Windll(Protocol):
    kernel32: _Kernel32
    shell32: _Shell32
    LoadLibrary: Callable[[str], _DnsApi]


class _WindowsCtypes(Protocol):
    windll: _Windll


# Typed views of modules whose Windows-only members typeshed omits elsewhere
windows_subprocess = cast('_WindowsSubprocess', subprocess)
windows_ctypes = cast('_WindowsCtypes', ctypes)


#
# Privileges
#


def is_admin() -> bool:
    if IS_MACOS or IS_LINUX:
        return hasattr(os, 'geteuid') and os.geteuid() == 0
    try:
        return bool(windows_ctypes.windll.shell32.IsUserAnAdmin())
    except AttributeError, OSError:
        return False


def use_linux_privileged_helper() -> bool:
    """Whether privileged Linux work goes through the polkit helper."""
    return IS_LINUX and not is_admin()


#
# Commands
#


def _resolve_command(args: Sequence[str]) -> list[str]:
    if not args:
        msg = 'Command must include an executable'
        raise ValueError(msg)
    executable = shutil.which(args[0]) or args[0]
    return [executable, *args[1:]]


def _run_command(
    args: Sequence[str],
    *,
    text: bool,
    timeout: float,
    creationflags: int = 0,
) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
    result = subprocess.run(
        _resolve_command(args),
        capture_output=True,
        text=text,
        encoding=COMMAND_ENCODING if text else None,
        errors='replace' if text else None,
        creationflags=creationflags,
        timeout=timeout,
        check=False,
        shell=False,
    )
    return cast('subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]', result)


def run_binary_command(
    args: Sequence[str],
    *,
    timeout: float,
    creationflags: int = 0,
) -> subprocess.CompletedProcess[bytes]:
    """Run a command without a shell and capture its raw output."""
    return cast(
        'subprocess.CompletedProcess[bytes]',
        _run_command(args, text=False, timeout=timeout, creationflags=creationflags),
    )


def run_text_command(
    args: Sequence[str],
    *,
    timeout: float,
    creationflags: int = 0,
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell and capture its output as text."""
    return cast(
        'subprocess.CompletedProcess[str]',
        _run_command(args, text=True, timeout=timeout, creationflags=creationflags),
    )
