"""A thread pool whose unfinished work never delays quitting."""

from __future__ import annotations

from concurrent.futures import Executor, Future
from functools import partial
from queue import SimpleQueue
from threading import Lock, Thread
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from collections.abc import Callable


class DaemonExecutor(Executor):
    """Runs work on daemon threads, starting one per job until there are enough.

    Python waits for the threads of a ``ThreadPoolExecutor`` when it exits, so
    one that waits on a slow server would keep the whole app open.

    Parameters
    ----------
    max_workers
        The most threads to run at once. Further work waits for one of them.
    thread_name
        The name of every thread.
    """

    def __init__(self, max_workers: int, thread_name: str) -> None:
        self._max_workers = max_workers
        self._thread_name = thread_name
        self._jobs: SimpleQueue[Callable[[], None]] = SimpleQueue()
        self._lock = Lock()
        self._threads = 0

    @override
    def submit[**P, R](self, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> Future[R]:
        future: Future[R] = Future()
        self._jobs.put(partial(_run, future, partial(fn, *args, **kwargs)))
        with self._lock:
            if self._threads < self._max_workers:
                self._threads += 1
                Thread(target=self._work, name=self._thread_name, daemon=True).start()
        return future

    def _work(self) -> None:
        # Never kept in a variable, so a finished job's data is freed while waiting
        while True:
            self._jobs.get()()


def _run[R](future: Future[R], work: Callable[[], R]) -> None:
    if not future.set_running_or_notify_cancel():
        return
    try:
        result = work()
    except BaseException as exc:  # ruff: ignore[catch-exception-or-base-exception]
        future.set_exception(exc)
    else:
        future.set_result(result)
