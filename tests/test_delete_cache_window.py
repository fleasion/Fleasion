from __future__ import annotations

import time
from collections.abc import Callable
from typing import cast

import pytest

pytest.importorskip('PySide6')

from PySide6.QtWidgets import QApplication, QDialog, QTextEdit

from fleasion.gui import delete_cache as delete_cache_module
from fleasion.gui.delete_cache import DeleteCacheWindow
from fleasion.localization import tr


def _on_done(dialog: DeleteCacheWindow, *, cleared: bool = True) -> None:
    callback = cast('Callable[[bool], None]', getattr(dialog, '_on_done'))
    callback(cleared)


def _on_finished(dialog: DeleteCacheWindow) -> None:
    callback = cast('Callable[[int], None]', getattr(dialog, '_on_finished'))
    callback(0)


def _release_if_finished(dialog: DeleteCacheWindow) -> None:
    callback = cast('Callable[[], None]', getattr(dialog, '_release_if_finished'))
    callback()


def _no_wait(_seconds: float) -> None:
    return None


def _raise_locked() -> list[str]:
    msg = 'storage is locked'
    raise PermissionError(msg)


def _live_windows() -> set[DeleteCacheWindow]:
    return cast('set[DeleteCacheWindow]', DeleteCacheWindow.__dict__['_live_windows'])


def _close_delay() -> int:
    return cast('int', DeleteCacheWindow.__dict__['_CLOSE_AFTER_DONE_MS'])


def _record_accept(values: list[bool]) -> Callable[[], None]:
    def accept() -> None:
        values.append(True)

    return accept


@pytest.fixture(scope='module')
def qt_app() -> QApplication:
    app = QApplication.instance()
    return cast('QApplication', app) if app is not None else QApplication([])


def test_delete_cache_window_closes_after_done(
    qt_app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = DeleteCacheWindow.__new__(DeleteCacheWindow)
    QDialog.__init__(dialog)
    dialog.status_text = QTextEdit()
    setattr(dialog, '_worker_done', False)
    setattr(dialog, '_dialog_finished', False)

    scheduled: dict[str, object] = {}

    def schedule(delay: int, callback: Callable[[], None]) -> None:
        scheduled.update(delay=delay, callback=callback)

    monkeypatch.setattr('fleasion.gui.delete_cache.QTimer.singleShot', schedule)
    accepted: list[bool] = []
    monkeypatch.setattr(dialog, 'accept', _record_accept(accepted))

    _on_done(dialog)

    assert dialog.status_text.toPlainText().endswith('Done.')
    assert scheduled['delay'] == _close_delay()
    callback = cast('Callable[[], None]', scheduled['callback'])
    callback()
    assert accepted == [True]
    dialog.deleteLater()
    qt_app.processEvents()


def test_delete_cache_window_keepalive_waits_for_worker_and_dialog(
    qt_app: QApplication,
) -> None:
    dialog = DeleteCacheWindow.__new__(DeleteCacheWindow)
    QDialog.__init__(dialog)
    setattr(dialog, '_worker_done', False)
    setattr(dialog, '_dialog_finished', False)
    live_windows = _live_windows()
    live_windows.add(dialog)

    _on_finished(dialog)
    assert dialog in live_windows

    setattr(dialog, '_worker_done', True)
    _release_if_finished(dialog)
    assert dialog not in live_windows

    dialog.deleteLater()
    qt_app.processEvents()


@pytest.mark.parametrize(
    ('delete', 'cleared'),
    [
        (lambda: ['Roblox was closed', 'Storage folder deleted successfully'], True),
        (lambda: ['Roblox was closed', 'Storage folder not found'], True),
        (
            lambda: [
                'Storage folder: Permission denied - attempting to unlock...',
                'Storage folder: unlocked and deleted successfully',
            ],
            True,
        ),
        (lambda: ['Roblox termination timed out', 'Cache deletion aborted'], False),
        (lambda: ['Failed to delete storage folder: permission denied'], False),
        (lambda: ['Storage database is a symbolic link; deletion skipped'], False),
        (_raise_locked, False),
    ],
)
def test_done_is_only_claimed_when_the_cache_was_cleared(
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    delete: Callable[[], list[str]],
    cleared: bool,
) -> None:
    monkeypatch.setattr(delete_cache_module, 'delete_cache', delete)
    monkeypatch.setattr(delete_cache_module.time, 'sleep', _no_wait)
    monkeypatch.setattr(DeleteCacheWindow, '_CLOSE_AFTER_DONE_MS', 0)
    window = DeleteCacheWindow()
    window.show()

    deadline = time.monotonic() + 5
    while not getattr(window, '_worker_done') and time.monotonic() < deadline:
        qt_app.processEvents()
    for _ in range(5):
        qt_app.processEvents()
        time.sleep(0.001)

    # A failure has to stay on screen long enough to be read
    assert window.isVisible() is not cleared
    text = window.status_text.toPlainText()
    ending = 'ui.gui.delete_cache.done' if cleared else 'ui.gui.delete_cache.failed'
    assert text.endswith(tr(ending))
    window.close()
    assert window not in _live_windows()
