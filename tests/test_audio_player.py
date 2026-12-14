from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
from numpy.typing import NDArray
from PySide6.QtWidgets import QApplication

from fleasion.widgets.preview import audio_player
from fleasion.widgets.preview.audio_player import AudioPlayerWidget

_app: QApplication | None = None


def _qapp() -> QApplication:
    global _app
    app = QApplication.instance()
    _app = cast('QApplication', app) if app is not None else QApplication([])
    return _app


def _play(player: AudioPlayerWidget) -> None:
    callback = cast('Callable[[], None]', getattr(player, '_play'))
    callback()


def _thread(player: AudioPlayerWidget) -> threading.Thread:
    thread = player.playback_thread
    assert thread is not None
    return thread


def _stub_loaded_audio(player: AudioPlayerWidget) -> None:
    player.audio_data = np.zeros((4096, 2), dtype=np.float32)
    player.sample_rate = 44100
    player.duration = len(player.audio_data) / player.sample_rate


def _stub_nonzero_audio(player: AudioPlayerWidget) -> None:
    player.audio_data = np.full((4096, 2), 0.5, dtype=np.float32)
    player.sample_rate = 44100
    player.duration = len(player.audio_data) / player.sample_rate


class RecordingStream:
    def __init__(self) -> None:
        self.stop_calls = 0
        self.close_calls = 0
        self.stop_thread: threading.Thread | None = None
        self.close_thread: threading.Thread | None = None

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.stop_calls += 1
        self.stop_thread = threading.current_thread()

    def close(self) -> None:
        self.close_calls += 1
        self.close_thread = threading.current_thread()


def _recording_stream_factory(stream: RecordingStream) -> Callable[..., RecordingStream]:
    def factory(**_kwargs: object) -> RecordingStream:
        return stream

    return factory


def test_stop_does_not_close_stream_on_ui_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    monkeypatch.setattr(AudioPlayerWidget, '_load_audio', _stub_loaded_audio)
    player = AudioPlayerWidget('unused')
    stream = RecordingStream()
    stop_event = threading.Event()
    player.stream = stream
    player.stop_event = stop_event

    player.stop()

    assert stop_event.is_set()
    assert stream.stop_calls == 0
    assert stream.close_calls == 0
    player.deleteLater()


def test_playback_worker_closes_stream_after_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    monkeypatch.setattr(AudioPlayerWidget, '_load_audio', _stub_loaded_audio)
    stream = RecordingStream()
    audio_player._ensure_sounddevice()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        'fleasion.widgets.preview.audio_player.sd.OutputStream',
        _recording_stream_factory(stream),
    )
    player = AudioPlayerWidget('unused')

    _play(player)
    player.stop()
    thread = _thread(player)
    thread.join(timeout=1)

    assert not thread.is_alive()
    assert stream.stop_calls == 1
    assert stream.close_calls == 1
    assert stream.close_thread is not threading.current_thread()
    player.deleteLater()


def test_playback_callback_outputs_nonzero_float32_audio(monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    monkeypatch.setattr(AudioPlayerWidget, '_load_audio', _stub_nonzero_audio)
    captured: dict[str, object] = {}

    class CallbackStream(RecordingStream):
        def __init__(self, **kwargs: object) -> None:
            super().__init__()
            self.kwargs: dict[str, object] = kwargs
            captured['kwargs'] = kwargs

        def start(self) -> None:
            callback = cast(
                'Callable[[NDArray[np.float32], int, object, object], None]',
                self.kwargs['callback'],
            )
            channels = cast('int', self.kwargs['channels'])
            outdata: NDArray[np.float32] = np.zeros((128, channels), dtype=np.float32)
            callback(outdata, len(outdata), None, None)
            captured['outdata'] = outdata

    def callback_stream_factory(**kwargs: object) -> CallbackStream:
        return CallbackStream(**kwargs)

    audio_player._ensure_sounddevice()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        'fleasion.widgets.preview.audio_player.sd.OutputStream',
        callback_stream_factory,
    )
    player = AudioPlayerWidget('unused')

    _play(player)
    player.stop()
    thread = _thread(player)
    thread.join(timeout=1)

    kwargs = cast('dict[str, object]', captured['kwargs'])
    outdata = cast('NDArray[np.float32]', captured['outdata'])
    assert kwargs['dtype'] == 'float32'
    assert outdata.dtype == np.float32
    assert np.any(outdata != 0)
    player.deleteLater()


def test_play_is_noop_when_portaudio_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    monkeypatch.setattr(AudioPlayerWidget, '_load_audio', _stub_loaded_audio)
    monkeypatch.setattr('fleasion.widgets.preview.audio_player._sounddevice_loaded', True)
    monkeypatch.setattr('fleasion.widgets.preview.audio_player.sd', None)
    monkeypatch.setattr(
        'fleasion.widgets.preview.audio_player._sounddevice_import_error',
        "OSError: cannot load library 'libportaudioarm64.dll': error 0x7e",
    )
    player = AudioPlayerWidget('unused')

    _play(player)

    assert not player.is_playing
    assert player.playback_thread is None
    player.deleteLater()


def test_player_starts_when_portaudio_import_fails() -> None:
    script = textwrap.dedent('''\
        import builtins
        from unittest.mock import patch

        import numpy as np
        from PySide6.QtWidgets import QApplication

        original_import = builtins.__import__

        def import_without_portaudio(name, *args, **kwargs):
            if name == 'sounddevice':
                raise OSError('PortAudio unavailable for test')
            return original_import(name, *args, **kwargs)

        import sys

        from fleasion.widgets.preview import audio_player

        # PortAudio is only initialized on first playback
        assert 'sounddevice' not in sys.modules

        app = QApplication([])
        with (
            patch('builtins.__import__', side_effect=import_without_portaudio),
            patch.object(audio_player.AudioPlayerWidget, '_load_audio'),
        ):
            player = audio_player.AudioPlayerWidget('unused')
            player.audio_data = np.zeros((4096, 2), dtype=np.float32)
            player.sample_rate = 44100
            player._play()

        assert audio_player.sd is None
        assert 'PortAudio unavailable for test' in audio_player._sounddevice_import_error
        assert not player.is_playing
        assert player.playback_thread is None
        player.close()
    ''')
    result = subprocess.run(
        [sys.executable, '-c', script],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _stub_ten_seconds(player: AudioPlayerWidget) -> None:
    player.audio_data = np.zeros((441_000, 2), dtype=np.float32)
    player.sample_rate = 44100
    player.duration = 10.0


def test_seeking_jumps_to_clicks_and_resumes_after_a_drag(monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    _qapp()
    monkeypatch.setattr(AudioPlayerWidget, '_load_audio', _stub_ten_seconds)
    audio_player._ensure_sounddevice()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        'fleasion.widgets.preview.audio_player.sd.OutputStream',
        _recording_stream_factory(RecordingStream()),
    )
    player = AudioPlayerWidget('unused')
    player.show()
    slider = player.progress_slider
    try:
        # The clock is sized once, so its changing digits never lay out the player
        size = player.time_label.size()
        assert player.time_label.minimumSize() == player.time_label.maximumSize()

        # A click on the groove seeks there, rather than stepping a page
        QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider.width() * 3 // 4, slider.height() // 2))
        assert 6.0 < player.playback_position / 44100 < 9.0
        assert player.time_label.text().startswith('00:0')
        assert player.time_label.size() == size

        # The volume jumps to a click too, rather than stepping
        volume = player.volume_slider
        volume.setValue(0)
        QTest.mouseClick(
            volume,
            Qt.MouseButton.LeftButton,
            pos=QPoint(volume.width() * 3 // 4, volume.height() // 2),
        )
        assert 60 < volume.value() < 90

        # Keys seek too, and the timer only runs while playing
        assert not player.timer.isActive()
        slider.setFocus()
        before = player.playback_position
        QTest.keyClick(slider, Qt.Key.Key_Left)
        assert player.playback_position < before

        # Dragging pauses, and playback carries on from where the handle is let go
        _play(player)
        assert player.timer.isActive()
        slider.sliderPressed.emit()
        assert not player.is_playing
        slider.setValue(2000)
        slider.sliderReleased.emit()
        assert player.is_playing
        assert player.playback_position == 2 * 44100
    finally:
        player.stop()
        player.deleteLater()
