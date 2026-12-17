"""Roblox's deployment service: release channels, live versions, history and package manifests.

Roblox publishes every Player build to its setup CDN as a set of zip packages,
listed by a ``{version}-rbxPkgManifest.txt`` manifest. ``clientsettingscdn``
names the build a channel currently serves, and the deploy history lists the
builds that came before it. Bootstrappers such as Bloxstrap and Fishstrap read
the same endpoints; this module only reads them and never changes anything.
"""

from __future__ import annotations

import json
import re
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, cast

from fleasion.utils.logging import log_buffer
from fleasion.utils.net.http import http_get

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    type HttpGet = Callable[[str, int, dict[str, str] | None], bytes]
    """Fetch a URL's body: ``(url, timeout, headers) -> bytes``."""


DEFAULT_CHANNEL: Final = 'LIVE'
"""The public release channel every launcher uses unless told otherwise."""

# Names Roblox and the bootstrappers use for the public channel
_DEFAULT_CHANNEL_ALIASES: Final = frozenset({'live', 'production', 'zlive'})
_CHANNEL_NAME = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_VERSION_HASH = re.compile(r'^(?:version-)?([0-9a-f]{16})$', re.IGNORECASE)
_FILE_VERSION = re.compile(r'^\d+(?:\.\d+){3}$')
_MD5 = re.compile(r'^[0-9a-f]{32}$', re.IGNORECASE)
_PACKAGE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')

SETUP_MIRRORS: Final[tuple[str, ...]] = (
    'https://setup.rbxcdn.com',
    'https://setup-aws.rbxcdn.com',
    'https://setup-ak.rbxcdn.com',
    'https://s3.amazonaws.com/setup.roblox.com',
)
"""Roblox's setup CDN and its mirrors, in the order they are tried."""

CLIENT_SETTINGS_HOSTS: Final[tuple[str, ...]] = (
    'https://clientsettingscdn.roblox.com',
    'https://clientsettings.roblox.com',
)
"""Hosts that name a channel's current build, CDN first."""

DEPLOY_HISTORY_URLS: Final[tuple[str, ...]] = (
    # Roblox hides new version hashes in its own history, and this community
    # mirror restores them. Only hashes come from it: every download is still
    # checked against Roblox's own package manifest
    'https://setup-rbxcdn.github.io/DeployHistory.txt',
    'https://setup.rbxcdn.com/DeployHistory.txt',
)
"""Deploy histories, the one with complete version hashes first."""

CHANNEL_LIST_URL: Final = (
    'https://raw.githubusercontent.com/RealMeddsam/config/refs/heads/main/Channels.json'
)
"""Froststrap's community list of channel names; most are private and are filtered out."""

KNOWN_PUBLIC_CHANNELS: Final[tuple[str, ...]] = (
    'zbeta',
    'zprojectuwpua',
    'zliveforbeta',
    'zcontrol',
    'zaflag',
    'z1daflag',
    'z1waflag',
)
"""Channels that answered without an account when this list was written.

They are always checked, so the channel list still has entries when the
community list cannot be read.
"""

# The proxy rewrites client settings for custom FastFlags; this asks it not to
_BYPASS_PROXY_HEADERS: Final = {'X-Fleasion-Bypass-Custom-FFlags': '1'}
_REQUEST_TIMEOUT: Final = 20
# Channels that are private, or do not exist, answer with one of these
_CHANNEL_UNAVAILABLE_CODES: Final = frozenset({401, 403, 404})
_DEPLOY_HISTORY_LINE = re.compile(
    r'New\s+(?P<binary>[A-Za-z]+?)(?:64)?\s+version-(?P<hash>[0-9a-f]{16}|hidden)\s+'
    r'at\s+(?P<date>[^,]+?),\s*file\s+version:\s*(?P<file>\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*\d+)',
    re.IGNORECASE,
)
_DEPLOY_HISTORY_DATE_FORMAT: Final = '%m/%d/%Y %I:%M:%S %p'
# Bounds how many requests a channel list can cause, and how many run at once
_MAX_LISTED_CHANNELS: Final = 500
_CHANNEL_PROBE_WORKERS: Final = 8


class BinaryType(StrEnum):
    """A Roblox build target, as the deployment service names it."""

    WINDOWS_PLAYER = 'WindowsPlayer'
    """The Windows Player, RobloxPlayerBeta.exe."""

    MAC_PLAYER = 'MacPlayer'
    """The macOS Player app bundle."""


class DeploymentError(RuntimeError):
    """The deployment service could not answer, or answered with something unusable."""


class ChannelUnavailableError(DeploymentError):
    """A channel is private to Roblox staff, or does not exist."""

    def __init__(self, channel: str, status: int) -> None:
        super().__init__(f'Channel {channel} is unavailable (HTTP {status})')
        self.channel = channel
        self.status = status


@dataclass(frozen=True, slots=True)
class ClientVersion:
    """The build a channel currently serves."""

    channel: str
    """The channel that serves it."""

    version: str
    """Its dotted file version, such as ``0.751.0.7511591``."""

    version_hash: str
    """Its ``version-<hash>`` folder name on the setup CDN."""


@dataclass(frozen=True, slots=True)
class Deployment:
    """One build in the deploy history."""

    version_hash: str
    """Its ``version-<hash>`` folder name on the setup CDN."""

    version: str
    """Its dotted file version, such as ``0.751.0.7511591``."""

    deployed_at: datetime | None
    """When Roblox deployed it, in the history's own time zone, if the date parsed."""


@dataclass(frozen=True, slots=True)
class Package:
    """One zip package of a build, as its manifest lists it."""

    name: str
    """Its file name, such as ``content-sky.zip``."""

    checksum: str
    """The lowercase MD5 of the packed file."""

    packed_size: int
    """The size of the download, in bytes."""

    size: int
    """The size once extracted, in bytes."""


def normalise_version_hash(value: str) -> str | None:
    """Return ``version-<hash>`` for a version hash with or without its prefix, else None."""
    match = _VERSION_HASH.match(value.strip())
    if match is None:
        return None
    return f'version-{match.group(1).lower()}'


def normalise_channel(value: str) -> str | None:
    """Return a channel's canonical name, ``LIVE`` for the public one, or None if invalid."""
    channel = value.strip()
    if not channel or channel.casefold() in _DEFAULT_CHANNEL_ALIASES:
        return DEFAULT_CHANNEL
    if _CHANNEL_NAME.match(channel) is None:
        return None
    return channel.lower()


def is_default_channel(channel: str) -> bool:
    """Whether a channel name is the public release channel."""
    return normalise_channel(channel) == DEFAULT_CHANNEL


def version_sort_key(version: str) -> tuple[int, ...]:
    """Order dotted file versions numerically, with unknown versions first."""
    if _FILE_VERSION.match(version) is None:
        return ()
    return tuple(int(part) for part in version.split('.'))


def client_version_path(binary_type: BinaryType, channel: str) -> str:
    """The client-version API path for a build target on a channel."""
    path = f'/v2/client-version/{binary_type.value}'
    if not is_default_channel(channel):
        path += f'/channel/{normalise_channel(channel)}'
    return path


def setup_location(mirror: str, channel: str, resource: str) -> str:
    """Return a setup CDN URL, under the shared channel folder for non-default channels."""
    base = mirror.rstrip('/')
    if not is_default_channel(channel):
        base += '/channel/common'
    return f'{base}/{resource.lstrip("/")}'


def parse_client_version(payload: bytes, channel: str) -> ClientVersion:
    """Read a client-version API response."""
    try:
        data: object = json.loads(payload)
    except (UnicodeDecodeError, ValueError) as exc:
        msg = 'The client version response is not JSON'
        raise DeploymentError(msg) from exc
    if not isinstance(data, dict):
        msg = 'The client version response is not an object'
        raise DeploymentError(msg)
    fields = cast('dict[str, object]', data)
    version = fields.get('version')
    upload = fields.get('clientVersionUpload')
    version_hash = normalise_version_hash(upload) if isinstance(upload, str) else None
    if not isinstance(version, str) or _FILE_VERSION.match(version) is None:
        msg = 'The client version response has no version'
        raise DeploymentError(msg)
    if version_hash is None:
        msg = 'The client version response has no version hash'
        raise DeploymentError(msg)
    return ClientVersion(
        channel=normalise_channel(channel) or DEFAULT_CHANNEL,
        version=version,
        version_hash=version_hash,
    )


def parse_channel_list(payload: bytes) -> list[str]:
    """Read a JSON array of channel names: canonical, each once, invalid names dropped."""
    try:
        data: object = json.loads(payload)
    except (UnicodeDecodeError, ValueError) as exc:
        msg = 'The channel list is not JSON'
        raise DeploymentError(msg) from exc
    if not isinstance(data, list):
        msg = 'The channel list is not an array'
        raise DeploymentError(msg)
    names: dict[str, None] = {}
    for item in cast('list[object]', data)[:_MAX_LISTED_CHANNELS]:
        if isinstance(item, str) and (channel := normalise_channel(item)) is not None:
            names[channel] = None
    return list(names)


def order_channels(versions: Iterable[ClientVersion]) -> list[ClientVersion]:
    """Order channels for display: LIVE, then those serving a build LIVE does not, then the rest.

    Channels are alphabetical within each group.
    """
    items = list(versions)
    live_hash = next((item.version_hash for item in items if item.channel == DEFAULT_CHANNEL), None)

    def key(item: ClientVersion) -> tuple[bool, bool, str]:
        return (item.channel != DEFAULT_CHANNEL, item.version_hash == live_hash, item.channel)

    return sorted(items, key=key)


def parse_package_manifest(text: str) -> list[Package]:
    """Read an ``rbxPkgManifest.txt``: a ``v0`` line, then four lines per package."""
    lines = [line.strip() for line in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    if not lines or lines[0] != 'v0':
        msg = 'The package manifest has an unknown format'
        raise DeploymentError(msg)
    body = lines[1:]
    if len(body) % 4:
        msg = 'The package manifest is truncated'
        raise DeploymentError(msg)

    packages: list[Package] = []
    seen: set[str] = set()
    for index in range(0, len(body), 4):
        name, checksum, packed_size, size = body[index : index + 4]
        if _PACKAGE_NAME.match(name) is None or '..' in name:
            msg = f'The package manifest names an unsafe package: {name!r}'
            raise DeploymentError(msg)
        if _MD5.match(checksum) is None:
            msg = f'The package manifest has no valid checksum for {name}'
            raise DeploymentError(msg)
        if not packed_size.isdigit() or not size.isdigit():
            msg = f'The package manifest has no valid size for {name}'
            raise DeploymentError(msg)
        if name.casefold() in seen:
            msg = f'The package manifest lists {name} twice'
            raise DeploymentError(msg)
        seen.add(name.casefold())
        packages.append(Package(name, checksum.lower(), int(packed_size), int(size)))
    if not packages:
        msg = 'The package manifest lists no packages'
        raise DeploymentError(msg)
    return packages


def _newest_first(items: Iterable[Deployment], *, undated_first: bool) -> list[Deployment]:
    """Sort builds newest first, putting builds without a date first or last."""

    def key(item: Deployment) -> tuple[bool, str, tuple[int, ...]]:
        dated = item.deployed_at is not None
        # The dates carry no zone, so only their order matters: ISO text keeps it
        stamp = item.deployed_at.isoformat() if item.deployed_at is not None else ''
        return (dated != undated_first, stamp, version_sort_key(item.version))

    return sorted(items, key=key, reverse=True)


def _parse_deploy_date(text: str) -> datetime | None:
    try:
        # Roblox writes these in its servers' local time, without a zone
        return datetime.strptime(text.strip(), _DEPLOY_HISTORY_DATE_FORMAT)  # ruff: ignore[call-datetime-strptime-without-zone]
    except ValueError:
        return None


def parse_deploy_history(text: str, binary_type: BinaryType) -> list[Deployment]:
    """Return a deploy history's builds of one target, newest first, each hash once."""
    # The history names Mac builds "Client", and Windows builds by their binary type
    wanted = 'client' if binary_type is BinaryType.MAC_PLAYER else binary_type.value.casefold()
    found: dict[str, Deployment] = {}
    for match in _DEPLOY_HISTORY_LINE.finditer(text):
        if match.group('binary').casefold() != wanted:
            continue
        raw_hash = match.group('hash').lower()
        if raw_hash == 'hidden':
            continue
        version_hash = f'version-{raw_hash}'
        version = '.'.join(part.strip() for part in match.group('file').split(','))
        deployed_at = _parse_deploy_date(match.group('date'))
        existing = found.get(version_hash)
        # A build deployed twice keeps its first deployment
        if existing is None or (
            deployed_at is not None
            and existing.deployed_at is not None
            and deployed_at < existing.deployed_at
        ):
            found[version_hash] = Deployment(version_hash, version, deployed_at)
    return _newest_first(found.values(), undated_first=False)


def _http_status(exc: BaseException) -> int | None:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code
    return None


class DeploymentClient:
    """Read Roblox's deployment endpoints, falling back across hosts and mirrors.

    Parameters
    ----------
    binary_type
        The build target whose versions are read.
    get
        Fetches a URL's body; tests pass a fake.
    """

    def __init__(
        self,
        binary_type: BinaryType = BinaryType.WINDOWS_PLAYER,
        *,
        get: HttpGet = http_get,
    ) -> None:
        self.binary_type = binary_type
        self._get = get
        self._mirror: str | None = None

    def _fetch_text(self, url: str, headers: dict[str, str] | None = None) -> str:
        return self._get(url, _REQUEST_TIMEOUT, headers).decode('utf-8', errors='replace')

    def client_version(self, channel: str = DEFAULT_CHANNEL) -> ClientVersion:
        """Return the build a channel serves now.

        Raises
        ------
        ChannelUnavailableError
            The channel is private or does not exist.
        DeploymentError
            No host answered with a usable version.
        """
        canonical = normalise_channel(channel)
        if canonical is None:
            msg = f'Invalid channel name: {channel!r}'
            raise DeploymentError(msg)
        path = client_version_path(self.binary_type, canonical)
        last_error: Exception | None = None
        for host in CLIENT_SETTINGS_HOSTS:
            try:
                payload = self._get(f'{host}{path}', _REQUEST_TIMEOUT, _BYPASS_PROXY_HEADERS)
            except OSError as exc:
                status = _http_status(exc)
                if status in _CHANNEL_UNAVAILABLE_CODES and canonical != DEFAULT_CHANNEL:
                    raise ChannelUnavailableError(canonical, status) from exc
                log_buffer.log('Versions', f'Client version lookup via {host} failed: {exc}')
                last_error = exc
                continue
            return parse_client_version(payload, canonical)
        msg = f'Could not read the current {canonical} version'
        raise DeploymentError(msg) from last_error

    def channel_names(self) -> list[str]:
        """Channel names worth checking: LIVE, the known public ones and the community list."""
        names = [DEFAULT_CHANNEL, *KNOWN_PUBLIC_CHANNELS]
        try:
            names += parse_channel_list(self._get(CHANNEL_LIST_URL, _REQUEST_TIMEOUT, None))
        except (OSError, DeploymentError) as exc:
            log_buffer.log('Versions', f'Could not read the community channel list: {exc}')
        return list(dict.fromkeys(names))

    def _try_client_version(self, channel: str) -> ClientVersion | None:
        try:
            return self.client_version(channel)
        except DeploymentError:
            return None

    def public_channels(self) -> list[ClientVersion]:
        """Every listed channel that answers without a Roblox account, in display order.

        Returns nothing when LIVE cannot be read either, since then Roblox
        is unreachable and every other lookup would fail too.
        """
        live = self._try_client_version(DEFAULT_CHANNEL)
        if live is None:
            return []
        others = [name for name in self.channel_names() if name != DEFAULT_CHANNEL]
        with ThreadPoolExecutor(
            max_workers=_CHANNEL_PROBE_WORKERS, thread_name_prefix='FleasionChannelProbe'
        ) as pool:
            found = [version for version in pool.map(self._try_client_version, others) if version]
        return order_channels([live, *found])

    def _mirrors(self) -> list[str]:
        if self._mirror is None:
            return list(SETUP_MIRRORS)
        return [self._mirror, *(mirror for mirror in SETUP_MIRRORS if mirror != self._mirror)]

    def fetch_from_setup(self, channel: str, resource: str) -> bytes:
        """Fetch a setup CDN file, trying each mirror until one answers.

        Raises
        ------
        DeploymentError
            The file is missing from every mirror, or none of them answered.
        """
        last_error: Exception | None = None
        missing = 0
        for mirror in self._mirrors():
            url = setup_location(mirror, channel, resource)
            try:
                payload = self._get(url, _REQUEST_TIMEOUT, None)
            except OSError as exc:
                if _http_status(exc) in {403, 404}:
                    missing += 1
                log_buffer.log('Versions', f'Setup mirror {mirror} failed for {resource}: {exc}')
                last_error = exc
                continue
            self._mirror = mirror
            return payload
        if missing == len(SETUP_MIRRORS):
            msg = f'{resource} does not exist on Roblox’s setup CDN'
            raise DeploymentError(msg) from last_error
        msg = f'Could not download {resource} from Roblox’s setup CDN'
        raise DeploymentError(msg) from last_error

    def package_manifest(self, version_hash: str, channel: str = DEFAULT_CHANNEL) -> list[Package]:
        """Return a build's packages; this also proves the build exists.

        Raises
        ------
        DeploymentError
            The hash is malformed, or the build has no readable manifest.
        """
        canonical = normalise_version_hash(version_hash)
        if canonical is None:
            msg = f'Invalid version hash: {version_hash!r}'
            raise DeploymentError(msg)
        if self.binary_type is not BinaryType.WINDOWS_PLAYER:
            msg = 'Package manifests exist only for Windows builds'
            raise DeploymentError(msg)
        payload = self.fetch_from_setup(channel, f'{canonical}-rbxPkgManifest.txt')
        return parse_package_manifest(payload.decode('utf-8', errors='replace'))

    def package_url(self, version_hash: str, package: str, channel: str = DEFAULT_CHANNEL) -> str:
        """The URL of one package on the mirror that last answered."""
        mirror = self._mirror or SETUP_MIRRORS[0]
        return setup_location(mirror, channel, f'{version_hash}-{package}')

    def package_urls(
        self, version_hash: str, package: str, channel: str = DEFAULT_CHANNEL
    ) -> list[str]:
        """A package's URL on every mirror, the one that last answered first."""
        return [
            setup_location(mirror, channel, f'{version_hash}-{package}')
            for mirror in self._mirrors()
        ]

    def deploy_history(self) -> list[Deployment]:
        """Return this target's builds, newest first, from the first history with hashes.

        Raises
        ------
        DeploymentError
            No history could be read.
        """
        last_error: Exception | None = None
        for url in DEPLOY_HISTORY_URLS:
            try:
                text = self._fetch_text(url)
            except OSError as exc:
                log_buffer.log('Versions', f'Deploy history {url} failed: {exc}')
                last_error = exc
                continue
            deployments = parse_deploy_history(text, self.binary_type)
            if deployments:
                return deployments
        msg = 'No deploy history listed any version hashes'
        raise DeploymentError(msg) from last_error


def merge_deployments(
    history: Sequence[Deployment], extra: Iterable[Deployment]
) -> list[Deployment]:
    """Add builds the history lacks, such as the live one, keeping its order newest first."""
    merged = {item.version_hash: item for item in history}
    for item in extra:
        merged.setdefault(item.version_hash, item)
    return _newest_first(merged.values(), undated_first=True)
