"""Glass theme settings, legacy blur migration and command palette ranking."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from fleasion.gui import command_palette
from fleasion.gui.glass.state import GlassState
from fleasion.utils.linux import legacy_blur

if TYPE_CHECKING:
    from pathlib import Path


class _FakeConfig:
    def __init__(self, settings: dict[str, object]) -> None:
        self.settings = settings

    @property
    def accent_color(self) -> str:
        return str(self.settings.get('accent_color', 'Ice'))

    @accent_color.setter
    def accent_color(self, value: str) -> None:
        self.settings['accent_color'] = value


def test_state_persists_through_config() -> None:
    config = _FakeConfig({'accent_color': 'Mint'})
    state = GlassState()
    state.configure(config)  # pyright: ignore[reportArgumentType]
    assert state.settings.accent == 'Mint'
    state.set_accent('Ice')
    assert config.settings['accent_color'] == 'Ice'


def test_unknown_accent_falls_back_to_default_colour() -> None:
    state = GlassState()
    state.settings.accent = 'Nope'
    assert state.settings.accent_color.startswith('#')


@pytest.mark.parametrize(
    'current,expected',
    [
        ("['Firefox', 'fleasion']", "['Firefox']"),
        ("['New', 'fleasion', 'Other']", "['New', 'Other']"),
        ("['New']", None),
    ],
)
def test_legacy_blur_restores_only_owned_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, current: str, expected: str | None
) -> None:
    backup = tmp_path / 'backup.json'
    backup.write_text(
        json.dumps({'whitelist': "['Firefox']", 'whitelist_applied': "['Firefox', 'fleasion']"})
    )
    writes: list[str] = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[1] == 'write':
            writes.append(args[3])
        return subprocess.CompletedProcess(args, 0, stdout=current)

    monkeypatch.setattr(legacy_blur.subprocess, 'run', run)
    legacy_blur._restore(backup, 'dconf')  # pyright: ignore[reportPrivateUsage]
    assert writes == ([] if expected is None else [expected])
    assert not backup.exists()


def test_legacy_blur_restores_an_unset_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backup = tmp_path / 'backup.json'
    backup.write_text(json.dumps({'whitelist': '', 'whitelist_applied': "['fleasion']"}))
    commands: list[str] = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(args[1])
        return subprocess.CompletedProcess(args, 0, stdout="['fleasion']")

    monkeypatch.setattr(legacy_blur.subprocess, 'run', run)
    legacy_blur._restore(backup, 'dconf')  # pyright: ignore[reportPrivateUsage]
    assert commands == ['read', 'reset']
    assert not backup.exists()


@pytest.mark.parametrize(
    ('original', 'applied'),
    [
        # The user listed Fleasion themselves
        ("['fleasion']", "['fleasion']"),
        # The backup does not describe a write Glass made
        ("['Firefox']", "['Other', 'fleasion']"),
    ],
)
def test_legacy_blur_leaves_unowned_entry_alone_and_drops_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: str, applied: str
) -> None:
    backup = tmp_path / 'backup.json'
    backup.write_text(json.dumps({'whitelist': original, 'whitelist_applied': applied}))

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail('No dconf command should run without proof that Glass added the entry')

    monkeypatch.setattr(legacy_blur.subprocess, 'run', unexpected)
    legacy_blur._restore(backup, 'dconf')  # pyright: ignore[reportPrivateUsage]

    # Nothing is left to undo, so later launches skip the check
    assert not backup.exists()


def test_legacy_blur_keeps_backup_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = tmp_path / 'backup.json'
    backup.write_text(json.dumps({'whitelist': '', 'whitelist_applied': "['fleasion']"}))

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError

    monkeypatch.setattr(legacy_blur.subprocess, 'run', fail)
    legacy_blur._restore(backup, 'dconf')  # pyright: ignore[reportPrivateUsage]
    assert backup.exists()


def test_palette_ranks_word_starts_first() -> None:
    def noop() -> None:
        return None

    commands = [
        command_palette.Command('Open Configs', 'Action', noop),
        command_palette.Command('Show mod conflicts', 'Action', noop),
        command_palette.Command('Glass', 'Theme', noop),
    ]
    ranked = command_palette.rank(commands, 'confl')
    assert [c.title for c in ranked] == ['Show mod conflicts']
    assert command_palette.rank(commands, '')[0].title == 'Open Configs'
    assert command_palette.fuzzy_score('zzz', 'Theme Glass') is None
