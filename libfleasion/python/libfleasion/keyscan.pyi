"""Read-only recovery of TLS secrets from the memory of a running Roblox client, for the splice proxy.

Each scan looks for the connection with `client_random`, given in hex, or for
every TLS 1.3 connection when it is `None`. A malformed `client_random`
finds nothing without reading memory. Scans release the GIL, and remember
where they last validated a connection in each process so the next lookup
starts nearby.

A scan returns a dict from each connection's client random, in lowercase hex,
to its secrets by NSS key log label: the five TLS 1.3 secrets, such as
`CLIENT_TRAFFIC_SECRET_0`, or a TLS 1.2 master secret under `CLIENT_RANDOM`.
`read_keylog` and `RosemaryChannel` return the same shape.

The `find_*` functions locate each client's player process, and never pick
up Roblox Studio, a zombie, or a process that only mentions a client.
"""

from os import PathLike
from typing import Self, final

__all__ = [
    'RosemaryChannel',
    'SkippedMemory',
    'StopToken',
    'find_android_community_pid',
    'find_rosemary_pid',
    'find_sober_pid',
    'find_windows_player_pid',
    'native_nightcap_desktop',
    'read_keylog',
    'scan_android',
    'scan_rosemary',
    'scan_sober',
    'scan_windows',
]

type _SecretMap = dict[str, dict[str, bytes]]

@final
class StopToken:
    """Asks a running scan to stop at its next chunk. Shared between threads."""

    def __new__(cls) -> Self: ...
    def set(self) -> None:
        """Ask every scan holding this token to stop."""
    def is_set(self) -> bool:
        """Whether the scans should stop."""

@final
class SkippedMemory:
    """Large named arenas a missed Sober lookup skipped.

    This usually means an allocator renamed its heap.
    """

    @property
    def arenas(self) -> list[tuple[str, int]]:
        """Each arena's name and resident bytes, largest first."""
    @property
    def scanned_regions(self) -> int:
        """How many regions the lookup scanned."""
    @property
    def scanned_bytes(self) -> int:
        """How many bytes the lookup scanned."""

def scan_windows(
    pid: int, *, client_random: str | None = None, stop: StopToken | None = None
) -> _SecretMap:
    """Scan the Windows player.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, in hex, or `None` for every TLS 1.3
        connection.
    stop
        Stops the scan when set.

    Returns
    -------
    _SecretMap
        The secrets found, empty on other platforms or when the process
        cannot be opened.
    """

def scan_rosemary(
    pid: int, *, client_random: str | None = None, stop: StopToken | None = None
) -> _SecretMap:
    """Scan the macOS player under Rosemary on Linux.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, in hex, or `None` for every TLS 1.3
        connection.
    stop
        Stops the scan when set.

    Returns
    -------
    _SecretMap
        The secrets found, empty on other platforms.

    Raises
    ------
    PermissionError
        If the process's memory may not be read, such as under Yama ptrace
        restrictions.
    """

def scan_android(
    pid: int, *, client_random: str | None = None, stop: StopToken | None = None
) -> _SecretMap:
    """Scan a community Android player: Cordial, Nightcap or Mocktail.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, in hex, or `None` for every TLS 1.3
        connection.
    stop
        Stops the scan when set.

    Returns
    -------
    _SecretMap
        The secrets found, empty on other platforms.
    """

def scan_sober(
    pid: int, *, client_random: str | None = None, stop: StopToken | None = None
) -> tuple[_SecretMap, SkippedMemory | None]:
    """Scan the Android player under Sober.

    Parameters
    ----------
    pid
        The player's process ID.
    client_random
        The connection to look for, in hex, or `None` for every TLS 1.3
        connection.
    stop
        Stops the scan when set.

    Returns
    -------
    tuple[_SecretMap, SkippedMemory | None]
        The secrets found, empty on other platforms, and the large arenas
        the first targeted miss in a process skipped.
    """

def find_windows_player_pid() -> int | None:
    """Find the running Windows player.

    Returns
    -------
    int | None
        The PID of the player process with the largest working set, or
        `None` when none is running or on other platforms.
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

def find_android_community_pid(client: str | None = None) -> tuple[int, str] | None:
    """Find this user's community Android player on Linux.

    Parameters
    ----------
    client
        `'cordial'`, `'nightcap'` or `'mocktail'`, or `None` for any of them.

    Returns
    -------
    tuple[int, str] | None
        The PID of the live player with libroblox mapped and the most
        resident memory, and the client it runs. `None` when none is
        running, off Linux, or for an unknown client.
    """

def native_nightcap_desktop(
    home: str | PathLike[str], data_dirs: str = '/usr/local/share:/usr/share'
) -> bool:
    """Tell whether a native Nightcap package is installed.

    Native Nightcap and Mocktail ship the same `mocktail` executable, so this
    decides which one a native engine process belongs to.

    Parameters
    ----------
    home
        The user's home directory.
    data_dirs
        The `XDG_DATA_DIRS` search list.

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
        The secrets by client random. Empty for a symlink, a file over 8 MiB
        or an unreadable file; a line that is not ASCII ends the read.
    """

@final
class RosemaryChannel:
    """The private key channel to a Fleasion-launched macOS player under Rosemary.

    Rosemary scans its own guest memory and only ever answers with validated
    TLS secrets. One request runs at a time, and a broken or timed-out reply
    closes the channel for good, so a late answer is never attributed to
    another connection.

    Parameters
    ----------
    fd
        A connected Unix socket descriptor, as from `socket.detach()`, which
        the channel takes ownership of.
    timeout
        Seconds each send and receive may take, or 0 for no limit.

    Raises
    ------
    OSError
        If the descriptor cannot be used, or off Unix.
    """

    def __new__(cls, fd: int, *, timeout: float = 15.0) -> Self: ...
    @property
    def closed(self) -> bool:
        """Whether the channel has closed, by request or after a broken reply."""
    def close(self) -> None:
        """Close the socket."""
    def ping(self) -> None:
        """Check that Rosemary's key service answers, without touching memory.

        Raises
        ------
        ConnectionError
            If the channel is closed or the service is unavailable.
        """
    def secrets_for(self, client_random: str) -> _SecretMap:
        """Request the validated secrets of one connection.

        Parameters
        ----------
        client_random
            The connection's 32-byte client random in hex.

        Returns
        -------
        _SecretMap
            Its secrets, or an empty dict while Rosemary has not found it.

        Raises
        ------
        ValueError
            If `client_random` is not 32 bytes of hex, or the reply payload is
            malformed.
        ConnectionError
            If the channel is closed, or the reply broke its framing.
        TimeoutError
            If the reply did not arrive in time.
        OSError
            If Rosemary's scanner failed.
        """
