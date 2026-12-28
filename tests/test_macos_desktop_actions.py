"""macOS alerts in any language, and automatic cache clearing that never closes a Player."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleasion.utils.macos import desktop as macos

#
# Alerts
#

_STRING = r'"((?:[^"\\]|\\.)*)"'
_ESCAPES = {'\\n': '\n', '\\t': '\t', '\\r': '\r', '\\"': '"', '\\\\': '\\'}
"""Every escape AppleScript accepts in a string. It refuses to run a script with any other."""


def _read_alert(script: str) -> list[str]:
    match = re.fullmatch(f'display alert {_STRING} message {_STRING}', script)
    assert match is not None

    def unescape(text: str) -> str:
        return re.sub(r'\\.', lambda escape: _ESCAPES[escape.group()], text)

    return [unescape(text) for text in match.groups()]


@pytest.mark.parametrize(
    'title, message',
    [
        ('Fleasion', 'Plain English'),
        ('Fleasion läuft bereits', 'Schließe "Roblox" zuerst.\n\\Ordner'),
        ('Уже запущено', '正在运行 🎮'),
    ],
)
def test_alert_shows_text_in_any_language(
    monkeypatch: pytest.MonkeyPatch, title: str, message: str
) -> None:
    scripts: list[str] = []

    def run(args: list[str], *, timeout: float) -> object:
        del timeout
        scripts.append(args[-1])
        return SimpleNamespace(returncode=0, stderr=b'')

    monkeypatch.setattr(macos, '_run_binary_command', run)

    macos.show_message_box(title, message)

    assert _read_alert(scripts[0]) == [title, message]


def test_alert_that_cannot_be_shown_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    logs: list[str] = []

    def log(_category: str, message: str) -> None:
        logs.append(message)

    def run(_args: list[str], *, timeout: float) -> object:
        del timeout
        return SimpleNamespace(returncode=1, stderr=b'syntax error')

    monkeypatch.setattr(macos.log_buffer, 'log', log)
    monkeypatch.setattr(macos, '_run_binary_command', run)

    macos.show_message_box('Fleasion', 'Already running')

    assert logs == ['Fleasion: Already running']


#
# Automatic cache clearing
#


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    storage = tmp_path / 'Roblox' / 'rbx-storage.db'
    storage.parent.mkdir()
    storage.write_bytes(b'live')
    monkeypatch.setattr(macos, 'STORAGE_DB', storage)
    monkeypatch.setattr(macos, 'STORAGE_DB_GDK', tmp_path / 'gdk' / 'rbx-storage.db')
    monkeypatch.setattr(macos, 'APP_CACHE_DIR', tmp_path / 'cache')
    return storage


@pytest.mark.parametrize('still_open', ['native', 'managed'])
def test_automatic_clear_leaves_an_open_player_alone(
    monkeypatch: pytest.MonkeyPatch, storage: Path, still_open: str
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        pytest.fail('Automatic cache clearing must not close a Player')

    managed = object() if still_open == 'managed' else None
    monkeypatch.setattr(macos, 'active_managed_rosemary_session', lambda: managed)
    monkeypatch.setattr(macos, 'is_roblox_running', lambda: still_open == 'native')
    monkeypatch.setattr(macos, 'terminate_roblox', refuse)
    monkeypatch.setattr(macos, 'shutdown_managed_rosemary_session', refuse)

    deletion = macos.delete_cache(terminate_running=False)

    assert not deletion.complete
    assert deletion.messages == [
        'Roblox started or is still running; automatic cache deletion skipped'
    ]
    assert storage.read_bytes() == b'live'


def test_clearing_reports_a_file_it_could_not_delete(
    monkeypatch: pytest.MonkeyPatch, storage: Path
) -> None:
    def refuse(_path: Path) -> None:
        raise PermissionError

    monkeypatch.setattr(macos, 'active_managed_rosemary_session', lambda: None)
    monkeypatch.setattr(macos, 'is_roblox_running', lambda: False)
    monkeypatch.setattr(Path, 'unlink', refuse)

    deletion = macos.delete_cache()

    assert not deletion.complete
    assert 'Failed to delete storage database: permission denied' in deletion.messages
    assert storage.exists()


def test_automatic_clear_deletes_the_cache_of_a_closed_player(
    monkeypatch: pytest.MonkeyPatch, storage: Path
) -> None:
    monkeypatch.setattr(macos, 'active_managed_rosemary_session', lambda: None)
    monkeypatch.setattr(macos, 'is_roblox_running', lambda: False)

    deletion = macos.delete_cache(terminate_running=False)

    assert deletion.complete
    assert 'Storage database deleted successfully' in deletion.messages
    assert not storage.exists()
