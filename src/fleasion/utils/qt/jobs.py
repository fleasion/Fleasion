"""Background jobs for widgets: work off the GUI thread, whose results come back on it.

A widget never waits for a job it no longer needs. Each job belongs to a
generation, and a result from an older generation is dropped, so a preview
switches assets instantly even while a large decode finishes. Jobs over a
limit wait for a free thread, and never start once they are outdated.

Quitting waits for every job still running, even one whose widget is gone,
as Qt aborts the process when a running thread is destroyed.
"""

from __future__ import annotations

import atexit
from collections import deque
from typing import TYPE_CHECKING, Final, cast, override

from PySide6.QtCore import QObject, QThread, Signal

from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable

JOB_ERRORS: Final = (EOFError, ImportError, OSError, RuntimeError, TypeError, ValueError)
"""What a decoder or fetch can raise for bad data or a failed download.

libfleasion's errors are ValueErrors, and requests' are OSErrors.
"""


class _Job(QThread):
    """A thread that runs one function and reports its result or error."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[], object]) -> None:
        super().__init__()
        self._work = work

    @override
    def run(self) -> None:
        try:
            result = self._work()
        except JOB_ERRORS as exc:
            log_buffer.log('Jobs', f'Background job failed: {exc}')
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)


_unfinished: set[QThread] = set()
"""Every thread running for any widget, and those no widget waits for anymore."""


@atexit.register
def _wait_for_unfinished() -> None:
    for job in list(_unfinished):
        job.wait()


def finish_in_background(thread: QThread) -> None:
    """Let a thread end by itself, then delete it. Only quitting waits for it."""
    _unfinished.add(thread)

    def forget() -> None:
        if thread in _unfinished:
            _unfinished.discard(thread)
            thread.deleteLater()

    # One that ended before the connection never emits the signal again
    thread.finished.connect(forget)
    if thread.isFinished():
        forget()


class Jobs(QObject):
    """The jobs of one widget, each tied to the generation that started it."""

    def __init__(self, parent: QObject | None = None, *, limit: int | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._limit = limit
        self._running: set[_Job] = set()
        self._waiting: deque[_Job] = deque()

    @property
    def generation(self) -> int:
        """The current generation; results of earlier ones are dropped."""
        return self._generation

    def advance(self) -> None:
        """Start a new generation: drop running jobs' results, and jobs still waiting for a thread."""
        self._generation += 1
        while self._waiting:
            self._waiting.popleft().deleteLater()

    def run[T](
        self,
        work: Callable[[], T],
        done: Callable[[T], None],
        failed: Callable[[str], None],
    ) -> None:
        """Run a function on a thread, then pass its result to `done` or its error to `failed`.

        Neither is called once a newer generation has started.
        """
        generation = self._generation

        # Without a parent: its deletion can come after these jobs are gone, and
        # would then reach into a freed parent
        job = _Job(work)

        def on_success(result: object) -> None:
            if generation == self._generation:
                done(cast('T', result))

        def on_failure(error: str) -> None:
            if generation == self._generation:
                failed(error)

        def on_finished() -> None:
            self._running.discard(job)
            _unfinished.discard(job)
            job.deleteLater()
            self._start_waiting()

        job.succeeded.connect(on_success)
        job.failed.connect(on_failure)
        job.finished.connect(on_finished)
        self._waiting.append(job)
        self._start_waiting()

    def _start_waiting(self) -> None:
        """Start waiting jobs, oldest first, while the limit allows."""
        while self._waiting and (self._limit is None or len(self._running) < self._limit):
            job = self._waiting.popleft()
            self._running.add(job)
            _unfinished.add(job)
            job.start()

    def wait(self) -> None:
        """Drop every result, and wait for the running jobs to end, as on shutdown."""
        self.advance()
        for job in list(self._running):
            job.wait()
