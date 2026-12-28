"""Key scans of this test's own process, through the real Linux memory readers."""

from __future__ import annotations

import ctypes
import mmap
import os
import struct
import sys
from typing import TYPE_CHECKING

import pytest

from libfleasion import keyscan
from libfleasion.tls import expand_label

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

linux_only = pytest.mark.skipif(sys.platform != 'linux', reason='reads /proc/<pid>/mem')

_STRUCT_SIZE = 0x900

# The LP64 OpenSSL 3.5 SSL_CONNECTION fields the scanners validate
_LAYOUT = {
    'server_random': 0x168,
    'client_random': 0x188,
    'handshake_secret': 0x5BC,
    'master_secret': 0x5FC,
    'client_finished': 0x67C,
    'server_finished': 0x6BC,
    'finished_hash': 0x6FC,
    'handshake_hash': 0x73C,
    'client_traffic': 0x77C,
    'server_traffic': 0x7BC,
    'exporter': 0x7FC,
}

_TLS13_LABELS = {
    'CLIENT_HANDSHAKE_TRAFFIC_SECRET',
    'SERVER_HANDSHAKE_TRAFFIC_SECRET',
    'CLIENT_TRAFFIC_SECRET_0',
    'SERVER_TRAFFIC_SECRET_0',
    'EXPORTER_SECRET',
}

type _Scan = Callable[..., dict[bytes, keyscan.Secrets]]


def _scan_sober(pid: int, **kwargs: object) -> dict[bytes, keyscan.Secrets]:
    return keyscan.scan_sober(pid, **kwargs).secrets  # pyright: ignore[reportArgumentType]


_SCANNERS: list[_Scan] = [keyscan.scan_rosemary, keyscan.scan_android, _scan_sober]


def _derive(secret: bytes, label: bytes, context: bytes) -> bytes:
    return expand_label(secret, label, 32, 'sha256', context)


def _connection(client_random: bytes) -> tuple[bytes, bytes]:
    """Build a consistent TLS 1.3 client connection and its client traffic secret."""
    raw = bytearray(_STRUCT_SIZE)
    struct.pack_into('<I', raw, 0x48, 0x0304)
    fields = {
        'client_random': client_random,
        'server_random': os.urandom(32),
        'finished_hash': os.urandom(32),
        'handshake_hash': os.urandom(32),
        'handshake_secret': os.urandom(32),
        'master_secret': os.urandom(32),
    }
    handshake, master = fields['handshake_secret'], fields['master_secret']
    client_handshake = _derive(handshake, b'c hs traffic', fields['handshake_hash'])
    server_handshake = _derive(handshake, b's hs traffic', fields['handshake_hash'])
    fields |= {
        'client_traffic': _derive(master, b'c ap traffic', fields['finished_hash']),
        'server_traffic': _derive(master, b's ap traffic', fields['finished_hash']),
        'exporter': _derive(master, b'exp master', fields['finished_hash']),
        'client_finished': _derive(client_handshake, b'finished', b''),
        'server_finished': _derive(server_handshake, b'finished', b''),
    }
    for name, value in fields.items():
        offset = _LAYOUT[name]
        raw[offset : offset + 32] = value
    return bytes(raw), fields['client_traffic']


@pytest.fixture
def planted() -> Iterator[tuple[bytes, bytes]]:
    """Plant a connection in private anonymous memory, as a heap would hold it."""
    client_random = os.urandom(32)
    raw, client_traffic = _connection(client_random)
    memory = mmap.mmap(-1, 1 << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    try:
        memory[0x1234 : 0x1234 + len(raw)] = raw
        yield client_random, client_traffic
    finally:
        memory.close()


@linux_only
@pytest.mark.parametrize('scan', _SCANNERS)
def test_targeted_scan_finds_a_connection_in_this_process(
    scan: _Scan, planted: tuple[bytes, bytes]
) -> None:
    client_random, client_traffic = planted
    found = scan(os.getpid(), client_random=client_random)
    assert set(found[client_random].labels) == _TLS13_LABELS
    assert found[client_random]['CLIENT_TRAFFIC_SECRET_0'] == client_traffic


@linux_only
@pytest.mark.parametrize('scan', _SCANNERS)
def test_stopped_scan_finds_nothing(scan: _Scan, planted: tuple[bytes, bytes]) -> None:
    client_random, _ = planted
    stop = keyscan.StopToken()
    stop.set()
    assert scan(os.getpid(), client_random=client_random, stop=stop) == {}


@linux_only
@pytest.mark.parametrize('threads', [1, 4])
@pytest.mark.parametrize('scan', _SCANNERS)
def test_one_scan_finds_several_client_randoms(scan: _Scan, threads: int) -> None:
    connections = [_connection(os.urandom(32)) for _ in range(3)]
    memory = mmap.mmap(-1, 4 << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    try:
        for index, (raw, _) in enumerate(connections):
            offset = 0x1234 + index * (1 << 20)
            memory[offset : offset + len(raw)] = raw
        randoms = [raw[0x188 : 0x188 + 32] for raw, _ in connections]
        found = scan(os.getpid(), client_random=randoms, threads=threads)
        for random, (_, client_traffic) in zip(randoms, connections, strict=True):
            assert found[random]['CLIENT_TRAFFIC_SECRET_0'] == client_traffic
    finally:
        memory.close()


def _present_pages(start: int, size: int) -> int:
    """How many pages of this process's memory from `start` are present."""
    page = mmap.PAGESIZE
    with open('/proc/self/pagemap', 'rb') as pagemap:
        pagemap.seek(start // page * 8)
        entries = pagemap.read(size // page * 8)
    return sum(
        struct.unpack_from('<Q', entries, offset)[0] >> 63 for offset in range(0, len(entries), 8)
    )


@linux_only
@pytest.mark.parametrize('scan', [keyscan.scan_rosemary, keyscan.scan_android])
def test_resident_only_scans_page_nothing_in(scan: _Scan, planted: tuple[bytes, bytes]) -> None:
    client_random, client_traffic = planted
    untouched = mmap.mmap(-1, 64 << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    try:
        address = ctypes.addressof(ctypes.c_char.from_buffer(untouched))
        assert _present_pages(address, 64 << 20) == 0
        found = scan(os.getpid(), client_random=client_random, resident_only=True, threads=4)
        assert found[client_random]['CLIENT_TRAFFIC_SECRET_0'] == client_traffic
        assert _present_pages(address, 64 << 20) == 0
    finally:
        untouched.close()


@pytest.mark.parametrize('scan', [*_SCANNERS, keyscan.scan_windows])
def test_client_random_sequences_hold_bytes_and_are_never_empty(scan: _Scan) -> None:
    with pytest.raises(ValueError, match='no client randoms'):
        scan(os.getpid(), client_random=[])
    with pytest.raises(ValueError, match='32 bytes'):
        scan(os.getpid(), client_random=[b'\xab' * 32, b'\xab' * 31])
    with pytest.raises(TypeError):
        scan(os.getpid(), client_random=[b'\xab' * 32, 'ab' * 32])


@pytest.mark.parametrize('scan', [*_SCANNERS, keyscan.scan_windows])
def test_scans_take_at_least_one_thread(scan: _Scan) -> None:
    with pytest.raises(ValueError):
        scan(2**31 - 1, client_random=b'\xab' * 32, threads=0)
    assert scan(2**31 - 1, client_random=b'\xab' * 32, threads=4) == {}


@pytest.mark.parametrize('scan', [*_SCANNERS, keyscan.scan_windows])
@pytest.mark.parametrize('client_random', [b'\xab' * 31, b'\xab' * 33])
def test_client_randoms_must_be_32_bytes(scan: _Scan, client_random: bytes) -> None:
    with pytest.raises(ValueError, match='32 bytes'):
        scan(os.getpid(), client_random=client_random)


@pytest.mark.parametrize('scan', [*_SCANNERS, keyscan.scan_windows])
def test_client_randoms_are_never_hex(scan: _Scan) -> None:
    with pytest.raises(TypeError):
        scan(os.getpid(), client_random='ab' * 32)


@pytest.mark.parametrize('scan', [*_SCANNERS, keyscan.scan_windows])
def test_missing_process_finds_nothing(scan: _Scan) -> None:
    assert scan(2**31 - 1, client_random=b'\xab' * 32) == {}


def test_stop_token_is_shared_between_holders() -> None:
    stop = keyscan.StopToken()
    assert not stop.is_set()
    assert repr(stop) == 'StopToken(set=False)'
    stop.set()
    assert stop.is_set()
    assert repr(stop) == 'StopToken(set=True)'


@pytest.mark.skipif(sys.platform == 'win32', reason='a Windows player may be running')
def test_windows_player_is_never_found_elsewhere() -> None:
    assert keyscan.find_windows_player_pid() is None
    assert keyscan.find_windows_player_ports() == {}
    assert keyscan.scan_windows(os.getpid()) == {}


def test_process_discovery_never_raises() -> None:
    for pid in (keyscan.find_rosemary_pid(), keyscan.find_sober_pid()):
        assert pid is None or pid > 0
    player = keyscan.find_android_community_process()
    clients = {keyscan.Client.CORDIAL, keyscan.Client.NIGHTCAP, keyscan.Client.MOCKTAIL}
    assert player is None or (player.pid > 0 and player.client in clients)
    assert sorted(str(client) for client in clients) == ['cordial', 'mocktail', 'nightcap']
    with pytest.raises(TypeError):
        keyscan.find_android_community_process('sober')  # pyright: ignore[reportArgumentType]


@pytest.mark.skipif(sys.platform == 'linux', reason='Linux has live clients to find')
def test_linux_clients_are_never_found_elsewhere() -> None:
    assert keyscan.find_rosemary_pid() is None
    assert keyscan.find_sober_pid() is None
    assert keyscan.find_android_community_process() is None


def _assert_tls13_secrets(found: dict[bytes, keyscan.Secrets]) -> None:
    for client_random, secrets in found.items():
        assert len(client_random) == 32
        assert 'CLIENT_RANDOM' in secrets or _TLS13_LABELS <= set(secrets.labels)


def test_live_rosemary_player_scan() -> None:
    pid = keyscan.find_rosemary_pid()
    if pid is None:
        pytest.skip('Rosemary Roblox player is not running')
    try:
        _assert_tls13_secrets(keyscan.scan_rosemary(pid))
    except PermissionError:
        pytest.skip('Yama ptrace restrictions deny reading the player')


def test_live_sober_player_scan() -> None:
    pid = keyscan.find_sober_pid()
    if pid is None:
        pytest.skip('Sober is not running')
    _assert_tls13_secrets(keyscan.scan_sober(pid).secrets)


def test_live_community_android_player_scan() -> None:
    player = keyscan.find_android_community_process()
    if player is None:
        pytest.skip('No community Android player is running')
    _assert_tls13_secrets(keyscan.scan_android(player.pid))


def test_keylog_reads_only_well_formed_lines(tmp_path: Path) -> None:
    random = 'AB' * 32
    path = tmp_path / 'keys.log'
    path.write_text(
        f'# comment\nCLIENT_TRAFFIC_SECRET_0 {random} {"11" * 32}\nSHORT {random} {"22" * 8}\n',
        encoding='ascii',
    )
    secrets = keyscan.Secrets({'CLIENT_TRAFFIC_SECRET_0': b'\x11' * 32})
    assert keyscan.read_keylog(path) == {b'\xab' * 32: secrets}
    assert keyscan.read_keylog(tmp_path / 'missing.log') == {}


def test_large_keylogs_give_their_newest_secrets(tmp_path: Path) -> None:
    path = tmp_path / 'keys.log'
    old, new = (f'CLIENT_RANDOM {seed * 32} {"11" * 48}\n' for seed in ('aa', 'bb'))
    path.write_text(f'{old}{"# padding" * 1024 * 1024}\n{new}', encoding='ascii')
    assert set(keyscan.read_keylog(path)) == {b'\xbb' * 32}


def test_secrets_are_looked_up_by_label_and_never_shown() -> None:
    secrets = keyscan.Secrets({'CLIENT_RANDOM': b'\x01' * 48})
    assert secrets.get('CLIENT_RANDOM') == b'\x01' * 48
    assert secrets.get('EXPORTER_SECRET') is None
    assert 'CLIENT_RANDOM' in secrets
    assert len(secrets) == 1
    with pytest.raises(KeyError):
        _ = secrets['EXPORTER_SECRET']
    assert repr(secrets) == "Secrets(labels=['CLIENT_RANDOM'])"


def test_native_nightcap_desktop_reads_the_given_directories(tmp_path: Path) -> None:
    applications = tmp_path / 'share' / 'applications'
    applications.mkdir(parents=True)
    (applications / 'io.github.CoderDayton.nightcap.desktop').write_text('Exec=/usr/bin/mocktail\n')
    assert keyscan.native_nightcap_desktop(tmp_path / 'home', [tmp_path / 'share'])
    assert not keyscan.native_nightcap_desktop(tmp_path / 'home', [])
