"""Fleasion's flags and a bootstrapper's own share the macOS launch settings file."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from PySide6.QtWidgets import QApplication

from fleasion.modifications import (
    macos_bootstrapper_bridge as bridge_module,
    manager as modifications_manager,
)
from fleasion.modifications.fflag_manager import FastFlagManager
from fleasion.modifications.global_settings_manager import GlobalSettingsManager
from fleasion.modifications.macos_bootstrapper_bridge import MacBootstrapperBridge
from fleasion.modifications.manager import ModificationManager

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_BOOTSTRAPPER_FLAGS = {'DFFlagDisableDPIScale': True}
_OUR_FLAGS = {'FFlagDebugSkyGray': 'True'}


@pytest.fixture
def launch_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The launch settings of one macOS install, which only a bootstrapper writes."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    contents = tmp_path / 'Roblox.app' / 'Contents'
    (contents / 'Resources').mkdir(parents=True)
    path = contents / 'MacOS' / 'ClientSettings' / 'ClientAppSettings.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_BOOTSTRAPPER_FLAGS), encoding='utf-8')
    return path


def _resources(launch_settings: Path) -> Path:
    return launch_settings.parents[2] / 'Resources'


def _read(path: Path) -> object:
    return json.loads(path.read_text(encoding='utf-8'))


def test_reapplying_keeps_the_merged_bootstrapper_flags(
    tmp_path: Path, launch_settings: Path
) -> None:
    flags = FastFlagManager([_resources(launch_settings)], tmp_path / 'stash')

    flags.reassert_macos_bootstrapper_flags({'grey_sky': True})
    flags.write({'grey_sky': True})

    assert _read(launch_settings) == {**_BOOTSTRAPPER_FLAGS, **_OUR_FLAGS}


def test_flags_turned_off_leave_the_launch_settings(tmp_path: Path, launch_settings: Path) -> None:
    flags = FastFlagManager([_resources(launch_settings)], tmp_path / 'stash')

    flags.write({'grey_sky': True})
    flags.write({'pause_voxelizer': True})

    assert _read(launch_settings) == {**_BOOTSTRAPPER_FLAGS, 'DFFlagDebugPauseVoxelizer': 'True'}

    flags.restore()
    assert _read(launch_settings) == _BOOTSTRAPPER_FLAGS


#
# The bridge
#


@pytest.fixture
def bridge(
    tmp_path: Path, launch_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MacBootstrapperBridge]:
    """A running bridge over a real manager with one mod and one flag."""
    app = QApplication.instance() or QApplication([])
    config = tmp_path / 'config'
    config.mkdir()
    source = tmp_path / 'source.png'
    source.write_bytes(b'mod')
    data = {
        'entries': [
            {
                'id': 'cursor',
                'target_path': 'content/cursor.png',
                'source_type': 'local_file',
                'source_value': str(source),
            }
        ],
        'fast_flags_enabled': True,
        'fast_flags': {'grey_sky': True},
    }
    (config / 'modifications.json').write_text(json.dumps(data), encoding='utf-8')
    monkeypatch.setattr(modifications_manager, 'MODIFICATIONS_JSON', config / 'modifications.json')
    monkeypatch.setattr(modifications_manager, 'MOD_ORIGINALS_DIR', config / 'ModOriginals')
    monkeypatch.setattr(modifications_manager, 'MOD_CACHE_DIR', config / 'ModCache')
    monkeypatch.setattr(modifications_manager, 'READ_ONLY_STATE_FILE', config / 'modes.json')
    monkeypatch.setattr(
        modifications_manager, '_find_roblox_dirs', lambda: [_resources(launch_settings)]
    )
    no_dirs: list[Path] = []
    monkeypatch.setattr(
        GlobalSettingsManager, '_find_all_user_roblox_dirs', staticmethod(lambda: no_dirs)
    )
    monkeypatch.setattr(bridge_module, 'is_roblox_running', lambda: False)
    monkeypatch.setattr(bridge_module, 'find_bootstrapper_restore_resource_dirs', lambda: no_dirs)
    monkeypatch.setattr(bridge_module, 'appleblox_data_dir', lambda: tmp_path / 'AppleBlox')

    manager = ModificationManager()
    manager.reapply_all()
    bridge = MacBootstrapperBridge(manager, app)
    yield bridge
    bridge.stop()

    # A pass that is still running would outlive the patches
    lock = cast('threading.Lock', bridge.__dict__['_managed_reapply_lock'])
    assert lock.acquire(timeout=5)
    lock.release()


def test_one_bootstrapper_launch_settles_and_keeps_its_flags(
    bridge: MacBootstrapperBridge, launch_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = cast('ModificationManager', bridge.__dict__['_manager'])
    passes: list[float] = []
    reapply_all = manager.reapply_all

    def slow_reapply() -> None:
        passes.append(time.monotonic())
        reapply_all()
        # Longer than a poll, so the bridge sees its own writes while it works
        time.sleep(0.06)

    monkeypatch.setattr(manager, 'reapply_all', slow_reapply)
    app = cast('QApplication', QApplication.instance())

    def run_for(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.002)

    run_for(0.2)
    passes.clear()
    launch_settings.write_text(json.dumps({**_BOOTSTRAPPER_FLAGS, 'New': '1'}), encoding='utf-8')
    run_for(1.5)

    assert 2 <= len(passes) <= 4
    assert _read(launch_settings) == {**_BOOTSTRAPPER_FLAGS, 'New': '1', **_OUR_FLAGS}


def test_a_rewrite_behind_the_last_pass_is_undone(
    bridge: MacBootstrapperBridge, launch_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = cast('ModificationManager', bridge.__dict__['_manager'])
    cursor = _resources(launch_settings) / 'content' / 'cursor.png'
    reapply_all = manager.reapply_all
    rewrites = [b'bootstrapper']

    def reapply_then_rewrite() -> None:
        reapply_all()
        if rewrites:
            cursor.write_bytes(rewrites.pop())

    monkeypatch.setattr(manager, 'reapply_all', reapply_then_rewrite)
    trigger = cast('Callable[[], threading.Thread]', getattr(bridge, '_trigger_managed_reapply'))
    bridge.__dict__['_managed_reapply_passes'] = 1
    needed: list[int] = []
    for _ in range(3):
        trigger().join(5)
        needed.append(cast('int', bridge.__dict__['_managed_reapply_passes']))

    assert needed == [1, 1, 0]
    assert cursor.read_bytes() == b'mod'
