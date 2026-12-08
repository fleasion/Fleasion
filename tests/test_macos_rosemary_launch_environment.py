"""Do not leak a frozen macOS application's launch context into Rosemary."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from fleasion.utils import macos_rosemary_launcher as launcher


@pytest.mark.parametrize(
    'contaminant',
    ['__CFBundleIdentifier', 'QT_PLUGIN_PATH', 'QML2_IMPORT_PATH',
     'QT_QPA_PLATFORM_PLUGIN_PATH', 'QT_QPA_FONTDIR',
     '_PYI_ARCHIVE_FILE', '_PYI_PARENT_PROCESS_LEVEL',
     'DYLD_LIBRARY_PATH', 'DYLD_INSERT_LIBRARIES'],
)
def test_rosemary_guest_strips_frozen_launch_metadata(
    monkeypatch: pytest.MonkeyPatch, contaminant: str, tmp_path: Path
) -> None:
    monkeypatch.setenv(contaminant, 'Fleasion.app/Contents/Frameworks')
    monkeypatch.setenv('KEEP_OTHER_APP_VARIABLES', 'kept')
    monkeypatch.setattr(launcher, 'managed_prefix_directory', lambda: tmp_path / 'prefix')
    env = launcher._rosemary_environment(None, runtime_executable=tmp_path / 'bin/rosemary')
    assert contaminant not in env
    assert env['ROSEMARY_PREFIX'] == str(tmp_path / 'prefix')
    assert env['ROSEMARY_PREFIX_HOME'] == 'host'
    assert env['SDL_MOUSE_FOCUS_CLICKTHROUGH'] == '1'
    assert env['KEEP_OTHER_APP_VARIABLES'] == 'kept'
    assert os.environ[contaminant] == 'Fleasion.app/Contents/Frameworks'


def test_prefix_create_and_verify_use_clean_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv('__CFBundleIdentifier', 'com.fleasion.app')
    monkeypatch.setenv('_PYI_ARCHIVE_FILE', '/tmp/AppTranslocation/Fleasion.app')
    monkeypatch.setattr(launcher, 'managed_prefix_directory', lambda: tmp_path / 'prefix')
    captured: list[dict[str, str]] = []

    def capture(_command: object, **kwargs: object) -> SimpleNamespace:
        captured.append(cast('dict[str, str]', kwargs['env']))
        return SimpleNamespace(returncode=0, stderr=b'')

    monkeypatch.setattr(launcher.subprocess, 'run', capture)
    launcher.ensure_managed_prefix(tmp_path / 'bin/rosemary')
    assert len(captured) == 2
    assert all('__CFBundleIdentifier' not in env for env in captured)
    assert all('_PYI_ARCHIVE_FILE' not in env for env in captured)
    assert all(env['ROSEMARY_OBJC'] == 'builtin' for env in captured)
    assert os.environ['__CFBundleIdentifier'] == 'com.fleasion.app'


def test_frozen_rosemary_launch_uses_only_embedded_sdl3(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resources = tmp_path / 'Fleasion.app/Contents/Frameworks'
    library = resources / 'rosemary-libs/libSDL3.dylib'
    library.parent.mkdir(parents=True)
    library.write_bytes(b'test-sdl3')
    monkeypatch.setattr(launcher.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(launcher.sys, '_MEIPASS', str(resources), raising=False)
    monkeypatch.setenv('DYLD_LIBRARY_PATH', '/opt/homebrew/lib')
    monkeypatch.setenv('DYLD_INSERT_LIBRARIES', '/tmp/something.dylib')
    env = launcher._rosemary_environment(None, runtime_executable=tmp_path / 'rosemary')
    assert env['DYLD_LIBRARY_PATH'] == str(library.parent)
    assert 'DYLD_INSERT_LIBRARIES' not in env
    assert os.environ['DYLD_LIBRARY_PATH'] == '/opt/homebrew/lib'


def test_frozen_rosemary_requires_bundled_sdl3_not_homebrew(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(launcher.sys, '_MEIPASS', str(tmp_path), raising=False)
    monkeypatch.setenv('DYLD_LIBRARY_PATH', '/opt/homebrew/lib')
    with pytest.raises(launcher.ManagedLaunchError, match='missing its bundled SDL3'):
        launcher._rosemary_environment(None, runtime_executable=tmp_path / 'rosemary')


@pytest.mark.parametrize('cap', [61, 120, 144, 240])
def test_managed_framerate_sets_both_rosemary_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cap: int
) -> None:
    monkeypatch.setenv('ROSEMARY_SCREEN_REFRESH_RATE', '75')
    monkeypatch.setenv('ROSEMARY_METAL_PRESENTATION_MODE', 'fifo')
    env = launcher._rosemary_environment(None, runtime_executable=tmp_path / 'rosemary', framerate_cap=cap)
    assert env['ROSEMARY_SCREEN_REFRESH_RATE'] == str(cap)
    assert env['ROSEMARY_METAL_PRESENTATION_MODE'] == 'immediate'
    assert os.environ['ROSEMARY_SCREEN_REFRESH_RATE'] == '75'
    assert os.environ['ROSEMARY_METAL_PRESENTATION_MODE'] == 'fifo'


@pytest.mark.parametrize('cap', [-1, 0, 30, 59, 60])
def test_framerate_at_or_below_60_leaves_rosemary_presentation_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cap: int
) -> None:
    monkeypatch.delenv('ROSEMARY_SCREEN_REFRESH_RATE', raising=False)
    monkeypatch.delenv('ROSEMARY_METAL_PRESENTATION_MODE', raising=False)
    env = launcher._rosemary_environment(None, runtime_executable=tmp_path / 'rosemary', framerate_cap=cap)
    assert 'ROSEMARY_SCREEN_REFRESH_RATE' not in env
    assert 'ROSEMARY_METAL_PRESENTATION_MODE' not in env


@pytest.mark.parametrize('cap', [0, 30, 60])
def test_low_framerate_preserves_explicit_parent_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cap: int
) -> None:
    monkeypatch.setenv('ROSEMARY_SCREEN_REFRESH_RATE', '120')
    monkeypatch.setenv('ROSEMARY_METAL_PRESENTATION_MODE', 'fifo')
    env = launcher._rosemary_environment(None, runtime_executable=tmp_path / 'rosemary', framerate_cap=cap)
    assert env['ROSEMARY_SCREEN_REFRESH_RATE'] == '120'
    assert env['ROSEMARY_METAL_PRESENTATION_MODE'] == 'fifo'
