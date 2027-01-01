"""Keep the executable's bundled libraries away from the programs Fleasion starts.

PyInstaller points ``LD_LIBRARY_PATH`` and Qt's plugin paths at the bundle, and
every program Fleasion starts inherits them. The system's Qt apps, such as
Dolphin and ``kde-open``, then load Fleasion's Qt next to their own and crash.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

_BUNDLE_PATH_VARIABLES: Final = ('LD_LIBRARY_PATH', 'QT_PLUGIN_PATH', 'QML2_IMPORT_PATH')


def restore_host_environment() -> None:
    """Remove the bundle's paths from the environment on Linux.

    Fleasion no longer needs them itself. The dynamic loader reads
    ``LD_LIBRARY_PATH`` only when a process starts, and PySide6 finds its own
    plugins without a variable.
    """
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle is None or not sys.platform.startswith('linux'):
        return

    # PyInstaller saves the user's own value here before replacing it
    original_library_path = os.environ.pop('LD_LIBRARY_PATH_ORIG', None)
    if original_library_path is not None:
        os.environ['LD_LIBRARY_PATH'] = original_library_path

    for name in _BUNDLE_PATH_VARIABLES:
        entries = os.environ.pop(name, '').split(os.pathsep)
        kept = [entry for entry in entries if entry and not Path(entry).is_relative_to(bundle)]
        if kept:
            os.environ[name] = os.pathsep.join(kept)
