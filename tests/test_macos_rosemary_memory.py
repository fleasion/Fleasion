"""Managed macOS Rosemary process lifecycle and external Rust memory access."""

from __future__ import annotations

import os
import sys
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from libfleasion.keyscan import Secrets

from fleasion.utils.macos.rosemary import memory

if TYPE_CHECKING:
    from pathlib import Path


def test_process_launch_does_not_require_custom_rosemary_ipc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def spawn(argv: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append({'argv': argv, **kwargs})
        return SimpleNamespace(pid=4923, poll=lambda: None)

    monkeypatch.setattr(memory.subprocess, 'Popen', spawn)
    env = os.environ.copy()
    session = memory.launch_managed_process(['rosemary', 'run', '--native', '/Applications/Roblox.app'], env=env)
    assert session.process.pid == 4923
    assert calls[0]['argv'] == ['rosemary', 'run', '--native', '/Applications/Roblox.app']
    assert calls[0]['env'] == env
    assert calls[0]['start_new_session'] is True
    assert calls[0]['stderr'] == memory.subprocess.PIPE
    assert calls[0]['stdout'] == memory.subprocess.PIPE
    assert 'pass_fds' not in calls[0]
    assert 'FLEASION_ROSEMARY_IPC_FD' not in calls[0]['env']


def test_real_child_is_owned_without_any_inherited_memory_socket() -> None:
    session = memory.launch_managed_process(
        [sys.executable, '-c', 'import time;time.sleep(0.1)'], env=os.environ.copy()
    )
    assert session.process.pid > 0
    assert session.process.wait(timeout=3) == 0
    assert not session.running


def test_managed_pid_is_only_externally_scanned_for_its_client_random(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = 5321
    seen: list[tuple[int, bytes, object]] = []
    expected = {b'\xa1' * 32: Secrets({'CLIENT_RANDOM': b'abc'})}
    token = SimpleNamespace(is_set=lambda: False)
    session = SimpleNamespace(running=True, process=SimpleNamespace(pid=pid, poll=lambda: None))
    monkeypatch.setattr(memory, 'active_session', lambda: session)

    def scan(
        scanned_pid: int, *, client_random: bytes, stop: object, threads: int, resident_only: bool
    ) -> dict[bytes, Secrets]:
        assert threads == 1
        assert not resident_only
        seen.append((scanned_pid, client_random, stop))
        return expected

    monkeypatch.setattr(memory, 'scan_rosemary', scan)
    assert memory.scan_active(client_random=b'\xa1' * 32, stop=token) == expected  # type: ignore[arg-type]
    assert seen == [(pid, b'\xa1' * 32, token)]


def test_does_not_scan_unowned_process_or_when_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory, 'active_session', lambda: None)
    monkeypatch.setattr(memory, 'scan_rosemary', lambda *_a, **_kw: pytest.fail('unowned PID'))
    assert memory.scan_active(client_random=b'\xb1' * 32) == {}
    session = SimpleNamespace(running=True, process=SimpleNamespace(pid=5321))
    monkeypatch.setattr(memory, 'active_session', lambda: session)
    assert memory.scan_active(client_random=b'\xb1' * 32, stop=SimpleNamespace(is_set=lambda: True)) == {}  # type: ignore[arg-type]


def test_access_probe_uses_owned_process_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    session = SimpleNamespace(running=True, process=SimpleNamespace(pid=2363))
    monkeypatch.setattr(memory, 'rosemary_memory_ready', lambda pid: seen.append(pid) or True)
    memory.verify_access(session)
    assert seen == [2363]


def test_access_probe_refuses_uninspectable_process(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SimpleNamespace(running=True, process=SimpleNamespace(pid=2363))
    monkeypatch.setattr(memory, 'rosemary_memory_ready', lambda _pid: False)
    with pytest.raises(OSError, match='no inspectable private memory'):
        memory.verify_access(session)
    session.running = False
    with pytest.raises(OSError, match='exited'):
        memory.verify_access(session)


def test_access_probe_names_an_exit_that_happens_during_the_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SimpleNamespace(running=True, process=SimpleNamespace(pid=2363))

    def exit_during_probe(_pid: int) -> bool:
        session.running = False
        return False

    monkeypatch.setattr(memory, 'rosemary_memory_ready', exit_during_probe)
    with pytest.raises(OSError, match='exited before its memory'):
        memory.verify_access(session)  # type: ignore[arg-type]


def test_shutdown_only_terminates_owned_managed_process(monkeypatch: pytest.MonkeyPatch) -> None:
    class Session:
        def __init__(self) -> None:
            self.process = SimpleNamespace(pid=8543, poll=lambda: None, wait=lambda *, timeout: 0)
            self.closed = False

        @property
        def running(self) -> bool:
            return self.process.poll() is None

        def close(self) -> None:
            self.closed = True

    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(memory.os, 'killpg', lambda pid, sig: calls.append((pid, sig)))
    first = Session()
    memory.set_active_session(first)  # type: ignore[arg-type]
    memory.shutdown_active_session(terminate=False)
    assert first.closed
    assert calls == []
    second = Session()
    memory.set_active_session(second)  # type: ignore[arg-type]
    memory.shutdown_active_session(terminate=True)
    assert second.closed
    assert calls == [(8543, memory.signal.SIGTERM)]
    assert memory.active_session() is None


def test_shutdown_escalates_only_owned_process_group_after_sigterm_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop a hung managed Rosemary guest without leaving a detached process."""
    calls: list[tuple[int, int]] = []
    state = {'killed': False}

    class Session:
        def __init__(self) -> None:
            self.process = SimpleNamespace(pid=9143, poll=self.poll, wait=self.wait)

        def poll(self) -> int | None:
            return 0 if state['killed'] else None

        @property
        def running(self) -> bool:
            return self.poll() is None

        def close(self) -> None:
            return

        def wait(self, *, timeout: float) -> int:
            assert timeout == 2
            if not state['killed']:
                raise memory.subprocess.TimeoutExpired('rosemary', timeout)
            return -9

    def signal_group(pid: int, signum: int) -> None:
        calls.append((pid, signum))
        if signum == memory.signal.SIGKILL:
            state['killed'] = True

    monkeypatch.setattr(memory.os, 'killpg', signal_group)
    memory.set_active_session(Session())  # type: ignore[arg-type]
    memory.shutdown_active_session(terminate=True)
    assert calls == [(9143, memory.signal.SIGTERM), (9143, memory.signal.SIGKILL)]
    assert memory.active_session() is None


def test_owned_session_cleanup_registration_is_lazy_and_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    registrations: list[object] = []
    monkeypatch.setattr(memory, '_cleanup_registered', threading.Event())
    monkeypatch.setattr(memory.atexit, 'register', lambda fn: registrations.append(fn))
    memory.set_active_session(None)
    assert registrations == []
    session = SimpleNamespace(running=False, process=SimpleNamespace(pid=8765), close=lambda: None)
    memory.set_active_session(session)
    memory.set_active_session(session)
    assert registrations == [memory.shutdown_active_session]
    memory.shutdown_active_session(terminate=False)


def test_native_scanner_failure_is_not_silently_reported_as_missing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SimpleNamespace(running=True, process=SimpleNamespace(pid=8214))
    monkeypatch.setattr(memory, 'active_session', lambda: session)
    monkeypatch.setattr(
        memory, 'scan_rosemary',
        lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError('Mach task denied')),
    )
    with pytest.raises(PermissionError, match='Mach task denied'):
        memory.scan_active(client_random=b'\xb5' * 32)
