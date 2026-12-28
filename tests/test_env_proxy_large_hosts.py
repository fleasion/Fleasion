"""Env Proxy next to a big hosts file, which it never uses itself."""

from __future__ import annotations

import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

import pytest

from fleasion.app.dialogs import hosts as hosts_dialogs
from fleasion.config.types import ProxyMode
from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.system import dns, host_os, hosts_file, processes
from fleasion.proxy.types import ProxyStartError
from tests.proxy_fakes import attach_runtime

if TYPE_CHECKING:
    from collections.abc import Callable

_HOST = 'assetdelivery.roblox.com'
_ENTRY = f'127.0.0.1 {_HOST} # Fleasion proxy entry\n'
_BLOCK_LIST = ''.join(f'0.0.0.0 ads{index}.example.com\n' for index in range(30_000))
_MIB = 1024 * 1024


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / 'hosts'
    monkeypatch.setattr(hosts_file, 'HOSTS_FILE', path)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(processes, 'other_proxy_owner_alive', lambda: False)
    return path


def _deny_reads(monkeypatch: pytest.MonkeyPatch, denied: Path) -> None:
    real_open = cast('Callable[..., object]', Path.open)

    def deny(self: Path, *args: object, **kwargs: object) -> object:
        if self == denied:
            raise PermissionError(13, 'Permission denied')
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', deny)


#
# Finding entries
#


@pytest.mark.parametrize(
    ('content', 'stale'),
    [
        (_BLOCK_LIST, False),
        (f'{_BLOCK_LIST}0.0.0.0 {_HOST}\n', False),
        (f'{_BLOCK_LIST}# 127.0.0.1 {_HOST}\n', False),
        (_BLOCK_LIST + _ENTRY, True),
        (f'{_BLOCK_LIST}::1 {_HOST.upper()}', True),
        (f'{_BLOCK_LIST}# Fleasion proxy entry\n{_BLOCK_LIST}', True),
        ('\n' * (3 * _MIB) + _ENTRY, True),
        # Lines longer than one block
        ('\0' * (3 * _MIB), False),
        ('127.0.0.1' + ' ad.example' * 300_000 + f' {_HOST}\n', True),
        ('127.0.0.1 localhost #' + ' ad.example' * 300_000 + f' {_HOST}\n', False),
        ('0.0.0.0' + ' ad.example' * 300_000 + f' {_HOST}\n', False),
        ('0.0.0.0' + ' ad.example' * 300_000 + '\n' + _ENTRY, True),
    ],
)
def test_large_hosts_files_are_searched_for_entries(
    hosts: Path, content: str, stale: bool
) -> None:
    hosts.write_text(content, encoding='utf-8')
    assert hosts.stat().st_size > 512 * 1024

    assert hosts_file.has_stale_hosts_entries({_HOST}) is stale


@pytest.mark.parametrize('offset', range(-60, 5, 3))
@pytest.mark.parametrize('line_start', ['\n', 'x'])
def test_entries_across_a_block_boundary_are_found(
    hosts: Path, offset: int, line_start: str
) -> None:
    hosts.write_bytes(b'y' * (_MIB + offset) + line_start.encode() + _ENTRY.encode())

    assert hosts_file.has_stale_hosts_entries({_HOST})


def test_large_hosts_file_is_not_loaded_whole(hosts: Path) -> None:
    hosts.write_bytes(b'0' * (40 * _MIB))
    tracemalloc.start()
    try:
        assert not hosts_file.has_stale_hosts_entries({_HOST})
        assert tracemalloc.get_traced_memory()[1] < 10 * _MIB
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize('content', [_ENTRY, _BLOCK_LIST + _ENTRY])
def test_unreadable_hosts_file_is_not_clean(
    hosts: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    hosts.write_text(content, encoding='utf-8')
    _deny_reads(monkeypatch, hosts)

    with pytest.raises(PermissionError):
        hosts_file.has_stale_hosts_entries({_HOST})


def test_missing_hosts_file_has_no_entries(hosts: Path) -> None:
    assert not hosts.exists()
    assert not hosts_file.has_stale_hosts_entries({_HOST})


#
# Proxy startup
#


class _Master(ProxyMaster):
    errors: list[ProxyStartError]

    def clean_up(self) -> bool:
        return self._cleanup_stale_proxy_startup_state(env_proxy_mode=True)

    @override
    def _emit_proxy_start_error(self, code: ProxyStartError, details: host_os.ErrorDetails) -> None:
        assert details['proxy_mode'] == ProxyMode.ENV
        self.errors.append(code)


@pytest.fixture
def master(monkeypatch: pytest.MonkeyPatch) -> _Master:
    monkeypatch.setattr(dns, 'flush_dns', lambda: None)
    proxy = _Master.__new__(_Master)
    attach_runtime(proxy)
    proxy.errors = []
    return proxy


def test_env_proxy_starts_next_to_a_big_block_list(hosts: Path, master: _Master) -> None:
    hosts.write_text(_BLOCK_LIST, encoding='utf-8')

    assert master.clean_up()
    assert master.errors == []


def test_env_proxy_refuses_a_large_file_with_its_own_entries(
    hosts: Path, master: _Master
) -> None:
    hosts.write_text(_BLOCK_LIST + _ENTRY, encoding='utf-8')

    assert not master.clean_up()
    assert master.errors == [ProxyStartError.HOSTS_FILE_TOO_LARGE]


def test_env_proxy_says_when_it_cannot_check_the_hosts_file(
    hosts: Path, master: _Master, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts.write_text(_ENTRY, encoding='utf-8')
    _deny_reads(monkeypatch, hosts)
    logged: list[tuple[str, str]] = []

    def log(category: str, message: str) -> None:
        logged.append((category, message))

    monkeypatch.setattr(hosts_file.log_buffer, 'log', log)

    assert master.clean_up()

    assert any(
        category == 'Error' and 'could not be checked' in message for category, message in logged
    )


#
# Startup prompt
#


class _Box:
    """A message box whose repair button is always clicked."""

    shown: list[str]

    class Icon:
        Warning = 1

    class ButtonRole:
        AcceptRole = 1
        ActionRole = 2
        RejectRole = 3

    class _Button:
        def setEnabled(self, _enabled: bool) -> None: ...

    def __init__(self, _parent: object = None) -> None:
        self._accept: object = None

    def addButton(self, _text: str, role: int) -> object:
        button = self._Button()
        if role == self.ButtonRole.AcceptRole:
            self._accept = button
        return button

    def clickedButton(self) -> object:
        return self._accept

    def setWindowTitle(self, title: str) -> None:
        self.shown.append(title)

    def setIcon(self, _icon: int) -> None: ...
    def setText(self, _text: str) -> None: ...
    def setInformativeText(self, _text: str) -> None: ...
    def setDefaultButton(self, _button: object) -> None: ...
    def exec(self) -> None: ...
    def show(self) -> None: ...
    def hide(self) -> None: ...
    def raise_(self) -> None: ...
    def activateWindow(self) -> None: ...


@pytest.fixture
def boxes(hosts: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The prompts that opened. Accepting one repairs the temporary hosts file."""
    shown: list[str] = []

    def repair(_owner: object) -> bool:
        return hosts_file.remove_hosts_entries({_HOST})

    def fail(_details: object) -> None:
        shown.append('failed')

    monkeypatch.setattr(_Box, 'shown', shown, raising=False)
    monkeypatch.setattr(hosts_dialogs, 'QMessageBox', _Box)
    monkeypatch.setattr(hosts_dialogs.QApplication, 'processEvents', lambda: None)
    monkeypatch.setattr(hosts_dialogs, 'visible_parent_widget', lambda: None)
    monkeypatch.setattr(hosts_dialogs, 'run_privileged_hosts_cleanup', repair)
    monkeypatch.setattr(hosts_dialogs, 'show_hosts_write_exhausted_dialog', fail)
    return shown


def test_a_big_block_list_opens_no_prompt(hosts: Path, boxes: list[str]) -> None:
    hosts.write_text(_BLOCK_LIST, encoding='utf-8')

    assert hosts_dialogs.show_env_proxy_stale_hosts_dialog()
    assert boxes == []


def test_a_repaired_block_list_may_stay_large(hosts: Path, boxes: list[str]) -> None:
    hosts.write_text(_BLOCK_LIST + _ENTRY, encoding='utf-8')

    assert hosts_dialogs.show_env_proxy_stale_hosts_dialog()

    assert len(boxes) == 1
    assert hosts.read_text(encoding='utf-8') == _BLOCK_LIST


def test_hosts_mode_still_needs_a_small_file(hosts: Path, boxes: list[str]) -> None:
    hosts.write_text(_BLOCK_LIST + _ENTRY, encoding='utf-8')
    details: host_os.ErrorDetails = {}
    assert hosts_file.hosts_file_is_oversized(details)

    assert not hosts_dialogs.show_oversized_hosts_file_dialog(details)
    assert boxes[-1] == 'failed'


def test_a_repair_that_cannot_be_checked_is_not_a_success(
    hosts: Path, boxes: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts.write_text(_BLOCK_LIST + _ENTRY, encoding='utf-8')

    def repair(_owner: object) -> bool:
        _deny_reads(monkeypatch, hosts)
        return True

    monkeypatch.setattr(hosts_dialogs, 'run_privileged_hosts_cleanup', repair)

    assert not hosts_dialogs.show_env_proxy_stale_hosts_dialog()
    assert boxes[-1] == 'failed'
