from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from fleasion.utils.audio import backend
from fleasion.utils.audio.clip import AudioClip
from fleasion.widgets.preview import audio_player
from fleasion.widgets.preview.audio_player import AudioPlayerWidget

_app: QApplication | None = None

type _Callback = Callable[[NDArray[np.float32], int, object, object], None]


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


def _clip(frames: int = 4096, value: float = 0.0) -> AudioClip:
    return AudioClip(np.full((frames, 2), value, dtype=np.float32), 44100)


def _process_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        _qapp().processEvents()
        time.sleep(0.001)


class RecordingStream:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.open_thread = threading.current_thread()
        self.stop_calls = 0
        self.close_calls = 0
        self.close_thread: threading.Thread | None = None

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.stop_calls += 1

    def close(self) -> None:
        self.close_calls += 1
        self.close_thread = threading.current_thread()

    def request(self, frames: int) -> NDArray[np.float32]:
        """The next frames, as PortAudio would ask for them."""
        outdata: NDArray[np.float32] = np.full((frames, 2), 9.0, dtype=np.float32)
        cast('_Callback', self.kwargs['callback'])(outdata, frames, None, None)
        return outdata


class FakeSoundDevice:
    PortAudioError = RuntimeError

    def __init__(self) -> None:
        self.streams: list[RecordingStream] = []

    def open_count(self) -> int:
        return sum(not stream.close_calls for stream in self.streams)

    def OutputStream(self, **kwargs: object) -> RecordingStream:
        stream = RecordingStream(**kwargs)
        self.streams.append(stream)
        return stream


@pytest.fixture(autouse=True)
def _stop_players() -> Iterator[None]:
    """Stop what a failed test left playing, as Python waits for playback before it exits."""
    yield
    for widget in _qapp().allWidgets():
        if isinstance(widget, AudioPlayerWidget):
            widget.stop()


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch) -> FakeSoundDevice:
    fake = FakeSoundDevice()
    monkeypatch.setattr(backend, 'sounddevice', lambda: fake)
    return fake


def test_the_stream_opens_and_closes_off_the_ui_thread(device: FakeSoundDevice) -> None:
    _qapp()
    player = AudioPlayerWidget(_clip())

    _play(player)
    _process_until(lambda: bool(device.streams))
    assert player.is_playing
    player.stop()
    assert not player.is_playing
    _thread(player).join(timeout=1)

    [stream] = device.streams
    assert stream.stop_calls == 1
    assert stream.close_calls == 1
    assert stream.open_thread is not threading.current_thread()
    assert stream.close_thread is not threading.current_thread()
    player.deleteLater()


def test_playback_fills_the_stream_and_ends_with_the_clip(device: FakeSoundDevice) -> None:
    _qapp()
    player = AudioPlayerWidget(_clip(frames=192, value=0.5))
    player.show()
    player.volume_slider.setValue(100)
    _play(player)
    _process_until(lambda: bool(device.streams))
    [stream] = device.streams
    assert stream.kwargs['dtype'] == 'float32'

    # The last chunk is padded with silence, and the one after it ends playback
    assert np.allclose(stream.request(128), 0.5)
    last = stream.request(128)
    assert np.allclose(last[:64], 0.5)
    assert not last[64:].any()
    assert player.is_playing
    assert not stream.request(128).any()
    assert not player.is_playing
    _process_until(lambda: player.play_pause_btn.text() == '▶')
    assert not player.timer.isActive()
    assert player.progress_slider.value() == player.progress_slider.maximum()

    # Playing again starts over
    _play(player)
    assert player.playback_position == 0
    player.stop()
    player.deleteLater()


def test_an_ended_stream_does_not_stop_the_next_one(device: FakeSoundDevice) -> None:
    _qapp()
    player = AudioPlayerWidget(_clip())
    _play(player)
    first = _thread(player)
    player.stop()
    _play(player)
    first.join(timeout=1)
    _qapp().processEvents()

    assert player.is_playing
    _process_until(lambda: device.open_count() == 1)
    player.stop()
    _process_until(lambda: not device.open_count())
    player.deleteLater()


def test_playing_again_during_a_drag_opens_no_second_stream(device: FakeSoundDevice) -> None:
    _qapp()
    player = AudioPlayerWidget(_clip(frames=441_000))
    _play(player)
    _process_until(lambda: device.open_count() == 1)

    # During a drag, Space decides whether letting go plays on
    for presses, plays in ((1, False), (1, True), (2, True)):
        player.progress_slider.sliderPressed.emit()
        for _ in range(presses):
            player.toggle_play_pause()
            assert not player.is_playing
        player.progress_slider.sliderReleased.emit()
        assert player.is_playing is plays
        _process_until(lambda: device.open_count() == int(player.is_playing))
    player.stop()
    _process_until(lambda: not device.open_count())
    player.deleteLater()


def test_a_stream_that_does_not_start_is_closed(
    device: FakeSoundDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_stream: RecordingStream) -> None:
        raise RuntimeError('no device')

    _qapp()
    monkeypatch.setattr(RecordingStream, 'start', fail)
    player = AudioPlayerWidget(_clip())
    _play(player)
    _thread(player).join(timeout=5)
    assert not player.is_playing
    assert device.open_count() == 0
    player.deleteLater()


def test_stopping_while_portaudio_starts_opens_no_stream(
    device: FakeSoundDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    _qapp()
    started = threading.Event()

    def slow_start() -> FakeSoundDevice:
        assert started.wait(5)
        return device

    monkeypatch.setattr(backend, 'sounddevice', slow_start)
    player = AudioPlayerWidget(_clip())
    _play(player)
    player.stop()
    started.set()
    _thread(player).join(timeout=5)
    assert not device.streams
    player.deleteLater()


def test_playbacks_take_turns_and_stopped_ones_never_open(
    device: FakeSoundDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    _qapp()
    busy: list[int] = []
    overlaps: list[int] = []

    def slow(_stream: RecordingStream) -> None:
        busy.append(1)
        overlaps.append(len(busy))
        time.sleep(0.05)
        busy.pop()

    monkeypatch.setattr(RecordingStream, 'start', slow)
    monkeypatch.setattr(RecordingStream, 'stop', slow)
    player = AudioPlayerWidget(_clip())
    for _ in range(10):
        _play(player)
        player.stop()
    _play(player)
    _process_until(lambda: device.open_count() == 1 and not busy)
    assert set(overlaps) == {1}
    assert len(device.streams) < 5
    player.stop()
    _process_until(lambda: not device.open_count())
    player.deleteLater()


def test_the_volume_is_remembered() -> None:
    class Settings:
        audio_volume = 40

    _qapp()
    settings = Settings()
    player = AudioPlayerWidget(_clip(), settings=settings)
    assert player.volume_slider.value() == 40
    player.volume_slider.setValue(55)
    assert settings.audio_volume == 55
    player.deleteLater()


def test_play_gives_up_when_portaudio_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    monkeypatch.setattr(backend, 'sounddevice', lambda: None)
    player = AudioPlayerWidget(_clip())
    player.show()

    logged: list[str] = []

    def log(_category: str, message: str) -> None:
        logged.append(message)

    monkeypatch.setattr(audio_player.log_buffer, 'log', log)
    _play(player)
    _process_until(lambda: not player.timer.isActive())

    assert not player.is_playing
    assert player.play_pause_btn.text() == '▶'
    assert len(logged) == 1
    player.deleteLater()


def test_a_missing_portaudio_is_only_looked_for_once(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[int] = []

    # A PortAudio that is found but fails to start raises a class of its own
    class PortAudioError(Exception):
        pass

    def fail() -> object:
        attempts.append(1)
        raise PortAudioError('No host API')

    load = getattr(backend, '_load')
    monkeypatch.setattr(backend, '_import_sounddevice', fail)
    load.cache_clear()
    try:
        assert backend.sounddevice() is None
        assert backend.sounddevice() is None
    finally:
        load.cache_clear()
    assert len(attempts) == 1


def test_making_a_player_does_not_start_portaudio(monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    monkeypatch.delitem(sys.modules, 'sounddevice', raising=False)
    AudioPlayerWidget(_clip()).deleteLater()
    assert 'sounddevice' not in sys.modules


# Decoding


def _encoded(tmp_path: Path, name: str, channels: int = 2, rate: int = 44100) -> bytes:
    import soundfile  # pyright: ignore[reportMissingTypeStubs]

    tone = 0.5 * np.sin(np.arange(rate) * 0.06).astype(np.float32)
    path = tmp_path / name
    write = cast('Callable[..., None]', soundfile.write)
    write(path, np.column_stack([tone] * channels), rate)
    return path.read_bytes()


@pytest.mark.parametrize('name', ['a.mp3', 'a.ogg', 'a.wav', 'a.flac'])
@pytest.mark.parametrize('channels', [1, 2])
def test_decoding_gives_stereo(tmp_path: Path, name: str, channels: int) -> None:
    clip = AudioClip.decode(_encoded(tmp_path, name, channels))

    assert clip.samples.dtype == np.float32
    assert clip.samples.shape[1] == 2
    assert clip.samples.flags.c_contiguous
    assert clip.sample_rate == 44100
    assert clip.duration == pytest.approx(1.0, abs=0.06)
    assert 0.4 < np.abs(clip.samples).max() <= 1.0


def test_surround_is_mixed_down(tmp_path: Path) -> None:
    clip = AudioClip.decode(_encoded(tmp_path, 'a.wav', channels=6))
    assert clip.samples.shape == (44100, 2)
    assert np.array_equal(clip.samples[:, 0], clip.samples[:, 1])


def test_an_mp3_without_a_clean_header_decodes(tmp_path: Path) -> None:
    data = _encoded(tmp_path, 'a.mp3')
    assert AudioClip.decode(b'\0' * 400 + data).duration > 0.9
    assert AudioClip.decode(data[137:]).duration > 0.1


def test_decoding_leaves_no_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _encoded(tmp_path, 'a.ogg')
    temporary = tmp_path / 'temporary'
    temporary.mkdir()
    monkeypatch.setattr('tempfile.tempdir', str(temporary))

    AudioClip.decode(data)
    with pytest.raises(RuntimeError):
        AudioClip.decode(b'not audio')
    assert not list(temporary.iterdir())


# Previews


def _held_decode(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, list[threading.Thread]]:
    """Hold every decode until the event is set, and list the threads decoding."""
    release = threading.Event()
    threads: list[threading.Thread] = []

    def decode(data: bytes) -> AudioClip:
        threads.append(threading.current_thread())
        assert release.wait(5)
        if data == b'bad':
            raise RuntimeError('broken')
        return _clip(frames=len(data) * 44100)

    monkeypatch.setattr(AudioClip, 'decode', decode)
    return release, threads


def test_the_panel_decodes_on_a_job_and_keeps_the_last_player(
    monkeypatch: pytest.MonkeyPatch, device: FakeSoundDevice
) -> None:
    from fleasion.cache.asset_content import AssetContent
    from fleasion.cache.preview.content import PreviewAsset
    from fleasion.widgets.preview.panel import PreviewPanel

    _qapp()
    release, threads = _held_decode(monkeypatch)
    panel = PreviewPanel(placeholder='')
    panel.show()

    def player() -> AudioPlayerWidget | None:
        return cast('AudioPlayerWidget | None', getattr(panel, '_audio_player'))

    def show(data: bytes) -> None:
        panel.show_asset(PreviewAsset(data, AssetContent.AUDIO))

    # Nothing is decoded on the GUI thread, and a slow decode says it is loading
    show(b'1')
    assert player() is None
    _process_until(panel.loading_label.isVisible)
    assert threading.current_thread() not in threads
    release.set()
    _process_until(lambda: player() is not None)
    first = player()
    assert first is not None
    assert first.isVisible()
    assert not panel.loading_label.isVisible()

    # The next asset stops the player, which stays on show until it is ready.
    # An asset passed over on the way is never shown
    _play(first)
    release.clear()
    show(b'22')
    show(b'333')
    assert player() is first
    assert first.isVisible()
    assert not first.is_playing

    # Nor does Space bring it back meanwhile
    space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(panel, space)
    assert not first.is_playing
    release.set()
    _process_until(lambda: player() is not first)
    second = player()
    assert second is not None
    assert second.clip.duration == 3
    assert not first.isVisible()
    _process_until(second.isVisible)
    QApplication.sendEvent(panel, space)
    assert second.is_playing

    # A sound that can't be decoded shows why
    show(b'bad')
    _process_until(lambda: panel.stack.currentWidget() is panel.text_view)
    assert 'broken' in panel.text_view.toPlainText()
    assert player() is None
    panel.shutdown()
    panel.deleteLater()


def test_the_modification_dialog_decodes_on_jobs(
    monkeypatch: pytest.MonkeyPatch, device: FakeSoundDevice
) -> None:
    from PySide6.QtWidgets import QLabel

    from fleasion.gui.modifications_tab import ModPreviewDialog
    from fleasion.modifications.manager import ModificationManager

    _qapp()
    release, threads = _held_decode(monkeypatch)

    def load_data(_dialog: ModPreviewDialog, mode: str) -> bytes:
        return b'1' if mode == 'mod' else b'bad'

    monkeypatch.setattr(ModPreviewDialog, '_load_data', load_data)
    dialog = ModPreviewDialog(cast('ModificationManager', None), 'sounds/a.ogg', 'A')
    dialog.show()
    assert not dialog.findChildren(AudioPlayerWidget)

    def labels() -> list[str]:
        return [label.text() for label in dialog.findChildren(QLabel)]

    release.set()
    _process_until(lambda: any('broken' in text for text in labels()))
    _process_until(lambda: bool(dialog.findChildren(AudioPlayerWidget)))
    assert len(threads) == 2
    assert threading.current_thread() not in threads
    [player] = dialog.findChildren(AudioPlayerWidget)
    _process_until(player.isVisible)

    # Closing the dialog stops the sound
    _play(player)
    dialog.close()
    assert not player.is_playing
    dialog.deleteLater()


def test_a_dialog_closed_early_drops_its_decodes(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleasion.gui.modifications_tab import ModPreviewDialog
    from fleasion.modifications.manager import ModificationManager

    _qapp()
    release, _threads = _held_decode(monkeypatch)

    def load_data(_dialog: ModPreviewDialog, _mode: str) -> bytes:
        return b'1'

    monkeypatch.setattr(ModPreviewDialog, '_load_data', load_data)
    dialog = ModPreviewDialog(cast('ModificationManager', None), 'sounds/a.ogg', 'A')
    dialog.show()
    dialog.reject()
    release.set()
    jobs = getattr(dialog, '_audio_jobs')
    _process_until(lambda: not getattr(jobs, '_running'))
    assert not dialog.findChildren(AudioPlayerWidget)
    dialog.deleteLater()


# Seeking


def test_seeking_jumps_to_clicks_and_resumes_after_a_drag(device: FakeSoundDevice) -> None:
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    _qapp()
    player = AudioPlayerWidget(_clip(frames=441_000))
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


def test_quitting_waits_for_playback_and_jobs(tmp_path: Path) -> None:
    script = textwrap.dedent('''\
        import sys, time
        import numpy as np
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from fleasion.utils.audio import backend
        from fleasion.utils.audio.clip import AudioClip
        from fleasion.utils.qt.jobs import Jobs
        from fleasion.widgets.preview.audio_player import AudioPlayerWidget

        class Stream:
            def __init__(self, **kwargs): pass
            def start(self): pass
            def stop(self): time.sleep(0.2)
            def close(self): print('stream closed', flush=True)

        class SoundDevice:
            PortAudioError = RuntimeError
            OutputStream = Stream

        def work():
            time.sleep(0.4)
            print('job done', flush=True)

        app = QApplication([])
        backend.sounddevice = lambda: SoundDevice
        player = AudioPlayerWidget(AudioClip(np.zeros((44100, 2), dtype=np.float32), 44100))
        player.toggle_play_pause()

        # The widget that started this job is gone before it ends
        jobs = Jobs()
        jobs.run(work, lambda _result: None, lambda _error: None)
        jobs.advance()
        del jobs
        QTimer.singleShot(100, app.quit)
        sys.exit(app.exec())
    ''')
    result = subprocess.run(
        [sys.executable, '-c', script],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={**os.environ, 'XDG_CONFIG_HOME': str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr
    assert sorted(result.stdout.splitlines()) == ['job done', 'stream closed']
