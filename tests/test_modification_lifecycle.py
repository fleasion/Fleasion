"""Saving, queueing, cancelling and signing in around modifications."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from PySide6.QtCore import Qt

from fleasion.modifications import manager as modifications_manager
from fleasion.modifications.global_settings_manager import GlobalSettingsManager
from fleasion.modifications.manager import ModificationManager

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import IO

    from fleasion.modifications.types import FastFlagSettings, NewModificationEntry
    from fleasion.utils.formats.json_types import JsonValue

_FLAGS_REL = Path('ClientSettings') / 'ClientAppSettings.json'
_TARGET = 'content/textures/cursor.png'
_WAIT_SECONDS = 5.0


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder a manager keeps its data in, with one install to modify."""
    folder = tmp_path / 'config'
    folder.mkdir()
    install = tmp_path / 'install'
    install.mkdir()
    monkeypatch.setattr(modifications_manager, 'MODIFICATIONS_JSON', folder / 'modifications.json')
    monkeypatch.setattr(modifications_manager, 'MOD_ORIGINALS_DIR', folder / 'ModOriginals')
    monkeypatch.setattr(modifications_manager, 'MOD_CACHE_DIR', folder / 'ModCache')
    monkeypatch.setattr(modifications_manager, 'READ_ONLY_STATE_FILE', folder / 'modes.json')
    monkeypatch.setattr(modifications_manager, '_find_roblox_dirs', lambda: [install])
    no_dirs: list[Path] = []
    monkeypatch.setattr(
        GlobalSettingsManager, '_find_all_user_roblox_dirs', staticmethod(lambda: no_dirs)
    )
    return folder


def _save(config: Path, **data: object) -> None:
    (config / 'modifications.json').write_text(
        json.dumps({'entries': [], 'fast_flags': {}, 'global_settings': {}, **data}),
        encoding='utf-8',
    )


def _saved(config: Path) -> dict[str, object]:
    return json.loads((config / 'modifications.json').read_text(encoding='utf-8'))


def _new_entry(source_type: str, source_value: str, target: str = _TARGET) -> NewModificationEntry:
    return {
        'display_name': target,
        'target_path': target,
        'source_type': source_type,
        'source_value': source_value,
    }


#
# Cancelled modifications
#


def test_a_slow_mod_writes_nothing_after_it_was_reset(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    downloading, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_download(*_args: object, **_kwargs: object) -> bytes:
        downloading.set()
        assert release.wait(_WAIT_SECONDS)
        return b'mod'

    monkeypatch.setattr(modifications_manager, 'http_get', slow_download)
    manager = ModificationManager()

    def note_finished(_entry_id: str) -> None:
        finished.set()

    manager.apply_finished.connect(note_finished, Qt.ConnectionType.DirectConnection)

    entry_id = manager.add_entry(_new_entry('cdn_url', 'https://example.invalid/cursor.png'))
    assert downloading.wait(_WAIT_SECONDS)
    assert manager.clear_entry(entry_id)
    release.set()
    assert finished.wait(_WAIT_SECONDS)

    assert not (tmp_path / 'install' / _TARGET).exists()


@pytest.mark.parametrize('undo', ['clear_entry', 'remove_entry'])
def test_a_mod_reset_before_its_thread_starts_is_not_applied(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch, undo: str
) -> None:
    del config
    started: list[Callable[[], object]] = []

    def run_later(func: Callable[..., object]) -> Callable[..., None]:
        return lambda *args: started.append(lambda: func(*args))

    monkeypatch.setattr(modifications_manager, 'run_in_thread', run_later)
    source = tmp_path / 'source.png'
    source.write_bytes(b'mod')
    manager = ModificationManager()

    entry_id = manager.add_entry(_new_entry('local_file', str(source)))
    assert getattr(manager, undo)(entry_id)
    for start in started:
        start()

    assert not (tmp_path / 'install' / _TARGET).exists()


def test_a_slow_mod_writes_nothing_after_everything_was_restored(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    downloading, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_download(*_args: object, **_kwargs: object) -> bytes:
        downloading.set()
        assert release.wait(_WAIT_SECONDS)
        return b'mod'

    monkeypatch.setattr(modifications_manager, 'http_get', slow_download)
    manager = ModificationManager()

    def note_finished(_entry_id: str) -> None:
        finished.set()

    manager.apply_finished.connect(note_finished, Qt.ConnectionType.DirectConnection)

    manager.add_entry(_new_entry('cdn_url', 'https://example.invalid/cursor.png'))
    assert downloading.wait(_WAIT_SECONDS)
    manager.restore_all()
    release.set()
    assert finished.wait(_WAIT_SECONDS)
    assert not (tmp_path / 'install' / _TARGET).exists()

    # Switching clients restores and then applies everything again
    manager.reapply_all()
    assert (tmp_path / 'install' / _TARGET).read_bytes() == b'mod'


#
# Turning FastFlags off
#


def test_a_delayed_write_does_not_turn_fast_flags_back_on(tmp_path: Path, config: Path) -> None:
    _save(config, fast_flags_enabled=True)
    manager = ModificationManager()
    manager.fast_flags_enabled = False

    manager.write_fast_flags({'grey_sky': True})

    assert not manager.fast_flags_enabled
    assert not (tmp_path / 'install' / _FLAGS_REL).exists()
    # The choice is kept for when FastFlags are turned on again
    assert _saved(config)['fast_flags'] == {'grey_sky': True}


def test_queued_changes_do_not_turn_fast_flags_back_on(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(config, fast_flags_enabled=True)
    manager = ModificationManager()
    caps: list[int | None] = []
    monkeypatch.setattr(manager.global_settings_manager, 'write', caps.append)
    manager.framerate_cap = 240
    manager.pending_modifications_queue.enqueue_fast_flags({'grey_sky': True})
    manager.pending_modifications_queue.enqueue_framerate_cap(240)

    manager.fast_flags_enabled = False
    manager.apply_pending_modifications()

    assert not manager.fast_flags_enabled
    assert not (tmp_path / 'install' / _FLAGS_REL).exists()
    assert caps == []


def test_enabled_fast_flags_are_still_written(tmp_path: Path, config: Path) -> None:
    del config
    manager = ModificationManager()
    manager.fast_flags_enabled = True

    manager.write_fast_flags({'grey_sky': True})

    assert (tmp_path / 'install' / _FLAGS_REL).is_file()


def test_changes_queued_while_roblox_runs_survive_closing_fleasion(config: Path) -> None:
    _save(config, fast_flags_enabled=True, fast_flags={'grey_sky': False})
    manager = ModificationManager()

    manager.pending_modifications_queue.enqueue_fast_flags({'grey_sky': True})
    manager.restore_all()

    assert ModificationManager().fast_flags == {'grey_sky': True}


def _refuse_deleting(patch: pytest.MonkeyPatch, denied: Path) -> None:
    unlink = Path.unlink

    def fake_unlink(path: Path, missing_ok: bool = False) -> None:
        if path == denied:
            raise PermissionError
        unlink(path, missing_ok=missing_ok)

    patch.setattr(Path, 'unlink', fake_unlink)


def test_flags_that_could_not_be_turned_off_are_removed_on_exit(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    settings = tmp_path / 'install' / _FLAGS_REL
    manager = ModificationManager()
    manager.fast_flags_enabled = True
    manager.write_fast_flags({'grey_sky': True})

    with monkeypatch.context() as patch:
        _refuse_deleting(patch, settings)
        manager.fast_flags_enabled = False
    assert settings.exists()
    manager.restore_all()

    assert not settings.exists()


def test_flags_restored_during_a_reapply_stay_restored(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(
        config,
        entries=[{'id': 'a', **_new_entry('cdn_url', 'https://example.invalid/cursor.png')}],
        fast_flags_enabled=True,
        fast_flags={'grey_sky': True},
        global_settings={'framerate_cap': 240},
    )
    manager = ModificationManager()
    caps: list[int | None] = []
    monkeypatch.setattr(manager.global_settings_manager, 'write', caps.append)

    # Fleasion is closed while the first download is still running
    def slow_download(*_args: object, **_kwargs: object) -> bytes:
        manager.restore_all()
        return b'mod'

    monkeypatch.setattr(modifications_manager, 'http_get', slow_download)
    manager.reapply_all()

    assert not (tmp_path / 'install' / _FLAGS_REL).exists()
    assert caps == []


def test_flags_and_cap_never_change_during_another_write(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    manager = ModificationManager()
    manager.framerate_cap = 240
    lock = cast('threading.Lock', manager.__dict__['_fs_lock'])
    calls: list[tuple[str, bool]] = []

    def note(name: str) -> Callable[..., set[Path]]:
        def call(*_args: object) -> set[Path]:
            calls.append((name, lock.locked()))
            return set()

        return call

    monkeypatch.setattr(manager.fflag_manager, 'write', note('write flags'))
    monkeypatch.setattr(manager.fflag_manager, 'restore', note('restore flags'))
    monkeypatch.setattr(manager.global_settings_manager, 'write', note('write cap'))
    monkeypatch.setattr(manager.global_settings_manager, 'restore', note('restore cap'))

    manager.fast_flags_enabled = True
    manager.write_fast_flags({'grey_sky': True})
    manager.reapply_all()
    manager.fast_flags_enabled = False
    manager.restore_all()

    written, restored = ['write flags', 'write cap'], ['restore flags', 'restore cap']
    assert calls == [(name, True) for name in (*written * 2, *restored * 2)]


#
# Saved data
#


def _refuse_reading(patch: pytest.MonkeyPatch, denied: Path, times: int | None = None) -> None:
    """Refuse to read one file, as when another program has it locked."""
    read_bytes = Path.read_bytes
    left = times

    def fake_read_bytes(path: Path) -> bytes:
        nonlocal left
        if path == denied and left != 0:
            left = None if left is None else left - 1
            raise PermissionError
        return read_bytes(path)

    patch.setattr(Path, 'read_bytes', fake_read_bytes)


def test_a_brief_lock_on_the_saved_modifications_is_waited_for(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(config, fast_flags={'grey_sky': True})

    _refuse_reading(monkeypatch, config / 'modifications.json', times=1)
    manager = ModificationManager()

    assert manager.fast_flags == {'grey_sky': True}
    assert not manager.saved_file_unreadable


def test_modifications_that_cannot_be_read_for_now_are_not_saved_over(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = [{'id': 'a', **_new_entry('local_file', 'cursor.png')}]
    _save(config, entries=entries, fast_flags_enabled=True, fast_flags={'grey_sky': True})
    saved = (config / 'modifications.json').read_bytes()

    with monkeypatch.context() as patch:
        _refuse_reading(patch, config / 'modifications.json')
        manager = ModificationManager()
        manager.framerate_cap = 240
    assert manager.saved_file_unreadable
    assert (config / 'modifications.json').read_bytes() == saved
    assert list(config.glob('modifications.json.unreadable-*')) == []

    # The next save after it can be read again keeps both
    manager.fast_flags = {'pause_voxelizer': True}
    kept = ModificationManager()
    assert [entry['id'] for entry in kept.entries] == ['a']
    assert kept.fast_flags_enabled
    assert kept.fast_flags == {'pause_voxelizer': True}
    assert kept.framerate_cap == 240


def test_damaged_modifications_that_cannot_be_renamed_are_not_saved_over(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = config / 'modifications.json'
    saved.write_bytes(b'{"entries": [')
    replace = Path.replace

    def fake_replace(path: Path, target: Path) -> Path:
        if path == saved:
            raise PermissionError
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'replace', fake_replace)
        manager = ModificationManager()
        manager.fast_flags = {'grey_sky': True}
    assert saved.read_bytes() == b'{"entries": ['

    manager.fast_flags = {'pause_voxelizer': True}
    assert _saved(config)['fast_flags'] == {'pause_voxelizer': True}
    assert [path.read_bytes() for path in config.glob('*.unreadable-*')] == [b'{"entries": [']


def test_the_newest_of_two_overlapping_saves_is_kept(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = ModificationManager()
    write_json = modifications_manager.write_json
    writing, release = threading.Event(), threading.Event()

    def slow_first_write(path: Path, data: JsonValue) -> None:
        if not writing.is_set():
            writing.set()
            assert release.wait(_WAIT_SECONDS)
        write_json(path, data)

    def save(cap: int) -> None:
        manager.global_settings = {'framerate_cap': cap}

    monkeypatch.setattr(modifications_manager, 'write_json', slow_first_write)
    older = threading.Thread(target=save, args=(60,))
    newer = threading.Thread(target=save, args=(240,))
    older.start()
    assert writing.wait(_WAIT_SECONDS)
    newer.start()
    newer.join(0.2)
    release.set()
    for thread in (older, newer):
        thread.join(_WAIT_SECONDS)

    assert _saved(config)['global_settings'] == {'framerate_cap': 240}


def test_modifications_saved_in_a_legacy_encoding_load(config: Path) -> None:
    data = {'entries': [{'id': 'a', 'display_name': 'Canción', 'target_path': _TARGET}]}
    (config / 'modifications.json').write_bytes(
        json.dumps(data, ensure_ascii=False).encode('cp1252')
    )

    assert ModificationManager().entries[0].get('display_name') == 'Canción'


@pytest.mark.parametrize('content', [b'{"entries": [{"id": "a"', b'\xff\x00\x81garbage', b'[1, 2]'])
def test_unreadable_modifications_are_set_aside_instead_of_erased(
    config: Path, content: bytes
) -> None:
    (config / 'modifications.json').write_bytes(content)
    manager = ModificationManager()

    manager.fast_flags = {'grey_sky': True}

    kept = [path.read_bytes() for path in config.glob('modifications.json.unreadable-*')]
    assert kept == [content]
    assert _saved(config)['fast_flags'] == {'grey_sky': True}


def test_a_failed_save_keeps_the_previous_modifications(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(config, fast_flags={'grey_sky': True})
    manager = ModificationManager()

    # Stands in for the disk filling up or Fleasion being killed partway
    def fail_partway(_data: object, handle: object, **_kwargs: object) -> None:
        cast('IO[str]', handle).write('{"entries": [')
        msg = 'No space left on device'
        raise OSError(msg)

    monkeypatch.setattr(json, 'dump', fail_partway)
    with pytest.raises(OSError, match='No space'):
        manager.fast_flags = {'pause_voxelizer': True}

    assert _saved(config)['fast_flags'] == {'grey_sky': True}


def test_simultaneous_saves_leave_a_complete_file(config: Path) -> None:
    manager = ModificationManager()
    start = threading.Barrier(4)
    broken: list[Exception] = []

    def save_repeatedly(size: int) -> None:
        start.wait()
        for index in range(60):
            try:
                manager.fast_flags = cast(
                    'FastFlagSettings', {f'flag-{number}': index for number in range(size)}
                )
                _saved(config)
            except (ValueError, OSError, RuntimeError) as exc:
                broken.append(exc)

    threads = [
        threading.Thread(target=save_repeatedly, args=(size,)) for size in (5, 400, 900, 1500)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert broken == []


#
# Signing in on macOS
#


class _SignedOutScraper:
    """A cache scraper whose login only appears once the user signs in."""

    def __init__(self) -> None:
        self.signed_in = threading.Event()
        self.waits = 0

    def get_roblosecurity(self, *, wait: bool = False) -> str | None:
        if wait:
            self.waits += 1
            assert self.signed_in.wait(_WAIT_SECONDS)
        return 'cookie' if self.signed_in.is_set() else None

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]:
        del asset_id
        return (b'mod', 200) if extra_headers else (None, 403)


def test_reapplying_does_not_wait_for_a_sign_in(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scraper = _SignedOutScraper()

    def find_login(**_kwargs: object) -> str | None:
        return scraper.get_roblosecurity()

    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr('fleasion.utils.roblox.auth.get_roblosecurity', find_login)
    source = tmp_path / 'source.png'
    source.write_bytes(b'local')
    _save(
        config,
        entries=[
            {'id': 'asset', **_new_entry('asset_id', '123')},
            {'id': 'local', **_new_entry('local_file', str(source), 'content/other.png')},
        ],
    )
    manager = ModificationManager(cache_scraper=scraper)
    applied = threading.Event()

    def note_applied(entry_id: str, status: str, _error: str) -> None:
        if (entry_id, status) == ('asset', 'applied'):
            applied.set()

    manager.entry_status_changed.connect(note_applied, Qt.ConnectionType.DirectConnection)

    reapply = threading.Thread(target=manager.reapply_all, daemon=True)
    reapply.start()
    reapply.join(1.0)
    finished_signed_out = not reapply.is_alive()
    manager_reapplied = threading.Thread(target=manager.reapply_all, daemon=True)
    if finished_signed_out:
        manager_reapplied.start()
        manager_reapplied.join(1.0)
    scraper.signed_in.set()

    assert finished_signed_out
    assert (tmp_path / 'install' / 'content' / 'other.png').read_bytes() == b'local'

    # Signing in later applies what needed the login, with one waiter for all of it
    assert applied.wait(_WAIT_SECONDS)
    assert (tmp_path / 'install' / _TARGET).read_bytes() == b'mod'
    assert scraper.waits == 1
