"""Test the opt-in Windows repair without changing real network settings."""

from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace

import pytest

from fleasion.app import elevation
from fleasion.proxy.system import windows_tcp

# pyright: reportPrivateUsage=false


@pytest.mark.parametrize(('provider', 'expected'), [('bbr2', 'BBR2'), ('Cubic', 'CUBIC'), ('BBR', None), ('BBR2 CUBIC', None)])
def test_provider(monkeypatch: pytest.MonkeyPatch, provider: str, expected: str | None) -> None:
    def query(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert args[1:] == ['interface', 'tcp', 'show', 'supplemental', 'template=internet']
        return subprocess.CompletedProcess(args, 0, stdout=f'Fournisseur : {provider}\r\n'.encode())

    monkeypatch.setattr(windows_tcp.host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(windows_tcp.host_os, 'windows_subprocess', SimpleNamespace(CREATE_NO_WINDOW=0))
    monkeypatch.setattr(subprocess, 'run', query)
    assert windows_tcp.internet_provider() == expected


def test_stall_requires_bbr2_and_data_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_tcp, 'internet_provider', lambda: 'BBR2')
    assert not windows_tcp.confirmed_stall()

    async def timeout(_client: asyncio.StreamReader, _sender: asyncio.StreamWriter) -> None:
        raise TimeoutError

    monkeypatch.setattr(windows_tcp, '_exchange', timeout)
    assert windows_tcp.confirmed_stall()
    monkeypatch.setattr(windows_tcp, 'internet_provider', lambda: 'CUBIC')
    assert not windows_tcp.confirmed_stall()


@pytest.mark.parametrize('admin', [True, False])
@pytest.mark.parametrize(('before', 'after', 'code', 'expected'), [
    ('BBR2', 'CUBIC', 0, True), ('BBR2', 'BBR2', 0, False),
    ('CUBIC', 'CUBIC', 0, False), ('BBR2', 'CUBIC', 1, False),
])
def test_verified_change(monkeypatch: pytest.MonkeyPatch, *, admin: bool, before: str, after: str, code: int, expected: bool) -> None:
    providers = iter((before, after))
    calls: list[str] = []
    args = 'interface tcp set supplemental template=internet congestionprovider=cubic'

    def direct(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert command == [str(windows_tcp.NETSH), *args.split()]
        calls.append('direct')
        return subprocess.CompletedProcess(command, code, stdout=b'Ok.\r\n')

    def elevate(exe: str, params: str, hwnd: int, **kwargs: object) -> bool:
        assert (exe, params, hwnd) == (str(windows_tcp.NETSH), args, 5)
        assert kwargs['wait_for_completion'] is True
        calls.append('uac')
        return code == 0

    monkeypatch.setattr(elevation, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(elevation, 'is_admin', lambda: admin)
    monkeypatch.setattr(windows_tcp, 'internet_provider', lambda: next(providers))
    monkeypatch.setattr(windows_tcp.host_os, 'windows_subprocess', SimpleNamespace(CREATE_NO_WINDOW=0))
    monkeypatch.setattr(subprocess, 'run', direct)
    monkeypatch.setattr(elevation, '_launch_windows_admin', elevate)
    assert elevation.repair_windows_tcp(5) == expected
    assert calls == (['direct' if admin else 'uac'] if before == 'BBR2' else [])


def test_retry_and_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    calls: list[bool] = []

    def detect() -> bool:
        calls.append(True)
        return True

    monkeypatch.setattr(windows_tcp, '_launch_check', windows_tcp._LaunchCheck())
    monkeypatch.setattr(windows_tcp, '_PENDING', threading.Event())
    monkeypatch.setattr(windows_tcp, 'confirmed_stall', detect)
    cancelled = threading.Event()
    cancelled.set()
    windows_tcp.check_hidden_player(cancelled)
    assert not windows_tcp.take_prompt()
    windows_tcp.check_hidden_player(None)
    assert windows_tcp.take_prompt()
    windows_tcp.check_hidden_player(None)
    assert not windows_tcp.take_prompt()
    assert calls == [True]
