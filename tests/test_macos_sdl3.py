"""Pinned SDL3 packaging works without depending on end-user Homebrew installs."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleasion.scripts import macos_sdl3

@pytest.fixture
def fake_payload(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    contents = {
        macos_sdl3.SDL3_LIBRARY_NAME: b'universal-test-dylib',
        macos_sdl3.SDL3_METALLIB_NAME: b'metal-shaders',
        macos_sdl3.SDL3_LICENSE_NAME: b'zlib-license',
    }
    for attribute, name in (
        ('SDL3_DYLIB_SHA256', macos_sdl3.SDL3_LIBRARY_NAME),
        ('SDL3_METALLIB_SHA256', macos_sdl3.SDL3_METALLIB_NAME),
        ('SDL3_LICENSE_SHA256', macos_sdl3.SDL3_LICENSE_NAME),
    ):
        monkeypatch.setattr(macos_sdl3, attribute, hashlib.sha256(contents[name]).hexdigest())
    return contents


def test_pinned_payload_verification_rejects_tampering(
    tmp_path: Path, fake_payload: dict[str, bytes]
) -> None:
    for filename, data in fake_payload.items():
        (tmp_path / filename).write_bytes(data)
    assert macos_sdl3.verified_payload(tmp_path)
    (tmp_path / macos_sdl3.SDL3_LIBRARY_NAME).write_bytes(b'other library')
    assert not macos_sdl3.verified_payload(tmp_path)


def test_sdl3_prep_copies_verified_official_files_and_uses_cached_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_payload: dict[str, bytes]
) -> None:
    calls: list[str] = []

    def fake_download(destination: Path) -> None:
        calls.append('download')
        destination.write_bytes(b'disk image')

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        if command[0] == '/usr/bin/hdiutil' and command[1] == 'attach':
            calls.append('mount')
            mount = Path(command[5])
            framework = mount / 'SDL3.xcframework/macos-arm64_x86_64/SDL3.framework/Versions/A'
            framework.mkdir(parents=True)
            (framework / 'Resources').mkdir()
            (framework / 'SDL3').write_bytes(fake_payload[macos_sdl3.SDL3_LIBRARY_NAME])
            (framework / 'Resources/default.metallib').write_bytes(
                fake_payload[macos_sdl3.SDL3_METALLIB_NAME]
            )
            (mount / 'LICENSE.txt').write_bytes(fake_payload[macos_sdl3.SDL3_LICENSE_NAME])
            return SimpleNamespace(returncode=0, stdout='')
        if command[0] == '/usr/bin/hdiutil' and command[1] == 'detach':
            calls.append('unmount')
            return SimpleNamespace(returncode=0, stdout='')
        if command[0] == '/usr/bin/lipo':
            calls.append('both architectures checked')
            return SimpleNamespace(returncode=0, stdout='')
        if command[0] == '/usr/bin/otool':
            calls.append(f'system libraries checked: {command[2]}')
            return SimpleNamespace(
                returncode=0,
                stdout='test-dylib:\n\t@rpath/SDL3.framework/Versions/A/SDL3 (version)\n'
                '\t/usr/lib/libSystem.B.dylib (version)\n',
            )
        raise AssertionError(f'Unexpected external command: {command}')

    monkeypatch.setattr(macos_sdl3, '_download_pinned_dmg', fake_download)
    monkeypatch.setattr(macos_sdl3.subprocess, 'run', fake_run)
    dest = tmp_path / 'bundled'
    lib = macos_sdl3.prepare_vendored_sdl3(dest)
    assert lib.read_bytes() == fake_payload[macos_sdl3.SDL3_LIBRARY_NAME]
    assert macos_sdl3.verified_payload(dest)
    assert calls.index('mount') < calls.index('unmount')
    assert 'both architectures checked' in calls
    assert 'system libraries checked: arm64' in calls
    assert 'system libraries checked: x86_64' in calls
    calls.clear()
    assert macos_sdl3.prepare_vendored_sdl3(dest) == lib
    assert calls == ['both architectures checked', 'system libraries checked: arm64', 'system libraries checked: x86_64']


def test_sdl3_missing_or_non_system_dependency_fails_packaging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(_command: list[str], **_kw: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=0,
            stdout='SDL3:\n\t@rpath/SDL3.framework/Versions/A/SDL3 (version)\n'
            '\t/opt/homebrew/opt/sdl3/lib/libSDL3.dylib (version)\n',
        )

    monkeypatch.setattr(macos_sdl3.subprocess, 'run', fake_run)
    with pytest.raises(macos_sdl3.SDL3PackagingError, match='non-system'):
        macos_sdl3._verify_system_only_dependencies(tmp_path / 'library')  # pyright: ignore[reportPrivateUsage]
    assert not macos_sdl3.verified_payload(tmp_path)


def test_sdl3_packaging_is_part_of_both_macos_slices() -> None:
    root = Path(__file__).resolve().parents[1]
    build = (root / 'src/fleasion/scripts/macos_build.py').read_text()
    spec = (root / 'Fleasion.spec').read_text()
    assert 'prepare_vendored_sdl3()' in build
    assert "'rosemary-libs/libSDL3.dylib'" in build
    assert "'rosemary-libs/default.metallib'" in build
    assert "'rosemary-libs/LICENSE-SDL3.txt'" in build
    assert "binaries.append((str(SDL3_STAGING_DIR / SDL3_LIBRARY_NAME), 'rosemary-libs'))" in spec
    assert "if not verified_payload():" in spec
