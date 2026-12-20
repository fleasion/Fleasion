"""Check the Linux executables for lazily loaded modules and libraries that must not be bundled."""

from __future__ import annotations

import re
from fnmatch import fnmatch
from typing import TYPE_CHECKING

from fleasion.scripts.ci.payload.archive import find_one, missing_modules, read_archive, run

if TYPE_CHECKING:
    from pathlib import Path

REQUIRED_MODULES = (
    'fleasion.utils.qt.diagnostics',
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
    'browser_cookie3',
)
HELPER_MODULES = ('cryptography.x509', 'cryptography.x509.oid')

# The audio backends and Fontconfig must come from the host, not the GitHub runner
_HOST_AUDIO_LIBRARY = re.compile(r'lib(portaudio|asound|jack|pulse|pulsecommon-|pipewire-)')
_UNUSED_QT_LIBRARY = re.compile(r'libQt6(Qml|Quick|VirtualKeyboard)|libqtvirtualkeyboardplugin')


def verify(dist: Path) -> list[str]:
    """Return every problem found in the Linux executable and proxy helper archives."""
    executable = find_one(dist, 'Fleasion-v*-Linux')
    helper = find_one(dist, 'fleasion-linux-proxy-helper')
    errors: list[str] = []
    if executable is None:
        errors.append(f'Could not find the Linux executable in {dist}/.')
    if helper is None:
        errors.append(f'Could not find the Linux proxy helper in {dist}/.')
    if executable is None or helper is None:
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
    errors.extend(
        f"Linux package must use the target system's Fontconfig, but bundles {name}."
        for name in sorted(basenames)
        if name.startswith('libfontconfig.so')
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
    run(verify, 'Linux')


if __name__ == '__main__':
    main()
