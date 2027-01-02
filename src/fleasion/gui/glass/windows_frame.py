"""Restore Windows snap and DWM animation styles on frameless Glass windows."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Final, override

from PySide6.QtCore import QAbstractNativeEventFilter, QByteArray
from PySide6.QtWidgets import QApplication, QWidget

_GWL_STYLE: Final = -16
_WS_MAXIMIZEBOX: Final = 0x00010000
_WS_MINIMIZEBOX: Final = 0x00020000
_WS_THICKFRAME: Final = 0x00040000
_WS_SYSMENU: Final = 0x00080000
_WS_CAPTION: Final = 0x00C00000

_GLASS_FRAME_STYLES: Final = (
    _WS_CAPTION | _WS_THICKFRAME | _WS_MAXIMIZEBOX | _WS_MINIMIZEBOX | _WS_SYSMENU
)

_SWP_NOSIZE: Final = 0x0001
_SWP_NOMOVE: Final = 0x0002
_SWP_NOZORDER: Final = 0x0004
_SWP_NOACTIVATE: Final = 0x0010
_SWP_FRAMECHANGED: Final = 0x0020

_DWMWA_TRANSITIONS_FORCEDISABLED: Final = 3
_WM_NCCALCSIZE: Final = 0x0083
_MONITOR_DEFAULTTONEAREST: Final = 2

_glass_hwnds: set[int] = set()
_event_filter: list[_GlassFrameEventFilter] = []


class _NcCalcSizeParams(ctypes.Structure):
    _fields_ = [
        ('rgrc', wintypes.RECT * 3),
        ('lppos', ctypes.c_void_p),
    ]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('rcMonitor', wintypes.RECT),
        ('rcWork', wintypes.RECT),
        ('dwFlags', wintypes.DWORD),
    ]


class _GlassFrameEventFilter(QAbstractNativeEventFilter):
    """Consume ``WM_NCCALCSIZE`` so Glass HWNDs keep DWM animations without a native bar."""

    @override
    def nativeEventFilter(
        self,
        event_type: QByteArray | bytes,
        message: object,
    ) -> tuple[bool, int]:
        if event_type not in {b'windows_generic_MSG', b'windows_dispatcher_MSG'}:
            return False, 0
        try:
            addr = int(message)  # type: ignore[arg-type]
        except TypeError, ValueError:
            return False, 0
        if not addr:
            return False, 0

        msg = wintypes.MSG.from_address(addr)
        if msg.message == _WM_NCCALCSIZE and msg.wParam and msg.hWnd in _glass_hwnds:
            user32 = ctypes.windll.user32
            if msg.lParam:
                monitor = user32.MonitorFromWindow(msg.hWnd, _MONITOR_DEFAULTTONEAREST)
                if monitor:
                    info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
                    if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                        params = _NcCalcSizeParams.from_address(msg.lParam)
                        rect = params.rgrc[0]
                        work = info.rcWork
                        # Clamp maximized thick-frame rects that Windows expands past the work area
                        if (
                            user32.IsZoomed(msg.hWnd)
                            or rect.left < work.left
                            or rect.top < work.top
                            or rect.right > work.right
                            or rect.bottom > work.bottom
                        ):
                            rect.left = max(rect.left, work.left)
                            rect.top = max(rect.top, work.top)
                            rect.right = min(rect.right, work.right)
                            rect.bottom = min(rect.bottom, work.bottom)
            return True, 0
        return False, 0


def _ensure_event_filter() -> None:
    if _event_filter:
        return
    app = QApplication.instance()
    if app is None:
        return
    filt = _GlassFrameEventFilter()
    app.installNativeEventFilter(filt)
    _event_filter.append(filt)


def _enable_dwm_transitions(hwnd: int) -> None:
    """Re-enable DWM minimize/maximize/restore animations for this HWND."""
    disabled = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(
        hwnd,
        _DWMWA_TRANSITIONS_FORCEDISABLED,
        ctypes.byref(disabled),
        ctypes.sizeof(disabled),
    )


def apply_windows_snap_styles(window: QWidget) -> None:
    """Re-apply Win32 styles and ``WM_NCCALCSIZE`` hook for Snap and DWM animations."""
    if sys.platform != 'win32' or QApplication.platformName() != 'windows':
        return
    if not window.isWindow():
        return

    hwnd = int(window.winId())
    if not hwnd:
        return

    _glass_hwnds.add(hwnd)
    _ensure_event_filter()
    _enable_dwm_transitions(hwnd)

    user32 = ctypes.windll.user32
    style = user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
    new_style = style | _GLASS_FRAME_STYLES
    if new_style == style:
        return

    user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, new_style)
    user32.SetWindowPos(
        hwnd,
        0,
        0,
        0,
        0,
        0,
        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
    )
