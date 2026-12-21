"""Draw through Qt's software OpenGL when Qt falls back to it on Windows.

Without a usable graphics driver, Qt creates its contexts in the bundled
``opengl32sw.dll``. PyOpenGL always loads the system ``opengl32.dll``, which
knows nothing of those contexts, so everything it draws is lost.
"""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtGui import QGuiApplication, QOpenGLContext

# PyOpenGL copies its flags when this loads, which must be after gl.py sets them
lazy from OpenGL import platform as gl_platform

from fleasion.utils.logging import log_buffer

_SOFTWARE_LIBRARY = 'opengl32sw.dll'


def follow_qt_software_opengl() -> None:
    """Point PyOpenGL at Qt's software library if Qt draws with it.

    Must run before ``OpenGL.GL`` is imported, which binds its functions to
    the library PyOpenGL has at that moment.
    """
    if sys.platform != 'win32' or QGuiApplication.instance() is None:
        return

    # Asking makes Qt pick its library now, if no context has made it do so yet
    QOpenGLContext.openGLModuleType()

    # Qt loads the software library only to use it
    get_module_handle = ctypes.WinDLL('kernel32').GetModuleHandleW
    get_module_handle.argtypes = [ctypes.c_wchar_p]
    get_module_handle.restype = ctypes.c_void_p
    handle = get_module_handle(_SOFTWARE_LIBRARY)
    if not handle:
        return

    library = ctypes.WinDLL(_SOFTWARE_LIBRARY, handle=handle)
    get_current_context = library.wglGetCurrentContext
    get_current_context.restype = ctypes.c_void_p

    # PyOpenGL already read these from the system library when it was imported
    gl_platform.PLATFORM.GL = library
    gl_platform.PLATFORM.OpenGL = library
    gl_platform.PLATFORM.GetCurrentContext = get_current_context
    gl_platform.GetCurrentContext = get_current_context
    log_buffer.log('OpenGL', 'No usable graphics driver, so 3D previews use software OpenGL')
