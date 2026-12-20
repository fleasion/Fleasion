"""Unit tests for the bounded-lifetime splice key provider."""

from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING
import pytest

from libfleasion.keyscan import AndroidProcess, Client, Secrets, StopToken

from fleasion.proxy.transport.splice_keys import KeyProvider
from fleasion.utils.linux.client_keys import LinuxClientKey

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def test_key_provider_retries_missing_or_partial_keylog(tmp_path: Path) -> None:
    async def run() -> None:
        keylog = tmp_path / 'keys.log'
        provider = KeyProvider(keylog)
        client_random = b'\xab' * 32

        async def publish() -> None:
            await asyncio.sleep(0.15)
            keylog.write_text(
                '# Test keys only\nmalformed line\n'
                f'CLIENT_TRAFFIC_SECRET_0 {client_random.hex()} not-hex\n'
                f'CLIENT_TRAFFIC_SECRET_0 {client_random.hex()} {"cd" * 32}\n',
                encoding='ascii',
            )

        task = asyncio.create_task(publish())
        assert (
            await provider.get(client_random, 'CLIENT_TRAFFIC_SECRET_0', wait_seconds=2)
            == bytes.fromhex('cd' * 32)
        )
        await task
        provider.clear()

    asyncio.run(run())


def test_key_provider_timeout_raises(tmp_path: Path) -> None:
    async def run() -> None:
        keylog = tmp_path / 'missing.log'
        provider = KeyProvider(keylog)
        with pytest.raises(TimeoutError):
            await provider.get(b'\xaa' * 32, 'CLIENT_TRAFFIC_SECRET_0', wait_seconds=0.1)
        provider.clear()

    asyncio.run(run())



@pytest.mark.skipif(sys.platform != 'linux', reason='Linux client process scanning')
def test_linux_splice_key_provider_scans_only_the_configured_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.proxy.transport import splice_keys as keys

    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(
        keys, 'find_rosemary_pid',
        lambda: calls.append(('find-rosemary', None)) or 111,
    )
    monkeypatch.setattr(
        keys, 'find_sober_pid',
        lambda: calls.append(('find-sober', None)) or 222,
    )
    monkeypatch.setattr(
        keys, 'find_android_community_process',
        lambda client=None: calls.append(('find-community', client)) or AndroidProcess(333, Client.MOCKTAIL),
    )
    monkeypatch.setattr(
        keys, 'scan_rosemary',
        lambda pid, **_kwargs: calls.append(('scan-rosemary', pid)) or {b'rosemary': Secrets({})},
    )
    monkeypatch.setattr(
        keys, 'scan_sober',
        lambda pid, **_kwargs: SimpleNamespace(
            secrets=calls.append(('scan-sober', pid)) or {b'sober': Secrets({})}, skipped=None
        ),
    )
    monkeypatch.setattr(
        keys, 'scan_android',
        lambda pid, **_kwargs: calls.append(('scan-mocktail', pid)) or {b'mocktail': Secrets({})},
    )
    for selected, expected in [
        (LinuxClientKey.SOBER, [('find-sober', None), ('scan-sober', 222)]),
        (LinuxClientKey.MOCKTAIL, [('find-community', Client.MOCKTAIL), ('scan-mocktail', 333)]),
        (LinuxClientKey.ROSEMARY, [('find-rosemary', None), ('scan-rosemary', 111)]),
    ]:
        calls.clear()
        provider = KeyProvider(linux_client_key=selected)
        result = provider._read((b'\xaa' * 32,), StopToken())  # pyright: ignore[reportPrivateUsage]
        assert selected.encode() in result
        assert calls == expected
        provider.clear()

    calls.clear()
    monkeypatch.setattr(keys, 'find_android_community_process', lambda _client: None)
    provider = KeyProvider(linux_client_key=LinuxClientKey.MOCKTAIL)
    assert provider._read((b'\xaa' * 32,), StopToken()) == {}  # pyright: ignore[reportPrivateUsage]
    assert calls == []


def test_slow_missing_key_does_not_starve_other_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing, available = b'\xaa' * 32, b'\xbb' * 32
    label = 'CLIENT_TRAFFIC_SECRET_0'
    started, release = threading.Event(), threading.Event()
    provider = KeyProvider(linux_client_key=LinuxClientKey.ROSEMARY)

    def fake_scan(client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        if missing in client_randoms:
            started.set()
            release.wait(timeout=2)
            return {}
        return {available: Secrets({label: b'c' * 32})}

    monkeypatch.setattr(provider, '_read', fake_scan)

    async def run() -> None:
        blocked = asyncio.create_task(provider.get(missing, label, wait_seconds=0.4))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            assert await provider.get(available, label, wait_seconds=0.25) == b'c' * 32
        finally:
            release.set()
            await asyncio.gather(blocked, return_exceptions=True)
            provider.clear()

    asyncio.run(run())
