"""Processes the proxy needs to know about: its owner, and what holds a port."""

from __future__ import annotations

import contextlib
import csv
import ctypes
import ipaddress
import json
import os
import re
import shlex
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import TypedDict

from fleasion.utils.formats.json_types import as_object_list, is_object_dict

from . import host_os

_UNSPECIFIED_IPV4 = str(ipaddress.IPv4Address(0))


class _PortListener(TypedDict):
    pid: int
    process_name: str
    local_address: str


# Tracks which elevated Fleasion PID currently owns the proxy/hosts/watchdog.
# Other instances check this on startup to avoid disturbing a live proxy.
PROXY_OWNER_PID_FILE = host_os.PLATFORM_TEMP_DIR / 'fleasion_proxy_owner.pid'

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_FILETIME_UNIX_EPOCH_SECONDS = 11_644_473_600
"""Seconds between 1601, where Windows starts counting, and 1970."""
_START_TIME_TOLERANCE_SECONDS = 60
"""Allows for rounding, and for the system clock being corrected while the owner runs."""
_ELAPSED_TIME_RE = re.compile(r'(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)')
"""Matches ``[[days-]hours:]minutes:seconds``, which ``ps`` prints in every language."""


#
# Proxy owner
#


def _pid_is_alive(pid: int) -> bool:
    """Return True if the process with *pid* is still running."""
    if not host_os.IS_WINDOWS:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        else:
            return True

    still_active = 259
    inherit_handle = False
    handle = host_os.windows_ctypes.windll.kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION,
        inherit_handle,
        pid,
    )
    if not handle:
        return False
    try:
        code = ctypes.c_ulong(0)
        host_os.windows_ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == still_active
    finally:
        host_os.windows_ctypes.windll.kernel32.CloseHandle(handle)


def _windows_process_start_time(pid: int) -> float | None:
    kernel32 = host_os.windows_ctypes.windll.kernel32
    inherit_handle = False
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, inherit_handle, pid)
    if not handle:
        return None

    # Other modules declare this function too, and ctypes refuses any other type
    created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
    try:
        succeeded = kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
    finally:
        kernel32.CloseHandle(handle)
    if not succeeded:
        return None
    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
    return ticks / 10**7 - _FILETIME_UNIX_EPOCH_SECONDS


def _process_start_time(pid: int) -> float | None:
    """Return when a process started, in Unix time, or None if that is unknown."""
    if host_os.IS_WINDOWS:
        return _windows_process_start_time(pid)

    try:
        result = host_os.run_text_command(['ps', '-o', 'etime=', '-p', str(pid)], timeout=5)
    except OSError, subprocess.SubprocessError:
        return None
    match = _ELAPSED_TIME_RE.fullmatch(result.stdout.strip())
    if match is None:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return time.time() - (((days * 24 + hours) * 60 + minutes) * 60 + seconds)


def other_proxy_owner_alive() -> bool:
    """Return True if another elevated Fleasion instance currently owns the proxy.

    Checked at startup so we never delete another instance's watchdog or
    hosts entries while it is still running.
    """
    try:
        pid = int(PROXY_OWNER_PID_FILE.read_text().strip())
        recorded_at = PROXY_OWNER_PID_FILE.stat().st_mtime
    except OSError, ValueError:
        return False
    if pid == os.getpid() or not _pid_is_alive(pid):
        return False

    # Process IDs get reused, and the owner was running before it wrote the file
    started_at = _process_start_time(pid)
    return started_at is None or started_at <= recorded_at + _START_TIME_TOLERANCE_SECONDS


#
# Port listeners
#


def extract_exe_from_command(command: str) -> Path | None:
    """Extract an executable path from a registry shell/open command string."""
    if not command:
        return None

    cmd = command.replace('\x00', '').strip()
    if not cmd:
        return None

    match = re.match(r'(.+?\.exe)(?:["\s]|$)', cmd, re.IGNORECASE)
    if match:
        exe_path = match.group(1).strip('"')
    else:
        try:
            parts = shlex.split(cmd, posix=False)
        except ValueError:
            parts = []
        exe_path = parts[0].strip('"') if parts else cmd.split()[0]

    if not exe_path:
        return None
    return Path(exe_path)


def _get_process_name_from_pid(pid: int) -> str:
    """Resolve a PID to process name using tasklist."""
    try:
        result = host_os.run_text_command(
            ['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=5,
        )
    except OSError, subprocess.SubprocessError:
        return 'Unknown'

    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.upper().startswith('INFO:'):
            return 'Unknown'
        with contextlib.suppress(csv.Error, StopIteration):
            row = next(csv.reader([line]))
            if row and row[0]:
                return row[0].strip()
    return 'Unknown'


def _list_port_listeners_powershell(port: int) -> list[_PortListener]:
    """Return listening process info for a TCP port via Get-NetTCPConnection."""
    ps_cmd = (
        f'$rows=Get-NetTCPConnection -State Listen -LocalPort {port} -ErrorAction SilentlyContinue | '
        'ForEach-Object { '
        '$p=Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; '
        '[PSCustomObject]@{ '
        'LocalAddress=$_.LocalAddress; '
        'PID=$_.OwningProcess; '
        "ProcessName=$(if($p){$p.ProcessName}else{'Unknown'}) "
        '} '
        '}; '
        'if($rows){$rows | ConvertTo-Json -Compress}'
    )
    try:
        result = host_os.run_text_command(
            ['powershell', '-NoProfile', '-Command', ps_cmd],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=6,
        )
    except OSError, subprocess.SubprocessError:
        return []

    if result.returncode != 0:
        return []

    payload = (result.stdout or '').strip()
    if not payload:
        return []

    try:
        parsed: object = json.loads(payload)
    except json.JSONDecodeError:
        return []

    # PowerShell prints a lone object instead of a one-element list
    rows = as_object_list(parsed) or [parsed]
    listeners: list[_PortListener] = []
    for row_value in rows:
        if not is_object_dict(row_value):
            continue
        row = row_value
        try:
            raw_pid = row.get('PID', 0)
            pid = int(raw_pid) if isinstance(raw_pid, int | str | bytes) else 0
        except ValueError:
            pid = 0
        if pid <= 0:
            continue

        process_name = str(row.get('ProcessName') or 'Unknown').strip() or 'Unknown'
        local_address = (
            str(row.get('LocalAddress') or _UNSPECIFIED_IPV4).strip() or _UNSPECIFIED_IPV4
        )
        listeners.append(
            {
                'pid': pid,
                'process_name': process_name,
                'local_address': local_address,
            }
        )
    return listeners


def _list_port_listeners_netstat(port: int) -> list[_PortListener]:
    """Fallback listener lookup using netstat + tasklist."""
    try:
        result = host_os.run_text_command(
            ['netstat', '-aon', '-p', 'tcp'],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=6,
        )
    except OSError, subprocess.SubprocessError:
        return []

    listeners: list[_PortListener] = []
    suffix = f':{port}'
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 5:
            continue

        proto, local_addr, _, state, pid_text = parts[:5]
        if proto.upper() != 'TCP' or state.upper() != 'LISTENING':
            continue
        if not (local_addr.endswith((suffix, f']{suffix}'))):
            continue

        try:
            pid = int(pid_text)
        except ValueError:
            continue

        local_address = local_addr
        if local_addr.startswith('['):
            # [::]:443 -> [::]
            local_address = local_addr.rsplit(']:', 1)[0] + ']'
        elif ':' in local_addr:
            # 0.0.0.0:443 -> 0.0.0.0
            local_address = local_addr.rsplit(':', 1)[0]

        listeners.append(
            {
                'pid': pid,
                'process_name': _get_process_name_from_pid(pid),
                'local_address': local_address,
            }
        )

    return listeners


def list_port_listeners(port: int) -> list[_PortListener]:
    """Return unique listener records for a TCP port."""
    if host_os.IS_MACOS or host_os.IS_LINUX:
        try:
            result = host_os.run_text_command(
                ['lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN'],
                timeout=6,
            )
        except OSError, subprocess.SubprocessError:
            result = None

        listeners: list[_PortListener] = []
        if result is not None and result.returncode == 0:
            for raw_line in result.stdout.splitlines()[1:]:
                parts = raw_line.split()
                if len(parts) < 9:
                    continue
                try:
                    pid = int(parts[1])
                except ValueError:
                    continue
                local_address = parts[8].rsplit('->', 1)[0]
                if ':' in local_address:
                    local_address = local_address.rsplit(':', 1)[0]
                listeners.append(
                    {
                        'pid': pid,
                        'process_name': parts[0],
                        'local_address': local_address or _UNSPECIFIED_IPV4,
                    }
                )
    else:
        listeners = _list_port_listeners_powershell(port)
        if not listeners:
            listeners = _list_port_listeners_netstat(port)

    unique: list[_PortListener] = []
    seen: set[tuple[int, str, str]] = set()
    for entry in listeners:
        pid = int(entry.get('pid', 0) or 0)
        process_name = str(entry.get('process_name') or 'Unknown').strip() or 'Unknown'
        local_address = (
            str(entry.get('local_address') or _UNSPECIFIED_IPV4).strip() or _UNSPECIFIED_IPV4
        )
        key = (pid, process_name.lower(), local_address)
        if key in seen:
            continue
        seen.add(key)
        unique.append(
            {
                'pid': pid,
                'process_name': process_name,
                'local_address': local_address,
            }
        )

    unique.sort(key=lambda x: (x['pid'], x['process_name'].lower(), x['local_address']))
    return unique
