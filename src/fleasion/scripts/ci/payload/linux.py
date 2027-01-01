"""Check the Linux executables for lazily loaded modules and libraries that must not be bundled."""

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
    'browser_cookie3',
)
HELPER_MODULES = ('cryptography.x509',)

# The audio backends and the font libraries must come from the host, not the GitHub runner
_HOST_AUDIO_LIBRARY = re.compile(r'lib(portaudio|asound|jack|pulse|pulsecommon-|pipewire-)')
_HOST_FONT_LIBRARY = re.compile(r'lib(fontconfig|expat|freetype|png16|bz2)\.so')
_UNUSED_QT_LIBRARY = re.compile(r'libQt6(Qml|Quick|VirtualKeyboard)|libqtvirtualkeyboardplugin')


def verify(dist: Path) -> list[str]:
    """Return every problem found in the Linux executable and proxy helper archives."""
    executable = current_package(dist, 'Linux')
    helper = dist / 'fleasion-linux-proxy-helper'
    errors: list[str] = []
    if executable is None:
        errors.append(f'Could not find the Linux executable in {dist}/.')
    if not helper.is_file():
        errors.append(f'Could not find the Linux proxy helper in {dist}/.')
    if executable is None or errors:
        return errors

    archive = read_archive(executable)
    basenames = {name.rsplit('/', 1)[-1] for name in archive.files}
    errors.extend(
        f'Linux package must use the host audio backend, but bundles {name}.'
        for name in sorted(basenames)
        if _HOST_AUDIO_LIBRARY.match(name)
    )
    errors.extend(
        f'Linux package is missing required runtime module: {module}'
        for module in missing_modules(archive, REQUIRED_MODULES)
    )
    if not any(fnmatch(name, 'libfleasion/_native*.so') for name in archive.files):
        errors.append('Linux package is missing the compiled libfleasion module.')
    if not any(fnmatch(name, 'regex/_regex*.so') for name in archive.files):
        errors.append('Linux package is missing the compiled regex module.')
    if 'fleasion/dist_info.json' not in archive.files:
        errors.append('Linux package is missing its Git commit information.')
    errors.extend(
        f"Linux package must use the target system's font libraries, but bundles {name}."
        for name in sorted(basenames)
        if _HOST_FONT_LIBRARY.match(name)
    )
    errors.extend(
        f'Linux package must not bundle unused Qt virtual-keyboard/QML library {name}.'
        for name in sorted(archive.files)
        if _UNUSED_QT_LIBRARY.search(name)
    )

    errors.extend(
        f'Linux proxy helper is missing required runtime module: {module}'
        for module in missing_modules(read_archive(helper), HELPER_MODULES)
    )
    return errors


def main() -> None:
    """Check ``dist/`` and exit non-zero if the Linux payload is incomplete."""
    run(verify, label='Linux')


if __name__ == '__main__':
    main()
