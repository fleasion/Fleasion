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
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fleasion.utils import log_buffer
from fleasion.utils.macos import proxy_helper as macos_proxy_helper

from . import host_os, processes

_WATCHDOG_TASK_NAME = 'Fleasion-HostsWatchdog'
_WATCHDOG_LOOKAHEAD = 30  # seconds ahead the task is scheduled
WATCHDOG_INTERVAL = 10  # seconds between watchdog refreshes
_WATCHDOG_SCHTASKS_TIMEOUT = 20
_WATCHDOG_TASK_XML = host_os.PLATFORM_TEMP_DIR / 'fleasion_watchdog_task.xml'
_SCHTASKS_EXE = str(
    Path(os.environ.get(host_os.SYSTEM_ROOT_ENV_KEY, r'C:\Windows')) / 'System32' / 'schtasks.exe'
)

# PowerShell command that strips Fleasion entries from the hosts file and
# flushes DNS.  Encoded as UTF-16-LE base64 to avoid XML/shell-escaping pain.
#
# Guarded by a PID check: if a Fleasion process is still alive and owns the
# proxy (PID file present + process running), the script exits without touching
# the hosts file.  This prevents two failure modes:
#   1. Kill-and-replace: old instance's task fires after new instance wrote hosts.
#   2. Slow-machine false-fire: AV delays schtasks long enough that the task's
#      trigger time passes before the next refresh updates it.
#
# The PID file path is embedded literally (not via $env:TEMP) because this
# script runs as SYSTEM whose %TEMP% is C:\Windows\Temp, not the user's folder.
_pid_path_ps = str(processes.PROXY_OWNER_PID_FILE).replace('\\', '/')
_WATCHDOG_PS_CMD = (
    f'$pp="{_pid_path_ps}";'
    '$alive=$false;'
    'if(Test-Path $pp){'
    'try{$fpid=[int](Get-Content $pp -Raw);'
    'if(Get-Process -Id $fpid -ErrorAction SilentlyContinue){$alive=$true}}catch{}};'
    'if(-not $alive){'
    '$f="$env:SystemRoot/System32/drivers/etc/hosts";'
    "[System.IO.File]::WriteAllLines($f,((Get-Content $f)|Where-Object{$_ -notmatch '# Fleasion proxy entry'}));"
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


def _watchdog_create_command() -> list[str]:
    run_at = datetime.now(UTC).astimezone() + timedelta(seconds=_WATCHDOG_LOOKAHEAD)
    _WATCHDOG_TASK_XML.write_text(_build_watchdog_xml(run_at), encoding='utf-16')
    return [
        _SCHTASKS_EXE,
        '/create',
        '/TN',
        _WATCHDOG_TASK_NAME,
        '/XML',
        str(_WATCHDOG_TASK_XML),
        '/RU',
        'SYSTEM',
        '/F',
    ]


def upsert_watchdog_task() -> None:
    """Create (or replace) the watchdog task to fire _WATCHDOG_LOOKAHEAD seconds from now."""
    if not host_os.IS_WINDOWS:
        return
    try:
        result = host_os.run_binary_command(
            _watchdog_create_command(),
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=_WATCHDOG_SCHTASKS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        log_buffer.log(
            'Watchdog',
            f'schtasks timed out after {_WATCHDOG_SCHTASKS_TIMEOUT}s while creating '
            f'{_WATCHDOG_TASK_NAME}; Task Scheduler or security software may be slow/blocking it. '
            f'XML: {_WATCHDOG_TASK_XML}',
        )
        return
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Watchdog', f'Could not upsert watchdog task (non-fatal): {exc}')
        return
    if result.returncode != 0:
        err = (result.stderr or result.stdout or b'').decode('utf-8', errors='replace').strip()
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
    with contextlib.suppress(OSError):
        _WATCHDOG_TASK_XML.unlink(missing_ok=True)


#
# Heartbeat
#


class Heartbeat:
    """Keep the crash guard armed while the proxy runs.

    Windows pushes the scheduled task forward; macOS pings its privileged
    helper, which restores the hosts file itself once the pings stop.
    """

    def __init__(self) -> None:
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

    @staticmethod
    def _run(stop: threading.Event) -> None:
        while not stop.wait(WATCHDOG_INTERVAL):
            if host_os.IS_MACOS and not macos_proxy_helper.helper_heartbeat():
                log_buffer.log('ProxyHelper', 'macOS proxy helper heartbeat failed')
            elif not host_os.IS_MACOS:
                upsert_watchdog_task()
