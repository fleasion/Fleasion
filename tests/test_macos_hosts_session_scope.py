"""Global macOS Hosts File routing belongs to owned Rosemary sessions only."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from tests.proxy_fakes import attach_runtime
from fleasion.proxy import master
from fleasion.proxy.system import host_os
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.config.types import ProxyMode

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager


class _FakeThread:
    def __init__(self, **_kwargs: object) -> None:
        self.started = False

    def start(self) -> None:
        self.started = True

    def is_alive(self) -> bool:
        return False


@pytest.mark.parametrize('hosts', [True, False])
def test_proxy_starts_hosts_only_when_managed_guest_is_armed(
    monkeypatch: pytest.MonkeyPatch, hosts: bool
) -> None:
    monkeypatch.setattr(host_os, 'IS_MACOS', True)
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', True)
    monkeypatch.setattr(master.threading, 'Thread', _FakeThread)
    proxy = master.ProxyMaster.__new__(master.ProxyMaster)
    attach_runtime(proxy)
    proxy.config_manager = cast('ConfigManager', SimpleNamespace(
        macos_rosemary_enabled=True, proxy_mode=ProxyMode.HOSTS if hosts else ProxyMode.ENV
    ))
    proxy._lock = threading.Lock()  # pyright: ignore[reportPrivateUsage]
    proxy._thread = None  # pyright: ignore[reportPrivateUsage]
    proxy._running = False  # pyright: ignore[reportPrivateUsage]
    proxy._env_proxy_ready = threading.Event()  # pyright: ignore[reportPrivateUsage]
    proxy._hosts_proxy_ready = threading.Event()  # pyright: ignore[reportPrivateUsage]
    proxy._macos_managed_hosts_armed = False  # pyright: ignore[reportPrivateUsage]
    proxy._macos_managed_hosts_generation = 0  # pyright: ignore[reportPrivateUsage]
    proxy._macos_managed_hosts_lock = threading.RLock()  # pyright: ignore[reportPrivateUsage]

    proxy.start()
    assert (proxy._thread is None) is hosts  # pyright: ignore[reportPrivateUsage]
    if hosts:
        generation = proxy.start_for_macos_managed_rosemary()
        assert generation == 1
        assert proxy._thread is not None  # pyright: ignore[reportPrivateUsage]
        assert proxy._macos_managed_hosts_armed  # pyright: ignore[reportPrivateUsage]
        cleaned: list[bool] = []
        monkeypatch.setattr(proxy, 'stop', lambda: cleaned.append(True))
        proxy.release_macos_managed_rosemary_hosts(generation - 1)
        assert not cleaned
        proxy.release_macos_managed_rosemary_hosts(generation)
        assert cleaned == [True]
        assert not proxy._macos_managed_hosts_armed  # pyright: ignore[reportPrivateUsage]
        proxy.release_macos_managed_rosemary_hosts(generation)
        assert cleaned == [True]
        proxy.config_manager.proxy_mode = ProxyMode.ENV
        proxy.release_macos_managed_rosemary_hosts(generation)
        assert cleaned == [True]
