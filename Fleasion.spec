from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version as distribution_version
from pathlib import Path
from typing import TYPE_CHECKING

from PyInstaller.building.api import COLLECT, EXE, PYZ
from PyInstaller.building.build_main import Analysis
from PyInstaller.building.osx import BUNDLE  # pyright: ignore[reportMissingTypeStubs]
from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

from fleasion.dist_info import DIST_INFO_FILENAME
from fleasion.git_info import read_git_info, write_dist_info
from fleasion.version import build_artifact_version, macos_bundle_version, read_project_version

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from typing import TypeVar

    type CollectionEntry = tuple[str, str]
    type TocEntry = tuple[object, ...]
    TocItem = TypeVar('TocItem', bound=tuple[object, ...])


_QT_HIDDEN_IMPORTS = [
    'PySide6.QtCore',
    'PySide6.QtGui',
    'PySide6.QtNetwork',
    'PySide6.QtOpenGL',
    'PySide6.QtWidgets',
]

_OPENGL_HIDDEN_IMPORTS = [
    'OpenGL.platform.glx',
    'OpenGL.platform.egl',
]

_COMPILED_HIDDEN_IMPORTS = [
    'certifi',
    'compression.zstd',
    'numpy',
    'orjson',
    'regex',
]

# These third-party modules are loaded through importlib at runtime. PyInstaller
# cannot reliably infer those edges, so keep them explicit just like Fleasion's
# own lazy feature modules.
_LAZY_RUNTIME_HIDDEN_IMPORTS = [
    'OpenGL.GL',
    'OpenGL.error',
    'cryptography.fernet',
    'requests',
    'sounddevice',
    'soundfile',
]

_WINDOWS_HIDDEN_IMPORTS = [
    'pythoncom',
    'pywintypes',
    'win32api',
    'win32clipboard',
    'win32com.client',
    'win32con',
    'win32crypt',
    'win32file',
    'win32security',
    'winreg',
]

_BASE_EXCLUDES = [
    'PyQt5',
    'mitmproxy',  # removed - replaced by proxy/server.py
    'mitmproxy_rs',  # removed
    'setuptools',
    'wsproto',  # mitmproxy dep, no longer needed
]

_NUMPY_EXCLUDES = [
    'numpy._pyinstaller.tests',
    'numpy.conftest',
    'numpy.f2py',
]

_QT_EXCLUDES = [
    'PySide6.QtAxContainer',
    'PySide6.Qt3DAnimation',
    'PySide6.Qt3DCore',
    'PySide6.Qt3DExtras',
    'PySide6.Qt3DInput',
    'PySide6.Qt3DLogic',
    'PySide6.Qt3DRender',
    'PySide6.QtBluetooth',
    'PySide6.QtCharts',
    'PySide6.QtDataVisualization',
    'PySide6.QtDesigner',
    'PySide6.QtGraphs',
    'PySide6.QtGraphsWidgets',
    'PySide6.QtHelp',
    'PySide6.QtMultimedia',
    'PySide6.QtMultimediaWidgets',
    'PySide6.QtNetworkAuth',
    'PySide6.QtNfc',
    'PySide6.QtPdf',
    'PySide6.QtPdfWidgets',
    'PySide6.QtPositioning',
    'PySide6.QtPrintSupport',
    'PySide6.QtQml',
    'PySide6.QtQuick',
    'PySide6.QtQuick3D',
    'PySide6.QtQuickWidgets',
    'PySide6.QtRemoteObjects',
    'PySide6.QtSensors',
    'PySide6.QtSerialPort',
    'PySide6.QtSpatialAudio',
    'PySide6.QtSql',
    'PySide6.QtStateMachine',
    'PySide6.QtSvg',
    'PySide6.QtSvgWidgets',
    'PySide6.QtTest',
    'PySide6.QtTextToSpeech',
    'PySide6.QtWebChannel',
    'PySide6.QtWebEngineCore',
    'PySide6.QtWebEngineQuick',
    'PySide6.QtWebEngineWidgets',
    'PySide6.QtWebSockets',
    'PySide6.QtXml',
    'PySide6.QtUiTools',
]

# Only the Linux file dialogs talk to D-Bus
if not sys.platform.startswith('linux'):
    _QT_EXCLUDES.append('PySide6.QtDBus')

_UNUSED_QT_RUNTIME_NAMES = {
    'libqpdf.so',
    'libqtiff.so',
    'libQt6Pdf.so.6',
    'qpdf.dll',
    'qtiff.dll',
    'Qt6Pdf.dll',
    'libqpdf.dylib',
    'libqtiff.dylib',
    'QtPdf.framework',
}

# Linux and macOS wheels keep translations under Qt/, Windows wheels do not
_UNUSED_QT_RUNTIME_PATH_PARTS = (
    'PySide6/Qt/translations/',
    'PySide6/translations/',
)

_HOST_AUDIO_LIB_PREFIXES = (
    'libportaudio.so',
    'libasound.so',
    'libjack.so',
    'libpulse.so',
    'libpulsecommon-',
    'libpipewire-',
)

# Fontconfig, FreeType and the libraries that only those two load
_HOST_FONT_LIB_PREFIXES = (
    'libfontconfig.so',
    'libexpat.so',
    'libfreetype.so',
    'libpng16.so',
    'libbz2.so',
)

# The Linux virtual-keyboard input plugin is the only consumer of this QML/
# Qt Quick chain. Fleasion uses Qt Widgets, so its inclusion is unnecessary
_UNUSED_LINUX_QT_VIRTUAL_KEYBOARD_NAMES = {
    'libQt6Qml.so.6',
    'libQt6QmlMeta.so.6',
    'libQt6QmlModels.so.6',
    'libQt6QmlWorkerScript.so.6',
    'libQt6Quick.so.6',
    'libQt6VirtualKeyboard.so.6',
    'libQt6VirtualKeyboardQml.so.6',
    'libqtvirtualkeyboardplugin.so',
}

# The one-file build extracts everything again on every launch, and Defender
# scans each new file, so data nothing reads slows down every Windows startup
_UNUSED_WINDOWS_PATH_PREFIXES = (
    'tzdata/',  # dateutil only parses ISO timestamps with explicit offsets here
    'OpenGL/DLLS/',  # freeglut and GLE, while Qt creates every GL context
    'pythonwin/',  # The MFC GUI bindings of pywin32
    'mfc140u.dll',
)

# Pulled in only by the virtual-keyboard input plugin, as on Linux
_UNUSED_WINDOWS_QT_VIRTUAL_KEYBOARD_NAMES = {
    'Qt6Qml.dll',
    'Qt6QmlMeta.dll',
    'Qt6QmlModels.dll',
    'Qt6QmlWorkerScript.dll',
    'Qt6Quick.dll',
    'Qt6VirtualKeyboard.dll',
    'qtvirtualkeyboardplugin.dll',
}

# sounddevice ships every architecture and an ASIO build beside each, but the
# x64 executable only loads this one
_WINDOWS_PORTAUDIO_DIR = '_sounddevice_data/portaudio-binaries/'
_WINDOWS_PORTAUDIO_NAME = 'libportaudio64bit.dll'


def _run_pyinstaller_spec(spec_path: str, *, env: dict[str, str] | None = None) -> None:
    build_env = os.environ.copy()
    if env:
        build_env.update(env)
    command = [
        sys.executable,
        '-m',
        'fleasion.scripts._pyinstaller',
    ]
    if os.environ.get('FLEASION_CLEAN_BUILD') == '1':
        command.append('--clean')
    command.extend(['--noconfirm', spec_path])
    subprocess.run(
        command,
        check=True,
        env=build_env,
    )


def _collect_package(package: str) -> None:
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas.extend(package_datas)
    binaries.extend(package_binaries)
    hiddenimports.extend(package_hiddenimports)


def _collect_optional_package(package: str) -> None:
    if importlib.util.find_spec(package):
        _collect_package(package)


def _runtime_fleasion_modules() -> list[str]:
    modules: list[str] = []
    source_root = Path('src/fleasion')
    excluded_files = {
        source_root / 'linux_proxy_helper_daemon.py',
        source_root / 'macos_proxy_helper_daemon.py',
    }
    for path in source_root.rglob('*.py'):
        # Offline analysis modules are not reachable from the application.
        # They have optional disassembler dependencies not shipped in releases.
        if (
            path in excluded_files
            or source_root / 'scripts' in path.parents
            or source_root / 'modifications' / 'hyperion' in path.parents
        ):
            continue
        parts = list(path.relative_to('src').with_suffix('').parts)
        if parts[-1] == '__init__':
            parts.pop()
        modules.append('.'.join(parts))
    return sorted(set(modules))


def _entry_name_matches(entry: TocEntry, names: set[str]) -> bool:
    return any(Path(str(part)).name in names for part in entry[:2])


def _entry_path_contains(entry: TocEntry, path_parts: tuple[str, ...]) -> bool:
    return any(
        path_part in str(part).replace('\\', '/') for part in entry[:2] for path_part in path_parts
    )


def _is_unused_qt_runtime_entry(entry: TocEntry) -> bool:
    return _entry_name_matches(
        entry,
        _UNUSED_QT_RUNTIME_NAMES,
    ) or _entry_path_contains(entry, _UNUSED_QT_RUNTIME_PATH_PARTS)


def _entry_name_startswith(entry: TocEntry, prefixes: tuple[str, ...]) -> bool:
    return any(Path(str(part)).name.startswith(prefixes) for part in entry[:2])


def _is_unused_windows_entry(entry: TocEntry) -> bool:
    # Only the bundled name, since source paths depend on the build machine
    name = str(entry[0]).replace('\\', '/')
    if name.startswith(_WINDOWS_PORTAUDIO_DIR):
        return not name.endswith(f'/{_WINDOWS_PORTAUDIO_NAME}')
    return name.startswith(_UNUSED_WINDOWS_PATH_PREFIXES) or _entry_name_matches(
        entry, _UNUSED_WINDOWS_QT_VIRTUAL_KEYBOARD_NAMES
    )


def _drop_entries[TocItem: tuple[object, ...]](
    entries: Iterable[TocItem],
    predicate: Callable[[TocItem], bool],
) -> list[TocItem]:
    return [entry for entry in entries if not predicate(entry)]


def _build_linux_helper() -> None:
    _run_pyinstaller_spec('FleasionLinuxProxyHelper.spec')


def _build_macos_helper(target_arch: str | None) -> None:
    helper_env = {'MACOS_TARGET_ARCH': target_arch} if target_arch else None
    _run_pyinstaller_spec('FleasionDarwinProxyHelper.spec', env=helper_env)
    if target_arch in _bundled_macos_helpers:
        shutil.copy2(_bundled_legacy_macos_helper, _bundled_macos_helpers[target_arch])


try:
    _app_version = read_project_version()
    _artifact_version = build_artifact_version(_app_version)
    _bundle_version = macos_bundle_version(_app_version)
except (OSError, ValueError) as exc:
    msg = f'Could not resolve the Fleasion build version: {exc}'
    raise SystemExit(msg) from exc
_exe_name = f'Fleasion-v{_artifact_version}'
try:
    _distribution_version = distribution_version('fleasion')
except PackageNotFoundError as e:
    msg = 'Fleasion distribution metadata is missing. Run uv sync before building.'
    raise SystemExit(msg) from e
if _distribution_version != _app_version:
    msg = (
        f'Fleasion distribution metadata is {_distribution_version}, but pyproject.toml '
        f'declares {_app_version}. Run uv sync before building.'
    )
    raise SystemExit(msg)
if sys.platform == 'win32':
    _exe_name = f'{_exe_name}-Windows'
elif sys.platform.startswith('linux'):
    _exe_name = f'{_exe_name}-Linux'
_macos_target_arch = (
    os.environ.get('MACOS_TARGET_ARCH', 'universal2') if sys.platform == 'darwin' else None
)
_bundled_macos_helpers = {
    'arm64': Path('dist/fleasion-proxy-helper-arm64'),
    'x86_64': Path('dist/fleasion-proxy-helper-x86_64'),
}
_bundled_legacy_macos_helper = Path('dist/fleasion-proxy-helper')
_bundled_linux_helper = Path('dist/fleasion-linux-proxy-helper')

datas: list[CollectionEntry] = [
    ('src/fleasion/fleasionlogoHR.ico', '.'),
    ('src/fleasion/fleasionlogoHR.icns', '.'),
    ('src/fleasion/macos_proxy_helper_daemon.py', '.'),
    ('src/fleasion/modifications/bundled/empty.mp3', 'fleasion/modifications/bundled'),
    ('src/fleasion/modifications/bundled/empty.ogg', 'fleasion/modifications/bundled'),
    ('src/fleasion/modifications/bundled/empty.mesh', 'fleasion/modifications/bundled'),
    ('src/fleasion/modifications/bundled/empty.tex', 'fleasion/modifications/bundled'),
]
datas.extend(copy_metadata('fleasion'))

# The app logs its commit at startup and shows it in the About window
_dist_info = read_git_info(Path.cwd())
if _dist_info is not None:
    _dist_info_path = Path('build', DIST_INFO_FILENAME)
    write_dist_info(_dist_info, _dist_info_path)
    datas.append((str(_dist_info_path), 'fleasion'))
else:
    print('WARNING: No Git commit found, the build will not include one', file=sys.stderr)

binaries: list[CollectionEntry] = []
if sys.platform == 'win32':
    # libfleasion loads libktx from the directory of its own compiled module
    binaries.append(('libfleasion/python/libfleasion/ktx.dll', 'libfleasion'))
hiddenimports: list[str] = _runtime_fleasion_modules()

# PyInstaller follows PEP 810 `lazy import` statements like eager ones, but a
# few modules are still imported by a name built at runtime (translation
# tables). Include every
# Fleasion runtime module so those stay bundled. Build orchestration and
# privileged-helper entry points are excluded above

# NumPy is imported from feature modules that are not all reached during the
# launcher import walk. Its hidden import invokes PyInstaller's NumPy hook,
# which collects the native runtime without pulling in tests and build tools.

# Keep Qt collection narrow. collect_all('PySide6') pulls in QML/QtQuick,
# Designer, SQL drivers, multimedia, translations, and other modules that the
# app does not use, which more than doubles the one-file executable size
hiddenimports.extend(_QT_HIDDEN_IMPORTS)
hiddenimports.extend(_LAZY_RUNTIME_HIDDEN_IMPORTS)

# Every libfleasion area is a module of its own, adopted from the compiled
# one on import, and several are only imported lazily
hiddenimports.extend(collect_submodules('libfleasion'))

# PyOpenGL resolves platform backends dynamically. The upstream PyInstaller
# hook includes GLX on Linux, but Wayland sessions can select EGL instead
hiddenimports.extend(collect_submodules('OpenGL.arrays'))
hiddenimports.extend(_OPENGL_HIDDEN_IMPORTS)

# sounddevice/soundfile are single-file modules, but their native runtime
# libraries live in sibling data packages that PyInstaller does not discover
for audio_runtime_package in ('_sounddevice_data', '_soundfile_data'):
    _collect_optional_package(audio_runtime_package)

# certifi provides a bundled public CA store for urllib HTTPS fallbacks
datas.extend(collect_data_files('certifi', includes=['cacert.pem']))
hiddenimports.extend(_COMPILED_HIDDEN_IMPORTS)

if sys.platform == 'win32':
    # win32 extensions (pywin32) - needed for .ROBLOSECURITY cookie decryption
    hiddenimports.extend(_WINDOWS_HIDDEN_IMPORTS)
elif sys.platform == 'darwin':
    # Rosemary loads SDL3 with dlopen instead of a link-time dependency
    # Bundle an independently verified universal dylib in Fleasion.app
    from fleasion.scripts.macos_sdl3 import (
        SDL3_LIBRARY_NAME,
        SDL3_LICENSE_NAME,
        SDL3_METALLIB_NAME,
        SDL3_STAGING_DIR,
        verified_payload,
    )

    if not verified_payload():
        msg = 'Missing verified SDL3 runtime; build Fleasion using uv run build'
        raise SystemExit(msg)
    binaries.append((str(SDL3_STAGING_DIR / SDL3_LIBRARY_NAME), 'rosemary-libs'))
    datas.extend((str(SDL3_STAGING_DIR / filename), 'rosemary-libs') for filename in (
        SDL3_LICENSE_NAME, SDL3_METALLIB_NAME,
    ))
    _build_macos_helper(_macos_target_arch)
    _wanted_macos_helpers = (
        [_bundled_macos_helpers[_macos_target_arch]]
        if _macos_target_arch in _bundled_macos_helpers
        else list(_bundled_macos_helpers.values())
    )
    _existing_macos_helpers = [helper for helper in _wanted_macos_helpers if helper.exists()]
    if not _existing_macos_helpers and _bundled_legacy_macos_helper.exists():
        _existing_macos_helpers = [_bundled_legacy_macos_helper]
    if not _existing_macos_helpers:
        msg = (
            'Missing dist/fleasion-proxy-helper-arm64 or dist/fleasion-proxy-helper-x86_64. '
            'Fleasion.spec could not build the macOS helper.'
        )
        raise SystemExit(msg)
    datas.extend((str(helper), '.') for helper in _existing_macos_helpers)
    _collect_package('browser_cookie3')
    _collect_package('Cryptodome')
elif sys.platform.startswith('linux'):
    _collect_package('browser_cookie3')
    _build_linux_helper()
    if not _bundled_linux_helper.exists():
        msg = (
            'Missing dist/fleasion-linux-proxy-helper. '
            'Fleasion.spec could not build the Linux proxy helper.'
        )
        raise SystemExit(msg)
    datas.extend(
        ((str(_bundled_linux_helper), '.'), ('src/fleasion/linux_proxy_helper_daemon.py', '.'))
    )

a = Analysis(
    ['src/fleasion/__main__.py'],
    pathex=['src'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=['pyinstaller_hooks'],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[*_BASE_EXCLUDES, *_NUMPY_EXCLUDES, *_QT_EXCLUDES],
    noarchive=False,
    optimize=0,
)

a.binaries = _drop_entries(a.binaries, _is_unused_qt_runtime_entry)
a.datas = _drop_entries(a.datas, _is_unused_qt_runtime_entry)
if sys.platform == 'win32':
    a.binaries = _drop_entries(a.binaries, _is_unused_windows_entry)
    a.datas = _drop_entries(a.datas, _is_unused_windows_entry)
if sys.platform.startswith('linux'):
    # The Qt virtual-keyboard plugin pulls in otherwise unused QML/Qt Quick
    # libraries; retain desktop input-method plugins such as IBus and Compose
    a.binaries = _drop_entries(
        a.binaries,
        lambda entry: _entry_name_matches(entry, _UNUSED_LINUX_QT_VIRTUAL_KEYBOARD_NAMES),
    )
    # PyInstaller also emits top-level SONAME symlinks for these libraries
    a.datas = _drop_entries(
        a.datas,
        lambda entry: _entry_name_matches(entry, _UNUSED_LINUX_QT_VIRTUAL_KEYBOARD_NAMES),
    )
    # The sounddevice hook and dependency scan can collect the build machine's
    # audio backend stack. That can silence playback on other distros, so the
    # GUI player uses host PortAudio and host audio backend libraries.
    a.binaries = _drop_entries(
        a.binaries,
        lambda entry: _entry_name_startswith(entry, _HOST_AUDIO_LIB_PREFIXES),
    )
    # Fontconfig configuration files belong to the target Linux system. A
    # libfontconfig frozen from the build distro can be older than the target's
    # /etc/fonts syntax, producing a wall of parser warnings at startup. Keep
    # Qt's other bundled libraries, but resolve Fontconfig from the host.
    # Its own dependencies have to come along, since a host Fontconfig built
    # against a newer Expat or FreeType fails to load with an older one. Zlib
    # and Brotli stay because Qt needs them too.
    a.binaries = _drop_entries(
        a.binaries,
        lambda entry: _entry_name_startswith(entry, _HOST_FONT_LIB_PREFIXES),
    )
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [] if sys.platform == 'darwin' else a.binaries,
    [] if sys.platform == 'darwin' else a.datas,
    [],
    name=_exe_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=sys.platform.startswith('linux'),
    # UPX packs DLLs smaller, but they load and scan slower, which cost over a
    # second on every Windows launch
    upx=False,
    runtime_tmpdir=None,
    console=False,  # no console window for end users
    exclude_binaries=sys.platform == 'darwin',
    # uac_admin is intentionally NOT set here.
    # We handle elevation at runtime in the application module so the user can choose
    # read-only mode if they decline UAC, rather than being blocked entirely
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=_macos_target_arch,
    codesign_identity=None,
    entitlements_file=None,
    icon=(
        ['src/fleasion/fleasionlogoHR.ico']
        if sys.platform == 'win32'
        else ['src/fleasion/fleasionlogoHR.icns']
        if sys.platform == 'darwin'
        else None
    ),
)

if sys.platform == 'darwin':
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name='Fleasion',
    )
    app = BUNDLE(
        coll,
        name='Fleasion.app',
        icon='src/fleasion/fleasionlogoHR.icns',
        bundle_identifier='com.fleasion.app',
        info_plist={
            'CFBundleDisplayName': 'Fleasion',
            'CFBundleName': 'Fleasion',
            'CFBundleShortVersionString': _bundle_version,
            'CFBundleVersion': _bundle_version,
            'LSUIElement': True,
            'NSHighResolutionCapable': True,
        },
    )
