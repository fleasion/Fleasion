"""Finding, closing and replacing other running copies of Fleasion."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QSharedMemory

from fleasion.app import process_control, restart_handoff, single_instance

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_TASKLIST = """\
"System Idle Process","0","Services","0","8 K"
"Fleasion-v2.5.1-Windows.exe","100","Console","1","90,000 K"
"Fleasion-v2.4.9-Windows.exe","200","Console","1","90,000 K"
"fleasion.exe","300","Console","1","90,000 K"
"notes about Fleasion.exe","400","Console","1","9,000 K"
"pythonw.exe","500","Console","1","9,000 K"
"""


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Pretend to be PID 100 on Windows, and collect the commands that are run."""
    commands: list[list[str]] = []

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, _TASKLIST if 'tasklist' in args[0] else '', '')

    def nothing_answers(_payload: str, _timeout_ms: int) -> bool:
        return False

    monkeypatch.setattr(process_control.sys, 'platform', 'win32')
    monkeypatch.setattr(process_control.sys, 'executable', '/apps/Fleasion-v2.5.1-Windows.exe')
    monkeypatch.setattr(process_control.os, 'getpid', lambda: 100)
    monkeypatch.setattr(process_control.subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(process_control, 'resolve_executable', str)
    monkeypatch.setattr(process_control, 'run_trusted_text_command', run)
    monkeypatch.setattr(process_control, 'send_running_instance_command', nothing_answers)
    return commands


@pytest.fixture
def own_lock_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Use a lock of the test's own, never the one a real Fleasion holds."""
    key = f'FleasionTest-{secrets.token_hex(8)}'
    monkeypatch.setattr(single_instance, 'SINGLE_INSTANCE_KEY', key)
    monkeypatch.setattr(single_instance.single_instance_state, 'shared_memory', None)
    monkeypatch.setattr(single_instance.single_instance_state, 'control_server', None)
    monkeypatch.setattr(single_instance, '_other_fleasion_pids', lambda: [1234])
    yield key
    if (lock := single_instance.single_instance_state.shared_memory) is not None:
        lock.detach()

    # The last one to detach also removes a lock left behind by a crash
    leftover = QSharedMemory(key)
    if leftover.attach():
        leftover.detach()


#
# Finding other copies
#


def _no_wait(_seconds: float) -> None:
    return None


@pytest.mark.usefixtures('windows')
def test_another_version_counts_as_another_copy_on_windows() -> None:
    assert process_control.other_fleasion_pids() == [200, 300]


def test_a_copy_run_by_pythonw_never_matches_other_python_programs(
    monkeypatch: pytest.MonkeyPatch, windows: list[list[str]]
) -> None:
    processes = [
        {'ProcessId': 500, 'CommandLine': r'C:\Python\pythonw.exe C:\tools\backup.pyw'},
        {'ProcessId': 600, 'CommandLine': r'C:\Python\pythonw.exe -m fleasion'},
    ]

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        windows.append(args)
        output = _TASKLIST if 'tasklist' in args[0] else json.dumps(processes)
        return subprocess.CompletedProcess(args, 0, output, '')

    monkeypatch.setattr(process_control, 'run_trusted_text_command', run)
    monkeypatch.setattr(process_control.sys, 'executable', '/python/pythonw.exe')

    assert process_control.other_fleasion_pids() == [600]
    assert 'pythonw.exe' in windows[-1][-1]


def test_a_renamed_copy_is_asked_to_quit_and_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    def answer(payload: str, _timeout_ms: int) -> bool:
        # Quitting takes the other copy until the third time it's asked
        sent.append(payload)
        return len(sent) < 3

    monkeypatch.setattr(process_control, 'other_fleasion_pids', list)
    monkeypatch.setattr(process_control, 'send_running_instance_command', answer)
    monkeypatch.setattr(process_control.time, 'sleep', _no_wait)

    process_control.kill_other_fleasion_instances()

    assert sent == ['quit\n', '', '']


def test_killed_copies_are_waited_for_as_they_hold_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed: list[int] = []
    looks_until_gone = [3]

    def running() -> list[int]:
        if killed:
            looks_until_gone[0] -= 1
        return [1234] if looks_until_gone[0] > 0 else []

    def nothing_answers(_payload: str, _timeout_ms: int) -> bool:
        return False

    monkeypatch.setattr(process_control, 'other_fleasion_pids', running)
    monkeypatch.setattr(process_control, 'send_running_instance_command', nothing_answers)
    monkeypatch.setattr(process_control, '_terminate_other_fleasion_pid', killed.append)
    monkeypatch.setattr(process_control.time, 'sleep', _no_wait)

    process_control.kill_other_fleasion_instances()

    assert killed == [1234]
    assert looks_until_gone == [0]


#
# The single-instance lock
#


def test_the_lock_is_claimed_once_the_other_copy_is_gone(own_lock_key: str) -> None:
    other = QSharedMemory(own_lock_key)
    assert other.create(1)

    already_exists = QSharedMemory.SharedMemoryError.AlreadyExists
    assert single_instance.claim_single_instance() == already_exists
    assert single_instance.single_instance_state.shared_memory is None

    other.detach()
    assert (
        single_instance.claim_single_instance() == QSharedMemory.SharedMemoryError.NoError
    )
    assert single_instance.single_instance_state.shared_memory is not None


def test_a_copy_started_beside_another_can_restart_once_that_one_is_gone(
    own_lock_key: str,
) -> None:
    other = QSharedMemory(own_lock_key)
    assert other.create(1)
    assert not restart_handoff.suspend_single_instance_for_handoff(())

    other.detach()
    assert restart_handoff.suspend_single_instance_for_handoff(())

    # The slot is free for the replacement
    replacement = QSharedMemory(own_lock_key)
    assert replacement.create(1)


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows never leaves a lock behind')
@pytest.mark.parametrize('unrelated_pids', [[], [1234]])
def test_a_leftover_lock_is_cleared_unless_an_unrelated_copy_runs(
    unrelated_pids: list[int],
    own_lock_key: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = (
        'import os, sys; from PySide6.QtCore import QSharedMemory; '
        'lock = QSharedMemory(sys.argv[1]); assert lock.create(1); os._exit(0)'
    )
    subprocess.run([sys.executable, '-c', script, own_lock_key], check=True)
    pid, launcher_pid = os.getpid(), 4321

    def marker(_token: str, _phase: str, **_kwargs: object) -> int:
        return pid

    def aborted(*_args: object, **_kwargs: object) -> bool:
        return True

    monkeypatch.setattr(restart_handoff, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(restart_handoff, 'wait_for_restart_marker', marker)
    monkeypatch.setattr(restart_handoff, 'abort_restart_child_and_wait', aborted)
    monkeypatch.setattr(single_instance, '_other_fleasion_pids', lambda: [pid, launcher_pid, *unrelated_pids])
    monkeypatch.setattr(single_instance.single_instance_state, 'handed_over', False)

    restarted = restart_handoff.run_restart_handoff_parent(
        'a' * 32, launcher_pid, is_launcher_alive=lambda: False, terminate_launcher=lambda: None
    )

    assert restarted is not bool(unrelated_pids)


def test_an_elevated_copy_counts_as_another_copy_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    denied = QSharedMemory.SharedMemoryError.PermissionDenied

    monkeypatch.setattr(single_instance.sys, 'platform', 'win32')
    assert single_instance.is_held_by_another_instance(denied)

    monkeypatch.setattr(single_instance.sys, 'platform', 'linux')
    assert not single_instance.is_held_by_another_instance(denied)
    assert single_instance.is_held_by_another_instance(
        QSharedMemory.SharedMemoryError.AlreadyExists
    )
