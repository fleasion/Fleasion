"""Answers for removed batch entries, and coalesced removal logging.

Removed batch entries are answered with a permanent per-request error. A
silently missing entry reads as "No response from AD", a transient failure
the client retries for as long as the asset stays referenced. The shapes
below copy Roblox's own answers for an asset that does not exist.
"""

from __future__ import annotations

import time
from threading import Lock
from typing import TYPE_CHECKING, Final

from fleasion.utils import format_count, log_buffer

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonObject

    from .routes import RemovedRequest

REMOVED_ASSET_ERROR: Final[JsonObject] = {'code': 404, 'message': 'Request asset was not found'}
_REMOVED_V1_ERROR: Final[JsonObject] = {**REMOVED_ASSET_ERROR, 'customErrorCode': 14}
_REMOVED_V3_ERROR: Final[JsonObject] = {
    'code': 'ASSET_VERSION_NOT_FOUND',
    'message': 'Request asset was not found',
    'details': {'reason': 'ASSET_NOT_FOUND', 'additionalProperties': {}},
}

_LOG_SAMPLE: Final = 8
_REPEAT_LOG_SECONDS: Final = 60.0
_REPORTED_LIMIT: Final = 4096


def removed_response_items(removed: list[RemovedRequest], *, v3: bool) -> list[JsonObject]:
    """Build permanent error entries for requests a batch's removals dropped.

    The entries share the module's error objects and are meant only to be
    serialized into the response, not modified.
    """
    if v3:
        return [
            {
                'requestId': request_id,
                'assetId': asset_id,
                'assetTypeId': 0,
                'errors': [_REMOVED_V3_ERROR],
            }
            for request_id, asset_id in removed
        ]
    return [
        {
            'errors': [_REMOVED_V1_ERROR],
            'requestId': request_id,
            'isArchived': False,
            'assetTypeId': 0,
            'isRecordable': False,
        }
        for request_id, _ in removed
    ]


class RemovalLog:
    """Name each removed asset once, then summarize repeats instead of every batch."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._reported: set[int | str] = set()
        self._repeats = 0
        self._repeats_logged_at = 0.0

    def reset(self) -> None:
        with self._lock:
            self._reported.clear()
            self._repeats = 0
            self._repeats_logged_at = 0.0

    def log(self, asset_ids: list[int | str], *, unbatched: bool = False) -> None:
        if not asset_ids:
            return
        new_ids, repeats = self._record(asset_ids)
        suffix = ' (unbatched)' if unbatched else ''
        if new_ids:
            sample = ', '.join(str(i) for i in new_ids[:_LOG_SAMPLE])
            more = len(new_ids) - _LOG_SAMPLE
            extra = f' (+{more} more)' if more > 0 else ''
            log_buffer.log(
                'Remover',
                f'Removed {format_count(len(new_ids), "asset")}{suffix}: {sample}{extra}',
            )
        if repeats:
            log_buffer.log(
                'Remover',
                f'Removed {format_count(repeats, "repeat request")} for already listed assets '
                'since the last summary',
            )

    def _record(self, asset_ids: list[int | str]) -> tuple[list[int | str], int]:
        """Return the IDs not named before and any repeats now due for a summary."""
        now = time.monotonic()
        with self._lock:
            new_ids = list(dict.fromkeys(i for i in asset_ids if i not in self._reported))
            if len(self._reported) + len(new_ids) > _REPORTED_LIMIT:
                self._reported.clear()
            self._reported.update(new_ids)
            self._repeats += len(asset_ids) - len(new_ids)
            if not self._repeats or now - self._repeats_logged_at < _REPEAT_LOG_SECONDS:
                return new_ids, 0
            repeats = self._repeats
            self._repeats = 0
            self._repeats_logged_at = now
        return new_ids, repeats
