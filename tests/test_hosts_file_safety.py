"""The hosts file keeps its content, its permissions and its clean-up guarantees."""

import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Never, cast

import pytest

from fleasion.proxy.system import dns, host_os
from fleasion.proxy.system import hosts_file as hosts_file_module
from tests.hosts_fakes import fill_disk_at

_HOST = 'assetdelivery.roblox.com'
_ENTRY = f'127.0.0.1 {_HOST} # Fleasion proxy entry\n'


@pytest.fixture
def hosts_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / 'etc' / 'hosts'
    path.parent.mkdir()
    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', path)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_WRITE_DELAY', 0)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(dns, 'flush_dns', _do_nothing)
    return path


def _do_nothing() -> None:
    return None


def _deny_reads(monkeypatch: pytest.MonkeyPatch, denied: Path) -> None:
    real_read_text = cast('Callable[..., str]', Path.read_text)

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == denied:
            raise PermissionError(13, 'Permission denied', str(self))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)


def test_unreadable_hosts_file_is_not_reported_as_clean(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file.write_text(_ENTRY, encoding='utf-8')
    _deny_reads(monkeypatch, hosts_file)
    details: dict[str, object] = {}

    assert not hosts_file_module.remove_hosts_entries({_HOST}, details)

    assert 'Permission denied' in str(details['error'])
    assert details['notify_user'] is True


def test_missing_hosts_file_is_clean(hosts_file: Path) -> None:
    assert not hosts_file.exists()
    assert hosts_file_module.remove_hosts_entries({_HOST})


def test_hosts_edits_keep_bytes_that_are_not_utf8(hosts_file: Path) -> None:
    original = b'127.0.0.1 localhost\n# caf\xe9 \xff\n10.0.0.1 vm # \xc3\xa9\n'
    hosts_file.write_bytes(original + f'203.0.113.9 {_HOST} #gu_acc\n'.encode())

    assert hosts_file_module.add_hosts_entries({_HOST})
    assert original in hosts_file.read_bytes()
    assert hosts_file_module.remove_hosts_entries({_HOST})

    assert hosts_file.read_bytes() == original


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows adds entries with its own endings')
def test_hosts_edits_keep_other_line_endings(hosts_file: Path) -> None:
    original = b'127.0.0.1 localhost\r\n10.0.0.1 vm\n10.0.0.2 nas\r\n'
    hosts_file.write_bytes(original)

    assert hosts_file_module.add_hosts_entries({_HOST})
    assert original in hosts_file.read_bytes()
    assert hosts_file_module.remove_hosts_entries({_HOST})

    assert hosts_file.read_bytes() == original


def test_hosts_edit_on_a_full_disk_keeps_the_old_content(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = b'127.0.0.1 localhost\n10.0.0.1 vm\n'
    hosts_file.write_bytes(original)
    fill_disk_at(monkeypatch, len(original) + 10)
    details: dict[str, object] = {}

    assert not hosts_file_module.add_hosts_entries({_HOST}, details)

    assert 'No space left' in str(details['error'])
    assert hosts_file.read_bytes() == original


def test_conflict_on_a_line_that_is_not_utf8_can_be_logged(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file.write_bytes(f'203.0.113.9 {_HOST} # caf'.encode() + b'\xe9\n')
    logged: list[str] = []

    def log(_category: str, message: str) -> None:
        # The log file is UTF-8, so a message it cannot encode would raise
        logged.append(message.encode('utf-8').decode('utf-8'))

    monkeypatch.setattr(hosts_file_module.log_buffer, 'log', log)

    assert not hosts_file_module.add_hosts_entries({_HOST})
    assert any(_HOST in message for message in logged)


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX file modes')
@pytest.mark.parametrize('mode', [0o644, 0o664])
def test_fallback_write_keeps_the_hosts_file_mode(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch, mode: int
) -> None:
    hosts_file.write_text('127.0.0.1 localhost\n', encoding='utf-8')
    hosts_file.chmod(mode)
    real_write_text = cast('Callable[..., int]', Path.write_text)

    def write_text(self: Path, *args: object, **kwargs: object) -> int:
        if self == hosts_file:
            raise PermissionError(13, 'locked')
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'write_text', write_text)

    assert hosts_file_module.add_hosts_entries({_HOST})

    assert _ENTRY in hosts_file.read_text(encoding='utf-8')
    assert stat.S_IMODE(hosts_file.stat().st_mode) == mode


def test_cleanup_handles_a_large_hosts_file(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block_list = ''.join(f'0.0.0.0 ads{index}.example.com\n' for index in range(30_000))
    hosts_file.write_text(block_list + _ENTRY, encoding='utf-8')
    assert hosts_file.stat().st_size > 512 * 1024
    cancelled: list[bool] = []
    monkeypatch.setattr(
        hosts_file_module, 'cancel_hosts_cleanup_on_reboot', lambda: cancelled.append(True)
    )

    assert hosts_file_module.cleanup_hosts_entries({_HOST})

    assert hosts_file.read_text(encoding='utf-8') == block_list
    assert cancelled == [True]


@pytest.fixture
def pending_renames(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Collect boot-time renames instead of writing them to the registry."""
    renames: list[tuple[str, str]] = []

    def schedule(source: str, destination: str) -> None:
        renames.append((source, destination))

    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(hosts_file_module, '_schedule_pending_hosts_rename', schedule)
    return renames


def _nt_file(path: str) -> Path:
    return Path(path.removeprefix('!').removeprefix('\\??\\'))


def test_reboot_copy_is_not_scheduled_when_the_hosts_file_cannot_be_read(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch, pending_renames: list[tuple[str, str]]
) -> None:
    hosts_file.write_text('127.0.0.1 localhost\n' + _ENTRY, encoding='utf-8')
    _deny_reads(monkeypatch, hosts_file)

    hosts_file_module.schedule_hosts_cleanup_on_reboot()

    assert pending_renames == []


def test_reboot_copy_replaces_the_existing_hosts_file(
    hosts_file: Path, pending_renames: list[tuple[str, str]]
) -> None:
    hosts_file.write_bytes(b'127.0.0.1 localhost # caf\xe9\n' + _ENTRY.encode())

    hosts_file_module.schedule_hosts_cleanup_on_reboot()

    [(source, destination)] = pending_renames
    # Without the leading mark, Windows refuses to replace a file that exists
    assert destination == f'!\\??\\{hosts_file}'
    assert _nt_file(source).read_bytes() == b'127.0.0.1 localhost # caf\xe9\n'


def test_reboot_copy_is_on_disk_before_it_is_scheduled(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch, pending_renames: list[tuple[str, str]]
) -> None:
    """Otherwise a power cut could leave an empty copy for the next boot to install."""
    hosts_file.write_bytes(b'127.0.0.1 localhost\n')
    synced: list[tuple[int, int]] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        real_fsync(fd)
        synced.append((os.fstat(fd).st_size, len(pending_renames)))

    monkeypatch.setattr(os, 'fsync', fsync)

    hosts_file_module.schedule_hosts_cleanup_on_reboot()

    assert synced == [(hosts_file.stat().st_size, 0)]
    assert len(pending_renames) == 1


def test_reboot_copy_sits_beside_the_hosts_file(
    hosts_file: Path, pending_renames: list[tuple[str, str]]
) -> None:
    """The rename has to stay on one drive."""
    hosts_file.write_text('127.0.0.1 localhost\n', encoding='utf-8')

    hosts_file_module.schedule_hosts_cleanup_on_reboot()

    [(source, _destination)] = pending_renames
    assert _nt_file(source).parent == hosts_file.parent


def test_failed_reboot_copy_leaves_nothing_an_older_rename_could_use(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch, pending_renames: list[tuple[str, str]]
) -> None:
    hosts_file.write_text('127.0.0.1 localhost\n', encoding='utf-8')
    hosts_file_module.schedule_hosts_cleanup_on_reboot()
    copy = _nt_file(pending_renames[0][0])
    assert copy.is_file()

    def fail(_source: str, _destination: str) -> Never:
        raise PermissionError(5, 'Access is denied')

    monkeypatch.setattr(hosts_file_module, '_schedule_pending_hosts_rename', fail)
    hosts_file_module.schedule_hosts_cleanup_on_reboot()

    assert not copy.exists()
