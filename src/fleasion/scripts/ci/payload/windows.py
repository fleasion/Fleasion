"""Check the Windows executable for the modules, extensions and DLLs it loads lazily."""

from __future__ import annotations

import re
from fnmatch import fnmatch
from typing import TYPE_CHECKING

from fleasion.scripts.ci.payload.archive import current_package, missing_modules, read_archive, run

if TYPE_CHECKING:
    from pathlib import Path

REQUIRED_MODULES = (
    'fleasion.app.core',
    'fleasion.proxy.master',
    'libfleasion',
    'numpy',
    'orjson',
    'pydantic',
    'regex',
    'soundfile',
    'sounddevice',
    'cryptography.fernet',
    'h2',
    'hpack',
    'hyperframe',
    'win32com.client',
    'win32con',
    'winrt.windows.data.xml.dom',
    'winrt.windows.ui.notifications',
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
    executable = current_package(dist, 'Windows.exe')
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
    if not any(fnmatch(name, 'regex/_regex*.pyd') for name in files):
        errors.append('Windows package is missing the compiled regex module.')
    if 'fleasion/dist_info.json' not in files:
        errors.append('Windows package is missing its Git commit information.')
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
    run(verify, label='Windows')


if __name__ == '__main__':
    main()
