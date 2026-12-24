"""A player for one audio clip, with play, replay, seek and volume controls."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Final, Protocol, override

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fleasion.localization import tr
from fleasion.utils import log_buffer
from fleasion.utils.audio import backend
from fleasion.widgets.jump_slider import JumpSlider
from fleasion.widgets.spacing import GAP, PANEL_MARGINS
from fleasion.widgets.text import fit_label_to, style_text

if TYPE_CHECKING:
    from PySide6.QtGui import QHideEvent, QShowEvent

    from fleasion.utils.audio.clip import AudioClip, Samples

_REFRESH_MS: Final = 33
"""How often the playing position is shown, in milliseconds."""

_stream_lock = threading.Lock()
"""Held while a stream opens or closes, as PortAudio can't do either on two threads at once."""

_BLOCK_FRAMES: Final = 2048
"""How many frames PortAudio asks for at a time."""

_DEFAULT_VOLUME: Final = 70
"""The volume, from 0 to 100, of a player without settings."""


class _AudioSettings(Protocol):
    @property
    def audio_volume(self) -> int: ...

    @audio_volume.setter
    def audio_volume(self, value: int) -> None: ...


def _gain(volume: int) -> float:
    """What samples are multiplied by at a volume from 0 to 100, on a logarithmic scale."""
    return (10 ** (max(0, volume) / 100) - 1) / 9


def _format_time(seconds: float) -> str:
    """A time as MM:SS.mmm."""
    minutes, rest = divmod(int(seconds * 1000), 60_000)
    return f'{minutes:02d}:{rest // 1000:02d}.{rest % 1000:03d}'


class AudioPlayerWidget(QWidget):
    """A player for one clip.

    Each stretch of playback has its own thread and stop event. The thread
    opens and closes the PortAudio stream, as both can block for a while, and
    PortAudio calls back on a thread of its own for the samples. Neither thread
    touches Qt: the timer notices when playback ends.

    Python waits for playback threads before it exits, so PortAudio is never
    shut down while one is still using it.
    """

    def __init__(
        self,
        clip: AudioClip,
        parent: QWidget | None = None,
        settings: _AudioSettings | None = None,
    ) -> None:
        """
        Initialize the player, paused at the start.

        Args:
            clip: What to play
            parent: Parent widget
            settings: Where the chosen volume is remembered
        """
        super().__init__(parent)
        self.clip = clip
        self._settings = settings

        # The latest playback, whose stop event is set once it ends
        self.playback_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

        # The next frame to play, which the PortAudio thread moves on
        self.playback_position = 0
        self._position_lock = threading.Lock()

        # Dragging the position
        self._is_scrubbing = False
        self._resume_after_scrub = False

        volume = settings.audio_volume if settings else _DEFAULT_VOLUME
        self._gain = _gain(volume)
        self._setup_ui(volume)

        # The position is shown only while playing, and the timer waits otherwise
        self.timer = QTimer(self)
        self.timer.setInterval(_REFRESH_MS)
        self.timer.timeout.connect(self._show_playing)

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop)

    def _setup_ui(self, volume: int) -> None:
        # Volume
        self.volume_slider = JumpSlider()
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(volume)
        self.volume_slider.valueChanged.connect(self._set_volume)
        self.volume_slider.setFixedWidth(175)

        volume_row = QHBoxLayout()
        volume_row.setSpacing(GAP)
        volume_row.addStretch()
        volume_row.addWidget(QLabel(tr('ui.cache.audio_player.volume')))
        volume_row.addWidget(self.volume_slider)
        volume_row.addStretch()

        # Position, in milliseconds
        self.progress_slider = JumpSlider()
        self.progress_slider.setRange(0, int(self.clip.duration * 1000))
        self.progress_slider.valueChanged.connect(self._on_seek_value)
        self.progress_slider.sliderPressed.connect(self._start_scrub)
        self.progress_slider.sliderReleased.connect(self._end_scrub)
        self.progress_slider.setFixedWidth(226)

        progress_row = QHBoxLayout()
        progress_row.addStretch()
        progress_row.addWidget(self.progress_slider)
        progress_row.addStretch()

        # Buttons
        self.play_pause_btn = QPushButton(tr('ui.cache.audio_player.text'))
        self.play_pause_btn.clicked.connect(self.toggle_play_pause)
        self.play_pause_btn.setFixedSize(32, 32)
        self.play_pause_btn.setToolTip(tr('ui.cache.audio_player.play_pause'))

        self.replay_btn = QPushButton(tr('ui.cache.audio_player.text_2'))
        self.replay_btn.clicked.connect(self._replay)
        self.replay_btn.setFixedSize(32, 32)
        self.replay_btn.setToolTip(tr('ui.cache.audio_player.replay'))

        # Time, in a label sized once so its changing digits never move the buttons
        self.time_label = QLabel(self._time_text(0))
        style_text(self.time_label, tone='muted', pixel_size=11)
        fit_label_to(self.time_label, self._time_text(self.clip.duration))

        button_row = QHBoxLayout()
        button_row.setSpacing(GAP)
        button_row.addStretch()
        button_row.addWidget(self.play_pause_btn)
        button_row.addWidget(self.replay_btn)
        button_row.addWidget(self.time_label)
        button_row.addStretch()

        # The rows, centered in the panel
        rows = QVBoxLayout()
        rows.setSpacing(6)
        rows.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rows.addLayout(volume_row)
        rows.addLayout(progress_row)
        rows.addLayout(button_row)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.setSpacing(GAP)
        layout.addStretch()
        layout.addLayout(rows)
        layout.addStretch()

    # Controls

    @property
    def is_playing(self) -> bool:
        return self._stop_event is not None and not self._stop_event.is_set()

    def toggle_play_pause(self) -> None:
        """Pause if playing, or else play; during a drag, once the handle is let go."""
        if self._is_scrubbing:
            self._resume_after_scrub = not self._resume_after_scrub
        elif self.is_playing:
            self.stop()
        else:
            self._play()

    def stop(self) -> None:
        """Stop playing, and keep the position to play on from."""
        # The playback thread closes the stream, which can block
        if self._stop_event is not None:
            self._stop_event.set()
        self._show_playing()

    def _play(self) -> None:
        """Play from the position, or from the start once at the end."""
        self.stop()
        with self._position_lock:
            if self.playback_position >= len(self.clip.samples):
                self.playback_position = 0

        stop_event = threading.Event()
        self._stop_event = stop_event
        self.playback_thread = threading.Thread(
            target=self._run_playback, args=(stop_event,), name='fleasion-audio'
        )
        self.playback_thread.start()
        self._show_playing()

    def _replay(self) -> None:
        """Play from the start."""
        self.stop()
        with self._position_lock:
            self.playback_position = 0
        self._play()

    def _set_volume(self, volume: int) -> None:
        self._gain = _gain(volume)
        if self._settings:
            self._settings.audio_volume = volume

    # Playback, off the GUI thread

    def _run_playback(self, stop_event: threading.Event) -> None:
        """Play until the stop event is set, by a control or at the end of the clip."""
        try:
            self._play_stream(stop_event)
        finally:
            stop_event.set()

    def _play_stream(self, stop_event: threading.Event) -> None:
        sounddevice = backend.sounddevice()
        if sounddevice is None:
            log_buffer.log('Audio', 'Playback unavailable without PortAudio')
            return
        stream_errors = (RuntimeError, TypeError, ValueError, sounddevice.PortAudioError)

        def callback(outdata: Samples, frames: int, _time: object, status: object) -> None:
            if status:
                log_buffer.log('Audio', f'Audio callback status: {status}')
            self._fill(outdata, frames, stop_event)

        try:
            with _stream_lock:
                # Playback may have been stopped while PortAudio started or was busy
                if stop_event.is_set():
                    return
                stream = sounddevice.OutputStream(
                    samplerate=self.clip.sample_rate,
                    channels=2,
                    dtype='float32',
                    callback=callback,
                    blocksize=_BLOCK_FRAMES,
                )
        except stream_errors as exc:
            log_buffer.log('Audio', f'Error opening audio stream: {exc}')
            return

        # Stopping the stream plays what it has buffered, so the end is not cut off
        try:
            with _stream_lock:
                stream.start()
            stop_event.wait()
            with _stream_lock:
                stream.stop()
        except stream_errors as exc:
            log_buffer.log('Audio', f'Playback error: {exc}')

        try:
            with _stream_lock:
                stream.close()
        except stream_errors as exc:
            log_buffer.log('Audio', f'Error closing audio stream: {exc}')

    def _fill(self, outdata: Samples, frames: int, stop_event: threading.Event) -> None:
        """Give PortAudio the next frames, then silence and a stop once there are none."""
        with self._position_lock:
            start = self.playback_position
            chunk = self.clip.samples[start : start + frames]
            if stop_event.is_set() or not len(chunk):
                outdata[:] = 0
                stop_event.set()
                return
            self.playback_position = start + len(chunk)

        outdata[: len(chunk)] = chunk * self._gain
        outdata[len(chunk) :] = 0

    # Seeking

    def _start_scrub(self) -> None:
        """Pause while the handle is dragged, to play on from where it is let go."""
        self._is_scrubbing = True
        self._resume_after_scrub = self.is_playing
        self.stop()

    def _on_seek_value(self, value: int) -> None:
        """Follow a drag on the label, and seek to a click, a key or the wheel at once."""
        if self._is_scrubbing:
            self._show_time(value / 1000)
        else:
            self._seek(value / 1000)

    def _end_scrub(self) -> None:
        """Seek to where the handle was let go, and play on if it was playing."""
        self._is_scrubbing = False
        self._seek(self.progress_slider.value() / 1000)
        if self._resume_after_scrub:
            self._resume_after_scrub = False
            self._play()

    def _seek(self, seconds: float) -> None:
        """Move playback to a time; a playing stream carries on from there."""
        with self._position_lock:
            self.playback_position = int(seconds * self.clip.sample_rate)
        self._show_time(seconds)

    # Showing the state

    def _show_playing(self) -> None:
        """Show whether the clip is playing, and follow its position only while it is."""
        playing = self.is_playing
        self.play_pause_btn.setText(
            tr('ui.cache.audio_player.text_3') if playing else tr('ui.cache.audio_player.text')
        )
        self._show_position()

        if not playing or not self.isVisible():
            self.timer.stop()
        elif not self.timer.isActive():
            self.timer.start()

    def _show_position(self) -> None:
        """Show the playing position, unless the handle is being dragged."""
        if self._is_scrubbing:
            return
        seconds = self.playback_position / self.clip.sample_rate
        with QSignalBlocker(self.progress_slider):
            self.progress_slider.setValue(int(seconds * 1000))
        self._show_time(seconds)

    def _show_time(self, seconds: float) -> None:
        """Show a time against the duration, unless the label shows it already."""
        text = self._time_text(seconds)
        if self.time_label.text() != text:
            self.time_label.setText(text)

    def _time_text(self, seconds: float) -> str:
        return tr(
            'ui.cache.audio_player.value_value',
            value0=_format_time(seconds),
            value1=_format_time(self.clip.duration),
        )

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._show_playing()

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        self.timer.stop()
        super().hideEvent(event)
