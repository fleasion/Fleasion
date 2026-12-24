"""The queue every export of cached assets goes through."""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from fleasion.utils.qt.jobs import Jobs

if TYPE_CHECKING:
    from collections.abc import Callable

    from .export_progress import ExportProgress


class ExportQueue(QObject):
    """Runs one export at a time in the background, as two may write the same files."""

    def __init__(self) -> None:
        super().__init__()
        self._jobs = Jobs(self, limit=1)
        self._progress: set[ExportProgress] = set()

    def run[T](
        self,
        progress: ExportProgress,
        work: Callable[[], T],
        done: Callable[[T], None],
        failed: Callable[[str], None],
    ) -> None:
        """Run an export after those before it, then close the window that counts its assets."""
        self._progress.add(progress)

        def finish() -> None:
            self._progress.discard(progress)
            progress.finish()

        def on_done(result: T) -> None:
            finish()
            done(result)

        def on_failed(error: str) -> None:
            finish()
            failed(error)

        self._jobs.run(work, on_done, on_failed)

    def run_alone[T](
        self, work: Callable[[], T], done: Callable[[T], None], failed: Callable[[str], None]
    ) -> None:
        """Stop every export, and run something once none is left that could get in its way."""
        self._stop()
        self._jobs.run(work, done, failed)

    def shut_down(self) -> None:
        """Stop every export, and wait for the asset being written."""
        self._stop()
        self._jobs.wait()
        for progress in self._progress:
            progress.finish()
        self._progress.clear()

    def _stop(self) -> None:
        for progress in self._progress:
            progress.stop()


@cache
def export_queue() -> ExportQueue:
    """The one queue there is, as an export outlives the scraper tab it was started from."""
    queue = ExportQueue()
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(queue.shut_down)
    return queue
