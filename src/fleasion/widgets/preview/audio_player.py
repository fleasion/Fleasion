"""Audio player widget using sounddevice for Python 3.14 compatibility."""

from __future__ import annotations

import ctypes.util
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, override

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
lazy import numpy as np
lazy import soundfile as sf  # pyright: ignore[reportMissingTypeStubs]
lazy from numpy.typing import NDArray

from fleasion.localization import tr
from fleasion.widgets.jump_slider import JumpSlider
from fleasion.widgets.spacing import GAP, PANEL_MARGINS
from fleasion.widgets.text import fit_label_to, style_text

if TYPE_CHECKING:
    from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent

from fleasion.utils import log_buffer

_REFRESH_MS = 33
"""How often the playing position is shown, in milliseconds."""

type AudioArray = NDArray[np.float32]
type AudioCallback = Callable[[AudioArray, int, object, object], None]


class _AudioConfig(Protocol):
    @property
    def audio_volume(self) -> int: ...

    @audio_volume.setter
    def audio_volume(self, value: int) -> None: ...


class _OutputStreamLike(Protocol):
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
        callback: AudioCallback,
        blocksize: int,
    ) -> _OutputStreamLike: ...


class _SoundDeviceDefault(Protocol):
    device: object


class _SoundDeviceModule(Protocol):
    OutputStream: _OutputStreamFactory
    PortAudioError: type[Exception]
    default: _SoundDeviceDefault

    def query_devices(self) -> Sequence[object]: ...
    def get_portaudio_version(self) -> object: ...


def _import_sounddevice_runtime() -> _SoundDeviceModule:
    # Imported here, after the PortAudio library path is configured
    import sounddevice  # pyright: ignore[reportMissingTypeStubs]  # ruff: ignore[import-outside-top-level]

    return sounddevice  # pyright: ignore[reportReturnType]


_LINUX_LIBRARY_SEARCH_DIRS = (
    '/lib64',
    '/usr/lib64',
    '/lib/x86_64-linux-gnu',
    '/usr/lib/x86_64-linux-gnu',
    '/lib',
    '/usr/lib',
    '/usr/local/lib',
)


def _resolve_library_path(
    library_name: str, search_dirs: Iterable[str] | None = None
) -> Path | None:
    """Resolve a system shared library to an absolute path when possible."""
    resolved = ctypes.util.find_library(library_name)
    if not resolved:
        return None

    candidate = Path(resolved)
    if candidate.is_file():
        return candidate
    if Path(resolved).parent != Path():
        return None

    for search_dir in search_dirs or _LINUX_LIBRARY_SEARCH_DIRS:
        candidate = Path(search_dir) / resolved
        if candidate.is_file():
            return candidate
    return None


def _bundled_portaudio_path() -> Path | None:
    """Return PyInstaller's bundled PortAudio library, when available."""
    meipass = getattr(sys, '_MEIPASS', None)
    if not meipass:
        return None

    root = Path(meipass)
    for relative_path in (
        'libportaudio.so.2',
        'libportaudio.so',
        '_internal/libportaudio.so.2',
        '_internal/libportaudio.so',
    ):
        candidate = root / relative_path
        if candidate.is_file():
            return candidate
    return None


def _preferred_portaudio_path() -> Path | None:
    """Prefer the host audio stack; use bundled PortAudio only as fallback."""
    if not sys.platform.startswith('linux'):
        return None
    return _resolve_library_path('portaudio') or _bundled_portaudio_path()


def _import_sounddevice_with_preferred_portaudio() -> _SoundDeviceModule:
    """Import sounddevice with a deterministic PortAudio path on Linux."""
    original_find_library = ctypes.util.find_library
    preferred_portaudio = _preferred_portaudio_path()

    def find_library(name: str) -> str | None:
        if name == 'portaudio' and preferred_portaudio is not None:
            return str(preferred_portaudio)
        return original_find_library(name)

    if preferred_portaudio is not None:
        ctypes.util.find_library = find_library
    try:
        sounddevice = _import_sounddevice_runtime()
    finally:
        ctypes.util.find_library = original_find_library

    return sounddevice


def _load_sounddevice() -> tuple[_SoundDeviceModule | None, str | None]:
    # Disable playback when PortAudio is missing or incompatible so Fleasion can start
    try:
        return _import_sounddevice_with_preferred_portaudio(), None
    except OSError as exc:
        return None, f'{type(exc).__name__}: {exc}'


# Importing sounddevice initializes PortAudio, which enumerates every audio
# device (about 90 ms), so it is loaded on first playback instead of at startup
sd: _SoundDeviceModule | None = None
_sounddevice_import_error: str | None = None
_sounddevice_loaded = False
_sounddevice_lock = threading.Lock()
_audio_backend_logged = threading.Event()


def _ensure_sounddevice() -> _SoundDeviceModule | None:
    """Load sounddevice once and return it, or None when PortAudio is unusable."""
    global sd, _sounddevice_import_error, _sounddevice_loaded  # ruff: ignore[global-statement]
    with _sounddevice_lock:
        if not _sounddevice_loaded:
            sd, _sounddevice_import_error = _load_sounddevice()
            _sounddevice_loaded = True
    return sd


def _portaudio_error() -> type[Exception]:
    return sd.PortAudioError if sd is not None else RuntimeError


def _audio_diagnostic_value(callback: Callable[[], object]) -> object:
    try:
        return callback()
    except (OSError, RuntimeError, _portaudio_error()) as exc:
        return f'unavailable ({type(exc).__name__}: {exc})'


def _log_audio_backend_once() -> None:
    """Log the PortAudio backend selected by the GUI player once per process."""
    if _audio_backend_logged.is_set():
        return
    _audio_backend_logged.set()

    sounddevice = _ensure_sounddevice()
    if sounddevice is None:
        log_buffer.log(
            'Audio', f'PortAudio unavailable, playback disabled: {_sounddevice_import_error}'
        )
        return

    preferred = _audio_diagnostic_value(_preferred_portaudio_path)
    loaded = getattr(sounddevice, '_libname', None)
    version = getattr(sounddevice, '__version__', 'unknown')
    portaudio_version = _audio_diagnostic_value(sounddevice.get_portaudio_version)
    default_device = _audio_diagnostic_value(lambda: sounddevice.default.device)
    device_count = _audio_diagnostic_value(lambda: len(sounddevice.query_devices()))
    log_buffer.log(
        'Audio',
        'Backend '
        f'sounddevice={version} '
        f'preferred_portaudio={preferred or "default"} '
        f'loaded_portaudio={loaded or "unknown"} '
        f'portaudio_version={portaudio_version} '
        f'default_device={default_device} '
        f'device_count={device_count}',
    )


class AudioPlayerWidget(QWidget):
    """Audio player widget with play/pause, volume, and seek controls."""

    stopped = Signal()
    _playback_ui_update = Signal(str)

    def __init__(
        self,
        audio_file_path: str,
        parent: QWidget | None = None,
        config_manager: _AudioConfig | None = None,
    ) -> None:
        """
        Initialize audio player.

        Args:
            audio_file_path: Path to audio file (mp3, ogg, wav, etc.)
            parent: Parent widget
            config_manager: ConfigManager for persisting volume
        """
        super().__init__(parent)
        self._playback_ui_update.connect(self._safe_set_play_pause_text)
        self.audio_file_path = audio_file_path
        self.config_manager = config_manager

        # Playback state
        self.is_playing = False
        self.is_scrubbing = False
        self.should_stop = False
        self._resume_after_scrub = False

        # Position in samples (single source of truth)
        self.playback_position = 0

        # Audio data
        self.audio_data: AudioArray | None = None
        self.sample_rate: int | None = None
        self.duration = 0.0

        # Volume
        initial_slider = config_manager.audio_volume if config_manager else 70

        if initial_slider <= 0:
            self.volume = 0.0
        else:
            # Logarithmic mapping: volume = (10^(value/100) - 1) / 9
            self.volume = (pow(10, initial_slider / 100.0) - 1.0) / 9.0

        # Playback thread and stream
        self.stream: _OutputStreamLike | None = None
        self.playback_thread: threading.Thread | None = None
        self.stop_event: threading.Event | None = None
        self.position_lock = threading.Lock()
        self.stream_lock = threading.Lock()

        _log_audio_backend_once()
        self._load_audio()
        self._setup_ui()

        # The position is shown only while playing, and the timer waits otherwise
        self.timer = QTimer(self)
        self.timer.setInterval(_REFRESH_MS)
        self.timer.timeout.connect(self._update_ui)

    def _read_audio_data(self) -> None:
        source_audio, sample_rate = sf.read(self.audio_file_path, dtype='float32')
        audio_data = np.asarray(source_audio, dtype=np.float32)
        if len(audio_data.shape) == 1:
            audio_data = np.column_stack((audio_data, audio_data))
        elif audio_data.shape[1] == 1:
            audio_data = np.repeat(audio_data, 2, axis=1)
        elif audio_data.shape[1] > 2:
            mono = audio_data.mean(axis=1)
            audio_data = np.column_stack((mono, mono))

        self.audio_data = np.ascontiguousarray(np.clip(audio_data, -1.0, 1.0), dtype=np.float32)
        self.sample_rate = sample_rate
        self.duration = len(self.audio_data) / sample_rate

    def _loaded_audio(self) -> tuple[AudioArray, int]:
        if self.audio_data is None or self.sample_rate is None:
            msg = 'Audio data has not been loaded'
            raise RuntimeError(msg)
        return self.audio_data, self.sample_rate

    def _load_audio(self) -> None:
        """Load audio file and get metadata."""
        try:
            self._read_audio_data()
        except (OSError, RuntimeError, TypeError, ValueError, sf.LibsndfileError) as exc:
            log_buffer.log('Audio', f'Error loading audio: {exc}')
            self.duration = 0

    def _setup_ui(self) -> None:
        """Setup the UI."""
        layout = QVBoxLayout()
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.setSpacing(GAP)
        layout.addStretch()

        # Central container for all controls (centered)
        controls_container = QVBoxLayout()
        controls_container.setSpacing(6)
        controls_container.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Volume slider row
        volume_layout = QHBoxLayout()
        volume_layout.setSpacing(GAP)
        volume_layout.addStretch()
        volume_layout.addWidget(QLabel(tr('ui.cache.audio_player.volume')))

        self.volume_slider = JumpSlider()
        self.volume_slider.setRange(0, 100)
        # Set initial slider value from config if available, otherwise default to 70
        initial_val = self.config_manager.audio_volume if self.config_manager else 70
        self.volume_slider.setValue(initial_val)
        self.volume_slider.valueChanged.connect(self._set_volume)
        self.volume_slider.setFixedWidth(175)
        volume_layout.addWidget(self.volume_slider)

        volume_layout.addStretch()
        controls_container.addLayout(volume_layout)

        # Progress slider row
        progress_layout = QHBoxLayout()
        progress_layout.addStretch()
        self.progress_slider = JumpSlider()
        self.progress_slider.setRange(0, int(self.duration * 1000))
        self.progress_slider.valueChanged.connect(self._on_seek_value)
        self.progress_slider.sliderPressed.connect(self._start_scrub)
        self.progress_slider.sliderReleased.connect(self._end_scrub)
        self.progress_slider.setFixedWidth(226)
        progress_layout.addWidget(self.progress_slider)
        progress_layout.addStretch()
        controls_container.addLayout(progress_layout)

        # Play/Replay buttons and time label row
        button_time_layout = QHBoxLayout()
        button_time_layout.setSpacing(GAP)
        button_time_layout.addStretch()

        self.play_pause_btn = QPushButton(tr('ui.cache.audio_player.text'))
        self.play_pause_btn.clicked.connect(self.toggle_play_pause)
        self.play_pause_btn.setFixedSize(32, 32)
        self.play_pause_btn.setToolTip(tr('ui.cache.audio_player.play_pause'))
        button_time_layout.addWidget(self.play_pause_btn)

        self.replay_btn = QPushButton(tr('ui.cache.audio_player.text_2'))
        self.replay_btn.clicked.connect(self._replay)
        self.replay_btn.setFixedSize(32, 32)
        self.replay_btn.setToolTip(tr('ui.cache.audio_player.replay'))
        button_time_layout.addWidget(self.replay_btn)

        self.time_label = QLabel(
            tr('ui.cache.audio_player.00_00_000_value', value0=self._format_time(self.duration))
        )
        style_text(self.time_label, tone='muted', pixel_size=11)
        fit_label_to(self.time_label, self._time_text(self.duration))
        button_time_layout.addWidget(self.time_label)

        button_time_layout.addStretch()
        controls_container.addLayout(button_time_layout)

        layout.addLayout(controls_container)
        layout.addStretch()

        self.setLayout(layout)

    def toggle_play_pause(self) -> None:
        """Toggle play/pause state."""
        if not self.is_playing:
            self._play()
        else:
            self._pause()

    def _play(self) -> None:
        """Start playback."""
        if self.audio_data is None or self.sample_rate is None:
            return
        if _ensure_sounddevice() is None:
            log_buffer.log('Audio', f'Playback unavailable: {_sounddevice_import_error}')
            return

        # Reset if at end
        with self.position_lock:
            if self.playback_position >= len(self.audio_data):
                self.playback_position = 0

        self.is_playing = True
        self.should_stop = False
        self.play_pause_btn.setText(tr('ui.cache.audio_player.text_3'))
        self.timer.start()

        # Start playback thread
        stop_event = threading.Event()
        self.stop_event = stop_event
        self.playback_thread = threading.Thread(
            target=self._playback_worker,
            args=(stop_event,),
            daemon=True,
        )
        self.playback_thread.start()

    def _pause(self) -> None:
        """Pause playback."""
        self.is_playing = False
        self.should_stop = True
        self.play_pause_btn.setText(tr('ui.cache.audio_player.text'))
        if self.stop_event:
            self.stop_event.set()

        # Let the playback worker close the PortAudio stream. Closing can block
        # inside Pa_CloseStream on some device/backend transitions, and this
        # method runs on the Qt UI thread.

    def _replay(self) -> None:
        """Replay from beginning."""
        # Stop current playback
        if self.is_playing:
            self._pause()

        # Reset position
        with self.position_lock:
            self.playback_position = 0

        # Start playing
        self._play()

    def _write_audio_callback(
        self,
        stop_event: threading.Event,
        outdata: AudioArray,
        frames: int,
        status: object,
    ) -> None:
        if status:
            log_buffer.log('Audio', f'Audio callback status: {status}')
        with self.position_lock:
            start_pos = self.playback_position
            audio_data, _sample_rate = self._loaded_audio()
            end_pos = min(start_pos + frames, len(audio_data))
            chunk_size = end_pos - start_pos
            if chunk_size <= 0 or stop_event.is_set():
                outdata[:] = 0
                stop_event.set()
                return
            outdata[:chunk_size] = audio_data[start_pos:end_pos] * self.volume
            if chunk_size < frames:
                outdata[chunk_size:] = 0
            self.playback_position = end_pos

    def _create_output_stream(self, stop_event: threading.Event) -> _OutputStreamLike:
        sounddevice = _ensure_sounddevice()
        if sounddevice is None:
            msg = f'Playback unavailable: {_sounddevice_import_error}'
            raise RuntimeError(msg)

        def callback(
            outdata: AudioArray,
            frames: int,
            _time_info: object,
            status: object,
        ) -> None:
            self._write_audio_callback(stop_event, outdata, frames, status)

        _audio_data, sample_rate = self._loaded_audio()
        return sounddevice.OutputStream(
            samplerate=sample_rate,
            channels=2,
            dtype='float32',
            callback=callback,
            blocksize=2048,
        )

    def _wait_for_playback_stop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            time.sleep(0.01)
            with self.position_lock:
                audio_data, _sample_rate = self._loaded_audio()
                if self.playback_position >= len(audio_data):
                    self.should_stop = True
                    stop_event.set()

    @staticmethod
    def _close_output_stream(stream: _OutputStreamLike) -> None:
        try:
            stream.stop()
        except (RuntimeError, _portaudio_error()) as exc:
            log_buffer.log('Audio', f'Error stopping audio stream: {exc}')
        try:
            stream.close()
        except (RuntimeError, _portaudio_error()) as exc:
            log_buffer.log('Audio', f'Error closing audio stream: {exc}')

    def _finish_playback(
        self,
        stop_event: threading.Event,
        stream: _OutputStreamLike | None,
    ) -> None:
        is_current_playback = False
        with self.stream_lock:
            if self.stream is stream:
                self.stream = None
            if self.stop_event is stop_event:
                self.stop_event = None
                is_current_playback = True
        if not is_current_playback:
            return
        self.is_playing = False
        try:
            self._playback_ui_update.emit('▶')
        except RuntimeError:
            pass

    def _playback_worker(self, stop_event: threading.Event) -> None:
        """Worker thread for audio playback."""
        stream: _OutputStreamLike | None = None
        try:
            stream = self._create_output_stream(stop_event)
            with self.stream_lock:
                self.stream = stream
            stream.start()
            self._wait_for_playback_stop(stop_event)
        except (RuntimeError, TypeError, ValueError, _portaudio_error()) as exc:
            log_buffer.log('Audio', f'Playback error: {exc}')
        finally:
            if stream is not None:
                self._close_output_stream(stream)
            self._finish_playback(stop_event, stream)

    def _safe_set_play_pause_text(self, text: str) -> None:
        """Set play/pause button text from the main thread, safely."""
        try:
            self.play_pause_btn.setText(text)
        except RuntimeError:
            pass

    # Seeking

    def _start_scrub(self) -> None:
        """Pause while the handle is dragged, to play on from where it is let go."""
        self.is_scrubbing = True
        self._resume_after_scrub = self.is_playing
        if self.is_playing:
            self._pause()

    def _on_seek_value(self, value: int) -> None:
        """Follow a drag on the label, and seek to a click, a key or the wheel at once."""
        if self.is_scrubbing:
            self._show_time(value / 1000.0)
        else:
            self._seek(value / 1000.0)

    def _end_scrub(self) -> None:
        """Seek to where the handle was let go, and play on if it was playing."""
        self.is_scrubbing = False
        self._seek(self.progress_slider.value() / 1000.0)
        if self._resume_after_scrub:
            self._resume_after_scrub = False
            self._play()

    def _seek(self, seconds: float) -> None:
        """Move playback to a time; a playing stream carries on from there."""
        if self.sample_rate is None:
            return
        seconds = max(0.0, min(seconds, self.duration))
        with self.position_lock:
            self.playback_position = int(seconds * self.sample_rate)
        self._show_time(seconds)

    def _set_volume(self, value: int) -> None:
        """Set volume level."""
        # Logarithmic mapping: volume = (10^(value/100) - 1) / 9
        if value <= 0:
            self.volume = 0.0
        else:
            self.volume = (pow(10, value / 100.0) - 1.0) / 9.0

        if self.config_manager:
            self.config_manager.audio_volume = value

    # Showing the position

    def _update_ui(self) -> None:
        """Show the playing position, and stop the timer once playback stops."""
        if not self.is_scrubbing and self.sample_rate:
            with self.position_lock:
                current_time = self.playback_position / self.sample_rate
            with QSignalBlocker(self.progress_slider):
                self.progress_slider.setValue(int(current_time * 1000))
            self._show_time(current_time)

        # Keep button in sync with playback state (handles thread-safe UI updates)
        expected_text = '⏸' if self.is_playing else '▶'
        if self.play_pause_btn.text() != expected_text:
            self.play_pause_btn.setText(expected_text)
        if not self.is_playing:
            self.timer.stop()

    def _show_time(self, seconds: float) -> None:
        """Show a time against the duration, unless the label shows it already."""
        text = self._time_text(seconds)
        if self.time_label.text() != text:
            self.time_label.setText(text)

    def _time_text(self, seconds: float) -> str:
        return tr(
            'ui.cache.audio_player.value_value',
            value0=self._format_time(seconds),
            value1=self._format_time(self.duration),
        )

    def _format_time(self, seconds: float) -> str:
        """Format seconds as MM:SS.mmm."""
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        millis = int((seconds % 1) * 1000)
        return f'{minutes:02d}:{secs:02d}.{millis:03d}'

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.is_playing:
            self.timer.start()

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        self.timer.stop()
        super().hideEvent(event)

    def stop(self) -> None:
        """Stop playback and cleanup."""
        self.should_stop = True
        self.is_playing = False
        if self.stop_event:
            self.stop_event.set()

        if self.timer:
            self.timer.stop()

        self.stopped.emit()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Handle widget close."""
        self.stop()
        super().closeEvent(event)
