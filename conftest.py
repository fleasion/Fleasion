"""Repository-wide pytest environment guards."""

import gc
import os
import socket
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path, PurePath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Final, Protocol, cast

import pytest

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication, QWidget

_THREADED_ASYNCIO_MARKER = 'threaded_asyncio'

#
# Keeping tests away from the computer running them
#

_USER_FOLDER_KEYS: Final = {
    'win32': ('LOCALAPPDATA', 'APPDATA', 'USERPROFILE'),
    'darwin': ('FLEASION_USER_HOME', 'HOME'),
}
"""Environment variables that lead to the user's own files, by platform."""

_LINUX_USER_FOLDER_KEYS: Final = ('XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR', 'HOME')

_UNSET_FOLDER_KEYS: Final = ('XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME')
"""Variables most computers leave unset, so these folders are found through ``HOME``."""

_REAL_PROGRAMS: Final = frozenset(
    {
        'certutil',
        'flatpak',
        'launchctl',
        'netsh',
        'open',
        'osascript',
        'pkexec',
        'schtasks',
        'sudo',
        'systemctl',
        'xdg-open',
    }
)
"""Programs that open clients, ask for passwords or change the system."""

_HOSTS_FILES: Final = frozenset(
    {'/etc/hosts', '/private/etc/hosts', 'c:\\windows\\system32\\drivers\\etc\\hosts'}
)

_LOCAL_NAMES: Final = frozenset({'localhost', '', '::', '::1'})
"""Names a test may look up besides IPv4 addresses of this computer."""


class _PytestConfigIsolation:
    user_folders: TemporaryDirectory[str] | None = None
    original_values: Final[dict[str, str | None]] = {}


def _refuse_program(program: object) -> None:
    if isinstance(program, bytes):
        program = os.fsdecode(program)
    if not isinstance(program, str | PurePath):
        return
    name = PurePath(program).name.lower().removesuffix('.exe')
    if name in _REAL_PROGRAMS:
        msg = f'Tests must not run the real {name}'
        raise FileNotFoundError(msg)


def _refuse_lookup(host: object) -> None:
    name = host.decode() if isinstance(host, bytes) else host
    if isinstance(name, str) and name not in _LOCAL_NAMES and not name.startswith(('127.', '0.')):
        raise socket.gaierror(socket.EAI_NONAME, f'Tests must not look up {name}')


def _refuse_real_system(event: str, args: tuple[object, ...]) -> None:
    """Refuse what no test may do, also in threads that outlive the test's patches."""
    match event, args:
        case 'subprocess.Popen', (executable, command, *_):
            _refuse_program(executable)
            if isinstance(command, list | tuple):
                _refuse_program(next(iter(cast('Iterable[object]', command)), None))
        case 'socket.getaddrinfo', (host, *_):
            _refuse_lookup(host)
        case 'open', (str() as path, *_) if path.lower() in _HOSTS_FILES:
            msg = f'Tests must not open the real {path}'
            raise PermissionError(msg)
        case _:
            pass


def pytest_sessionstart(session: pytest.Session) -> None:
    """Keep the user's files, clients and network out of reach during pytest."""
    del session
    if 'fleasion.utils.paths' in sys.modules:
        pytest.exit('Fleasion paths were initialized before pytest could isolate the user config')

    _PytestConfigIsolation.user_folders = TemporaryDirectory(prefix='fleasion-pytest-')
    for key in _USER_FOLDER_KEYS.get(sys.platform, _LINUX_USER_FOLDER_KEYS):
        _PytestConfigIsolation.original_values[key] = os.environ.get(key)
        folder = Path(_PytestConfigIsolation.user_folders.name, key.lower())
        folder.mkdir(mode=0o700)
        os.environ[key] = str(folder)
    for key in _UNSET_FOLDER_KEYS:
        _PytestConfigIsolation.original_values[key] = os.environ.pop(key, None)

    sys.addaudithook(_refuse_real_system)


def _delete_leftover_top_level_widgets() -> None:
    """Delete widgets that tests left alive while Qt can still do it in order.

    PySide6 6.12 (and 6.11 on Python 3.15) crashes in its exit cleanup when it
    destroys parentless widgets after the interpreter starts finalizing.
    """
    if 'PySide6.QtWidgets' not in sys.modules:
        return
    from PySide6.QtCore import QCoreApplication, QEvent  # ruff: ignore[import-outside-top-level]
    from PySide6.QtWidgets import QApplication  # ruff: ignore[import-outside-top-level]

    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    for widget in QApplication.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Restore the external environment after pytest finishes."""
    del session, exitstatus
    _delete_leftover_top_level_widgets()
    for key, value in _PytestConfigIsolation.original_values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    if _PytestConfigIsolation.user_folders is not None:
        _PytestConfigIsolation.user_folders.cleanup()
        _PytestConfigIsolation.user_folders = None


class _ThreadFactory(Protocol):
    def __call__(
        self,
        *,
        target: Callable[[], None],
        name: str,
        daemon: bool,
    ) -> threading.Thread: ...


type _SocketPairFactory = Callable[[], tuple[socket.socket, socket.socket]]


def _cross_thread_socket_wakeup_failure(
    *,
    socketpair: _SocketPairFactory = socket.socketpair,
    thread_factory: _ThreadFactory = threading.Thread,
) -> str | None:
    """Return why a socket wakeup failed, or ``None`` when it works."""
    receiver, sender = socketpair()
    errors: list[OSError] = []

    def wake() -> None:
        try:
            sender.sendall(b'\0')
        except OSError as exc:
            errors.append(exc)

    worker = thread_factory(target=wake, name='pytest-sandbox-wakeup-probe', daemon=True)
    try:
        worker.start()
        worker.join(timeout=0.25)
        if worker.is_alive():
            return 'the cross-thread socket send did not finish within 0.25 seconds'
        if errors:
            error = errors[0]
            return f'{type(error).__name__}: {error}'

        receiver.settimeout(0.1)
        try:
            if receiver.recv(1) != b'\0':
                return 'the socketpair received an unexpected wakeup payload'
        except OSError as exc:
            return f'{type(exc).__name__}: {exc}'
        return None
    finally:
        receiver.close()
        sender.close()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Fail fast when selected async/thread tests would deadlock in a sandbox."""
    guarded_items = [item for item in items if item.get_closest_marker(_THREADED_ASYNCIO_MARKER)]
    if not guarded_items:
        return

    failure = _cross_thread_socket_wakeup_failure()
    if failure is None:
        return

    selected = ', '.join(item.nodeid for item in guarded_items[:3])
    if len(guarded_items) > 3:
        selected += f', and {len(guarded_items) - 3} more'
    pytest.exit(
        'Cross-thread event-loop wakeups are blocked in this environment '
        f'({failure}). The selected test(s) would hang: {selected}. '
        'Rerun pytest outside the restricted sandbox.',
        returncode=2,
    )


@pytest.fixture(scope='session')
def qapp() -> QApplication:
    """The one Qt application of the test run, drawn off the screen."""
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication  # ruff: ignore[import-outside-top-level]

    return cast('QApplication', QApplication.instance() or QApplication([]))


@pytest.fixture
def opened(qapp: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[QWidget]]:
    """Widgets to close and delete after the test, for fixtures that build them."""
    # Closing a widget may still need what the test replaced
    del monkeypatch
    widgets: list[QWidget] = []
    yield widgets
    for widget in widgets:
        widget.close()
        widget.deleteLater()
    qapp.processEvents()


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the test logs, as ``[category] message``, kept out of the log file."""
    from fleasion.utils.logging import log_buffer  # ruff: ignore[import-outside-top-level]

    lines: list[str] = []

    def log(category: str, message: str) -> None:
        lines.append(f'[{category}] {message}')

    monkeypatch.setattr(log_buffer, 'log', log)
    return lines


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _finish_qt_deletions() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    """Dispatch Qt deferred destruction after each test and its fixtures finish."""
    yield
    # Most tests never import Qt; do not initialize it just for teardown
    if 'PySide6.QtWidgets' not in sys.modules:
        return
    from PySide6.QtCore import QCoreApplication, QEvent, Qt  # ruff: ignore[import-outside-top-level]
    from PySide6.QtTest import QTest  # ruff: ignore[import-outside-top-level]
    from PySide6.QtWidgets import QApplication, QWidget  # ruff: ignore[import-outside-top-level]

    if isinstance(QApplication.instance(), QApplication):
        # Qt believes a key used with a test's key press is held until the next event
        if QApplication.keyboardModifiers() != Qt.KeyboardModifier.NoModifier:
            QTest.keyRelease(QWidget(), Qt.Key.Key_Shift)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        # Collected on another thread, leftover widgets crash Qt
        gc.collect()


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _no_real_accounts(  # pyright: ignore[reportUnusedFunction]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the Roblox logins of the computer running the tests out of them."""
    from fleasion.utils.roblox import accounts  # ruff: ignore[import-outside-top-level]

    unchecked = accounts.LoginCheck(accounts.LoginStatus.UNCHECKED)
    empty = accounts.AccountPool(lambda: (), lambda _cookie: unchecked)
    monkeypatch.setattr(accounts, 'pool', empty)


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def trashed(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> list[Path]:
    """Where files the test moved to the trash are, in a throwaway folder."""
    from fleasion.utils import trash  # ruff: ignore[import-outside-top-level]

    files: list[Path] = []

    def move_to_trash(path: Path) -> Path:
        files.append(path.rename(tmp_path_factory.mktemp('trash') / path.name))
        return files[-1]

    monkeypatch.setattr(trash, 'move_to_trash', move_to_trash)
    return files


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _forget_launch_wrappers() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    """Undo what arming Env Proxy for Quadra or Nutmeg leaves behind until Fleasion closes."""
    yield
    launch_wrapper = sys.modules.get('fleasion.utils.linux.clients.launch_wrapper')
    if launch_wrapper is not None:
        launch_wrapper.proxy_file.withdraw()
        launch_wrapper.pending.clear()
