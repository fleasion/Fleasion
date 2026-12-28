"""Own macOS Rosemary processes and inspect their guest memory through Rust.

The pinned upstream runtime must be signed with get-task-allow. No custom Rosemary
IPC or invasive modification to the guest is required.
"""

from __future__ import annotations

import atexit
import os
import signal
import subprocess
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from libfleasion.keyscan import rosemary_memory_ready, scan_rosemary

from fleasion.utils.logging import log_buffer

from . import diagnostics as macos_rosemary_diagnostics

if TYPE_CHECKING:
    from collections.abc import Sequence

    from libfleasion.keyscan import Secrets, StopToken


@dataclass(slots=True)
class RosemarySession:
    process: subprocess.Popen[bytes]
    diagnostics: macos_rosemary_diagnostics.ProcessDiagnostics | None = None

    def report_exit(self) -> None:
        """Log an unexpected exit before shutdown code can obscure its cause."""
        if self.diagnostics is not None:
            self.diagnostics.report_exit(self.process)

    def set_phase(self, phase: str) -> None:
        """Label the launch stage in an eventual exit report."""
        if self.diagnostics is not None:
            self.diagnostics.phase = phase

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def close(self) -> None:
        """Release session bookkeeping without touching a running player."""
        return


_active: RosemarySession | None = None
_active_lock = threading.Lock()
_cleanup_registered = threading.Event()


def active_session() -> RosemarySession | None:
    """Return only the session Fleasion itself launched and still owns."""
    with _active_lock:
        session = _active
        return session if session is not None and session.running else None


def set_active_session(session: RosemarySession | None) -> None:
    global _active
    with _active_lock:
        if session is not None and not _cleanup_registered.is_set():
            atexit.register(shutdown_active_session)
            _cleanup_registered.set()
        previous, _active = _active, session
    if previous is not None and previous is not session:
        previous.close()


def shutdown_active_session(*, terminate: bool = False) -> None:
    """Drop the owned process; optionally terminate only its process group."""
    global _active
    with _active_lock:
        session, _active = _active, None
    if session is None:
        return
    session.close()
    if not terminate or not session.running:
        return
    try:
        os.killpg(session.process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        session.process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        if not session.running:
            return
        # Rosemary may ignore SIGTERM while its guest process is still active
        # Escalate only the isolated process group that Fleasion itself created
        try:
            os.killpg(session.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        try:
            session.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            log_buffer.log('Error', 'Managed Rosemary process did not exit after SIGKILL')


def launch_managed_process(
    command: Sequence[str], *, env: dict[str, str], stdout: int | None = None
) -> RosemarySession:
    """Launch Rosemary directly; retain its PID for the Mach memory reader."""
    process = subprocess.Popen(
        list(command),
        env=env.copy(),
        stdin=subprocess.DEVNULL,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    diagnostics = macos_rosemary_diagnostics.ProcessDiagnostics(
        stdout=(
            macos_rosemary_diagnostics.OutputTail(output)
            if (output := getattr(process, 'stdout', None)) is not None
            else None
        ),
        stderr=(
            macos_rosemary_diagnostics.OutputTail(output)
            if (output := getattr(process, 'stderr', None)) is not None
            else None
        ),
    )
    if callable(getattr(process, 'wait', None)):
        macos_rosemary_diagnostics.begin_exit_watcher(process, diagnostics)
    return RosemarySession(process, diagnostics=diagnostics)


def verify_access(session: RosemarySession) -> None:
    """Fail explicitly if the pinned runtime is not inspectable by Fleasion."""
    if not session.running:
        msg = 'Managed Rosemary exited before its memory could be inspected'
        raise OSError(msg)
    if rosemary_memory_ready(session.process.pid):
        return

    # It may also have quit after the first check
    msg = (
        'Managed Rosemary has no inspectable private memory'
        if session.running
        else 'Managed Rosemary exited before its memory could be inspected'
    )
    raise OSError(msg)


def scan_active(
    *,
    client_random: bytes | Sequence[bytes],
    stop: StopToken | None = None,
    threads: int = 1,
    resident_only: bool = False,
) -> dict[bytes, Secrets]:
    """Recover cryptographically validated TLS secrets from the owned process."""
    session = active_session()
    if session is None:
        return {}
    try:
        if stop is not None and stop.is_set():
            return {}
        return scan_rosemary(
            session.process.pid,
            client_random=client_random,
            stop=stop,
            threads=threads,
            resident_only=resident_only,
        )
    except (OSError, ValueError) as exc:
        log_buffer.log('Error', f'Managed Rosemary TLS memory scan failed: {exc}')
        raise
