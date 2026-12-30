"""The Proxy tab's saved traffic: the file behind its "Preserve" option.

Traffic carries the headers that log the user in, so those are left out of the
file. The rows still show every request, but not a usable sign-in.
"""

from __future__ import annotations

import base64
import json
import re
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Final, cast

from pydantic import Base64Bytes, BaseModel, Field, ValidationError

from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import PROXY_TRAFFIC_FILE

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from fleasion.proxy.types import ProxyRequestLogEntry

type RowKey = tuple[float, str]
"""When a request was made and to which host, which tells a saved row from a live one."""

MAX_SAVED_ROWS: Final = 4000
"""Requests kept in the file, as many as the live log holds."""

MAX_SAVED_BYTES: Final = 64 * 1024 * 1024
"""Request and response bytes kept in the file. The oldest rows go first."""

_FILE_START: Final = '{"sign_ins_removed": true, "entries": ['
"""How a file saved without sign-ins begins, which older versions' files don't."""


#
# Leaving sign-ins out
#

_HEAD_END: Final = b'\r\n\r\n'

_SECRET_HEADERS: Final = re.compile(
    rb'^(cookie|set-cookie|authorization|proxy-authorization|x-csrf-token|x-api-key'
    rb'|x-bound-auth-token|rbx-authentication-ticket)[ \t]*:[^\r\n]*(?:\r?\n[ \t][^\r\n]*)*',
    re.IGNORECASE | re.MULTILINE,
)
"""Headers that act as the user, with any continuation lines."""

_LOGIN_COOKIE: Final = re.compile(
    rb'_(?:\||%7C)WARNING:-DO-NOT-SHARE[^\s"\';,<>\\]*', re.IGNORECASE
)
"""Roblox's login cookie value, wherever a message quotes it."""

_SIGN_IN_PATH: Final = re.compile(r'/(?:oauth|auth-token-service|login|signup)\b', re.IGNORECASE)
"""Endpoints that exchange passwords or tokens in their bodies."""


def _is_sign_in(host: str, path: str) -> bool:
    return host.lower().startswith('auth.') or _SIGN_IN_PATH.search(path) is not None


def _without_secrets(raw: bytes, *, keep_body: bool) -> bytes:
    """Return a captured message with nothing in it that could log someone in."""
    head, separator, body = raw.partition(_HEAD_END)
    head = _SECRET_HEADERS.sub(rb'\1: <not saved>', head)
    message = head + separator + (body if keep_body else b'')

    # The same length, so the body still matches its Content-Length
    return _LOGIN_COOKIE.sub(lambda match: b'*' * len(match[0]), message)


#
# Rows
#

type _Count = Annotated[int, Field(ge=0, lt=2**63)]


class _SavedRow(BaseModel):
    """A row as the file holds it. What belongs to a live connection isn't saved."""

    time: float
    host: str
    port: _Count = 443
    method: str = ''
    path: str = ''
    intercepted: bool = False
    status: _Count | None = None
    size: _Count = 0
    ms: _Count | None = None
    was_intercepted: bool = False
    dropped_request: bool | None = None
    dropped_response: bool | None = None
    request_raw: Base64Bytes | None = None
    response_raw: Base64Bytes | None = None


def _entry_to_row(entry: ProxyRequestLogEntry) -> dict[str, object]:
    row = {name: cast('object', entry.get(name)) for name in _SavedRow.model_fields}
    keep_body = not _is_sign_in(entry['host'], entry['path'])
    for name in ('request_raw', 'response_raw'):
        raw = entry.get(name)
        if raw:
            safe = _without_secrets(bytes(raw), keep_body=keep_body)
            row[name] = base64.b64encode(safe).decode('ascii')
        else:
            row[name] = None
    return row


def _row_to_entry(row: _SavedRow, entry_id: int) -> ProxyRequestLogEntry:
    keep_body = not _is_sign_in(row.host, row.path)
    entry: ProxyRequestLogEntry = {
        'id': entry_id,
        'time': row.time,
        'host': row.host,
        'port': row.port,
        'method': row.method,
        'path': row.path,
        'intercepted': row.intercepted,
        'status': row.status,
        'size': row.size,
        'ms': row.ms,
        'request_raw': (
            _without_secrets(row.request_raw, keep_body=keep_body) if row.request_raw else None
        ),
        'response_raw': (
            _without_secrets(row.response_raw, keep_body=keep_body) if row.response_raw else None
        ),
        'pending_stage': None,
        'was_intercepted': row.was_intercepted,
        'dropped_request': bool(row.dropped_request),
        'dropped_response': bool(row.dropped_response),
    }
    return entry


def _newest_that_fit(entries: Sequence[ProxyRequestLogEntry]) -> Sequence[ProxyRequestLogEntry]:
    """Return the last rows that stay inside both limits."""
    size = 0
    first = len(entries)
    oldest_allowed = max(0, len(entries) - MAX_SAVED_ROWS)
    while first > oldest_allowed:
        entry = entries[first - 1]
        size += len(entry['request_raw'] or b'') + len(entry['response_raw'] or b'')
        if size > MAX_SAVED_BYTES:
            break
        first -= 1
    return entries[first:]


#
# The file
#


class TrafficFile:
    """Loads and saves the rows. Both are slow for a full log, so run them off the GUI thread."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._latest_save = 0

    def load(self, live: Collection[RowKey] = ()) -> list[ProxyRequestLogEntry]:
        """Read the saved rows, skipping damaged ones and those in *live*.

        Rows get negative ids in time order, since live rows count up from 0 on
        every launch.

        Raises
        ------
        OSError
            If the file is there but can't be read right now.
        """
        try:
            data = cast('object', json.loads(self._path.read_bytes()))
        except FileNotFoundError:
            return []
        except (RecursionError, ValueError) as exc:
            log_buffer.log('Proxy', f'The saved traffic is damaged: {exc}')
            return []

        saved = cast('dict[str, object]', data).get('entries') if isinstance(data, dict) else None
        if not isinstance(saved, list):
            log_buffer.log('Proxy', 'The saved traffic is damaged: it holds no list of rows')
            return []

        rows: list[_SavedRow] = []
        damaged = 0
        for item in cast('list[object]', saved):
            try:
                row = _SavedRow.model_validate(item)
            except ValidationError:
                damaged += 1
                continue
            if (row.time, row.host) not in live:
                rows.append(row)
        if damaged:
            log_buffer.log('Proxy', f'Skipped {damaged} damaged rows in the saved traffic')

        return [_row_to_entry(row, index - len(rows)) for index, row in enumerate(rows)]

    def next_save(self) -> int:
        """Return the ticket for a new save, which outdates every earlier one."""
        with self._lock:
            self._latest_save += 1
            return self._latest_save

    def save(self, entries: Sequence[ProxyRequestLogEntry], ticket: int) -> None:
        """Replace the file with *entries*, unless *ticket* is outdated by the time it is written."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            # Temporary files are readable only by their owner, and stay so when renamed
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=self._path.parent,
                prefix=f'.{self._path.name}.',
                suffix='.tmp',
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(_FILE_START)
                for index, entry in enumerate(_newest_that_fit(entries)):
                    if index:
                        handle.write(',\n')
                    handle.write(json.dumps(_entry_to_row(entry)))
                handle.write(']}')

            with self._lock:
                if ticket == self._latest_save:
                    temporary.replace(self._path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def remove_old_sign_ins(self, *, keep_rows: bool) -> None:
        """Clean a file from an older version, which still holds logins, or delete it.

        The dashboard does this too, but it may never be opened during a run.
        """
        if not keep_rows:
            self.delete()
            return

        # Taken first, so rows a dashboard saves meanwhile are never replaced
        ticket = self.next_save()
        try:
            with self._path.open('rb') as saved:
                if saved.read(len(_FILE_START)) == _FILE_START.encode():
                    return
            self.save(self.load(), ticket)
        except FileNotFoundError:
            return
        except OSError as exc:
            log_buffer.log('Proxy', f'Could not clean the saved traffic: {exc}')

    def delete(self) -> None:
        """Delete the file and drop any save still being written."""
        with self._lock:
            self._latest_save += 1
            try:
                self._path.unlink(missing_ok=True)
            except OSError as exc:
                log_buffer.log('Proxy', f'Could not delete the saved traffic: {exc}')


TRAFFIC_FILE: Final = TrafficFile(PROXY_TRAFFIC_FILE)
"""The one saved log, shared by every dashboard opened during a run."""
