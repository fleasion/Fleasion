"""PyOpenGL as the scene viewport uses it, with per-call error checking off.

By default PyOpenGL calls ``glGetError`` after every GL call and raises on an
error, which in a Python render loop costs more than the drawing itself. The
viewport reads ``glGetError`` itself where it logs one. The flag must be set
before PyOpenGL loads its GL module, so every scene module imports GL from here.
So must the library it draws with, where Qt has fallen back to software OpenGL.
"""

import OpenGL

from .software_gl import follow_qt_software_opengl

OpenGL.ERROR_CHECKING = False
follow_qt_software_opengl()

from OpenGL import GL  # ruff: ignore[module-import-not-at-top-of-file] - The flag must be set first
from OpenGL.error import Error as OpenGLError  # ruff: ignore[module-import-not-at-top-of-file] - The flag must be set first

__all__ = ['GL', 'OpenGLError']
