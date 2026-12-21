"""Managed Rosemary captures bounded output without exposing Roblox credentials."""

from __future__ import annotations

import os
import signal
import sys
import threading

import pytest

from fleasion.utils.macos.rosemary import diagnostics
from fleasion.utils.macos.rosemary import memory


def test_sanitizer_preserves_crash_reason_without_logging_ticket() -> None:
    raw = (
        b'rosemary: dyld: Library not loaded: /missing/libfakedependency.dylib\n'
        b'launch arg: -protocolString roblox-player:1+launchmode:app+'
        b'gameinfo:synthetic-one-time-ticket+launchtime:123456\n'
        b'Auth header: Authorization: Bearer synthetic-bearer-token\n'
        b'Cookie: .ROBLOSECURITY=synthetic-cookie-value; Other=1\n'
        b'Error talking to https://example.com/private?access_token=synthetic-secret\n'
        b'x-csrf-token: synthetic-csrf-value\n'
        b'json: {"authToken": "tiny-secret", "status": "failed"}\n'
    )
    joined = '\n'.join(diagnostics.sanitize_output(raw))
    assert 'Library not loaded: /missing/libfakedependency.dylib' in joined
    assert 'synthetic-one-time-ticket' not in joined
    assert 'synthetic-bearer-token' not in joined
    assert 'synthetic-cookie-value' not in joined
    assert 'synthetic-secret' not in joined
    assert 'synthetic-csrf-value' not in joined
    assert 'tiny-secret' not in joined
    assert 'status' in joined
    assert 'launch URI redacted' in joined
    assert '<URL redacted>' in joined


def test_sanitizer_bounds_error_lines_and_line_length() -> None:
    lines = diagnostics.sanitize_output(b'\n'.join([b'exception: '+b'A'*2000]*70))
    assert len(lines) == 24
    assert all(len(line) <= 360 for line in lines)


def test_exit_status_formats_native_code_and_signal() -> None:
    assert diagnostics.exit_status(0) == 'exit code 0'
    assert diagnostics.exit_status(42) == 'exit code 42'
    assert diagnostics.exit_status(None) == 'still running'
    assert 'SIGKILL' in diagnostics.exit_status(-signal.SIGKILL)


def test_child_exits_with_bounded_stdout_stderr_and_safe_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logs: list[tuple[str, str]] = []
    def record(category: str, message: str) -> None:
        logs.append((category, message))

    monkeypatch.setattr(diagnostics.log_buffer, 'log', record)
    # Both streams exceed the OS pipe capacity; independent drainers are required
    program = (
        'import sys;'
        "sys.stdout.buffer.write(b'X'*220000 + bytes((10,)) + b'stdout marker' + bytes((10,)));"
        "sys.stderr.buffer.write(b'Y'*220000 + bytes((10,)) + "
        "b'dyld: missing dependency libsynthetic.so' + bytes((10,)));"
        'sys.stdout.flush();sys.stderr.flush();sys.exit(37)'
    )
    session = memory.launch_managed_process([sys.executable, '-c', program], env=os.environ.copy())
    assert session.process.wait(timeout=8) == 37
    assert not session.running
    session.report_exit()
    assert session.diagnostics is not None
    assert session.diagnostics.stdout is not None
    assert session.diagnostics.stderr is not None
    assert len(session.diagnostics.stdout.snapshot()) <= 48 * 1024
    assert len(session.diagnostics.stderr.snapshot()) <= 48 * 1024
    joined = '\n'.join(message for _category, message in logs)
    assert f'PID {session.process.pid}' in joined
    assert 'exit code 37' in joined
    assert 'dyld: missing dependency libsynthetic.so' in joined
    assert 'stdout marker' in joined
    # The separate exit watcher must not duplicate the diagnostic report
    assert sum('exited: exit code 37' in message for _cat, message in logs) == 1


def test_real_child_does_not_persist_printed_authentication_ticket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logs: list[str] = []
    logged = threading.Event()

    def record(_category: str, message: str) -> None:
        logs.append(message)
        if 'exit code 13' in message:
            logged.set()

    monkeypatch.setattr(diagnostics.log_buffer, 'log', record)
    program = (
        'import sys;'
        "print('stderr: gameinfo:synthetic-private-ticket', file=sys.stderr);"
        "print('stdout: roblox-player:1+gameinfo:synthetic-private-ticket');"
        'sys.exit(13)'
    )
    session = memory.launch_managed_process([sys.executable, '-c', program], env=os.environ.copy())
    assert session.process.wait(timeout=5) == 13
    session.report_exit()
    assert logged.wait(2)
    joined = '\n'.join(logs)
    assert 'synthetic-private-ticket' not in joined
    assert 'Roblox launch URI redacted' in joined
    assert 'exit code 13' in joined


def test_clean_gameplay_exit_does_not_dump_noisy_output(monkeypatch: pytest.MonkeyPatch) -> None:
    logs: list[str] = []
    def record(_category: str, message: str) -> None:
        logs.append(message)

    monkeypatch.setattr(diagnostics.log_buffer, 'log', record)
    session = memory.launch_managed_process(
        [sys.executable, '-c', "print('gameplay output');"], env=os.environ.copy()
    )
    session.set_phase('gameplay')
    assert session.process.wait(timeout=5) == 0
    session.report_exit()
    assert any('phase=gameplay' in line and 'exit code 0' in line for line in logs)
    assert not any('gameplay output' in line for line in logs)


@pytest.mark.parametrize(
    ('code', 'crash_signal', 'unexpected'),
    [
        (None, False, False),
        (0, False, False),
        (-signal.SIGTERM, False, False),
        (-signal.SIGKILL, False, False),
        (-signal.SIGINT, False, False),
        (-signal.SIGABRT, True, True),
        (-signal.SIGSEGV, True, True),
        (1, False, True),
        (127, False, True),
    ],
)
def test_exit_classification_separates_normal_and_forced_stops_from_crashes(
    code: int | None, crash_signal: bool, unexpected: bool
) -> None:
    assert diagnostics.is_crash_signal(code) is crash_signal
    assert diagnostics.is_unexpected_exit(code) is unexpected
