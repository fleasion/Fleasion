"""Download a Roblox Player build from the setup CDN and lay it out as Roblox's own installer does.

Each package is checked against the MD5 and size in Roblox's manifest, then
extracted into the folder the bootstrappers map it to. The build is assembled
in a hidden staging folder and renamed into place only once it is complete, so
a failed or cancelled install never leaves a half-written version behind.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final, Protocol

from fleasion.utils.formats.json_types import as_object_dict
from fleasion.utils.logging import log_buffer
from fleasion.utils.net.http import http_open
from fleasion.utils.paths import ROBLOX_VERSIONS_DIR

from .deployment import (
    DEFAULT_CHANNEL,
    DeploymentClient,
    DeploymentError,
    Package,
    normalise_channel,
    normalise_version_hash,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager

    type Opener = Callable[[str], AbstractContextManager[_Readable]]
    """Open a URL for reading in chunks."""

    type ProgressCallback = Callable[[InstallProgress], None]
    """Receives progress from the installing threads, never the GUI thread."""


WINDOWS_PLAYER_PACKAGE_DIRECTORIES: Final[Mapping[str, str]] = {
    'RobloxApp.zip': '',
    'Libraries.zip': '',
    'redist.zip': '',
    'WebView2.zip': '',
    'shaders.zip': 'shaders',
    'ssl.zip': 'ssl',
    'content-avatar.zip': 'content/avatar',
    'content-configs.zip': 'content/configs',
    'content-fonts.zip': 'content/fonts',
    'content-sky.zip': 'content/sky',
    'content-sounds.zip': 'content/sounds',
    'content-textures2.zip': 'content/textures',
    'content-models.zip': 'content/models',
    'content-textures3.zip': 'PlatformContent/pc/textures',
    'content-terrain.zip': 'PlatformContent/pc/terrain',
    'content-platform-fonts.zip': 'PlatformContent/pc/fonts',
    'content-platform-dictionaries.zip': 'PlatformContent/pc/shared_compression_dictionaries',
    'extracontent-luapackages.zip': 'ExtraContent/LuaPackages',
    'extracontent-translations.zip': 'ExtraContent/translations',
    'extracontent-models.zip': 'ExtraContent/models',
    'extracontent-textures.zip': 'ExtraContent/textures',
    'extracontent-places.zip': 'ExtraContent/places',
}
"""Where each Windows Player package extracts, relative to the version folder.

The same map Bloxstrap, Fishstrap and Froststrap use. A package missing here is
skipped and logged, as they do, so a new package Roblox adds cannot be unpacked
to a guessed location.
"""

SKIPPED_PACKAGES: Final = frozenset({'RobloxPlayerInstaller.exe', 'WebView2RuntimeInstaller.zip'})
"""Packages that install other things: Roblox's own installer and the WebView2 runtime."""

APP_SETTINGS_XML: Final = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Settings>\n'
    '\t<ContentFolder>content</ContentFolder>\n'
    '\t<BaseUrl>http://www.roblox.com</BaseUrl>\n'
    '</Settings>\n'
)
"""The AppSettings.xml Roblox's installer writes beside RobloxPlayerBeta.exe."""

METADATA_FILENAME: Final = 'fleasion-version.json'
"""What Fleasion records about a build it installed, inside its folder."""

WINDOWS_PLAYER_EXE: Final = 'RobloxPlayerBeta.exe'
"""The Player executable every Windows build contains, whatever platform reads the folder."""

_REQUIRED_PACKAGE: Final = 'RobloxApp.zip'
_CHUNK_SIZE: Final = 1024 * 1024
_DOWNLOAD_TIMEOUT: Final = 60
_DOWNLOAD_WORKERS: Final = 4
_DOWNLOADS_FOLDER: Final = '.downloads'


class _Readable(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


class InstallPhase(StrEnum):
    """What an install is doing."""

    MANIFEST = 'manifest'
    """Reading the build's package manifest."""

    DOWNLOAD = 'download'
    """Downloading and checking packages."""

    EXTRACT = 'extract'
    """Unpacking packages into the version folder."""

    FINISH = 'finish'
    """Moving the finished build into place."""


@dataclass(frozen=True, slots=True)
class InstallProgress:
    """How far an install has come in its current phase."""

    phase: InstallPhase
    """What the install is doing."""

    done: int
    """Bytes downloaded, or packages extracted, so far."""

    total: int
    """Bytes or packages in the whole phase; 0 when not yet known."""


class InstallError(RuntimeError):
    """A build could not be installed."""


class InstallCancelledError(InstallError):
    """The install was cancelled before it finished."""


def _open_url(url: str) -> AbstractContextManager[_Readable]:
    return http_open(url, _DOWNLOAD_TIMEOUT)


def package_destination(package: str) -> str | None:
    """The folder a package extracts to, or None for one that is skipped."""
    if package in SKIPPED_PACKAGES:
        return None
    return WINDOWS_PLAYER_PACKAGE_DIRECTORIES.get(package)


def safe_member_path(root: Path, destination: str, member: str) -> Path | None:
    """Where a zip member belongs under ``root``, or None if it would escape it.

    Roblox's packages use backslashes, and a member naming a parent folder or an
    absolute path is refused rather than written anywhere outside the build.
    """
    parts = PurePosixPath(member.replace('\\', '/')).parts
    if not parts or any(part in {'', '.', '..'} or ':' in part for part in parts):
        return None
    if parts[0] == '/':
        return None
    base = root.joinpath(*PurePosixPath(destination).parts) if destination else root
    return base.joinpath(*parts)


def _extract_members(bundle: zipfile.ZipFile, root: Path, destination: str) -> int:
    written = 0
    for info in bundle.infolist():
        if info.is_dir():
            continue
        target = safe_member_path(root, destination, info.filename)
        if target is None:
            msg = f'Package contains an unsafe path: {info.filename!r}'
            raise InstallError(msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        with bundle.open(info) as source, target.open('wb') as output:
            shutil.copyfileobj(source, output, _CHUNK_SIZE)
        written += 1
    return written


def extract_package(archive: Path, root: Path, destination: str) -> int:
    """Unpack one package into the build, returning how many files it wrote.

    Raises
    ------
    InstallError
        The package is not a valid zip, or one of its members is unsafe.
    """
    try:
        with zipfile.ZipFile(archive) as bundle:
            return _extract_members(bundle, root, destination)
    except zipfile.BadZipFile as exc:
        msg = f'{archive.name} is not a valid zip file'
        raise InstallError(msg) from exc


def read_metadata(version_dir: Path) -> dict[str, str]:
    """What Fleasion recorded when it installed a build; empty when unknown."""
    try:
        payload = as_object_dict(json.loads((version_dir / METADATA_FILENAME).read_text('utf-8')))
    except OSError, ValueError:
        return {}
    if payload is None:
        return {}
    return {key: value for key, value in payload.items() if isinstance(value, str)}


class _Progress:
    """Thread-safe byte counter that forwards totals to the caller's callback."""

    def __init__(self, callback: ProgressCallback | None, total: int) -> None:
        self._callback = callback
        self._total = total
        self._done = 0
        self._lock = threading.Lock()

    def add(self, amount: int) -> None:
        with self._lock:
            self._done += amount
            done = self._done
        if self._callback is not None:
            self._callback(InstallProgress(InstallPhase.DOWNLOAD, done, self._total))


@dataclass(frozen=True, slots=True)
class _InstallJob:
    """One install's build, staging folder and controls."""

    version_hash: str
    channel: str
    version: str
    staging: Path
    progress: ProgressCallback | None
    cancel: threading.Event

    def report(self, phase: InstallPhase, done: int, total: int) -> None:
        if self.progress is not None:
            self.progress(InstallProgress(phase, done, total))


class _Transfer:
    """One download attempt: its byte count and checksum, undone from progress on failure."""

    def __init__(self, counter: _Progress) -> None:
        self._counter = counter
        self._digest = hashlib.md5(usedforsecurity=False)
        self.received = 0

    @property
    def checksum(self) -> str:
        return self._digest.hexdigest()

    def add(self, chunk: bytes) -> None:
        self._digest.update(chunk)
        self.received += len(chunk)
        self._counter.add(len(chunk))

    def discard(self) -> None:
        self._counter.add(-self.received)
        self.received = 0


class VersionInstaller:
    """Install Windows Player builds into Fleasion's own versions folder.

    Parameters
    ----------
    client
        Reads manifests and supplies package URLs on every mirror.
    root
        The folder holding one ``version-<hash>`` folder per installed build.
    opener
        Opens a download URL; tests pass a fake.
    """

    def __init__(
        self,
        client: DeploymentClient,
        root: Path = ROBLOX_VERSIONS_DIR,
        *,
        opener: Opener = _open_url,
    ) -> None:
        self._client = client
        self._root = root
        self._opener = opener

    @property
    def root(self) -> Path:
        """The folder builds are installed into."""
        return self._root

    def version_dir(self, version_hash: str) -> Path:
        """The folder a build installs to.

        Raises
        ------
        InstallError
            The version hash is malformed.
        """
        canonical = normalise_version_hash(version_hash)
        if canonical is None:
            msg = f'Invalid version hash: {version_hash!r}'
            raise InstallError(msg)
        return self._root / canonical

    def is_installed(self, version_hash: str) -> bool:
        """Whether a complete build is already in place."""
        try:
            directory = self.version_dir(version_hash)
        except InstallError:
            return False
        return (directory / WINDOWS_PLAYER_EXE).is_file() and (
            directory / 'AppSettings.xml'
        ).is_file()

    def install(
        self,
        version_hash: str,
        *,
        channel: str = DEFAULT_CHANNEL,
        version: str = '',
        progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
        reinstall: bool = False,
    ) -> Path:
        """Install a build and return its folder.

        Parameters
        ----------
        version_hash
            The build's ``version-<hash>``, with or without the prefix.
        channel
            The channel whose setup folder serves the build.
        version
            The build's dotted file version, if known, to record beside it.
        progress
            Called from worker threads as the install advances.
        cancel
            Set to stop the install; it then raises `InstallCancelledError`.
        reinstall
            Replace a build that is already installed.

        Raises
        ------
        InstallCancelledError
            ``cancel`` was set.
        InstallError
            The build does not exist, a package failed its checks, or the
            folder could not be written.
        """
        target = self.version_dir(version_hash)
        if not reinstall and self.is_installed(target.name):
            return target

        job = _InstallJob(
            version_hash=target.name,
            channel=normalise_channel(channel) or DEFAULT_CHANNEL,
            version=version,
            staging=self._root / f'.{target.name}.partial',
            progress=progress,
            cancel=cancel or threading.Event(),
        )
        job.report(InstallPhase.MANIFEST, 0, 0)
        packages = self._wanted_packages(job)

        shutil.rmtree(job.staging, ignore_errors=True)
        try:
            self._assemble(job, packages)
            self._move_into_place(job, target)
        except OSError as exc:
            shutil.rmtree(job.staging, ignore_errors=True)
            msg = f'Could not write {job.version_hash}: {exc}'
            raise InstallError(msg) from exc
        except BaseException:
            shutil.rmtree(job.staging, ignore_errors=True)
            raise
        log_buffer.log('Versions', f'Installed Roblox {job.version_hash} to {target}')
        return target

    def _wanted_packages(self, job: _InstallJob) -> list[Package]:
        """The build's packages that extract into it, after checking it is a Player build."""
        try:
            packages = self._client.package_manifest(job.version_hash, job.channel)
        except DeploymentError as exc:
            raise InstallError(str(exc)) from exc
        if not any(package.name == _REQUIRED_PACKAGE for package in packages):
            msg = f'{job.version_hash} is not a Windows Player build'
            raise InstallError(msg)
        wanted: list[Package] = []
        for package in packages:
            if package_destination(package.name) is not None:
                wanted.append(package)
            elif package.name not in SKIPPED_PACKAGES:
                log_buffer.log('Versions', f'Skipping unmapped package {package.name}')
        return wanted

    def _assemble(self, job: _InstallJob, packages: list[Package]) -> None:
        """Download, check and unpack every package into the staging folder."""
        downloads = job.staging / _DOWNLOADS_FOLDER
        downloads.mkdir(parents=True)
        self._download_all(job, packages, downloads)
        self._extract_all(job, packages, downloads)
        job.report(InstallPhase.FINISH, 0, 0)
        shutil.rmtree(downloads)
        (job.staging / 'AppSettings.xml').write_text(APP_SETTINGS_XML, 'utf-8', newline='')
        metadata = {
            'version_hash': job.version_hash,
            'version': job.version,
            'channel': job.channel,
            'installed_at': datetime.now(UTC).isoformat(timespec='seconds'),
        }
        (job.staging / METADATA_FILENAME).write_text(json.dumps(metadata, indent=2) + '\n', 'utf-8')
        if not (job.staging / WINDOWS_PLAYER_EXE).is_file():
            msg = f'{job.version_hash} contains no {WINDOWS_PLAYER_EXE}'
            raise InstallError(msg)

    @staticmethod
    def _move_into_place(job: _InstallJob, target: Path) -> None:
        if job.cancel.is_set():
            raise InstallCancelledError(job.version_hash)
        if target.exists():
            shutil.rmtree(target)
        job.staging.rename(target)

    def _download_all(self, job: _InstallJob, packages: list[Package], downloads: Path) -> None:
        counter = _Progress(job.progress, sum(package.packed_size for package in packages))
        counter.add(0)
        with ThreadPoolExecutor(
            max_workers=_DOWNLOAD_WORKERS, thread_name_prefix='FleasionVersionDownload'
        ) as executor:
            futures = [
                executor.submit(self._download_package, job, package, downloads, counter)
                for package in packages
            ]
            try:
                for future in futures:
                    future.result()
            except BaseException:
                # One failure stops the rest instead of finishing doomed downloads
                job.cancel.set()
                raise

    def _download_package(
        self, job: _InstallJob, package: Package, downloads: Path, counter: _Progress
    ) -> None:
        destination = downloads / package.name
        errors: list[str] = []
        for url in self._client.package_urls(job.version_hash, package.name, job.channel):
            transfer = _Transfer(counter)
            try:
                self._stream(url, destination, transfer, job.cancel)
            except OSError as exc:
                transfer.discard()
                errors.append(f'{url}: {exc}')
                continue
            if transfer.received != package.packed_size or transfer.checksum != package.checksum:
                transfer.discard()
                errors.append(f'{url}: checksum mismatch')
                log_buffer.log('Versions', f'{package.name} from {url} failed its checksum')
                continue
            return
        destination.unlink(missing_ok=True)
        msg = f'Could not download {package.name}: ' + '; '.join(errors)
        raise InstallError(msg)

    def _stream(
        self, url: str, destination: Path, transfer: _Transfer, cancel: threading.Event
    ) -> None:
        if cancel.is_set():
            raise InstallCancelledError(destination.name)
        with self._opener(url) as response, destination.open('wb') as output:
            while chunk := response.read(_CHUNK_SIZE):
                if cancel.is_set():
                    raise InstallCancelledError(destination.name)
                output.write(chunk)
                transfer.add(chunk)

    @staticmethod
    def _extract_all(job: _InstallJob, packages: list[Package], downloads: Path) -> None:
        for index, package in enumerate(packages):
            if job.cancel.is_set():
                raise InstallCancelledError(package.name)
            job.report(InstallPhase.EXTRACT, index, len(packages))
            destination = package_destination(package.name)
            if destination is None:
                continue
            archive = downloads / package.name
            extract_package(archive, job.staging, destination)
            archive.unlink()
        job.report(InstallPhase.EXTRACT, len(packages), len(packages))
