"""Starting in Hosts mode clears what a crashed session left behind."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

import pytest

from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.system import dns, host_os, hosts_file, hosts_watchdog, processes
from tests.proxy_fakes import attach_runtime

if TYPE_CHECKING:
    from pathlib import Path

_ENTRY = '127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\n'


class _Master(ProxyMaster):
    def clean_up(self) -> bool:
        return self._cleanup_stale_proxy_startup_state(env_proxy_mode=False)

    @override
    def _emit_proxy_start_error(self, *_args: object, **_kwargs: object) -> None:
        pass


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / 'hosts'
    monkeypatch.setattr(hosts_file, 'HOSTS_FILE', path)
    monkeypatch.setattr(hosts_file, '_HOSTS_WRITE_DELAY', 0)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(host_os, 'IS_LINUX', False)
    monkeypatch.setattr(hosts_watchdog, 'delete_watchdog_task', lambda: None)
    monkeypatch.setattr(dns, 'flush_dns', lambda: None)
    return path


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The boot-time replacements, kept here instead of in the registry."""
    sources: list[str] = []

    def schedule(source: str, _destination: str) -> None:
        sources.append(source)

    def cancel(source: str) -> bool:
        sources.remove(source)
        return True

    monkeypatch.setattr(hosts_file, '_schedule_pending_hosts_rename', schedule)
    monkeypatch.setattr(hosts_file, '_cancel_pending_hosts_rename', cancel)
    return sources


def _make_master() -> _Master:
    master = _Master.__new__(_Master)
    attach_runtime(master)
    return master


def test_an_old_boot_copy_cannot_undo_later_hosts_edits(
    hosts: Path, scheduled: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, 'other_proxy_owner_alive', lambda: False)
    hosts.write_text(_ENTRY, encoding='utf-8')
    hosts_file.schedule_hosts_cleanup_on_reboot()
    hosts.write_text(f'10.0.0.1 added-later\n{_ENTRY}', encoding='utf-8')

    assert _make_master().clean_up()

    assert scheduled == []
    assert hosts.read_text(encoding='utf-8') == '10.0.0.1 added-later\n'
    assert list(hosts.parent.iterdir()) == [hosts]


@pytest.mark.parametrize('other_owner', [True, False])
def test_the_boot_copy_stays_while_entries_may_remain(
    hosts: Path, scheduled: list[str], monkeypatch: pytest.MonkeyPatch, other_owner: bool
) -> None:
    monkeypatch.setattr(processes, 'other_proxy_owner_alive', lambda: other_owner)
    hosts.write_text(_ENTRY, encoding='utf-8')
    hosts_file.schedule_hosts_cleanup_on_reboot()

    def refuse(_content: str) -> None:
        raise PermissionError(13, 'locked')

    monkeypatch.setattr(hosts_file, '_write_hosts_file', refuse)

    # Another running owner is left alone, and otherwise the cleanup fails
    assert _make_master().clean_up() is other_owner

    assert len(scheduled) == 1
