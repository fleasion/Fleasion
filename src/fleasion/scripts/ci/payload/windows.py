"""Check the Windows executable for the modules, extensions and DLLs it loads lazily."""

from __future__ import annotations

import re
from fnmatch import fnmatch
from typing import TYPE_CHECKING

from fleasion.scripts.ci.payload.archive import find_one, missing_modules, read_archive, run

if TYPE_CHECKING:
    from pathlib import Path

REQUIRED_MODULES = (
    'fleasion.utils.qt.diagnostics',
    'fleasion.widgets.preview.scene',
    'fleasion.widgets.scene.viewport',
    'fleasion.widgets.scene.gl',
    'libfleasion',
    'libfleasion.animation',
    'libfleasion.asset',
    'libfleasion.compression',
    'libfleasion.csg',
    'libfleasion.keyscan',
    'libfleasion.mesh',
    'libfleasion.rbx',
    'libfleasion.spring',
    'libfleasion.texture',
    'libfleasion.tls',
    'soundfile',
    'sounddevice',
    'cryptography.fernet',
    'h2',
    'h2.connection',
    'h2.config',
    'h2.events',
    'h2.settings',
    'h2.exceptions',
    'hpack',
    'hyperframe',
    'win11toast',
    'win32com.client',
    'win32con',
)
PYWIN32_EXTENSIONS = (
    'win32api',
    'win32clipboard',
    'win32crypt',
    'win32file',
    'win32security',
)
PYWIN32_DLL_PREFIXES = ('pythoncom', 'pywintypes')
GRAPHICS_PAYLOADS = ('QtOpenGL', 'opengl32sw.dll')


def verify(dist: Path) -> list[str]:
    """Return every problem found in the Windows executable's archive."""
    executable = find_one(dist, 'Fleasion-v*-Windows.exe')
    if executable is None:
        return [f'Could not find the Windows executable in {dist}/.']

    archive = read_archive(executable)
    # Windows file names are case-insensitive
    files = {name.lower() for name in archive.files}
    basenames = {name.rsplit('/', 1)[-1] for name in files}
    errors = [
        f'Windows package is missing required runtime module: {module}'
        for module in missing_modules(archive, REQUIRED_MODULES)
    ]

    errors.extend(
        f'Windows package is missing required PyWin32 extension: {extension}'
        for extension in PYWIN32_EXTENSIONS
        if not any(
            name.endswith('.pyd') and name.split('.', 1)[0] == extension for name in basenames
        )
    )
    if not any(fnmatch(name, 'libfleasion/_native*.pyd') for name in files):
        errors.append('Windows package is missing the compiled libfleasion module.')
    if 'libfleasion/ktx.dll' not in files:
        errors.append('Windows package is missing libktx beside the compiled libfleasion module.')
    errors.extend(
        f'Windows package is missing required PyWin32 runtime DLL: {prefix}'
        for prefix in PYWIN32_DLL_PREFIXES
        if not any(re.fullmatch(rf'{prefix}\d+\.dll', name) for name in basenames)
    )

    every_name = archive.files | archive.modules
    errors.extend(
        f'Windows package is missing required graphics payload: {payload}'
        for payload in GRAPHICS_PAYLOADS
        if not any(payload in name for name in every_name)
    )
    return errors


def main() -> None:
    """Check ``dist/`` and exit non-zero if the Windows payload is incomplete."""
    run(verify, 'Windows')


if __name__ == '__main__':
    main()
