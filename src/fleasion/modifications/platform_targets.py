"""Platform-specific Roblox resource target helpers."""

from __future__ import annotations

import ntpath
import plistlib
import sys
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Final
from xml.parsers.expat import ExpatError

from fleasion.utils.linux.client_keys import LinuxClientKey
lazy from fleasion.utils import paths
lazy from fleasion.utils.linux import client_registry as linux_clients, desktop as platform_linux

if TYPE_CHECKING:
    from collections.abc import Iterable

_ANDROID_CLIENT_KEYS: Final = frozenset(
    {LinuxClientKey.SOBER, LinuxClientKey.NIGHTCAP, LinuxClientKey.CORDIAL}
)
"""The clients that run Android Roblox and can replace its files."""

ANDROID_TARGET_PATHS: dict[str, str] = {
    r'PlatformContent\pc\textures\sky\sky512_bk.tex': 'android/textures/sky/sky512_bk.tex',
    r'PlatformContent\pc\textures\sky\sky512_dn.tex': 'android/textures/sky/sky512_dn.tex',
    r'PlatformContent\pc\textures\sky\sky512_ft.tex': 'android/textures/sky/sky512_ft.tex',
    r'PlatformContent\pc\textures\sky\sky512_lf.tex': 'android/textures/sky/sky512_lf.tex',
    r'PlatformContent\pc\textures\sky\sky512_rt.tex': 'android/textures/sky/sky512_rt.tex',
    r'PlatformContent\pc\textures\sky\sky512_up.tex': 'android/textures/sky/sky512_up.tex',
    r'PlatformContent\pc\textures\sky\indoor512_bk.tex': 'android/textures/sky/indoor512_bk.tex',
    r'PlatformContent\pc\textures\sky\indoor512_dn.tex': 'android/textures/sky/indoor512_dn.tex',
    r'PlatformContent\pc\textures\sky\indoor512_ft.tex': 'android/textures/sky/indoor512_ft.tex',
    r'PlatformContent\pc\textures\sky\indoor512_lf.tex': 'android/textures/sky/indoor512_lf.tex',
    r'PlatformContent\pc\textures\sky\indoor512_rt.tex': 'android/textures/sky/indoor512_rt.tex',
    r'PlatformContent\pc\textures\sky\indoor512_up.tex': 'android/textures/sky/indoor512_up.tex',
    r'PlatformContent\pc\textures\plastic\diffuse.dds': 'android/textures/plastic/diffuse.dds',
    r'PlatformContent\pc\textures\plastic\normal.dds': 'android/textures/plastic/normal.dds',
    r'PlatformContent\pc\textures\plastic\normaldetail.dds': 'android/textures/plastic/normaldetail.ktx',
    r'PlatformContent\pc\textures\studs.dds': 'android/textures/studs.dds',
}


def _normalise_key(target_path: str | Path) -> str:
    return str(target_path or '').replace('\\', '/').strip('/')


def _normalise_relative_target(target_path: str | Path) -> str:
    text = str(target_path or '').strip()
    normalised = text.replace('\\', '/')
    drive, _tail = ntpath.splitdrive(text)
    parts = [part for part in normalised.split('/') if part and part != '.']
    if drive or normalised.startswith('/') or not parts or any(part == '..' for part in parts):
        msg = 'Target path must be a safe relative resource path'
        raise ValueError(msg)
    return '/'.join(parts)


_ANDROID_TARGET_LOOKUP = {
    _normalise_key(source).casefold(): _normalise_key(destination)
    for source, destination in ANDROID_TARGET_PATHS.items()
}
_CANONICAL_LOOKUP = {
    destination.casefold(): _normalise_key(source)
    for source, destination in ANDROID_TARGET_PATHS.items()
}


def target_path_for_current_platform(target_path: str | Path) -> str:
    """Return the persisted logical target path.

    Client-specific mapping happens only after a concrete resource root is
    known. Keeping this compatibility helper logical prevents import-time UI
    constants from baking one Linux backend's layout into saved entries.
    """
    return str(target_path)


def canonical_target_path(target_path: str | Path) -> str:
    """Return a logical target, migrating paths saved for Android."""
    if not sys.platform.startswith('linux'):
        return str(target_path)
    try:
        normalised = _normalise_relative_target(target_path)
    except ValueError:
        return str(target_path)
    return _CANONICAL_LOOKUP.get(normalised.casefold(), normalised)


def _linux_resource_client_key(resource_dir: Path) -> str | None:
    """Identify the registered backend which owns a concrete resource root."""
    if not sys.platform.startswith('linux'):
        return None
    root = Path(resource_dir)
    try:
        owner = linux_clients.resource_root_owner(root, paths.USER_HOME)
        if owner is not None:
            return owner.client.key
        # Preserve the narrow legacy Sober adapter used by tests and existing
        # installations whose Flatpak metadata is temporarily unavailable.
        if platform_linux.is_sober_resource_dir(root):
            return LinuxClientKey.SOBER
    except ImportError, AttributeError, OSError:
        return None
    return None


def _target_path_for_client(client_key: str | None, target_path: str | Path) -> str:
    normalised = _normalise_relative_target(target_path)
    if client_key in _ANDROID_CLIENT_KEYS:
        return _ANDROID_TARGET_LOOKUP.get(normalised.casefold(), normalised)
    return normalised


def target_path_for_resource_dir(
    target_path: str | Path,
    resource_dir: Path,
) -> str:
    """Resolve a logical target for one concrete resource root.

    Unknown/future resource layouts keep the logical path until their backend
    registers an explicit mapping adapter here.
    """
    client_key = _linux_resource_client_key(resource_dir)
    return _target_path_for_client(client_key, target_path)


def content_prefixed_resource_root(resource_dir: Path) -> Path:
    """Return the base to which legacy ``content/...`` helpers may append."""
    return Path(resource_dir)


def client_version_of(resource_dir: Path) -> str | None:
    """The version of the macOS app a resource folder is in, or None if it is in none.

    Other clients get a new folder for each version, so theirs never changes.
    """
    if resource_dir.name != 'Resources' or resource_dir.parent.name != 'Contents':
        return None
    try:
        with (resource_dir.parent / 'Info.plist').open('rb') as file:
            info: object = plistlib.load(file)
    except OSError, ValueError, ExpatError:
        return None
    match info:
        case {'CFBundleShortVersionString': str() as version, 'CFBundleVersion': str() as build}:
            return f'{version} ({build})'
        case _:
            return None


def target_path_candidates_for_current_platform(target_path: str | Path) -> list[str]:
    """Return Android target candidates, preferred path first."""
    normalised = _normalise_relative_target(target_path)
    candidates = [_target_path_for_client(LinuxClientKey.SOBER, normalised), normalised]
    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate and candidate not in seen:
            unique.append(candidate)
            seen.add(candidate)
    return unique


def target_path_candidates_for_resource_dir(
    target_path: str | Path,
    resource_dir: Path,
) -> list[str]:
    """Return root-aware target candidates, preferred path first."""
    normalised = _normalise_relative_target(target_path)
    candidates = [target_path_for_resource_dir(normalised, resource_dir), normalised]

    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = _normalise_key(candidate)
        if key and key not in seen:
            unique.append(key)
            seen.add(key)
    return unique


def _read_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _read_zip_member(archive_path: Path, member: str) -> bytes | None:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            return archive.read(member)
    except KeyError, OSError, zipfile.BadZipFile:
        return None


def _newest_first(paths: Iterable[Path]) -> list[Path]:
    return sorted(paths, key=lambda path: path.stat().st_mtime_ns, reverse=True)


def _original_sources(resource_dir: Path | None) -> tuple[list[Path], list[Path]] | None:
    """Return the folders and packages a client reads its original files from.

    Parameters
    ----------
    resource_dir
        The client's texture folder, or None for the selected client.
    """
    key = (
        _linux_resource_client_key(resource_dir)
        if resource_dir is not None
        else _selected_linux_client_key()
    )
    if key == LinuxClientKey.SOBER:
        data = platform_linux.SOBER_DATA_DIR
        packages = sorted(data.glob('packages/*/com.roblox.client/base.apk'))
        return [data / 'assets', platform_linux.SOBER_LEGACY_EXE_DIR], packages
    if key not in _ANDROID_CLIENT_KEYS and key != LinuxClientKey.NIGHTCAP_MAC:
        return None

    if resource_dir is not None:
        client = linux_clients.resource_root_owner(resource_dir, paths.USER_HOME)
    else:
        installation = platform_linux.get_selected_linux_client_installation()
        client = installation.paths if installation is not None else None
    if client is None:
        return None
    if key == LinuxClientKey.NIGHTCAP_MAC:
        bundle = linux_clients.nightcap_mac_bundle(client.data_root)
        return ([bundle / 'Contents/Resources'], []) if bundle is not None else None
    if key == LinuxClientKey.NIGHTCAP:
        payloads = client.data_root.parent.parent / 'payloads'
        return [], _newest_first(payloads.glob('*/sober_apk/base.apk'))
    return [], _newest_first(client.data_root.glob('builds/*/base.apk'))


def _selected_linux_client_key() -> str:
    try:
        return platform_linux.selected_linux_client_key()
    except ImportError, AttributeError, OSError, ValueError:
        return LinuxClientKey.SOBER


def read_current_platform_original_asset(
    target_path: str | Path,
    resource_dir: Path | None = None,
) -> bytes | None:
    """Read an original resource from platform-native storage when possible."""
    if not sys.platform.startswith('linux'):
        return None
    try:
        sources = _original_sources(resource_dir)
    except ImportError, AttributeError, OSError:
        return None
    if sources is None:
        return None

    folders, packages = sources
    for rel in target_path_candidates_for_current_platform(target_path):
        for folder in folders:
            if (direct := _read_file(folder / rel)) is not None:
                return direct
        for package in packages:
            if (archived := _read_zip_member(package, f'assets/{rel}')) is not None:
                return archived
    return None


def read_current_platform_original_directory(
    target_dir: str | Path,
    resource_dir: Path | None = None,
) -> dict[str, bytes]:
    """Read immediate original files from a platform-native asset directory."""
    if not sys.platform.startswith('linux'):
        return {}
    try:
        sources = _original_sources(resource_dir)
        rel = _normalise_relative_target(target_dir)
    except ImportError, AttributeError, OSError, ValueError:
        return {}
    if sources is None:
        return {}

    folders, packages = sources
    result: dict[str, bytes] = {}
    for folder in folders:
        try:
            files = sorted(path for path in (folder / rel).iterdir() if path.is_file())
        except OSError:
            continue
        for path in files:
            data = _read_file(path)
            if data is not None:
                result.setdefault(path.name, data)

    prefix = f'assets/{rel.rstrip("/")}/'
    for package in packages:
        try:
            archive = zipfile.ZipFile(package)
        except OSError, zipfile.BadZipFile:
            continue
        with archive:
            for member in archive.namelist():
                name = member.removeprefix(prefix)
                if not member.startswith(prefix) or not name or '/' in name or name in result:
                    continue
                try:
                    result[name] = archive.read(member)
                except KeyError:
                    continue
    return result
