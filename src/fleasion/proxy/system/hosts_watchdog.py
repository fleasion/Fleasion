"""A Windows scheduled task that restores the hosts file if Fleasion is killed.

While the proxy runs, the task is kept scheduled a short time ahead and pushed
forward before it can fire. A force-killed process stops pushing it, so the
task fires and strips the proxy entries.

StartWhenAvailable is off in the task XML, so a deadline that passes while the
PC is off (power loss, BSOD) never fires on the next boot. The reboot-time
PendingFileRename guard handles that case, and the next Fleasion launch
deletes any stale watchdog task.
"""

from __future__ import annotations

import base64
import contextlib
import os
import re
import subprocess
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final

from fleasion.utils import log_buffer
from fleasion.utils.macos import proxy_helper as macos_proxy_helper

from . import host_os, hosts_file, processes

if TYPE_CHECKING:
    from collections.abc import Callable

_WATCHDOG_TASK_NAME = 'Fleasion-HostsWatchdog'
_WATCHDOG_LOOKAHEAD = 30  # seconds ahead the task is scheduled
WATCHDOG_INTERVAL = 10  # seconds between watchdog refreshes
_WATCHDOG_RETRY_INTERVAL = 2
"""Seconds until a failed refresh is tried again, before the 20-second lease ends."""
_FAILURES_BEFORE_NOTICE: Final = 3
"""Heartbeats that fail in a row before the user is told, since a single one often recovers."""
_WATCHDOG_SCHTASKS_TIMEOUT = 20
_SCHTASKS_EXE = str(
    Path(os.environ.get(host_os.SYSTEM_ROOT_ENV_KEY, r'C:\Windows')) / 'System32' / 'schtasks.exe'
)


def _powershell_literal(text: str) -> str:
    """Quote *text* as a plain string for PowerShell."""
    # PowerShell also ends a string at the typographic single quotes
    escaped = re.sub(r"(['\u2018\u2019\u201a\u201b])", r'\1\1', text)
    return f"'{escaped}'"


# PowerShell command that strips Fleasion entries from the hosts file and
# flushes DNS.  Encoded as UTF-16-LE base64 to avoid XML/shell-escaping pain.
#
# Guarded by a PID check: if a Fleasion process is still alive and owns the
# proxy (PID file present + process running), the script exits without touching
# the hosts file.  This prevents two failure modes:
#   1. Kill-and-replace: old instance's task fires after new instance wrote hosts.
#   2. Slow-machine false-fire: AV delays schtasks long enough that the task's
#      trigger time passes before the next refresh updates it.
# Windows reuses PIDs, so a process that started after the file was written is
# not the owner.
#
# The hosts file is edited as Latin-1, which maps every byte to one character
# and back, so text in any encoding survives.
#
# Once the entries are gone, the copy meant for the next boot goes too.  It would
# undo any later edit to the hosts file.
#
# The PID file path is embedded literally (not via $env:TEMP) because this
# script runs as SYSTEM whose %TEMP% is C:\Windows\Temp, not the user's folder.
_pid_path_ps = _powershell_literal(str(processes.PROXY_OWNER_PID_FILE).replace('\\', '/'))
_WATCHDOG_PS_CMD = (
    f'$pp={_pid_path_ps};'
    '$alive=$false;'
    'if(Test-Path -LiteralPath $pp){'
    'try{$fpid=[int](Get-Content -LiteralPath $pp -Raw);'
    '$p=Get-Process -Id $fpid -ErrorAction SilentlyContinue;'
    '$written=(Get-Item -LiteralPath $pp).LastWriteTime.AddSeconds(2);'
    'if($p -and $p.StartTime -le $written){$alive=$true}}catch{}};'
    'if(-not $alive){'
    '$d="$env:SystemRoot/System32/drivers/etc";$f="$d/hosts";'
    'try{$e=[System.Text.Encoding]::GetEncoding(28591);'
    '$o=$e.GetString([System.IO.File]::ReadAllBytes($f));$t=$o;'
    r"$t=[regex]::Replace($t,'(?m)^[^\n]*# Fleasion proxy entry[^\n]*\n?','');"
    'if($t -cne $o){[System.IO.File]::WriteAllBytes($f,$e.GetBytes($t))};'
    f'Remove-Item -LiteralPath "$d/{hosts_file.REBOOT_HOSTS_COPY_NAME}" '
    '-ErrorAction SilentlyContinue}catch{};'
    "Start-Process 'ipconfig.exe' '/flushdns' -NoNewWindow -Wait}"
)
_WATCHDOG_PS_ENCODED: str = base64.b64encode(_WATCHDOG_PS_CMD.encode('utf-16-le')).decode('ascii')


#
# Scheduled task
#


def _build_watchdog_xml(run_at: datetime) -> str:
    """Build a Task Scheduler XML document for a once-off task at *run_at*."""
    boundary = run_at.strftime('%Y-%m-%dT%H:%M:%S')
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Fleasion hosts watchdog: restores hosts file if Fleasion exits without cleanup</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{boundary}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT1M</ExecutionTimeLimit>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
  </Settings>
  <Actions>
    <Exec>
      <Command>powershell.exe</Command>
      <Arguments>-NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand {_WATCHDOG_PS_ENCODED}</Arguments>
    </Exec>
  </Actions>
</Task>"""


def _write_watchdog_xml() -> Path:
    """Write the task definition to a new file in Windows' own temp folder."""
    run_at = datetime.now(UTC).astimezone() + timedelta(seconds=_WATCHDOG_LOOKAHEAD)
    fd, raw_path = tempfile.mkstemp(
        prefix='fleasion_watchdog_', suffix='.xml', dir=host_os.SYSTEM_TEMP_DIR
    )
    with os.fdopen(fd, 'w', encoding='utf-16') as handle:
        handle.write(_build_watchdog_xml(run_at))
    return Path(raw_path)


def _watchdog_create_command(task_xml: Path) -> list[str]:
    return [
        _SCHTASKS_EXE,
        '/create',
        '/TN',
        _WATCHDOG_TASK_NAME,
        '/XML',
        str(task_xml),
        '/RU',
        'SYSTEM',
        '/F',
    ]


def upsert_watchdog_task() -> None:
    """Create (or replace) the watchdog task to fire _WATCHDOG_LOOKAHEAD seconds from now."""
    if not host_os.IS_WINDOWS:
        return
    task_xml: Path | None = None
    try:
        task_xml = _write_watchdog_xml()
        result = host_os.run_binary_command(
            _watchdog_create_command(task_xml),
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=_WATCHDOG_SCHTASKS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        log_buffer.log(
            'Watchdog',
            f'schtasks timed out after {_WATCHDOG_SCHTASKS_TIMEOUT}s while creating '
            f'{_WATCHDOG_TASK_NAME}; Task Scheduler or security software may be slow/blocking it',
        )
        return
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Watchdog', f'Could not upsert watchdog task (non-fatal): {exc}')
        return
    finally:
        if task_xml is not None:
            with contextlib.suppress(OSError):
                task_xml.unlink()
    if result.returncode != 0:
        output = result.stderr or result.stdout or b''
        err = output.decode(host_os.COMMAND_ENCODING, errors='replace').strip()
        log_buffer.log('Watchdog', f'schtasks returned non-zero ({result.returncode}): {err}')


def delete_watchdog_task() -> None:
    """Delete the watchdog task if it exists.  Safe to call even if absent."""
    if not host_os.IS_WINDOWS:
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        result = host_os.run_binary_command(
            [_SCHTASKS_EXE, '/delete', '/TN', _WATCHDOG_TASK_NAME, '/F'],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=_WATCHDOG_SCHTASKS_TIMEOUT,
        )
        if result.returncode == 0:
            log_buffer.log('Watchdog', 'Task deleted (clean exit)')


#
# Heartbeat
#


class Heartbeat:
    """Keep the crash guard armed while the proxy runs.

    Windows pushes the scheduled task forward; macOS pings its privileged
    helper, which restores the hosts file itself once the pings stop.
    """

    def __init__(self, on_helper_lost: Callable[[], None]) -> None:
        self.on_helper_lost = on_helper_lost
        """Called on the heartbeat thread, once each time the macOS helper stops answering."""

        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        stop = self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(stop,), daemon=True, name='fleasion-watchdog'
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the heartbeat and delete the scheduled task."""
        if self._stop is not None:
            self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        delete_watchdog_task()

    def _run(self, stop: threading.Event) -> None:
        delay = WATCHDOG_INTERVAL
        failures = 0
        while not stop.wait(delay):
            if not host_os.IS_MACOS:
                upsert_watchdog_task()
                continue

            if macos_proxy_helper.helper_heartbeat():
                if failures:
                    log_buffer.log('ProxyHelper', 'macOS proxy helper answers again')
                delay = WATCHDOG_INTERVAL
                failures = 0
                continue

            # A proxy that is shutting down no longer needs its helper
            if stop.is_set():
                return
            delay = _WATCHDOG_RETRY_INTERVAL
            failures += 1
            log_buffer.log('ProxyHelper', 'macOS proxy helper heartbeat failed')
            if failures == _FAILURES_BEFORE_NOTICE:
                self.on_helper_lost()
