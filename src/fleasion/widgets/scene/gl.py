"""PyOpenGL as the scene viewport uses it, with per-call error checking off.

By default PyOpenGL calls ``glGetError`` after every GL call and raises on an
error, which in a Python render loop costs more than the drawing itself. The
viewport reads ``glGetError`` itself where it logs one. The flag must be set
before PyOpenGL loads its GL module, so every scene module imports GL from here.
"""

import OpenGL

OpenGL.ERROR_CHECKING = False

from OpenGL import GL  # ruff: ignore[module-import-not-at-top-of-file] - The flag must be set first
from OpenGL.error import Error as OpenGLError  # ruff: ignore[module-import-not-at-top-of-file] - The flag must be set first

__all__ = ['GL', 'OpenGLError']
