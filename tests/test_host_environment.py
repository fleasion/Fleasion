from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

import pytest

from fleasion.host_environment import restore_host_environment

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set the environment up the way PyInstaller does for a Linux executable."""
    bundle = tmp_path / '_MEI12345'
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(sys, '_MEIPASS', str(bundle), raising=False)
    monkeypatch.setenv('LD_LIBRARY_PATH', str(bundle))
    monkeypatch.delenv('LD_LIBRARY_PATH_ORIG', raising=False)
    monkeypatch.setenv('QT_PLUGIN_PATH', str(bundle / 'PySide6/Qt/plugins'))
    monkeypatch.setenv('QML2_IMPORT_PATH', str(bundle / 'PySide6/Qt/qml'))
    return bundle


@pytest.mark.usefixtures('bundle')
def test_removes_every_bundle_path() -> None:
    restore_host_environment()

    assert 'LD_LIBRARY_PATH' not in os.environ
    assert 'QT_PLUGIN_PATH' not in os.environ
    assert 'QML2_IMPORT_PATH' not in os.environ


@pytest.mark.usefixtures('bundle')
def test_restores_the_users_library_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('LD_LIBRARY_PATH_ORIG', '/opt/libs:/opt/more')

    restore_host_environment()

    assert os.environ['LD_LIBRARY_PATH'] == '/opt/libs:/opt/more'
    assert 'LD_LIBRARY_PATH_ORIG' not in os.environ


def test_keeps_paths_outside_the_bundle(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('LD_LIBRARY_PATH', f'{bundle}:/opt/libs')

    restore_host_environment()

    assert os.environ['LD_LIBRARY_PATH'] == '/opt/libs'


def test_leaves_the_environment_alone_from_source(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(sys, '_MEIPASS')

    restore_host_environment()

    assert os.environ['LD_LIBRARY_PATH'] == str(bundle)
