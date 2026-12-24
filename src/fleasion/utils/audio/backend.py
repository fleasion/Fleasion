"""Loading sounddevice, and the PortAudio library it plays through."""

from __future__ import annotations

import ctypes.util
import sys
import threading
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from fleasion.utils.audio.clip import Samples

_LINUX_LIBRARY_SEARCH_DIRS: Final = (
    '/lib64',
    '/usr/lib64',
    '/lib/x86_64-linux-gnu',
    '/usr/lib/x86_64-linux-gnu',
    '/lib',
    '/usr/lib',
    '/usr/local/lib',
)

_load_lock = threading.Lock()


#
# What Fleasion uses of sounddevice, which has no type stubs
#


class OutputStream(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...


class _OutputStreamFactory(Protocol):
    def __call__(
        self,
        *,
        samplerate: int,
        channels: int,
        dtype: str,
        callback: Callable[[Samples, int, object, object], None],
        blocksize: int,
    ) -> OutputStream: ...


class _Defaults(Protocol):
    device: object


class SoundDevice(Protocol):
    """The sounddevice module."""

    OutputStream: _OutputStreamFactory
    PortAudioError: type[Exception]
    default: _Defaults

    def query_devices(self) -> Sequence[object]: ...
    def get_portaudio_version(self) -> object: ...


#
# Loading
#


def sounddevice() -> SoundDevice | None:
    """The sounddevice module, or None when PortAudio is missing or unusable.

    The first call starts PortAudio, which looks up every audio device and
    takes over 100 ms, so make it off the GUI thread.
    """
    with _load_lock:
        return _load()


@cache
def _load() -> SoundDevice | None:
    """Import sounddevice, and log which PortAudio it found."""
    # PortAudio starts as it is imported, and raises an error class of
    # sounddevice's own, which can't be named when the import fails
    try:
        module = _import_sounddevice()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
        log_buffer.log(
            'Audio', f'PortAudio unavailable, playback disabled: {type(exc).__name__}: {exc}'
        )
        return None
    _log_backend(module)
    return module


def _import_sounddevice() -> SoundDevice:
    """Import sounddevice with the preferred PortAudio library, which it looks up as it loads."""
    find_library = ctypes.util.find_library
    preferred = _preferred_portaudio_path()

    def find_preferred(name: str) -> str | None:
        return str(preferred) if name == 'portaudio' else find_library(name)

    if preferred is not None:
        ctypes.util.find_library = find_preferred
    try:
        import sounddevice as module  # pyright: ignore[reportMissingTypeStubs]  # ruff: ignore[import-outside-top-level]
    finally:
        ctypes.util.find_library = find_library
    return module  # pyright: ignore[reportReturnType]


def _log_backend(module: SoundDevice) -> None:
    def attempt(query: Callable[[], object]) -> object:
        try:
            return query()
        except (OSError, RuntimeError, module.PortAudioError) as exc:
            return f'unavailable ({type(exc).__name__}: {exc})'

    log_buffer.log(
        'Audio',
        'Backend '
        f'sounddevice={getattr(module, "__version__", "unknown")} '
        f'preferred_portaudio={_preferred_portaudio_path() or "default"} '
        f'loaded_portaudio={getattr(module, "_libname", None) or "unknown"} '
        f'portaudio_version={attempt(module.get_portaudio_version)} '
        f'default_device={attempt(lambda: module.default.device)} '
        f'device_count={attempt(lambda: len(module.query_devices()))}',
    )


#
# Finding PortAudio on Linux
#


@cache
def _preferred_portaudio_path() -> Path | None:
    """The host's PortAudio on Linux, or else the bundled one; None to let sounddevice choose."""
    if not sys.platform.startswith('linux'):
        return None
    return _resolve_library_path('portaudio') or _bundled_portaudio_path()


def _resolve_library_path(
    library_name: str, search_dirs: Iterable[str] = _LINUX_LIBRARY_SEARCH_DIRS
) -> Path | None:
    """The absolute path of a system shared library, if it can be found."""
    resolved = ctypes.util.find_library(library_name)
    if not resolved:
        return None

    # A bare file name is looked up in the usual directories
    candidate = Path(resolved)
    if candidate.is_file():
        return candidate
    if candidate.parent != Path():
        return None
    return _first_file(Path(directory) / resolved for directory in search_dirs)


def _bundled_portaudio_path() -> Path | None:
    """The PortAudio library PyInstaller bundled, if any."""
    bundle = getattr(sys, '_MEIPASS', None)
    if not bundle:
        return None
    return _first_file(
        Path(bundle) / directory / name
        for directory in ('', '_internal')
        for name in ('libportaudio.so.2', 'libportaudio.so')
    )


def _first_file(candidates: Iterable[Path]) -> Path | None:
    return next((path for path in candidates if path.is_file()), None)
