"""Load the Windows desktop module on any system, with a fake registry."""

from __future__ import annotations

import ctypes
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Never

if TYPE_CHECKING:
    import pytest

_SOURCE = Path(__file__).resolve().parents[1] / 'src/fleasion/utils/windows/desktop.py'


def _no_key(*_args: object, **_kwargs: object) -> Never:
    raise FileNotFoundError


def load_windows_desktop(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Return a fresh copy of the module, so tests can patch it freely."""
    winreg = ModuleType('winreg')
    winreg.__dict__.update(HKEY_CURRENT_USER=object(), OpenKey=_no_key, QueryValueEx=_no_key)
    monkeypatch.setitem(sys.modules, 'winreg', winreg)
    monkeypatch.setattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, raising=False)

    name = 'fleasion.utils.windows.desktop_under_test'
    spec = importlib.util.spec_from_file_location(name, _SOURCE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module
