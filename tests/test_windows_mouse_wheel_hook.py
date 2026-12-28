"""The Windows mouse wheel hook against stand-ins for the DLL functions it calls."""

from __future__ import annotations

import ctypes
import os
import queue
import time
from ctypes import wintypes
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from fleasion.gui import windows_hotkeys
from fleasion.gui.windows_hotkeys import WindowsHotkeyService

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.skipif(
    ctypes.sizeof(ctypes.c_void_p) != 8, reason='Handles only lose bits on 64-bit systems'
)

_MODULE = 0x7FF6_1234_0000
_HOOK = 0x0123_4567_89AB
_WM_MOUSEWHEEL = 0x020A
_NEXT_HOOK_RESULT = 7


class _MouseEvent(ctypes.Structure):
    """MSLLHOOKSTRUCT."""

    _fields_ = [
        ('x', ctypes.c_long),
        ('y', ctypes.c_long),
        ('mouseData', wintypes.DWORD),
        ('flags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _FakeWindows:
    """``ctypes.windll`` whose functions start untyped, as real DLL functions do."""

    def __init__(self) -> None:
        self._kept: list[object] = []
        self.unhooked: list[int | None] = []
        self.passed_on: list[tuple[int, int]] = []
        self.procedure: int | None = None

        pointer = ctypes.c_void_p
        self.kernel32 = SimpleNamespace(
            GetModuleHandleW=self._function(self._module_handle, pointer, pointer)
        )
        self.user32 = SimpleNamespace(
            SetWindowsHookExW=self._function(
                self._set_hook, pointer, ctypes.c_int, pointer, pointer, wintypes.DWORD
            ),
            UnhookWindowsHookEx=self._function(self._unhook, ctypes.c_int, pointer),
            CallNextHookEx=self._function(
                self._next_hook,
                ctypes.c_ssize_t,
                pointer,
                ctypes.c_int,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ),
        )

    def _function(self, implementation: Callable[..., object], *signature: Any) -> object:
        native = ctypes.CFUNCTYPE(*signature)(implementation)
        self._kept.append(native)
        address = ctypes.cast(native, ctypes.c_void_p).value
        return cast('Any', ctypes.pythonapi)._FuncPtr(address)

    def _module_handle(self, _name: int | None) -> int:
        return _MODULE

    def _set_hook(self, _kind: int, procedure: int, module: int | None, _thread: int) -> int | None:
        # Windows refuses a module it doesn't know
        if module != _MODULE:
            return None
        self.procedure = procedure
        return _HOOK

    def _unhook(self, hook: int | None) -> int:
        self.unhooked.append(hook)
        return hook == _HOOK

    def _next_hook(self, _hook: int | None, code: int, _message: int, lparam: int) -> int:
        self.passed_on.append((code, lparam))
        return _NEXT_HOOK_RESULT

    def scroll(self, delta: int) -> int:
        """Deliver a wheel event to the hook, as Windows does for every mouse event."""
        assert self.procedure is not None
        event = _MouseEvent(mouseData=(delta & 0xFFFF) << 16)
        procedure = ctypes.CFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )(self.procedure)
        address = ctypes.addressof(event)
        result = procedure(0, _WM_MOUSEWHEEL, address)
        assert self.passed_on[-1] == (0, address)
        return result


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> _FakeWindows:
    fake = _FakeWindows()
    monkeypatch.setattr(windows_hotkeys, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(ctypes, 'windll', fake, raising=False)
    monkeypatch.setattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, raising=False)
    return fake


def test_the_wheel_hook_is_installed_and_reports_the_direction(windows: _FakeWindows) -> None:
    events: queue.SimpleQueue[str] = queue.SimpleQueue()
    install = getattr(WindowsHotkeyService, '_install_mouse_wheel_hook')

    hook = install(events)

    assert hook is not None
    assert hook[0] == _HOOK

    # The other hooks of the system still see the event, and decide about it
    assert windows.scroll(120) == _NEXT_HOOK_RESULT
    assert windows.scroll(-120) == _NEXT_HOOK_RESULT
    assert [events.get_nowait(), events.get_nowait()] == ['up', 'down']

    ctypes.windll.user32.UnhookWindowsHookEx(hook[0])  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    assert windows.unhooked == [_HOOK]


def test_a_hooked_poller_answers_mouse_events_as_they_arrive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = WindowsHotkeyService()
    steps: list[str] = []

    def wait_for_message(*_args: object) -> int:
        steps.append('message')
        time.sleep(0.001)
        return 0

    user32 = SimpleNamespace(MsgWaitForMultipleObjects=wait_for_message)
    monkeypatch.setattr(windows_hotkeys, '_windll', lambda: SimpleNamespace(user32=user32))
    monkeypatch.setattr(service, '_pump_windows_messages', lambda: steps.append('answered'))
    wait = getattr(service, '_wait_for_next_poll')

    assert wait(hooked=True) is False

    # Several events fit in one poll interval, and none waits for its end
    assert len(steps) > 2
    assert steps == ['message', 'answered'] * (len(steps) // 2)

    service.stop()
    assert wait(hooked=True) is True
