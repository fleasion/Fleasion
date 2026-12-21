from ctypes import CDLL
from typing import Protocol

class _CurrentContext(Protocol):
    def __call__(self) -> int | None: ...

class _Platform:
    GL: CDLL
    OpenGL: CDLL
    GetCurrentContext: _CurrentContext

PLATFORM: _Platform
GetCurrentContext: _CurrentContext
