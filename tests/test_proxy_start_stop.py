"""Stopping the proxy while it starts, and starting it again right after."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast, override

import pytest

from fleasion.proxy import master as proxy_master
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.startup import self_tests, upstream_setup
from fleasion.proxy.system import dns, host_os, hosts_file, hosts_watchdog, processes
from fleasion.proxy.types import ProxyStartError
from fleasion.utils import log_buffer
from fleasion.utils.linux import proxy_helper as linux_proxy_helper
from tests.proxy_fakes import attach_runtime
from tests.waiting import wait_until

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper

_HOST = 'gamejoin.roblox.com'
_TIMEOUT = 5.0


class _Master(proxy_master.ProxyMaster):
    """The real start, stop and serve logic around stubbed startup stages."""

    def prepare_for_test(self, *, env: bool) -> None:
        self.env = env
        self.preparing = threading.Semaphore(0)
        self.may_prepare = threading.Semaphore(0)
        self.connecting = threading.Event()
        self.connects = True
        self.may_run = threading.Event()
        self.may_run.set()
        self.may_take_over = threading.Event()
        self.may_take_over.set()
        self.before_serving: Callable[[], None] | None = None
        self.created: list[FleasionProxy] = []
        self.active_workers = 0
        self.most_workers = 0

    @override
    def _use_env_proxy_mode(self) -> bool:
        return self.env

    @override
    def _use_splice_transport(self) -> bool:
        return True

    @override
    def _prepare_proxy_startup(
        self, env_proxy_mode: bool
    ) -> proxy_master._ProxyStartupState | None:  # pyright: ignore[reportPrivateUsage]
        self.active_workers += 1
        self.most_workers = max(self.most_workers, self.active_workers)
        self.preparing.release()
        assert self.may_prepare.acquire(timeout=_TIMEOUT)
        return cast(
            'proxy_master._ProxyStartupState',  # pyright: ignore[reportPrivateUsage]
            {'selected_linux_client_key': None, 'ca_patch_ok': True, 'ca_cert_path': Path('ca')},
        )

    @override
    async def _create_and_start_proxy_server(
        self, env_proxy_mode: bool, startup: object
    ) -> proxy_master._ProxyServerState | None:  # pyright: ignore[reportPrivateUsage]
        proxy = FleasionProxy(
            texture_stripper=cast('TextureStripper', SimpleNamespace()),
            cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
            host_certs={},
            port=0,
            explicit_proxy=True,
            tls_splice=True,
            intercept_hosts={_HOST},
        )
        self._proxy = proxy
        self.created.append(proxy)
        self.connecting.set()
        if not self.connects:
            await asyncio.Event().wait()
        await proxy.start()
        return {
            'active_hosts': {_HOST},
            'use_linux_helper': host_os.use_linux_privileged_helper(),
            'env_proxy_intercept_excluded_hosts': set(),
            'listen_port': proxy.port,
        }

    @override
    async def _verify_proxy_startup_tls(
        self, env_proxy_mode: bool, startup: object, server: object
    ) -> bool:
        if self.before_serving is not None:
            self.before_serving()
        return True

    @override
    def _run_next_worker(self, previous: threading.Thread | None) -> None:
        assert self.may_take_over.wait(_TIMEOUT)
        super()._run_next_worker(previous)

    @override
    def _run_proxy_worker(self) -> None:
        assert self.may_run.wait(_TIMEOUT)
        try:
            super()._run_proxy_worker()
        finally:
            self.active_workers -= 1

    @property
    def listening(self) -> list[FleasionProxy]:
        return [proxy for proxy in self.created if proxy._servers]  # pyright: ignore[reportPrivateUsage]

    def worker_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop_meanwhile(self) -> None:
        """Let another thread call stop(), which may have to wait for this one."""
        stopping = threading.Thread(target=self.stop)
        stopping.start()
        stopping.join(0.3)


class _System:
    """What Hosts mode leaves on the system, without touching any of it."""

    def __init__(self) -> None:
        self.left_behind: set[str] = set()
        self.helper_stops = 0
        self.verified = True
        self.while_arming: Callable[[], None] | None = None

    def add_entries(self, *_args: object, **_kwargs: object) -> bool:
        self.left_behind.add('entries')
        return True

    def remove_entries(self, *_args: object, **_kwargs: object) -> bool:
        self.left_behind.discard('entries')
        return True

    def verify_entries(self, _hosts: set[str], error_details: host_os.ErrorDetails) -> bool:
        if not self.verified:
            error_details.update(
                error_code=ProxyStartError.HOSTS_FILE_TOO_LARGE, notify_user=True
            )
        return self.verified

    def start_helper(self, *_args: object, **_kwargs: object) -> bool:
        self.left_behind.add('helper')
        return True

    def stop_helper(self) -> bool:
        self.left_behind.discard('helper')
        self.helper_stops += 1
        return True

    def arm_watchdog(self) -> None:
        if self.while_arming is not None:
            self.while_arming()
        self.left_behind.add('watchdog')


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _System:
    system = _System()
    left = system.left_behind

    async def relay_works(*_args: object, **_kwargs: object) -> tuple[bool, list[str]]:
        return True, []

    def start_heartbeat(_heartbeat: hosts_watchdog.Heartbeat) -> None:
        left.add('heartbeat')

    def stop_heartbeat(_heartbeat: hosts_watchdog.Heartbeat) -> None:
        left.difference_update({'heartbeat', 'watchdog'})

    monkeypatch.setattr(hosts_file, 'add_hosts_entries', system.add_entries)
    monkeypatch.setattr(hosts_file, 'remove_hosts_entries', system.remove_entries)
    monkeypatch.setattr(hosts_file, 'verify_hosts_entries', system.verify_entries)
    monkeypatch.setattr(
        hosts_file, 'schedule_hosts_cleanup_on_reboot', lambda: left.add('reboot copy')
    )
    monkeypatch.setattr(
        hosts_file, 'cancel_hosts_cleanup_on_reboot', lambda: left.discard('reboot copy')
    )
    monkeypatch.setattr(hosts_watchdog, 'upsert_watchdog_task', system.arm_watchdog)
    monkeypatch.setattr(hosts_watchdog.Heartbeat, 'start', start_heartbeat)
    monkeypatch.setattr(hosts_watchdog.Heartbeat, 'stop', stop_heartbeat)
    monkeypatch.setattr(linux_proxy_helper, 'start_helper', system.start_helper)
    monkeypatch.setattr(linux_proxy_helper, 'stop_helper', system.stop_helper)
    monkeypatch.setattr(self_tests, 'splice_connect_probe_result', relay_works)
    monkeypatch.setattr(processes, 'PROXY_OWNER_PID_FILE', tmp_path / 'owner.pid')
    monkeypatch.setattr(dns, 'flush_dns', lambda: None)
    return system


@pytest.fixture
def make_master(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Master]:
    def discard_log(_category: str, _message: str) -> None:
        pass

    for name in ('IS_WINDOWS', 'IS_MACOS', 'IS_LINUX'):
        monkeypatch.setattr(host_os, name, False)
    monkeypatch.setattr(host_os, 'use_linux_privileged_helper', lambda: False)
    monkeypatch.setattr(proxy_master, '_WORKER_EXIT_SECONDS', 0.2, raising=False)
    monkeypatch.setattr(log_buffer, 'log', discard_log)

    def make(*, env: bool = True) -> _Master:
        master = _Master.__new__(_Master)
        attach_runtime(master)
        master.prepare_for_test(env=env)
        return master

    return make


def test_stop_abandons_a_startup_that_is_still_preparing(
    make_master: Callable[..., _Master],
) -> None:
    master = make_master()
    master.start()
    assert master.preparing.acquire(timeout=_TIMEOUT)

    master.stop()
    assert not master.is_running

    master.may_prepare.release()
    wait_until(lambda: not master.worker_alive())
    assert master.listening == []
    assert not master.is_running


def test_stop_abandons_a_startup_that_waits_for_the_network(
    make_master: Callable[..., _Master],
) -> None:
    master = make_master()
    master.connects = False
    master.may_prepare.release()
    master.start()
    assert master.connecting.wait(_TIMEOUT)

    master.stop()

    wait_until(lambda: not master.worker_alive())
    assert not master.is_running


def test_start_right_after_stop_runs_once_the_old_worker_is_gone(
    make_master: Callable[..., _Master],
) -> None:
    master = make_master()
    master.start()
    assert master.preparing.acquire(timeout=_TIMEOUT)

    master.stop()
    master.start()
    assert master.is_running
    master.may_prepare.release(2)

    # The new worker starts over instead of the old one carrying on
    assert master.preparing.acquire(timeout=_TIMEOUT)
    assert master.wait_for_env_proxy_ready(timeout=_TIMEOUT)
    assert master.most_workers == 1
    assert len(master.created) == 1
    assert master.listening == master.created

    master.stop()
    wait_until(lambda: not master.worker_alive())
    assert master.listening == []


def test_two_quick_starts_share_one_worker(make_master: Callable[..., _Master]) -> None:
    master = make_master()
    master.may_run.clear()
    master.start()
    first_worker = master._thread  # pyright: ignore[reportPrivateUsage]
    master.start()
    assert master._thread is first_worker  # pyright: ignore[reportPrivateUsage]
    master.may_run.set()
    master.may_prepare.release(2)
    assert master.wait_for_env_proxy_ready(timeout=_TIMEOUT)

    # A second worker would prepare too
    assert master.preparing.acquire(timeout=_TIMEOUT)
    assert not master.preparing.acquire(timeout=0.3)
    assert len(master.created) == 1

    master.stop()
    wait_until(lambda: not master.worker_alive())


def test_stop_before_the_worker_took_over_leaves_nothing_running(
    make_master: Callable[..., _Master],
) -> None:
    master = make_master()
    master.start()
    assert master.preparing.acquire(timeout=_TIMEOUT)
    master.stop()

    # The second worker still waits for the first one when it is stopped too
    master.start()
    master.stop()
    master.may_prepare.release(2)

    wait_until(lambda: not master.worker_alive())
    assert not master.is_running
    assert master.listening == []


def test_stop_during_the_relay_probe_stops_the_linux_helper(
    make_master: Callable[..., _Master], monkeypatch: pytest.MonkeyPatch
) -> None:
    probing = threading.Event()
    stopped: list[bool] = []

    async def probe_forever(*_args: object, **_kwargs: object) -> tuple[bool, list[str]]:
        probing.set()
        await asyncio.Event().wait()
        return True, []

    def start_helper(*_args: object, **_kwargs: object) -> bool:
        return True

    def stop_helper() -> bool:
        stopped.append(True)
        return True

    monkeypatch.setattr(host_os, 'use_linux_privileged_helper', lambda: True)
    monkeypatch.setattr(linux_proxy_helper, 'start_helper', start_helper)
    monkeypatch.setattr(linux_proxy_helper, 'stop_helper', stop_helper)
    monkeypatch.setattr(self_tests, 'splice_connect_probe_result', probe_forever)
    monkeypatch.setattr(dns, 'flush_dns', lambda: None)

    def unexpected_write(*_args: object, **_kwargs: object) -> bool:
        pytest.fail('The hosts file belongs to the helper')

    monkeypatch.setattr(hosts_file, 'add_hosts_entries', unexpected_write)
    monkeypatch.setattr(hosts_file, 'remove_hosts_entries', unexpected_write)
    master = make_master(env=False)
    master.may_prepare.release()
    master.start()
    assert probing.wait(_TIMEOUT)

    master.stop()

    wait_until(lambda: not master.worker_alive())
    assert stopped == [True]
    assert master.listening == []
    assert not master.is_running


def test_stop_wins_over_a_worker_that_takes_over_meanwhile(
    make_master: Callable[..., _Master], monkeypatch: pytest.MonkeyPatch
) -> None:
    master = make_master()
    master.may_take_over.clear()
    cleanup = master.linux_client.cleanup

    def take_over_during_cleanup() -> None:
        monkeypatch.setattr(master.linux_client, 'cleanup', cleanup)
        master.may_take_over.set()
        assert master.preparing.acquire(timeout=_TIMEOUT)

    monkeypatch.setattr(master.linux_client, 'cleanup', take_over_during_cleanup)
    master.start()

    master.stop()
    master.may_prepare.release()

    wait_until(lambda: not master.worker_alive())
    assert master.created == []
    assert not master.is_running


def test_stop_just_before_serving_ends_the_startup(make_master: Callable[..., _Master]) -> None:
    master = make_master()
    master.before_serving = master.stop_meanwhile
    master.may_prepare.release()
    master.start()

    wait_until(lambda: not master.worker_alive())
    assert not master._active_env_proxy_mode  # pyright: ignore[reportPrivateUsage]
    assert master.listening == []
    assert not master.is_running


def test_stop_during_the_hosts_setup_removes_all_of_it(
    make_master: Callable[..., _Master], system: _System
) -> None:
    master = make_master(env=False)
    armed = threading.Event()

    def stop_while_arming() -> None:
        master.stop_meanwhile()
        armed.set()

    system.while_arming = stop_while_arming
    master.may_prepare.release()
    master.start()

    assert armed.wait(_TIMEOUT)
    wait_until(lambda: not master.worker_alive())
    assert system.left_behind == set()
    assert not processes.PROXY_OWNER_PID_FILE.exists()
    assert not master.is_running


@pytest.mark.parametrize('helper', [False, True])
def test_stop_just_before_the_hosts_setup_leaves_nothing(
    make_master: Callable[..., _Master],
    system: _System,
    monkeypatch: pytest.MonkeyPatch,
    helper: bool,
) -> None:
    master = make_master(env=False)
    monkeypatch.setattr(host_os, 'use_linux_privileged_helper', lambda: helper)
    finish_startup = master._finish_startup  # pyright: ignore[reportPrivateUsage]

    def stop_right_after(*, env_proxy_mode: bool) -> None:
        finish_startup(env_proxy_mode=env_proxy_mode)
        master.stop_meanwhile()

    monkeypatch.setattr(master, '_finish_startup', stop_right_after)
    master.may_prepare.release()
    master.start()

    wait_until(lambda: not master.worker_alive())
    assert system.left_behind == set()
    assert not master.wait_for_hosts_proxy_ready(timeout=0)
    assert not master.is_running


def test_hosts_entries_that_cannot_be_verified_are_removed_and_reported(
    make_master: Callable[..., _Master], system: _System
) -> None:
    errors: list[ProxyStartError] = []

    def report(code: ProxyStartError, _details: host_os.ErrorDetails) -> None:
        errors.append(code)

    system.verified = False
    master = make_master(env=False)
    master._on_proxy_start_error = report  # pyright: ignore[reportPrivateUsage]
    master.may_prepare.release()
    master.start()

    wait_until(lambda: not master.worker_alive())
    assert errors == [ProxyStartError.HOSTS_FILE_TOO_LARGE]
    assert system.left_behind == set()
    assert not master.is_running


def test_a_listener_that_ends_by_itself_stops_the_linux_helper(
    make_master: Callable[..., _Master], system: _System, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_os, 'use_linux_privileged_helper', lambda: True)
    master = make_master(env=False)
    master.may_prepare.release()
    master.start()
    assert master.wait_for_hosts_proxy_ready(timeout=_TIMEOUT)
    assert 'helper' in system.left_behind

    loop = master._loop  # pyright: ignore[reportPrivateUsage]
    assert loop is not None
    asyncio.run_coroutine_threadsafe(master.created[0].stop(), loop).result(_TIMEOUT)

    wait_until(lambda: not master.worker_alive())
    assert system.left_behind == set()
    assert system.helper_stops == 1
    assert not master.is_running


@pytest.mark.parametrize('env', [True, False])
@pytest.mark.usefixtures('system')
def test_a_feature_changed_during_startup_is_routed_once_it_ends(
    make_master: Callable[..., _Master], monkeypatch: pytest.MonkeyPatch, *, env: bool
) -> None:
    master = make_master(env=env)
    wanted = {_HOST}
    endpoint = SimpleNamespace(ip='203.0.113.1')

    def resolve(hosts: set[str]) -> dict[str, list[SimpleNamespace]]:
        return {host: [endpoint] for host in hosts}

    def add_feature() -> None:
        master.created[0].upstreams.endpoints_for_hosts = resolve  # pyright: ignore[reportAttributeAccessIssue]
        wanted.add('users.roblox.com')
        master.refresh_username_spoofer_interception()

    monkeypatch.setattr(master, '_desired_intercept_hosts', lambda: set(wanted), raising=False)
    monkeypatch.setattr(master, '_active_intercept_hosts', {_HOST}, raising=False)
    monkeypatch.setattr(master, '_log_intercept_configuration', lambda *_args: None, raising=False)
    monkeypatch.setattr(master, 'cache_scraper', SimpleNamespace(), raising=False)
    monkeypatch.setattr(dns, 'resolve_real_endpoints', resolve)
    monkeypatch.setattr(upstream_setup, 'set_proxy_upstream_endpoints', lambda *_args: None)
    monkeypatch.setattr(upstream_setup, 'set_cache_scraper_real_ips', lambda *_args: None)
    monkeypatch.setattr(upstream_setup, 'log_upstream_ip_coverage', lambda *_args: None)

    def verify(_hosts: set[str], error_details: object = None) -> bool:
        del error_details
        return True

    monkeypatch.setattr(hosts_file, 'verify_hosts_entries', verify)
    master.before_serving = add_feature
    master.may_prepare.release()
    master.start()
    wait_until(lambda: bool(master.created) and master.created[0].intercept.hosts == wanted)

    master.stop()
    wait_until(lambda: not master.worker_alive())
