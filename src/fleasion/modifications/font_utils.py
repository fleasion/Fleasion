"""Font family JSON rewriting — ported from Fishstrap's Bootstrapper.cs.

Copies a custom font file to ``content/fonts/CustomFont.ttf`` in each Roblox
directory and rewrites every ``content/fonts/families/*.json`` manifest so
that all ``assetId`` fields point to ``rbxasset://fonts/CustomFont.ttf``.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs

from fleasion.utils import log_buffer

from .originals import OriginalFile, recorded_originals
from .platform_targets import client_version_of
from .stash_paths import resource_stash_dir

if TYPE_CHECKING:
    from collections.abc import Callable

# Recognised font magic bytes (first 4 bytes of the file).
FONT_HEADERS: dict[str, bytes] = {
    'ttf': b'\x00\x01\x00\x00',
    'otf': b'\x4f\x54\x54\x4f',  # "OTTO"
    'ttc': b'\x74\x74\x63\x66',  # "ttcf"
}

CUSTOM_FONT_PATH = 'rbxasset://fonts/CustomFont.ttf'
CUSTOM_FONT_REL = Path('content') / 'fonts' / 'CustomFont.ttf'
FAMILIES_REL = Path('content') / 'fonts' / 'families'
GENERATED_FONT_MARKER_REL = Path('content') / 'fonts' / '.fleasion-generated-custom-font'
GENERATED_FAMILIES_MARKER_REL = (
    Path('content') / 'fonts' / '.fleasion-generated-family-manifests.json'
)


def _font_original(roblox_dir: Path, install_stash: Path) -> OriginalFile:
    return OriginalFile(
        roblox_dir / CUSTOM_FONT_REL,
        install_stash / CUSTOM_FONT_REL,
        install_stash / GENERATED_FONT_MARKER_REL,
        client_version_of(roblox_dir),
    )


def validate_font_bytes(data: bytes) -> bool:
    """Return ``True`` if *data* starts with a known font magic header."""
    if len(data) < 4:
        return False
    header = data[:4]
    return any(header == magic for magic in FONT_HEADERS.values())


def _is_object_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _is_manifest_name(name: str) -> bool:
    return Path(name).name == name and name.lower().endswith('.json')


def _adopt_generated_manifests(roblox_dir: Path, install_stash: Path) -> None:
    """Record the manifests that an older version listed as its own in one file."""
    listed = install_stash / GENERATED_FAMILIES_MARKER_REL
    try:
        names: object = json.loads(listed.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return
    except ValueError:
        names = []

    for name in names if _is_object_list(names) else ():
        if isinstance(name, str) and _is_manifest_name(name):
            rel = FAMILIES_REL / name
            original = OriginalFile.with_backup(roblox_dir / rel, install_stash / rel)
            if not original.recorded:
                original.mark_created()
    listed.unlink()


def apply_custom_font(
    font_data: bytes,
    roblox_dirs: list[Path],
    stash_dir: Path,
    family_manifest_loader: Callable[[Path], dict[str, bytes]] | None = None,
) -> None:
    """Copy the custom font and rewrite family manifests in every Roblox dir.

    ``family_manifest_loader`` supplies packaged manifests for clients such as
    Sober, where the originals live inside an APK instead of the writable
    resource root. Missing manifests are materialized into the overlay and
    tracked so reset can remove only files Fleasion created.
    """
    for roblox_dir in roblox_dirs:
        # Copy font file
        install_stash = resource_stash_dir(stash_dir, roblox_dir)
        _adopt_generated_manifests(roblox_dir, install_stash)
        _font_original(roblox_dir, install_stash).write(font_data)

        # Rewrite family manifests
        families_dir = roblox_dir / FAMILIES_REL
        client_version = client_version_of(roblox_dir)
        packaged_manifests = (
            family_manifest_loader(roblox_dir) if family_manifest_loader is not None else {}
        )
        existing_names: set[str] = set()
        with contextlib.suppress(OSError):
            existing_names = {path.name for path in families_dir.glob('*.json')}

        for name in sorted(existing_names | packaged_manifests.keys()):
            if not _is_manifest_name(name):
                continue

            json_path = families_dir / name
            needs_write = not json_path.is_file()
            source = packaged_manifests.get(name) if needs_write else None
            if needs_write and source is None:
                continue
            try:
                family = json.loads(json_path.read_bytes() if source is None else source)
            except OSError, ValueError:
                continue

            changed = False
            for face in family.get('faces', []):
                if face.get('assetId') != CUSTOM_FONT_PATH:
                    face['assetId'] = CUSTOM_FONT_PATH
                    changed = True

            if changed or needs_write:
                backup = install_stash / FAMILIES_REL / name
                original = OriginalFile.with_backup(json_path, backup, client_version)
                original.write(json.dumps(family, indent=2).encode('utf-8'))

        log_buffer.log('Modifications', f'Applied custom font in {roblox_dir.name}')


def restore_font_families(
    roblox_dirs: list[Path],
    stash_dir: Path,
) -> None:
    """Undo the custom font and restore original family JSONs from stash."""
    for roblox_dir in roblox_dirs:
        install_stash = resource_stash_dir(stash_dir, roblox_dir)
        _adopt_generated_manifests(roblox_dir, install_stash)
        families_dir = roblox_dir / FAMILIES_REL
        manifests = recorded_originals(
            install_stash / FAMILIES_REL, families_dir, client_version_of(roblox_dir)
        )

        # A file Fleasion never replaced has no record, and stays
        restored = False
        failures: list[OSError] = []
        for original in (_font_original(roblox_dir, install_stash), *manifests):
            try:
                restored = original.restore() or restored
            except OSError as exc:
                failures.append(exc)

        # One protected file must not leave the others modified
        if failures:
            raise failures[0]
        if not restored:
            continue

        for directory in (families_dir, roblox_dir / 'content' / 'fonts'):
            with contextlib.suppress(OSError):
                directory.rmdir()

        log_buffer.log('Modifications', f'Restored font families in {roblox_dir.name}')
