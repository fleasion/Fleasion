"""Keeping macOS interception alive, and the helper's hosts edits in order."""

import json
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import cast

import pytest

from fleasion import macos_proxy_helper_daemon as daemon
from fleasion.utils.macos import proxy_helper as client
from tests.hosts_fakes import fill_disk_at

_HOSTS = {'assetdelivery.roblox.com', 'gamejoin.roblox.com'}


@pytest.fixture
def hosts_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Connect the real client to the real request handler, without a socket."""
    path = tmp_path / 'hosts'
    path.write_text('127.0.0.1 localhost\n', encoding='utf-8')
    token_file = tmp_path / 'token'
    token_file.write_text('x' * 48, encoding='utf-8')
    monkeypatch.setattr(daemon, 'HOSTS_FILE', path)
    monkeypatch.setattr(daemon, '_token_file', token_file)
    monkeypatch.setattr(daemon, '_flush_dns', _do_nothing)
    monkeypatch.setattr(daemon, '_active_hosts', set[str]())
    monkeypatch.setattr(daemon, '_last_heartbeat', 0.0)
    handle = cast('Callable[[object], dict[str, object]]', vars(daemon)['_handle_request'])

    def request(
        action: str, hosts: set[str] | None = None, timeout: float = 3.0, **_kwargs: object
    ) -> dict[str, object]:
        del timeout
        message = {'token': 'x' * 48, 'action': action, 'hosts': sorted(hosts or ())}
        # The real server turns every error into a failed response
        return handle(json.loads(json.dumps(message)))

    monkeypatch.setattr(client, '_request', request)
    monkeypatch.setattr(client, '_requested_hosts', set[str](), raising=False)
    return path


def _do_nothing() -> None:
    return None


def _set_hosts(hosts: Iterable[object]) -> None:
    cast('Callable[[Iterable[object]], None]', vars(daemon)['_set_hosts'])(hosts)


def test_heartbeat_restores_hosts_after_the_lease_ran_out(hosts_file: Path) -> None:
    assert client.helper_apply_hosts(_HOSTS)
    # What the helper does once heartbeats stop, for example while the Mac is busy
    _set_hosts([])
    assert 'roblox.com' not in hosts_file.read_text(encoding='utf-8')

    assert client.helper_heartbeat()

    content = hosts_file.read_text(encoding='utf-8')
    assert all(f'127.0.0.1 {host} # Fleasion proxy entry' in content for host in _HOSTS)


def test_heartbeat_leaves_cleared_hosts_alone(hosts_file: Path) -> None:
    assert client.helper_apply_hosts(_HOSTS)
    assert client.helper_clear_hosts()

    assert client.helper_heartbeat()

    assert hosts_file.read_text(encoding='utf-8') == '127.0.0.1 localhost\n'


def test_heartbeat_reports_failure_when_hosts_cannot_be_restored(hosts_file: Path) -> None:
    assert client.helper_apply_hosts(_HOSTS)
    _set_hosts([])
    hosts_file.write_text('203.0.113.1 gamejoin.roblox.com\n', encoding='utf-8')

    assert not client.helper_heartbeat()


def test_hosts_edits_keep_every_other_byte(hosts_file: Path) -> None:
    original = b'127.0.0.1 localhost\r\n10.0.0.1 vm # caf\xe9\n10.0.0.2 nas\r\n'
    hosts_file.write_bytes(original)

    _set_hosts(_HOSTS)
    assert original in hosts_file.read_bytes()
    _set_hosts([])

    assert hosts_file.read_bytes() == original


def test_hosts_edit_on_a_full_disk_keeps_the_old_content(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = hosts_file.read_bytes()
    fill_disk_at(monkeypatch, len(original) + 10)

    with pytest.raises(OSError, match='No space left'):
        _set_hosts(_HOSTS)

    assert hosts_file.read_bytes() == original


def test_overlapping_hosts_updates_run_one_after_another(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clear that starts late must not finish in the middle of an apply."""
    running = 0
    overlapped = False
    guard = threading.Lock()
    real_default = cast('Callable[[str], object]', vars(daemon)['_parse_entries'])

    def slow_parse(content: str) -> object:
        nonlocal running, overlapped
        with guard:
            running += 1
            overlapped = overlapped or running > 1
        time.sleep(0.05)
        with guard:
            running -= 1
        return real_default(content)

    monkeypatch.setattr(daemon, '_parse_entries', slow_parse)
    updates = [_HOSTS, set[str](), _HOSTS, set[str]()]
    threads = [threading.Thread(target=_set_hosts, args=(hosts,)) for hosts in updates]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not overlapped
    active = cast('set[str]', vars(daemon)['_active_hosts'])
    content = hosts_file.read_text(encoding='utf-8')
    assert {host for host in _HOSTS if host in content} == active


def test_lease_is_checked_again_before_hosts_are_cleared(
    hosts_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An apply that lands while the monitor decides must win."""
    _set_hosts(_HOSTS)
    monkeypatch.setattr(daemon, '_last_heartbeat', time.monotonic() - 60)
    real_monotonic = time.monotonic
    applied = False

    def renew_after_first_look() -> float:
        # The monitor reads the clock inside its check, so renew right after it
        nonlocal applied
        now = real_monotonic()
        if not applied:
            applied = True
            threading.Thread(target=_set_hosts, args=(_HOSTS,)).start()
            time.sleep(0.1)
        return now

    class OnePass(threading.Event):
        passes = 0

        def wait(self, timeout: float | None = None) -> bool:
            del timeout
            self.passes += 1
            return self.passes > 1

    monkeypatch.setattr(daemon, '_stop_event', OnePass())
    monkeypatch.setattr(daemon.time, 'monotonic', renew_after_first_look)

    cast('Callable[[], None]', vars(daemon)['_lease_monitor'])()
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and not thread.daemon:
            thread.join(timeout=2)

    content = hosts_file.read_text(encoding='utf-8')
    assert all(host in content for host in _HOSTS)


def test_helper_keeps_bytes_that_are_not_utf8(hosts_file: Path) -> None:
    original = b'127.0.0.1 localhost # caf\xe9\n'
    hosts_file.write_bytes(original)

    _set_hosts(_HOSTS)
    _set_hosts([])

    assert hosts_file.read_bytes() == original


def test_conflict_on_a_line_that_is_not_utf8_can_be_reported(hosts_file: Path) -> None:
    hosts_file.write_bytes(b'203.0.113.1 gamejoin.roblox.com # caf\xe9\n')

    with pytest.raises(RuntimeError, match='hosts conflict') as error:
        _set_hosts(_HOSTS)

    str(error.value).encode('utf-8')
