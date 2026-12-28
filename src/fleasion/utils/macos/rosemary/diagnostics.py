"""Bounded, credential-safe diagnostics for a managed Rosemary child process."""

from __future__ import annotations

import re
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from typing import IO

_MAX_CAPTURE_BYTES = 48 * 1024
_MAX_DIAGNOSTIC_LINES = 24
_MAX_LINE_LENGTH = 360

# Never persist the raw subprocess output: Rosemary can echo -protocolString
# and that argument can contain a one-use Roblox authentication ticket
_SENSITIVE_URI = re.compile(r'(?i)(?<![\w.])roblox(?:-player)?:[^\s"\'<>]+')
_WEB_URI = re.compile(r'(?i)https?://[^\s"\'<>]+')
_AUTH_VALUE = re.compile(
    r'(?i)(?:(?:\.ROBLOSECURITY|rbx-authentication-ticket|x-csrf-token|'
    r'authorization|set-cookie|cookie|gameinfo|password|secret|access[_-]?token|'
    r'auth[_-]?ticket|bearer)\s*[:=]\s*)[^\s;,}"\']+'
)
_SENSITIVE_HEADER = re.compile(
    r'(?i)\b(?:Authorization|Cookie|Set-Cookie|X-CSRF-Token|rbx-authentication-ticket)\s*:\s*.*'
)
_JSON_CREDENTIAL = re.compile(
    r"""(?i)["'][^"']*(?:token|ticket|secret|password|credential|cookie|authorization|csrf|key)["']\s*:\s*(?:["'][^"']*["']|[^\s,}]+)"""
)
_BEARER = re.compile(r'(?i)\bBearer\s+[^\s,;}]+')
_OPAQUE = re.compile(r'(?<![\w])[A-Za-z0-9_+./=-]{40,}(?![\w])')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


def redact_launch_links(text: str) -> str:
    """Replace every Roblox launch link, which can hold a login ticket or a server code."""
    return _SENSITIVE_URI.sub('<Roblox launch URI redacted>', text)


def sanitize_output(raw: bytes) -> list[str]:
    """Keep useful error text without disclosing launch URIs or credentials."""
    lines: list[str] = []
    for raw_line in raw.decode('utf-8', errors='replace').splitlines()[-_MAX_DIAGNOSTIC_LINES:]:
        clean = redact_launch_links(raw_line)
        clean = _WEB_URI.sub('<URL redacted>', clean)
        clean = _JSON_CREDENTIAL.sub('<JSON credential redacted>', clean)
        clean = _SENSITIVE_HEADER.sub('<sensitive header redacted>', clean)
        clean = _BEARER.sub('<Bearer credential redacted>', clean)
        clean = _AUTH_VALUE.sub('<credential redacted>', clean)
        clean = _OPAQUE.sub('<opaque value redacted>', clean)
        clean = _CONTROL.sub(' ', clean).strip()
        if clean:
            lines.append(clean[:_MAX_LINE_LENGTH])
    return lines


class OutputTail:
    """Drain a child pipe without blocking the child or keeping unbounded output."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._stream = stream
        self._chunks: deque[bytes] = deque()
        self._length = 0
        self._lock = threading.Lock()
        self._done = threading.Event()
        threading.Thread(target=self._drain, name='RosemaryOutputDrain', daemon=True).start()

    def _drain(self) -> None:
        try:
            while data := self._stream.read(4096):
                self._append(data)
        except OSError:
            pass
        finally:
            self._done.set()
            self._stream.close()

    def _append(self, data: bytes) -> None:
        with self._lock:
            self._chunks.append(data)
            self._length += len(data)
            while self._length > _MAX_CAPTURE_BYTES:
                excess = self._length - _MAX_CAPTURE_BYTES
                first = self._chunks.popleft()
                if len(first) > excess:
                    self._chunks.appendleft(first[excess:])
                    self._length -= excess
                else:
                    self._length -= len(first)

    def snapshot(self, *, wait_for_eof: bool = False) -> bytes:
        """Copy only the bounded tail; optionally wait briefly after process exit."""
        if wait_for_eof:
            self._done.wait(0.4)
        with self._lock:
            return b''.join(self._chunks)


@dataclass(slots=True)
class ProcessDiagnostics:
    """Collect subprocess output and report a process exit once."""

    stdout: OutputTail | None
    stderr: OutputTail | None
    started: float = field(default_factory=time.monotonic)
    phase: str = 'startup'
    _reported: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def report_exit(self, process: subprocess.Popen[bytes]) -> None:
        """Write an exit code, startup phase and sanitized output to Fleasion's log."""
        with self._lock:
            if self._reported:
                return
            self._reported = True
            code = process.poll()
            status = exit_status(code)
            duration = time.monotonic() - self.started
            log_buffer.log(
                'Rosemary',
                f'Managed process PID {process.pid} exited: {status}; '
                f'phase={self.phase}; elapsed={duration:.1f}s',
            )
            if code == 0 and self.phase == 'gameplay':
                return
            for name, tail in (('stderr', self.stderr), ('stdout', self.stdout)):
                if tail is None:
                    continue
                lines = sanitize_output(tail.snapshot(wait_for_eof=True))
                if not lines:
                    log_buffer.log('Rosemary', f'Captured {name}: <empty>')
                else:
                    for line in lines:
                        log_buffer.log('Rosemary', f'{name}: {line}')


_CRASH_SIGNALS = frozenset(
    sig.value
    for name in ('SIGABRT', 'SIGBUS', 'SIGFPE', 'SIGILL', 'SIGSEGV', 'SIGSYS', 'SIGTRAP')
    if (sig := getattr(signal, name, None)) is not None
)


def is_crash_signal(code: int | None) -> bool:
    """Return whether a return code represents termination by a fatal crash signal."""
    return code is not None and code < 0 and (-code) in _CRASH_SIGNALS


def is_unexpected_exit(code: int | None) -> bool:
    """Return whether a return code indicates a crash or error rather than a normal or forced stop."""
    return code is not None and (code > 0 or is_crash_signal(code))


def exit_status(code: int | None) -> str:
    """Explain a native exit code or termination signal."""
    if code is None:
        return 'still running'
    if code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = 'unknown signal'
        return f'signal {-code} ({name})'
    return f'exit code {code}'


def begin_exit_watcher(process: subprocess.Popen[bytes], diagnostics: ProcessDiagnostics) -> None:
    """Log the actual child termination, even if it occurs after startup."""

    def watch() -> None:
        try:
            process.wait()
        except (OSError, subprocess.SubprocessError) as exc:
            log_buffer.log('Rosemary', f'Could not observe process exit: {type(exc).__name__}')
        else:
            diagnostics.report_exit(process)

    threading.Thread(target=watch, name='RosemaryExitWatcher', daemon=True).start()
