"""Prepare a pinned, self-contained SDL3 payload for Fleasion's macOS bundle."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

SDL3_VERSION = '3.4.22'
SDL3_DMG_URL = 'https://github.com/libsdl-org/SDL/releases/download/release-3.4.22/SDL3-3.4.22.dmg'
SDL3_DMG_SHA256 = '9f5e89a9280b25ed82fc74f647d56fc75e5aac10da3e79851db43c9725365231'
SDL3_DYLIB_SHA256 = 'e044f364e4ad7b607fdbf8c020fbdc086ad5208e195f34b9c0c5cf6cc2795385'
SDL3_METALLIB_SHA256 = 'aee8cd45b9a4483b4b18e8211c3db6698ec2e208ecc0e902798f54a35c893630'
SDL3_LICENSE_SHA256 = '1c040b8271b37e5076359f8fd54240e371114112924d2df81ef87c7d6a1dfdfd'
SDL3_STAGING_DIR = Path('.tools/rosemary-runtime')
SDL3_LIBRARY_NAME = 'libSDL3.dylib'
SDL3_METALLIB_NAME = 'default.metallib'
SDL3_LICENSE_NAME = 'LICENSE-SDL3.txt'
_MAX_IMAGE_SIZE = 55 * 1024 * 1024


class SDL3PackagingError(RuntimeError):
    """The macOS app cannot be packaged with a verified SDL3 dependency."""


def _sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verified_payload(directory: Path = SDL3_STAGING_DIR) -> bool:
    """Accept only the pinned universal dylib, metallib and license bytes."""
    required = (
        (SDL3_LIBRARY_NAME, SDL3_DYLIB_SHA256),
        (SDL3_METALLIB_NAME, SDL3_METALLIB_SHA256),
        (SDL3_LICENSE_NAME, SDL3_LICENSE_SHA256),
    )
    return all(
        (directory / filename).is_file()
        and not (directory / filename).is_symlink()
        and _sha256(directory / filename) == digest
        for filename, digest in required
    )


def _download_pinned_dmg(destination: Path) -> None:
    if urlsplit(SDL3_DMG_URL).scheme != 'https':
        msg = 'SDL3 download is not HTTPS'
        raise SDL3PackagingError(msg)
    request = urllib.request.Request(SDL3_DMG_URL, headers={'User-Agent': 'Fleasion-macOS-build'})
    digest = hashlib.sha256()
    count = 0
    with urllib.request.urlopen(request, timeout=60) as response, destination.open('xb') as file:  # ruff: ignore[suspicious-url-open-usage] - Pinned URL and SHA-256
        if urlsplit(str(response.geturl())).scheme != 'https':
            msg = 'SDL3 download redirected outside HTTPS'
            raise SDL3PackagingError(msg)
        while chunk := response.read(1024 * 1024):
            count += len(chunk)
            if count > _MAX_IMAGE_SIZE:
                msg = 'SDL3 download exceeded the size limit'
                raise SDL3PackagingError(msg)
            digest.update(chunk)
            file.write(chunk)
    if digest.hexdigest() != SDL3_DMG_SHA256:
        msg = 'SDL3 download failed its pinned SHA-256 check'
        raise SDL3PackagingError(msg)


def _verify_system_only_dependencies(binary: Path) -> None:
    # Verify both slices independently: otool -L on a universal image prints
    # a separate header for each architecture
    for arch in ('arm64', 'x86_64'):
        result = subprocess.run(
            ['/usr/bin/otool', '-arch', arch, '-L', str(binary)],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        # The self ID is a framework-relative name; all actual dependencies
        # must come with macOS, not Homebrew or another developer-installed lib
        for line in result.stdout.splitlines()[1:]:
            name = line.strip().split(' (', 1)[0]
            if name == '@rpath/SDL3.framework/Versions/A/SDL3':
                continue
            if not name.startswith(('/System/Library/', '/usr/lib/')):
                msg = f'SDL3 {arch} depends on a non-system macOS library: {name}'
                raise SDL3PackagingError(msg)


def _verify_universal(binary: Path) -> None:
    subprocess.run(
        ['/usr/bin/lipo', str(binary), '-verify_arch', 'arm64', 'x86_64'],
        check=True,
        capture_output=True,
        timeout=15,
    )
    _verify_system_only_dependencies(binary)


def prepare_vendored_sdl3(directory: Path = SDL3_STAGING_DIR) -> Path:
    """Cache the official universal SDL3 binary for embedding in Fleasion.app.

    This runs only on the macOS build computer. Fleasion users do not need
    Homebrew, SDL3, or any other non-system runtime package installed.
    """
    if verified_payload(directory):
        _verify_universal(directory / SDL3_LIBRARY_NAME)
        return directory / SDL3_LIBRARY_NAME

    with tempfile.TemporaryDirectory(prefix='fleasion-sdl3-build-') as temp:
        root = Path(temp)
        image = root / 'SDL3.dmg'
        mount = root / 'mount'
        mount.mkdir()
        _download_pinned_dmg(image)
        subprocess.run(
            [
                '/usr/bin/hdiutil',
                'attach',
                '-readonly',
                '-nobrowse',
                '-mountpoint',
                str(mount),
                str(image),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        try:
            framework = mount / 'SDL3.xcframework/macos-arm64_x86_64/SDL3.framework/Versions/A'
            expected_files = (
                (framework / 'SDL3', SDL3_LIBRARY_NAME, SDL3_DYLIB_SHA256),
                (
                    framework / 'Resources/default.metallib',
                    SDL3_METALLIB_NAME,
                    SDL3_METALLIB_SHA256,
                ),
                (mount / 'LICENSE.txt', SDL3_LICENSE_NAME, SDL3_LICENSE_SHA256),
            )
            for source, name, expected_hash in expected_files:
                if source.is_symlink() or not source.is_file() or _sha256(source) != expected_hash:
                    msg = f'Official SDL3 image has unexpected {name} bytes'
                    raise SDL3PackagingError(msg)
                shutil.copy2(source, root / name)
            _verify_universal(root / SDL3_LIBRARY_NAME)
        finally:
            subprocess.run(
                ['/usr/bin/hdiutil', 'detach', '-force', str(mount)],
                check=True,
                capture_output=True,
                timeout=45,
            )
        directory.mkdir(parents=True, exist_ok=True)
        for filename in (SDL3_LIBRARY_NAME, SDL3_METALLIB_NAME, SDL3_LICENSE_NAME):
            destination = directory / filename
            stage = directory / f'.{filename}.{os.getpid()}.tmp'
            try:
                shutil.copyfile(root / filename, stage)
                stage.replace(destination)
            finally:
                stage.unlink(missing_ok=True)
    if not verified_payload(directory):
        msg = 'SDL3 runtime could not be staged and verified'
        raise SDL3PackagingError(msg)
    log.info('Prepared bundled SDL3 %s for both macOS architectures', SDL3_VERSION)
    return directory / SDL3_LIBRARY_NAME
