"""Undo the Blur my Shell whitelist entry added by earlier Glass versions."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from ast import literal_eval
from threading import Thread
from typing import TYPE_CHECKING, Final, cast

from fleasion.utils.paths import CONFIG_DIR

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)
_KEY: Final = '/org/gnome/shell/extensions/blur-my-shell/applications/whitelist'
_APP: Final = 'fleasion'


def _entries(raw: str) -> list[str]:
    values: object = literal_eval(raw.removeprefix('@as').strip() or '[]')
    if isinstance(values, list) and all(
        isinstance(value, str) for value in cast('list[object]', values)
    ):
        return cast('list[str]', values)
    msg = 'Invalid Blur my Shell whitelist'
    raise ValueError(msg)


def _restore_owned_entry(backup: Path, executable: str) -> None:
    def dconf(*args: str) -> str:
        return subprocess.run(
            [executable, *args], capture_output=True, text=True, check=True, timeout=3
        ).stdout.strip()

    saved: dict[str, str] = json.loads(backup.read_text(encoding='utf-8'))
    original = saved['whitelist']
    before = _entries(original)
    # The entry predates Fleasion's change or was never written by it, so there is nothing to undo
    if _APP in before or _entries(saved['whitelist_applied']) != [*before, _APP]:
        backup.unlink(missing_ok=True)
        return

    current = _entries(dconf('read', _KEY))
    if _APP in current:
        current.remove(_APP)
        # Preserve later desktop edits and restore an unset key exactly
        if not original and not current:
            dconf('reset', _KEY)
        else:
            value = original if current == before else repr(current) if current else '@as []'
            dconf('write', _KEY, value)
    backup.unlink(missing_ok=True)


def _restore(backup: Path, executable: str) -> None:
    try:
        _restore_owned_entry(backup, executable)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        SyntaxError,
        subprocess.SubprocessError,
    ):
        log.warning('Could not restore the legacy Glass blur entry from %s', backup, exc_info=True)


def restore_legacy_blur() -> None:
    """Only installations with a saved whitelist need a desktop command."""
    backup = CONFIG_DIR / 'blur-my-shell-backup.json'
    if backup.is_file() and (executable := shutil.which('dconf')):
        Thread(
            target=_restore, args=(backup, executable), name='restore-glass-blur', daemon=True
        ).start()
