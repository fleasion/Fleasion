"""Stable per-install paths for modification originals."""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.utils import log_buffer
lazy from fleasion.utils.linux import desktop as platform_linux

if TYPE_CHECKING:
    from collections.abc import Iterable


def resource_stash_key(resource_dir: Path) -> str:
    """Return a stable per-install key, since separate installs can share a name."""
    resource_dir = Path(resource_dir)
    try:
        resolved = resource_dir.resolve()
    except OSError:
        resolved = resource_dir.absolute()

    if resource_dir.parent.name == 'Contents' and resource_dir.parent.parent.suffix == '.app':
        label = resource_dir.parent.parent.stem
    elif sys.platform.startswith('linux'):
        label = f'LinuxRoblox-{resource_dir.name}'
    elif 'AppleBlox' in resource_dir.parts:
        label = 'AppleBloxBackup'
    elif 'Froststrap' in resource_dir.parts and 'ModBackup' in resource_dir.parts:
        label = f'FroststrapBackup-{resource_dir.name}'
    elif resource_dir.name != 'Resources':
        label = resource_dir.name
    else:
        label = resource_dir.parent.name or 'Resources'
    label = re.sub(r'[^A-Za-z0-9_.-]+', '-', label).strip('-') or 'Resources'
    digest = hashlib.sha256(str(resolved).encode('utf-8')).hexdigest()[:12]
    return f'Resources-{label}-{digest}'


def _is_sober_resource_path(resource_dir: Path) -> bool:
    if 'org.vinegarhq.Sober' in resource_dir.parts:
        return True
    try:
        return platform_linux.is_sober_resource_dir(resource_dir)
    except AttributeError, ImportError:
        return False


def _migrate_legacy_sober_stash(
    stash_dir: Path,
    resource_dir: Path,
    destination: Path,
) -> None:
    """Move an unambiguous pre-registry Sober stash to its hashed key.

    Old Linux builds keyed originals only by ``asset_overlay`` or ``exe``.
    Those names are safe to claim only for a known Sober resource root.  A
    failed rename falls back to a non-destructive copy, leaving the legacy
    directory available for recovery.
    """
    if not sys.platform.startswith('linux') or not _is_sober_resource_path(resource_dir):
        return
    legacy = stash_dir / resource_dir.name
    if destination.exists() or not legacy.is_dir() or legacy == destination:
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        legacy.rename(destination)
    except OSError:
        try:
            shutil.copytree(legacy, destination)
        except OSError:
            # The caller can still use a fresh hashed stash.  Never delete or
            # overwrite the only legacy copy when migration is uncertain.
            pass


def _split_legacy_windows_stash(legacy: Path, installs: list[Path]) -> None:
    first, *others = installs
    for install in others:
        destination = legacy.parent / resource_stash_key(install)
        if destination.exists():
            continue

        # A copy cut short must not look finished on the next launch
        partial = destination.with_name(f'{destination.name}.partial')
        shutil.rmtree(partial, ignore_errors=True)
        shutil.copytree(legacy, partial, ignore=shutil.ignore_patterns('ClientSettings'))
        partial.rename(destination)

    # Moved last, so the shared stash is still there if a copy failed
    destination = legacy.parent / resource_stash_key(first)
    if not destination.exists():
        legacy.rename(destination)


def migrate_legacy_windows_stashes(stash_dir: Path, resource_dirs: Iterable[Path]) -> None:
    """Give each Windows install its own copy of a stash keyed only by folder name.

    Older versions named the stash after the version folder, so two installs of
    the same build shared one and only the first was restored. That build's own
    files are right for both, but flags belong to the install they came from.
    """
    if sys.platform != 'win32':
        return

    # The same install can be found under two spellings, which share one new stash
    by_key: dict[str, Path] = {}
    for resource_dir in resource_dirs:
        by_key.setdefault(resource_stash_key(resource_dir), resource_dir)

    by_name: dict[str, list[Path]] = {}
    for resource_dir in by_key.values():
        by_name.setdefault(resource_dir.name, []).append(resource_dir)

    for name, installs in by_name.items():
        legacy = stash_dir / name
        if not legacy.is_dir():
            continue
        try:
            _split_legacy_windows_stash(legacy, installs)
        except OSError as exc:
            log_buffer.log('Modifications', f'Could not migrate the stash {name}: {exc}')


def resource_stash_dir(stash_dir: Path, resource_dir: Path) -> Path:
    stash_root = Path(stash_dir)
    resource_root = Path(resource_dir)
    destination = stash_root / resource_stash_key(resource_root)
    _migrate_legacy_sober_stash(stash_root, resource_root, destination)
    return destination
