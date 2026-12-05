from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from fleasion.utils.paths import CONFIG_DIR

# Keep Rosemary-managed session storage outside its disposable emulator prefix
_PRIVATE_STORAGE_FILES = (
    'Cookies/com.roblox.RobloxPlayer.cookies.tsv',
    'Keychains/rosemary-items.tsv',
)

_MIRRORED_LIBRARY_DIRECTORIES = (
    'Roblox',
    'Logs',
    'Preferences',
    'Caches',
    'Application Support',
    'HTTPStorages',
    'WebKit',
)


def managed_home_directory() -> Path:
    """Return the durable, application-owned home for the Rosemary guest."""
    return CONFIG_DIR / 'runtimes' / 'rosemary' / 'home'


def _private_directory(path: Path) -> None:
    """Create a private directory without following an existing symlink."""
    if path.is_symlink():
        msg = f'Refusing a symbolic link for private Rosemary storage: {path}'
        raise OSError(msg)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir():
        msg = f'Rosemary storage is not a directory: {path}'
        raise OSError(msg)
    path.chmod(0o700)


def _private_file(path: Path) -> None:
    """Pre-create Rosemary's stores with mode 0600 without replacing data."""
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
    except FileExistsError:
        fd = os.open(path, os.O_RDONLY | nofollow)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            msg = f'Unsafe Rosemary storage file: {path}'
            raise OSError(msg)
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def seed_roblox_session(cookie: str) -> None:
    """Use an already-authorized Fleasion login for the Rosemary guest.

    The jar remains in private, persistent storage outside the emulator prefix.
    Only the Roblox auth row is replaced; other guest cookies are retained.
    """
    if not cookie or len(cookie) > 16384 or any(ord(char) < 0x20 or ord(char) == 0x7f for char in cookie):
        msg = 'Invalid Roblox authentication cookie'
        raise ValueError(msg)

    path = managed_home_directory() / 'Library/Cookies/com.roblox.RobloxPlayer.cookies.tsv'
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, os.O_RDONLY | nofollow)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            msg = f'Unsafe Rosemary storage file: {path}'
            raise OSError(msg)
        with os.fdopen(fd, 'rb', closefd=False) as handle:
            previous = handle.read(1024 * 1024 + 1)
        if len(previous) > 1024 * 1024:
            msg = 'Rosemary cookie jar is unexpectedly large'
            raise OSError(msg)
    finally:
        os.close(fd)

    # Rosemary persists six TSV fields: name, value, domain, path, secure, expiry
    remaining = [
        line for line in previous.splitlines()
        if not line.startswith(b'.ROBLOSECURITY\t')
    ]
    expiry = int(time.time()) + 24 * 60 * 60
    row = f'.ROBLOSECURITY\t{cookie}\t.roblox.com\t/\t1\t{expiry}'.encode()
    payload = b'\n'.join([*remaining, row]) + b'\n'

    # An exclusive temp file prevents partial cookie writes from reaching Rosemary
    for _attempt in range(10):
        candidate = path.parent / f'.{path.name}.{os.getpid()}.{os.urandom(8).hex()}.tmp'
        try:
            temporary = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
            break
        except FileExistsError:
            continue
    else:
        msg = 'Could not allocate a private temporary cookie file'
        raise OSError(msg)
    try:
        with os.fdopen(temporary, 'wb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        Path(candidate).replace(path)
    finally:
        candidate.unlink(missing_ok=True)


def prepare_managed_home(*, host_home: Path | None = None) -> Path:
    """Isolate emulated cookies while retaining existing Roblox settings.

    The macOS privacy service denies ordinary GUI applications access to the
    host's Library/Cookies directory. Rosemary otherwise silently loads an
    empty NSHTTPCookieStorage. A private guest home allows normal session
    persistence without Full Disk Access; all other selected application
    directories remain at their existing host locations.
    """
    home = managed_home_directory()
    for path in (
        home,
        home / 'Library',
        home / 'Library' / 'Cookies',
        home / 'Library' / 'Keychains',
    ):
        _private_directory(path)

    for relative in _PRIVATE_STORAGE_FILES:
        _private_file(home / 'Library' / relative)

    source_library = (host_home or Path.home()) / 'Library'
    library = home / 'Library'
    for name in _MIRRORED_LIBRARY_DIRECTORIES:
        source = source_library / name
        if not source.is_dir():
            continue
        destination = library / name
        if destination.is_symlink():
            if destination.readlink() != source:
                msg = f'Unexpected Rosemary home link: {destination}'
                raise OSError(msg)
        elif destination.exists():
            msg = f'Existing Rosemary home entry cannot be replaced: {destination}'
            raise OSError(msg)
        else:
            destination.symlink_to(source, target_is_directory=True)

    return home
