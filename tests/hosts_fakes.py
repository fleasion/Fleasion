"""Stand-ins for a computer that has trouble writing its hosts file."""

from __future__ import annotations

import errno
import io
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, override

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest


class _FullDiskFile(io.FileIO):
    """A file on a disk with room for only so many bytes of it."""

    capacity = 0

    @override
    def write(self, data: Any, /) -> int:
        room = self.capacity - self.tell()
        if room <= 0:
            raise OSError(errno.ENOSPC, 'No space left on device')
        return super().write(memoryview(data)[:room])


def fill_disk_at(monkeypatch: pytest.MonkeyPatch, capacity: int) -> None:
    """Let no file opened for writing grow past ``capacity`` bytes."""
    real_open = cast('Callable[..., object]', io.open)

    def open_on_full_disk(
        path: Path, mode: str = 'r', buffering: int = -1, *args: Any, **kwargs: Any
    ) -> object:
        if 'w' not in mode:
            return real_open(path, mode, buffering, *args, **kwargs)

        raw = _FullDiskFile(path, 'w')
        raw.capacity = capacity
        file = io.BufferedWriter(raw)
        if 'b' in mode:
            return file
        return io.TextIOWrapper(file, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', open_on_full_disk)
