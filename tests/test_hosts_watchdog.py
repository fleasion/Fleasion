"""The Windows watchdog task and the macOS heartbeat that restore the hosts file."""

import base64
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from xml.etree import ElementTree

import pytest

from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.system import host_os, hosts_watchdog, processes
from fleasion.proxy.types import ProxyStartError
from tests.proxy_fakes import attach_runtime


def _watchdog_script() -> str:
    encoded = cast('str', vars(hosts_watchdog)['_WATCHDOG_PS_ENCODED'])
    return base64.b64decode(encoded).decode('utf-16-le')


def test_task_file_is_new_every_time_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system_temp = tmp_path / 'Windows' / 'Temp'
    system_temp.mkdir(parents=True)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os.windows_subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(host_os, 'SYSTEM_TEMP_DIR', system_temp, raising=False)
    task_files: list[Path] = []

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        path = Path(command[command.index('/XML') + 1])
        ElementTree.fromstring(path.read_text(encoding='utf-16'))
        task_files.append(path)
        return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    monkeypatch.setattr(host_os, 'run_binary_command', run)

    hosts_watchdog.upsert_watchdog_task()
    hosts_watchdog.upsert_watchdog_task()

    assert [path.parent for path in task_files] == [system_temp, system_temp]
    assert task_files[0] != task_files[1]
    assert not any(path.exists() for path in task_files)


def test_watchdog_script_treats_the_owner_path_as_plain_text() -> None:
    quote = cast('object', vars(hosts_watchdog).get('_powershell_literal'))

    assert callable(quote)
    assert quote("C:/Ann's $files/x") == "'C:/Ann''s $files/x'"
    owner = str(processes.PROXY_OWNER_PID_FILE).replace('\\', '/')
    assert f"'{owner}'" in _watchdog_script()
    assert f'"{owner}"' not in _watchdog_script()


def test_watchdog_script_edits_the_hosts_file_as_bytes() -> None:
    script = _watchdog_script()

    # Get-Content and WriteAllLines disagree about the encoding, which damages text
    assert 'ReadAllBytes' in script
    assert 'WriteAllBytes' in script
    assert 'WriteAllLines' not in script

    # The script's own pattern, applied the way .NET applies it to Latin-1 text
    match = re.search(r"\[regex\]::Replace\(\$t,'([^']+)',''\)", script)
    assert match is not None
    original = b'127.0.0.1 localhost # caf\xe9\r\n\xef\xbb\xbf# \xd0\x96\n'
    entry = b'127.0.0.1 gamejoin.roblox.com # Fleasion proxy entry'
    dirty = entry + b'\r\n' + original + entry + b'\n' + entry
    cleaned = re.sub(match.group(1), '', dirty.decode('latin-1')).encode('latin-1')
    assert cleaned == original


def test_watchdog_script_checks_that_the_owner_pid_was_not_reused() -> None:
    script = _watchdog_script()

    assert 'StartTime' in script
    assert 'LastWriteTime' in script


def test_watchdog_script_drops_the_reboot_copy_once_it_cleaned_up() -> None:
    """Otherwise the next boot would undo hosts edits made after the crash."""
    assert 'fleasion_hosts_restore.txt' in _watchdog_script()


def _beat(
    monkeypatch: pytest.MonkeyPatch, results: list[bool]
) -> tuple[list[float], list[int], list[str]]:
    """Run one heartbeat per result.

    Returns
    -------
    tuple[list[float], list[int], list[str]]
        The waits, the number of heartbeats before each notice, and the log.
    """
    waits: list[float] = []
    notices: list[int] = []
    logged: list[str] = []
    answers = iter(results)

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout or 0)
            return len(waits) > len(results)

    def log(_category: str, message: str) -> None:
        logged.append(message)

    monkeypatch.setattr(host_os, 'IS_MACOS', True)
    monkeypatch.setattr(
        hosts_watchdog.macos_proxy_helper, 'helper_heartbeat', lambda: next(answers)
    )
    monkeypatch.setattr(hosts_watchdog.log_buffer, 'log', log)

    heartbeat = hosts_watchdog.Heartbeat(lambda: notices.append(len(waits)))
    heartbeat._run(Stop())  # pyright: ignore[reportPrivateUsage]
    return waits, notices, logged


def test_missed_macos_heartbeat_is_retried_before_the_lease_runs_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits, _, _ = _beat(monkeypatch, [True, False, True, True])

    interval = hosts_watchdog.WATCHDOG_INTERVAL
    assert waits[0] == waits[1] == waits[3] == interval
    # The helper gives up after 20 seconds, and a failed request can take two
    assert interval + 2 + waits[2] + 2 < 20


def test_a_lost_macos_helper_is_reported_once_until_it_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down = [False] * 5
    _, notices, logged = _beat(monkeypatch, [True, *down, True, False, False, True, *down])

    # Two failures in a row are not enough for a notice
    assert notices == [4, 13]
    assert sum('answers again' in message for message in logged) == 2


def test_no_notice_when_the_proxy_stops_during_a_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = threading.Event()
    beats: list[bool] = []
    notices: list[bool] = []

    def heartbeat() -> bool:
        beats.append(False)
        if len(beats) == 3:
            stop.set()
        return False

    monkeypatch.setattr(host_os, 'IS_MACOS', True)
    monkeypatch.setattr(hosts_watchdog, 'WATCHDOG_INTERVAL', 0)
    monkeypatch.setattr(hosts_watchdog, '_WATCHDOG_RETRY_INTERVAL', 0)
    monkeypatch.setattr(hosts_watchdog.macos_proxy_helper, 'helper_heartbeat', heartbeat)

    hosts_watchdog.Heartbeat(lambda: notices.append(True))._run(  # pyright: ignore[reportPrivateUsage]
        stop
    )

    assert len(beats) == 3
    assert notices == []


def test_a_lost_macos_helper_reaches_the_app_and_keeps_the_proxy_running() -> None:
    codes: list[ProxyStartError] = []

    def report(code: ProxyStartError, _details: dict[str, object]) -> None:
        codes.append(code)

    master = ProxyMaster.__new__(ProxyMaster)
    attach_runtime(master)
    state = vars(master)
    state.update(_on_proxy_start_error=report, _running=True)

    cast('hosts_watchdog.Heartbeat', state['_heartbeat']).on_helper_lost()

    assert codes == [ProxyStartError.MACOS_HELPER_LOST]
    assert master.is_running
