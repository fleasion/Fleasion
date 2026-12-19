"""The settings file: loading the sections, and saving them shortly after they change."""

from __future__ import annotations

import json
import threading
from contextlib import suppress
from copy import deepcopy
from functools import partial
from typing import TYPE_CHECKING, Final, override

from fleasion.utils.formats.json_types import as_json_object

from .json_files import load_json_file, write_json
from .migrations import SETTINGS_VERSION, VERSION_KEY, migrate
from .profiles import file_signature
from .settings import AppState, Layout, Settings, stored_keys
from .values import int_value

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonObject

    from .types import FileSignature

SAVE_DELAY_SECONDS: Final = 0.5
"""How long saving waits after the last change, so a burst of edits writes once."""


class SettingsLoadError(ValueError):
    """An existing settings file could not be loaded without losing user data."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        super().__init__(f'{reason}: {path}')


def read_settings(path: Path) -> JsonObject:
    """The raw settings stored at ``path``, or an empty object for a new install.

    Raises
    ------
    SettingsLoadError
        The file exists but isn't a readable JSON object, so loading it would
        lose the user's settings.
    """
    if not path.exists():
        return {}
    try:
        loaded = as_json_object(load_json_file(path))
    except (json.JSONDecodeError, OSError, TypeError, UnicodeDecodeError) as exc:
        raise SettingsLoadError(path, 'Could not read existing Fleasion settings') from exc
    if loaded is None:
        raise SettingsLoadError(path, 'Existing Fleasion settings are not a JSON object')
    return loaded


def load_settings(path: Path) -> Settings:
    """The preferences stored at ``path``, read without ever writing the file.

    Short-lived helpers, such as elevated repairs, use this so they never
    rewrite the user's settings.
    """
    raw = read_settings(path)
    migrate(raw)
    return Settings.model_validate(raw)


class _SaveTimer(threading.Thread):
    """Runs one save after a delay, unless it's cancelled first.

    A ``Thread`` subclass rather than ``threading.Timer``, which looks its base
    class up by name each time and breaks when that name is replaced.
    """

    def __init__(self, delay: float, save: Callable[[], None]) -> None:
        super().__init__(name='SettingsSave', daemon=True)
        self._delay = delay
        self._save = save
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    @override
    def run(self) -> None:
        if not self._cancelled.wait(self._delay):
            self._save()


class SettingsFile:
    """Owns the settings file: validates what it holds, and writes every change back.

    Saving waits ``SAVE_DELAY_SECONDS`` after the last change. Code that must
    reach the disk before the process restarts or exits calls ``flush``.

    Attributes
    ----------
    settings : Settings
        The user's preferences.
    layout : Layout
        How windows and tables were last arranged.
    state : AppState
        What Fleasion has already done or shown on this machine.
    """

    def __init__(self, path: Path, stored: JsonObject | None = None) -> None:
        self.path = path
        raw = read_settings(path) if stored is None else deepcopy(stored)

        # Upgrade older files before validating, so existing choices survive.
        # A file from a newer build keeps its version, so that build won't
        # rerun its migrations after going back to this one
        migrated = bool(raw) and migrate(raw)
        self.version = max(SETTINGS_VERSION, int_value(raw.get(VERSION_KEY)))
        self.settings = Settings.model_validate(raw)
        self.layout = Layout.model_validate(raw)
        self.state = AppState.model_validate(raw)

        # Keys this build doesn't know, such as those of newer builds, are kept
        known = stored_keys()
        self._unknown: JsonObject = {
            key: value for key, value in raw.items() if key not in known and key != VERSION_KEY
        }

        # The pending save, and a count that tells a stale timer it was replaced
        self._lock = threading.RLock()
        self._timer: _SaveTimer | None = None
        self._revision = 0
        self._last_written = file_signature(path)

        for section in (self.settings, self.layout, self.state):
            section.events.all.connect(self._schedule_save)

        # Keep upgraded settings, so migrations never run twice. If this write
        # fails, the next saved change writes them instead
        if migrated:
            with suppress(OSError):
                self.flush()

    @property
    def has_pending_save(self) -> bool:
        """Whether a change is waiting to be written."""
        with self._lock:
            return self._timer is not None

    @property
    def last_written_signature(self) -> FileSignature:
        """The file's stat signature after this process last wrote it."""
        with self._lock:
            return self._last_written

    def stored(self) -> JsonObject:
        """Everything the file holds, as it would be written now."""
        return {
            VERSION_KEY: self.version,
            **self._unknown,
            **self.settings.model_dump(mode='json'),
            **self.layout.model_dump(mode='json'),
            **self.state.model_dump(mode='json'),
        }

    def flush(self) -> None:
        """Write the settings now, cancelling any pending save."""
        with self._lock:
            self._cancel_pending_save()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, self.stored())
            self._last_written = file_signature(self.path)

    def _schedule_save(self) -> None:
        with self._lock:
            self._cancel_pending_save()
            timer = _SaveTimer(SAVE_DELAY_SECONDS, partial(self._save_if_current, self._revision))
            self._timer = timer
            timer.start()

    def _save_if_current(self, revision: int) -> None:
        with self._lock:
            # A later change restarted the delay, or flush already wrote it
            if revision == self._revision and self._timer is not None:
                self.flush()

    def _cancel_pending_save(self) -> None:
        self._revision += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
