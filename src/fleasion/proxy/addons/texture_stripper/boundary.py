"""One error type for every best-effort integration the stripper calls into.

Converters, lazily imported tools and the cache scraper may fail in ways their
callers cannot list. Calls into them run inside :data:`dynamic_boundary`, which
re-raises any failure as :class:`DynamicBoundaryError`. Callers then catch
:data:`BEST_EFFORT_ERRORS` and fall back to the original asset.
"""

from __future__ import annotations

import struct
import zlib
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from types import TracebackType


class DynamicBoundaryError(RuntimeError):
    """A failure raised inside an optional or dynamically loaded integration."""


class _DynamicBoundary:
    """Re-raise any failure inside the block as :class:`DynamicBoundaryError`.

    That includes a lazy import that fails to resolve on first use.
    """

    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if isinstance(exc, Exception):
            raise DynamicBoundaryError(str(exc)) from exc


dynamic_boundary: Final = _DynamicBoundary()

BEST_EFFORT_ERRORS: Final = (
    DynamicBoundaryError,
    OSError,
    TypeError,
    ValueError,
    EOFError,
    OverflowError,
    struct.error,
    zlib.error,
)
