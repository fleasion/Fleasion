"""The user's own version of one file Fleasion replaces, and putting it back.

A managed file is in one of three states:

- Untouched: there is no backup and no marker, so whatever is there is the
  user's and restoring leaves it alone.
- Replaced: the backup holds the user's file, and restoring copies it back.
- Created: the marker says there was no file, and restoring deletes Fleasion's.

The record is only dropped once the file is back, so an interrupted restore can
be repeated and a repeated one changes nothing.

A client that updates itself in place puts its new file where Fleasion's was, and
the backup is then of a version that is gone. A note next to the backup says what
Fleasion wrote and for which version of the client. Only a file that is something
else, in a client that is another version, came with an update. Other programs
also write to these files, so different contents alone prove nothing.
"""

from __future__ import annotations

import errno
import filecmp
import hashlib
import json
import shutil
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self

from fleasion.config.json_files import clear_read_only

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

CREATED_MARKER_SUFFIX: Final = '.fleasion_new'
"""Added to a backup's name for the marker of a file that did not exist before."""

_WRITTEN_NOTE_SUFFIX: Final = '.fleasion-written'
"""Added to a backup's name for the note of what Fleasion wrote over the file."""

_PARTIAL_SUFFIX: Final = '.partial'
"""Added to a backup's name while it is being copied."""


def is_write_refusal(error: OSError) -> bool:
    """Whether an error means that nothing may be written there, so nothing was."""
    return isinstance(error, PermissionError) or error.errno == errno.EROFS


def recorded_originals(
    stash: Path, live: Path, client_version: str | None = None
) -> Iterator[OriginalFile]:
    """Every file under the folder ``live`` that has a record under ``stash``."""
    backups = {
        path.with_name(path.name.removesuffix(CREATED_MARKER_SUFFIX))
        for path in stash.rglob('*')
        if path.is_file() and not path.name.endswith((_WRITTEN_NOTE_SUFFIX, _PARTIAL_SUFFIX))
    }
    for backup in sorted(backups):
        yield OriginalFile.with_backup(live / backup.relative_to(stash), backup, client_version)


@dataclass(frozen=True, slots=True)
class OriginalFile:
    """What Fleasion remembers about one file it may replace."""

    live: Path
    backup: Path
    created_marker: Path

    client_version: str | None = None
    """The version of the client the file belongs to, or None to not look for updates."""

    @classmethod
    def with_backup(cls, live: Path, backup: Path, client_version: str | None = None) -> Self:
        """Use the marker that belongs next to ``backup``."""
        marker = backup.with_name(backup.name + CREATED_MARKER_SUFFIX)
        return cls(live, backup, marker, client_version)

    @property
    def recorded(self) -> bool:
        """Whether the user's version is already known."""
        return self.backup.exists() or self.created_marker.exists()

    @property
    def _written_note(self) -> Path:
        return self.backup.with_name(self.backup.name + _WRITTEN_NOTE_SUFFIX)

    def _note_written(self, data: bytes) -> None:
        """Remember what was written, which is only needed to notice an update."""
        if self.client_version is None:
            return
        note = {'version': self.client_version, 'sha256': hashlib.sha256(data).hexdigest()}
        with suppress(OSError):
            self._written_note.write_text(json.dumps(note), encoding='utf-8')

    def _replaced_by_update(self) -> bool:
        """Whether an update of the client put its own file where Fleasion's was."""
        if self.client_version is None or not self.recorded or not self.live.is_file():
            return False
        try:
            note: object = json.loads(self._written_note.read_text(encoding='utf-8'))
            match note:
                case {'version': str() as version, 'sha256': str() as written}:
                    return (
                        version != self.client_version
                        and written != hashlib.sha256(self.live.read_bytes()).hexdigest()
                    )
                case _:
                    return False
        except OSError, ValueError:
            return False

    def mark_created(self) -> None:
        """Remember that there was no file before Fleasion's."""
        self.created_marker.parent.mkdir(parents=True, exist_ok=True)
        self.created_marker.touch()

    def _back_up(self) -> None:
        # A copy cut short must never pass for the whole original
        partial = self.backup.with_name(f'{self.backup.name}{_PARTIAL_SUFFIX}')
        partial.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.live, partial)
        partial.replace(self.backup)

    def record(self) -> None:
        """Keep the user's version, unless it is already known."""
        if self.recorded:
            return
        if self.live.exists():
            self._back_up()
        else:
            self.mark_created()

    def forget(self) -> None:
        """Drop the record, because the file is the user's again."""
        if self.backup.exists():
            clear_read_only(self.backup)
            self.backup.unlink()
        self.created_marker.unlink(missing_ok=True)

        # Last, because only this note tells that a record left by a crash is outdated
        self._written_note.unlink(missing_ok=True)

    def write(self, data: bytes) -> None:
        """Replace the file with ``data``, keeping the user's version first."""
        updated = self._replaced_by_update()
        known_before = self.recorded and not updated
        if updated:
            self._back_up()
            self.created_marker.unlink(missing_ok=True)
        else:
            self.record()

        try:
            self._write_live(data)
        except OSError as exc:
            # Nothing was written, and a record kept now would go stale
            if not known_before and is_write_refusal(exc):
                self.forget()
            raise
        self._note_written(data)

    def _write_live(self, data: bytes) -> None:
        # Cut short, the new content would look like the file of an update
        self._written_note.unlink(missing_ok=True)

        # Rewriting the same content would look like a change to file watchers
        if self.live.is_file() and self.live.read_bytes() == data:
            return
        self.live.parent.mkdir(parents=True, exist_ok=True)
        if self.live.exists():
            clear_read_only(self.live)
        self.live.write_bytes(data)

    def restore(self) -> bool:
        """Put the user's version back, and report whether there was a record."""
        if not self.recorded:
            return False

        if self._replaced_by_update():
            self.forget()
            return True

        # Cut short, the restored file would look like the file of an update
        self._written_note.unlink(missing_ok=True)
        if self.backup.exists():
            self._copy_backup()
        elif self.live.exists():
            clear_read_only(self.live)
            self.live.unlink()
        self.forget()
        return True

    def _copy_backup(self) -> None:
        self.live.parent.mkdir(parents=True, exist_ok=True)
        if self.live.exists():
            clear_read_only(self.live)
        try:
            shutil.copy2(self.backup, self.live)
        except OSError as exc:
            if not is_write_refusal(exc):
                raise

            # Older versions also kept backups of files they were refused to change
            if not self.live.is_file() or not filecmp.cmp(self.backup, self.live, shallow=False):
                raise
