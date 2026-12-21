"""Background jobs for widgets: work off the GUI thread, whose results come back on it.

A widget never waits for a job it no longer needs. Each job belongs to a
generation, and a result from an older generation is dropped, so a preview
switches assets instantly even while a large decode finishes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast, override

from PySide6.QtCore import QObject, QThread, Signal

from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable

# Errors a decoder or fetch can raise for bad data or a failed download.
# libfleasion's errors are ValueErrors, and requests' are OSErrors
JOB_ERRORS = (EOFError, ImportError, OSError, RuntimeError, TypeError, ValueError)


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
            log_buffer.log('Preview', f'Preview job failed: {exc}')
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)


class Jobs(QObject):
    """The jobs of one preview, each tied to the generation that started it."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._running: set[_Job] = set()

    @property
    def generation(self) -> int:
        """The current generation; results of earlier ones are dropped."""
        return self._generation

    def advance(self) -> None:
        """Start a new generation, so every running job's result is dropped."""
        self._generation += 1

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
            job.deleteLater()

        job.succeeded.connect(on_success)
        job.failed.connect(on_failure)
        job.finished.connect(on_finished)
        self._running.add(job)
        job.start()

    def wait(self) -> None:
        """Drop every result, and wait for the running jobs to end, as on shutdown."""
        self.advance()
        for job in list(self._running):
            job.wait()
