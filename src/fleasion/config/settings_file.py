"""The settings file: loading the sections, and saving them shortly after they change."""

from __future__ import annotations

import json
import threading
from contextlib import suppress
from copy import deepcopy
from functools import partial
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QCoreApplication, QObject, Signal

from fleasion.utils import log_buffer
from fleasion.utils.formats.json_types import as_json_object

from .json_files import decode_json, file_signature, load_json_file, write_json
from .migrations import SETTINGS_VERSION, VERSION_KEY, migrate
from .settings import AppState, Layout, Settings
from .values import int_value

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonObject

    from .types import FileSignature

SAVE_DELAY_SECONDS: Final = 0.5
"""How long saving waits after the last change, so a burst of edits writes once."""

RETRY_DELAY_SECONDS: Final = 5.0
"""How long a save that failed waits before trying again."""

_KNOWN_KEYS: Final = frozenset(
    name for section in (Settings, Layout, AppState) for name in section.model_fields
)
"""Every key the sections read from the file."""


class SettingsLoadError(ValueError):
    """An existing settings file could not be loaded without losing user data."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        super().__init__(f'{reason}: {path}')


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


class _SaveRequests(QObject):
    merge = Signal(object)
    """Save this file now, merging edits another program made to it."""


_SAVE_REQUESTS: Final = _SaveRequests()
"""Carries merge requests from save threads to the thread that owns the settings.

One object for every file, never deleted: a Qt object freed by the garbage
collector on another thread can deadlock or crash.
"""

# Requests run on its thread, which must outlive any worker thread that
# happens to import this module first
if (_app := QCoreApplication.instance()) is not None:
    _SAVE_REQUESTS.moveToThread(_app.thread())


class SettingsFile:
    """Owns the settings file: validates what it holds, and writes every change back.

    Saving waits ``SAVE_DELAY_SECONDS`` after the last change. Code that must
    reach the disk before the process restarts or exits calls ``flush``.

    If another program edited the file since Fleasion last wrote it, a save
    keeps those edits for every setting Fleasion hasn't changed meanwhile.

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
        raw = self.read(path) if stored is None else deepcopy(stored)

        # Upgrade older files before validating, so existing choices survive.
        # A file from a newer build keeps its version, so that build won't
        # rerun its migrations after going back to this one
        migrated = bool(raw) and migrate(raw)
        self.version = max(SETTINGS_VERSION, int_value(raw.get(VERSION_KEY)))
        self.settings = Settings.model_validate(raw)
        self.layout = Layout.model_validate(raw)
        self.state = AppState.model_validate(raw)

        self._unknown = self._unknown_keys(raw)

        # Whether a change isn't written yet, the settings it touched, the save
        # waiting to write it, and a count that tells a stale timer it was replaced
        self._lock = threading.RLock()
        self._unsaved = False
        self._changed: set[str] = set()
        self._merging = False
        self._timer: _SaveTimer | None = None
        self._revision = 0
        self._last_written = file_signature(path)

        self._subscriptions = [
            section.on_change(None, self._schedule_save) for section in self._sections()
        ]

        # Keep upgraded settings, so migrations never run twice. If this write
        # fails, the next saved change writes them instead
        if migrated:
            self._unsaved = True
            with suppress(OSError):
                self.flush()

    @staticmethod
    def read(path: Path, *, rewrite: bool = True) -> JsonObject:
        """The raw settings stored at ``path``, or an empty object for a new install.

        A file in a legacy text encoding is rewritten as UTF-8, unless ``rewrite``
        is off.

        Raises
        ------
        SettingsLoadError
            The file exists but isn't a readable JSON object, so loading it would
            lose the user's settings.
        """
        if not path.exists():
            return {}
        try:
            loaded = as_json_object(
                load_json_file(path) if rewrite else decode_json(path.read_bytes())[0]
            )
        except (json.JSONDecodeError, OSError, TypeError, UnicodeDecodeError) as exc:
            raise SettingsLoadError(path, 'Could not read existing Fleasion settings') from exc
        if loaded is None:
            raise SettingsLoadError(path, 'Existing Fleasion settings are not a JSON object')
        return loaded

    @staticmethod
    def read_preferences(path: Path) -> Settings:
        """The preferences stored at ``path``, read without ever writing the file.

        Short-lived helpers, such as elevated repairs, use this so they never
        rewrite the user's settings.
        """
        raw = SettingsFile.read(path, rewrite=False)
        migrate(raw)
        return Settings.model_validate(raw)

    @classmethod
    def reset(cls, path: Path) -> None:
        """Replace the settings file with defaults, only after the user chose to."""
        cls(path, stored={}).flush()

    @staticmethod
    def _unknown_keys(raw: JsonObject) -> JsonObject:
        """Keys this build doesn't read, such as those of newer builds, to keep on saving."""
        return {
            key: value
            for key, value in raw.items()
            if key not in _KNOWN_KEYS and key != VERSION_KEY
        }

    @property
    def has_pending_save(self) -> bool:
        """Whether a change isn't written yet, including one whose save failed."""
        with self._lock:
            return self._unsaved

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
        """Write the settings now, cancelling any pending save.

        Call it on the thread that owns the settings, which merging edits made
        elsewhere assigns.

        Raises
        ------
        OSError
            If the file can't be written; the changes stay unsaved.
        """
        with self._lock:
            self._cancel_pending_save()
            self._merge_edits_made_elsewhere()
            self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.path, self.stored())
        self._last_written = file_signature(self.path)
        self._changed.clear()
        self._unsaved = False

    def _sections(self) -> tuple[Settings, Layout, AppState]:
        return self.settings, self.layout, self.state

    def _schedule_save(self, field: str) -> None:
        with self._lock:
            if self._merging:
                return
            self._changed.add(field)
            self._unsaved = True
            self._start_timer(SAVE_DELAY_SECONDS)

    def _edited_elsewhere(self) -> bool:
        """Whether another program wrote the file since Fleasion last did."""
        signature = file_signature(self.path)
        return signature is not None and signature != self._last_written

    def _merge_edits_made_elsewhere(self) -> None:
        """Take another program's edits to every setting not changed here since the last write.

        A deleted or unreadable file has nothing to merge, so it never resets settings.
        """
        if not self._edited_elsewhere():
            return
        try:
            raw = self.read(self.path, rewrite=False)
        except SettingsLoadError:
            return
        if not raw:
            return
        migrate(raw)
        theirs = (
            Settings.model_validate(raw),
            Layout.model_validate(raw),
            AppState.model_validate(raw),
        )

        # The sections are generic here, so their fields are read and set by name
        self._merging = True
        try:
            for ours, their in zip(self._sections(), theirs, strict=True):
                for name in type(ours).model_fields:
                    value = getattr(their, name)
                    if name not in self._changed and value != getattr(ours, name):
                        setattr(ours, name, value)
        finally:
            self._merging = False

        self._unknown = self._unknown_keys(raw)
        self.version = max(self.version, int_value(raw.get(VERSION_KEY)))
        log_buffer.log('Settings', 'Kept settings another program changed in the settings file')

    def save(self) -> None:
        """Write the settings now, or try again shortly if the file can't be written.

        Call it on the thread that owns the settings, which merging edits made
        elsewhere assigns.
        """
        try:
            self.flush()
        except OSError as exc:
            log_buffer.log('Settings', f'Could not save settings, retrying: {exc}')
            with self._lock:
                self._start_timer(RETRY_DELAY_SECONDS)

    def _start_timer(self, delay: float) -> None:
        self._cancel_pending_save()
        timer = _SaveTimer(delay, partial(self._save_if_current, self._revision))
        self._timer = timer
        timer.start()

    def _save_if_current(self, revision: int) -> None:
        with self._lock:
            # A later change restarted the delay, or flush already wrote it
            if revision != self._revision or self._timer is None:
                return
            # Merging assigns settings, so the owning thread saves instead. The
            # write follows this one check, so this thread never merges
            if self._edited_elsewhere():
                self._timer = None
                _SAVE_REQUESTS.merge.emit(self)
                return
            try:
                self._cancel_pending_save()
                self._write()
            except OSError as exc:
                # Another program may hold the file for a moment, so try again later
                log_buffer.log('Settings', f'Could not save settings, retrying: {exc}')
                self._start_timer(RETRY_DELAY_SECONDS)

    def _cancel_pending_save(self) -> None:
        self._revision += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


# Merging assigns settings, which happens only on the thread that owns them
_SAVE_REQUESTS.merge.connect(SettingsFile.save)
