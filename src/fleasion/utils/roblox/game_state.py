"""Whether the player has left a game, read from the newest Roblox Player log."""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

_JOINED = b'[FLog::Output] ! Joining game'
_LEFT = (
    b'[FLog::Network] Time to disconnect replication data:',
    b'[FLog::SingleSurfaceApp] leaveUGCGameInternal',
)
_TAIL = 2_000_000
# How far a log line may predate the intercepted join and still belong to it
_SLACK = 30.0


def _log_dir() -> Path | None:
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA', '')) / 'Roblox' / 'logs'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Logs' / 'Roblox'
    return None


def _stamp(line: bytes) -> float:
    """Return when a line was logged, or 0 when it does not say."""
    try:
        return datetime.fromisoformat(line.split(b',', 1)[0].decode()).timestamp()
    except ValueError:
        return 0.0


class GameState:
    """Reports a game as left only when the log clearly shows it.

    The log must first show the current game being joined, so that an old log,
    a log elsewhere or new wording never stops the count.
    """

    def __init__(self, log_dir: Path | None = None) -> None:
        self._dir = log_dir or _log_dir()
        self._path: Path | None = None
        self._offset = 0
        self._join_time = 0.0
        self._places: list[bytes] = []
        self._joined = False
        self._left = False

    def reset(self, join_time: float, places: list[str]) -> None:
        """Start over for a join made at the given time to a game with these places."""
        self._join_time = join_time
        self._places = [f' place {place} '.encode() for place in places]
        self._joined = self._left = False

    def _read_new(self) -> bytes:
        """Return what the followed log has gained since the last look."""
        if self._joined and self._path is not None:
            # A newer log says nothing of the game this one showed being joined
            return self._read_from(self._path)
        logs = self._dir.glob('*_Player_*.log') if self._dir else ()
        path = max(logs, key=lambda p: p.stat().st_mtime, default=None)
        if path is None:
            self._joined = self._left = False
            return b''
        if path != self._path:
            self._joined = self._left = False
            self._offset = max(path.stat().st_size - _TAIL, 0)
            self._path = path
        return self._read_from(path)

    def _read_from(self, path: Path) -> bytes:
        with path.open('rb') as file:
            file.seek(self._offset)
            return file.read()

    def poll(self) -> bool:
        """Return False only if the current game is known to have been left."""
        try:
            data = self._read_new()
        except OSError:
            return not self._left
        # Leave a half-written line for next time
        data = data[: data.rfind(b'\n') + 1]
        self._offset += len(data)
        for line in data.splitlines():
            if _JOINED in line:
                if _stamp(line) < self._join_time - _SLACK:
                    continue
                if any(place in line for place in self._places):
                    self._joined, self._left = True, False
                elif self._joined:
                    # Another game, whose join was not intercepted
                    self._left = True
            elif self._joined and any(mark in line for mark in _LEFT):
                self._left = True
        return not self._left
