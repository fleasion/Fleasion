"""Read-only recovery of TLS secrets from the memory of a running Roblox client, for the splice proxy.

Each scan looks for the connection with `client_random`, its 32 bytes, for
the connections with each client random in a sequence of them, or for every
TLS 1.3 connection when it is `None`. A scan for several ends once it has
found them all, so one walk of memory serves several lookups. Scans release
the GIL, and remember where they last validated a connection in each process
so the next lookup starts nearby.

Every scan walks memory the same way: first, one at a time, the small places
earlier connections were found, then every other piece of memory, which up
to `threads` threads share, likeliest first. With `resident_only`, a scan
skips pages the player does not hold in RAM, since reading them would page
them in: from disk, or as fresh pages the player never touched. Windows and
Linux readers can tell which pages those are; elsewhere a scan reads
everything.

A scan returns a dict from each connection's client random to its `Secrets`:
the five TLS 1.3 secrets, such as ``CLIENT_TRAFFIC_SECRET_0``, or a TLS 1.2
master secret under ``CLIENT_RANDOM``. `read_keylog` returns the same shape,
and `scan_sober` a `SoberScan` holding it.

The `find_*` functions locate each client's player process, and never pick
up Roblox Studio, a zombie, or a process that only mentions a client.
"""

from collections.abc import Sequence
from enum import Enum
from os import PathLike
from typing import ClassVar, Self, final

__all__ = [
    'AndroidProcess',
    'Client',
    'Secrets',
    'SkippedArena',
    'SkippedMemory',
    'SoberScan',
    'StopToken',
    'find_android_community_process',
    'find_rosemary_pid',
    'find_sober_pid',
    'find_windows_player_pid',
    'find_windows_player_ports',
    'native_nightcap_desktop',
    'read_keylog',
    'rosemary_memory_ready',
    'scan_android',
    'scan_rosemary',
    'scan_sober',
    'scan_windows',
]

type _SecretMap = dict[bytes, Secrets]
type _ClientRandoms = bytes | Sequence[bytes]

class Client(Enum):
    """A community Android player for Linux.

    Each value is the client's name, as Fleasion's client keys spell it,
    which ``str()`` also gives.
    """

    CORDIAL = 'cordial'
    """Cordial, which runs ``cordial-run``."""

    NIGHTCAP = 'nightcap'
    """Nightcap, which runs a ``mocktail`` engine of its own."""

    MOCKTAIL = 'mocktail'
    """Mocktail."""

@final
class Secrets:
    """The secrets of one connection, by NSS key log label, such as ``CLIENT_TRAFFIC_SECRET_0``.

    A scan finds all five TLS 1.3 secrets or a TLS 1.2 master secret under
    ``CLIENT_RANDOM``; a key log may hold fewer. The repr shows the labels
    only, never the secrets. Compares equal to another with the same
    secrets. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, secrets: dict[str, bytes]) -> Self:
        """Hold secrets by label."""
    def get(self, label: str) -> bytes | None:
        """Get the secret under a label, or None."""
    @property
    def labels(self) -> list[str]:
        """The labels of the secrets held, in order."""
    def __getitem__(self, label: str) -> bytes: ...
    def __contains__(self, label: str) -> bool: ...
    def __len__(self) -> int: ...
    def __eq__(self, other: object, /) -> bool: ...

@final
class StopToken:
    """Asks a running scan to stop at its next chunk. Shared between threads."""

    def __new__(cls) -> Self: ...
    def set(self) -> None:
        """Ask every scan holding this token to stop."""
    def is_set(self) -> bool:
        """Whether the scans should stop."""

@final
class SkippedArena:
    """One large named arena a missed Sober lookup skipped.

    Compares equal to another arena with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, name: str, size: int) -> Self: ...
    @property
    def name(self) -> str:
        """The arena's name, such as ``[anon:scudo:primary]``."""
    @property
    def size(self) -> int:
        """Its resident bytes."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class SkippedMemory:
    """Large named arenas a missed Sober lookup skipped.

    This usually means an allocator renamed its heap.
    """

    @property
    def arenas(self) -> list[SkippedArena]:
        """The arenas, largest first."""
    @property
    def scanned_regions(self) -> int:
        """How many regions the lookup scanned."""
    @property
    def scanned_bytes(self) -> int:
        """How many bytes the lookup scanned."""

@final
class SoberScan:
    """What a scan of the Android player under Sober found."""

    @property
    def secrets(self) -> _SecretMap:
        """The secrets found, by client random, empty on other platforms."""
    @property
    def skipped(self) -> SkippedMemory | None:
        """The large arenas the first targeted miss in a process skipped."""

@final
class AndroidProcess:
    """A community Android player's process and the client it runs.

    Compares equal to another process with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, pid: int, client: Client) -> Self: ...
    @property
    def pid(self) -> int:
        """The process ID."""
    @property
    def client(self) -> Client:
        """The client running the player."""
    def __eq__(self, other: object, /) -> bool: ...

def scan_windows(
    pid: int,
    *,
    client_random: _ClientRandoms | None = None,
    stop: StopToken | None = None,
    threads: int = 1,
    resident_only: bool = False,
) -> _SecretMap:
    """Scan the Windows player.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, a sequence of them, or `None` for every
        TLS 1.3 connection.
    stop
        Stops the scan when set.
    threads
        The most threads to read with, at least 1.
    resident_only
        Skip memory the player does not hold in RAM, where that can be
        told, so the scan pages nothing in.

    Returns
    -------
    _SecretMap
        The secrets found, empty on other platforms or when the process
        cannot be opened.

    Raises
    ------
    TypeError
        If a client random is not bytes.
    ValueError
        If a client random is not 32 bytes, the sequence is empty, or
        `threads` is 0.
    """

def scan_rosemary(
    pid: int,
    *,
    client_random: _ClientRandoms | None = None,
    stop: StopToken | None = None,
    threads: int = 1,
    resident_only: bool = False,
) -> _SecretMap:
    """Scan the macOS player under Rosemary on Linux or macOS.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, a sequence of them, or `None` for every
        TLS 1.3 connection.
    stop
        Stops the scan when set.
    threads
        The most threads to read with, at least 1.
    resident_only
        Skip memory the player does not hold in RAM, where that can be
        told, so the scan pages nothing in.

    Returns
    -------
    _SecretMap
        The secrets found, empty once the player has quit and on other
        platforms.

    Raises
    ------
    PermissionError
        If the process's memory cannot be inspected under Yama or macOS Mach permissions.
    TypeError
        If a client random is not bytes.
    ValueError
        If a client random is not 32 bytes, the sequence is empty, or
        `threads` is 0.
    """

def rosemary_memory_ready(pid: int) -> bool:
    """Check whether the managed macOS Rosemary process can be inspected.

    Parameters
    ----------
    pid
        The process ID returned by launching Rosemary through Fleasion.

    Returns
    -------
    bool
        Whether the process has inspectable private memory. False once it has
        quit, and off macOS.

    Raises
    ------
    PermissionError
        If the Rosemary executable lacks debugging permission.
    """

def scan_android(
    pid: int,
    *,
    client_random: _ClientRandoms | None = None,
    stop: StopToken | None = None,
    threads: int = 1,
    resident_only: bool = False,
) -> _SecretMap:
    """Scan a community Android player: Cordial, Nightcap or Mocktail.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, a sequence of them, or `None` for every
        TLS 1.3 connection.
    stop
        Stops the scan when set.
    threads
        The most threads to read with, at least 1.
    resident_only
        Skip memory the player does not hold in RAM, where that can be
        told, so the scan pages nothing in.

    Returns
    -------
    _SecretMap
        The secrets found, empty on other platforms.

    Raises
    ------
    TypeError
        If a client random is not bytes.
    ValueError
        If a client random is not 32 bytes, the sequence is empty, or
        `threads` is 0.
    """

def scan_sober(
    pid: int,
    *,
    client_random: _ClientRandoms | None = None,
    stop: StopToken | None = None,
    threads: int = 1,
    resident_only: bool = False,
) -> SoberScan:
    """Scan the Android player under Sober.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, a sequence of them, or `None` for every
        TLS 1.3 connection.
    stop
        Stops the scan when set.
    threads
        The most threads to read with, at least 1.
    resident_only
        Skip memory the player does not hold in RAM, where that can be
        told, so the scan pages nothing in.

    Returns
    -------
    SoberScan
        The secrets found, and any large arenas the first targeted miss in
        a process skipped.

    Raises
    ------
    TypeError
        If a client random is not bytes.
    ValueError
        If a client random is not 32 bytes, the sequence is empty, or
        `threads` is 0.
    """

def find_windows_player_pid() -> int | None:
    """Find the running Windows player.

    Returns
    -------
    int | None
        The PID of the player process with the largest working set, or
        `None` when none is running or on other platforms.
    """

def find_windows_player_ports() -> dict[int, int]:
    """Find the Windows player behind each TCP connection to this computer.

    Returns
    -------
    dict[int, int]
        The PID of each connection's player, by the connection's local port.
        Empty when no player has one, or on other platforms.
    """

def find_rosemary_pid() -> int | None:
    """Find the macOS player running under Rosemary on Linux.

    Returns
    -------
    int | None
        The PID of the player with the most resident memory, or `None` when
        none is running or off Linux. Roblox Studio is never returned.
    """

def find_sober_pid() -> int | None:
    """Find Sober's game process on Linux.

    Returns
    -------
    int | None
        The PID of Sober's `Main` thread group, else its process with the
        most resident memory, or `None` when none is running or off Linux.
    """

def find_android_community_process(client: Client | None = None) -> AndroidProcess | None:
    """Find this user's community Android player on Linux.

    Parameters
    ----------
    client
        The client to look for, or `None` for any of them.

    Returns
    -------
    AndroidProcess | None
        The live player with libroblox mapped and the most resident memory,
        with the client it runs. `None` when none is running, or off Linux.
    """

def native_nightcap_desktop(
    home: str | PathLike[str], data_dirs: Sequence[str | PathLike[str]] | None = None
) -> bool:
    """Tell whether a native Nightcap package is installed.

    Native Nightcap and Mocktail ship the same `mocktail` executable, so this
    decides which one a native engine process belongs to.

    Parameters
    ----------
    home
        The user's home directory.
    data_dirs
        The data directories `XDG_DATA_DIRS` lists, or None for the ones it
        falls back to, ``/usr/local/share`` and ``/usr/share``.

    Returns
    -------
    bool
        Whether a Nightcap desktop file runs `mocktail` outside Flatpak, with
        no Mocktail desktop file beside it.
    """

def read_keylog(path: str | PathLike[str]) -> _SecretMap:
    """Read the secrets in an NSS key log a client wrote itself.

    Parameters
    ----------
    path
        The key log file.

    Returns
    -------
    _SecretMap
        The secrets by client random, from the last 1 MiB of a larger file.
        Empty for a symlink or an unreadable file; a line that is not ASCII
        ends the read.
    """
