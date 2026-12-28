"""Routes from batch requests to the CDN downloads that serve their replacements.

A batch request is rewritten before Roblox answers it, so a replacement is
first queued under its ``batchId_requestId``. When the batch response arrives
the queued route is tied to the CDN URL Roblox was given, either the original
content-hash URL or a synthetic one. The CDN request for that URL then takes
the route and serves the replacement.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Lock
from typing import TYPE_CHECKING, Final, Literal, NamedTuple
from weakref import WeakSet

from libfleasion.animation import Rig

from fleasion.config.replacement_filters import ALWAYS
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from fleasion.config.replacement_filters import FilteredRoute, ReplacementFilter
    from fleasion.utils.formats.json_types import JsonValue


class RouteAction(StrEnum):
    """How a replaced asset is served once Roblox requests it."""

    LOCAL = 'local'
    """Serve a local file in place of the download."""

    CDN = 'cdn'
    """Redirect the download to another URL."""

    SOLID = 'solid'
    """Inject an OBJ mesh into the original SolidModel."""

    SOLID_V3 = 'solid_v3'
    """Inject an OBJ mesh, forcing a version 3 SolidModel."""

    SOLID_OBJ = 'solid_obj'
    """A queued ``SOLID_V3`` injection, before the batch response ties it to a URL."""

    ANIM_RIG = 'anim_rig'
    """Read the original animation, then serve the replacement converted to its rig."""

    FILTERED = 'filtered'
    """Read the original, then serve the replacement whose filters it passes."""

    REMOVE = 'remove'
    """Answer a direct asset request as removed."""


type PendingValue = tuple[RouteAction, str]
type RequiredRig = frozenset[Rig]
type FilteredRoutes = tuple[FilteredRoute, ...]

ANY_RIG: Final[RequiredRig] = frozenset(Rig)
"""Rigs for an animation replacement that applies whatever rig the original targets."""


class AnimCandidate(NamedTuple):
    """What one rule does with an original animation it covers."""

    path: str | None
    """The local file to serve, or ``None`` to remove the animation."""

    rigs: RequiredRig = ANY_RIG
    filters: ReplacementFilter = ALWAYS


type AnimRoute = tuple[AnimCandidate, ...]

type FileAction = Literal[
    RouteAction.LOCAL, RouteAction.CDN, RouteAction.SOLID, RouteAction.SOLID_V3
]

# What a CDN request is answered with: the action names the value's shape
type CdnMatch = (
    tuple[FileAction, str]
    | tuple[Literal[RouteAction.ANIM_RIG], AnimRoute]
    | tuple[Literal[RouteAction.FILTERED], FilteredRoutes]
)


def as_cdn_match(value: PendingValue) -> CdnMatch | None:
    """Read a stored route as a CDN match, if its kind serves a file or URL directly."""
    match value:
        case (
            RouteAction.LOCAL | RouteAction.CDN | RouteAction.SOLID | RouteAction.SOLID_V3 as kind,
            target,
        ):
            return kind, target
        case _:
            return None


type RemovedRequest = tuple[JsonValue, JsonValue]


@dataclass(frozen=True, slots=True)
class SentBatch:
    """What rewriting a batch request found out about the entries it sent, by index."""

    slots: Mapping[int, int] = field(default_factory=dict[int, int])
    """TexturePack slot of each entry that has one."""

    original_ids: Mapping[int, JsonValue] = field(default_factory=dict[int, 'JsonValue'])
    """The asset IDs that ID rules swapped."""


SYNTHETIC_ROUTE_LIMIT: Final = 8192

# Original-URL routes kept across repeat requests while durable routes are on
STICKY_ROUTE_LIMIT: Final = 8192

# Every table alive in this process, so a cache clear can reach the proxy's
_live_tables: WeakSet[RouteTable] = WeakSet()


def reset_live_routes(reason: str = '') -> dict[str, int]:
    """Discard the routes of every live table, as after Roblox's cache was cleared."""
    totals: dict[str, int] = {}
    for table in tuple(_live_tables):
        for name, count in table.reset(reason).items():
            totals[name] = totals.get(name, 0) + count
    return totals


def _take[V](routes: dict[str, V], key: str, *, sticky: bool) -> V | None:
    """Read a route, consuming it unless it must survive repeat requests."""
    if key not in routes:
        return None
    value = routes.pop(key)

    # Re-insert to keep the most recently used routes when trimming
    if sticky:
        routes[key] = value
    return value


def _trim_oldest[V](routes: dict[str, V], limit: int) -> None:
    while len(routes) > limit:
        del routes[next(iter(routes))]


def _batch_of(request_key: str) -> str:
    return request_key.split('_', 1)[0]


class RouteTable:
    """Queued and committed replacement routes shared by every proxy session.

    Sessions run on several threads. :attr:`lock` guards every map; methods
    named ``*_locked`` expect the caller to hold it for a compound update.

    A route generation ties queued routes to the configuration they were built
    from. Resetting the table starts a new generation, so a batch rewritten
    under the old rules cannot commit routes afterwards.
    """

    def __init__(self) -> None:
        self.lock = Lock()
        self.generation = 0

        # Queued per request, keyed by ``batchId_requestId``
        self.pending: dict[str, PendingValue] = {}
        self.filtered_pending: dict[str, FilteredRoutes] = {}
        self.anim_pending: dict[str, AnimRoute] = {}

        # Committed per original CDN URL
        self.local_redirects: dict[str, str] = {}
        self.cdn_redirects: dict[str, str] = {}
        self.solid_injections: dict[str, str] = {}
        self.solid_force_v3: set[str] = set()
        self.filtered_cdn_routes: dict[str, FilteredRoutes] = {}
        self.anim_rig_local: dict[str, AnimRoute] = {}

        # Committed per synthetic URL, oldest first
        self.synthetic: OrderedDict[str, PendingValue] = OrderedDict()

        # Batches in flight, the first ones still being rewritten
        self.preparing: set[str] = set()
        self.batch_generations: dict[str, int] = {}
        self.removed_requests: dict[str, list[RemovedRequest]] = {}
        self.sent_batches: dict[str, SentBatch] = {}
        self.v3_batches: set[str] = set()
        _live_tables.add(self)

    #
    # Lifecycle
    #

    def reset(self, reason: str = '') -> dict[str, int]:
        """Discard every request-derived route without deleting reusable assets."""
        with self.lock:
            counts = {
                'pending': len(self.pending),
                'local': len(self.local_redirects),
                'cdn': len(self.cdn_redirects),
                'solid': len(self.solid_injections),
                'filtered': len(self.filtered_cdn_routes) + len(self.filtered_pending),
                'batches': len(self.batch_generations),
                'synthetic': len(self.synthetic),
                'anim_pending': len(self.anim_pending),
                'anim_routes': len(self.anim_rig_local),
            }
            for routes in (
                self.pending,
                self.filtered_pending,
                self.anim_pending,
                self.local_redirects,
                self.cdn_redirects,
                self.solid_injections,
                self.filtered_cdn_routes,
                self.anim_rig_local,
                self.synthetic,
                self.batch_generations,
                self.removed_requests,
                self.sent_batches,
            ):
                routes.clear()
            self.solid_force_v3.clear()
            self.v3_batches.clear()
            self.generation += 1

        if reason and any(counts.values()):
            summary = ', '.join(f'{name}={count}' for name, count in counts.items())
            log_buffer.log('Replacer', f'Cleared stale routes ({reason}): {summary}')
        return counts

    def begin_preparation(self, batch_id: str) -> None:
        """Count a batch as pending before its routes are known."""
        with self.lock:
            self.preparing.add(batch_id)

    def end_preparation(self, batch_id: str) -> None:
        with self.lock:
            self.preparing.discard(batch_id)

    def register_batch(self, batch_id: str) -> int:
        """Start queueing routes for a batch under the current generation."""
        with self.lock:
            self.batch_generations[batch_id] = self.generation
            return self.generation

    def commit_batch_locked(self, batch_id: str) -> bool:
        """Finish a batch, reporting whether its queued routes are still current."""
        generation = self.batch_generations.pop(batch_id, None)
        return generation is not None and generation == self.generation

    def discard_batch(self, batch_id: str) -> None:
        """Drop a batch's unresolved routes once it completes or fails."""
        prefix = f'{batch_id}_'
        with self.lock:
            self.preparing.discard(batch_id)
            self.batch_generations.pop(batch_id, None)
            self.removed_requests.pop(batch_id, None)
            self.sent_batches.pop(batch_id, None)
            self.v3_batches.discard(batch_id)
            for routes in (self.pending, self.filtered_pending, self.anim_pending):
                for key in tuple(routes):
                    if key.startswith(prefix):
                        del routes[key]

    #
    # Queueing from batch requests
    #

    def _is_current_locked(self, request_key: str) -> bool:
        generation = self.batch_generations.get(_batch_of(request_key))
        return generation is not None and generation == self.generation

    def queue(self, request_key: str, value: PendingValue) -> bool:
        with self.lock:
            if not self._is_current_locked(request_key):
                return False
            self.pending[request_key] = value
            return True

    def queue_filtered(self, request_key: str, routes: FilteredRoutes) -> bool:
        with self.lock:
            if not self._is_current_locked(request_key):
                return False
            self.filtered_pending[request_key] = routes
            return True

    def queue_anim(self, request_key: str, value: AnimRoute) -> bool:
        with self.lock:
            if not self._is_current_locked(request_key):
                return False
            self.anim_pending[request_key] = value
            return True

    def record_removed(self, batch_id: str, removed: list[RemovedRequest]) -> None:
        """Remember requests a removal rule dropped so the response can answer them."""
        with self.lock:
            if batch_id in self.batch_generations:
                self.removed_requests[batch_id] = removed

    def record_sent(self, batch_id: str, sent: SentBatch) -> None:
        """Remember what is known of a batch's outbound entries for its response."""
        with self.lock:
            if batch_id in self.batch_generations:
                self.sent_batches[batch_id] = sent

    def take_sent(self, batch_id: str) -> SentBatch:
        with self.lock:
            return self.sent_batches.pop(batch_id, None) or SentBatch()

    def mark_v3(self, batch_id: str) -> None:
        with self.lock:
            self.v3_batches.add(batch_id)

    def take_removed(self, batch_id: str) -> tuple[list[RemovedRequest], bool]:
        """Return a batch's dropped requests and whether it uses the V3 schema."""
        with self.lock:
            removed = self.removed_requests.pop(batch_id, [])
            is_v3 = batch_id in self.v3_batches
            self.v3_batches.discard(batch_id)
        return removed, is_v3

    def has_pending(self) -> bool:
        with self.lock:
            return bool(self.pending or self.filtered_pending or self.preparing)

    #
    # Committing from batch responses
    #

    def take_pending(self, request_key: str) -> PendingValue | None:
        """Take a queued route, for a caller that serves it without a batch response."""
        with self.lock:
            return self.pending.pop(request_key, None)

    def pending_key_locked(self, candidates: Iterable[str]) -> str:
        """Return the first candidate key that has a queued route, or ``''``."""
        for key in candidates:
            if key in self.pending or key in self.filtered_pending:
                return key
        return ''

    def remember_synthetic_locked(self, url: str, value: PendingValue) -> None:
        self.synthetic[url] = value
        while len(self.synthetic) > SYNTHETIC_ROUTE_LIMIT:
            self.synthetic.popitem(last=False)

    def remember_synthetic(self, url: str, value: PendingValue) -> None:
        with self.lock:
            self.remember_synthetic_locked(url, value)

    def commit_locked(
        self, base_url: str, kind: RouteAction, value: str, anim_pending: AnimRoute | None
    ) -> None:
        """Tie a queued route to the original CDN URL Roblox will request."""
        if kind is RouteAction.CDN:
            self.cdn_redirects[base_url] = value
            log_buffer.log('CDN', f'Will redirect {base_url[:60]}...')

        # An animation must first read the original to match its rig
        elif kind is RouteAction.LOCAL and anim_pending is not None:
            self.anim_rig_local[base_url] = anim_pending
            log_buffer.log('AnimConv', f'Queued rig-detect for {base_url[:60]}...')
        elif kind is RouteAction.LOCAL:
            self.local_redirects[base_url] = value
            log_buffer.log('Local', f'Will serve local for {base_url[:60]}...')

        # Mesh replacements are injected into the original SolidModel
        elif kind in {RouteAction.SOLID, RouteAction.SOLID_OBJ}:
            self.solid_injections[base_url] = value
            if kind is RouteAction.SOLID_OBJ:
                self.solid_force_v3.add(base_url)
            else:
                self.solid_force_v3.discard(base_url)
            log_buffer.log('SolidModel', f'Will inject OBJ for {base_url[:60]}...')

    def trim_sticky_locked(self) -> None:
        """Bound original-URL routes that are no longer consumed on use."""
        _trim_oldest(self.local_redirects, STICKY_ROUTE_LIMIT)
        _trim_oldest(self.cdn_redirects, STICKY_ROUTE_LIMIT)
        _trim_oldest(self.filtered_cdn_routes, STICKY_ROUTE_LIMIT)
        _trim_oldest(self.anim_rig_local, STICKY_ROUTE_LIMIT)
        _trim_oldest(self.solid_injections, STICKY_ROUTE_LIMIT)
        self.solid_force_v3.intersection_update(self.solid_injections)

    #
    # Lookups from CDN requests
    #

    def synthetic_route(self, url: str) -> PendingValue | None:
        with self.lock:
            entry = self.synthetic.get(url)
            if entry is not None:
                self.synthetic.move_to_end(url)
            return entry

    def has_route(self, base_url: str) -> bool:
        """Whether a CDN URL has a route, without consuming it."""
        with self.lock:
            return (
                base_url in self.local_redirects
                or base_url in self.cdn_redirects
                or base_url in self.solid_injections
                or base_url in self.filtered_cdn_routes
                or base_url in self.anim_rig_local
            )

    def take(self, base_url: str, *, sticky: bool) -> CdnMatch | None:
        """Take the route registered for an original CDN URL.

        With durable routes on, original-URL routes are the ones that depend on
        the original bytes (filters, rig detection) or could not be given a
        synthetic URL. Roblox re-requests these URLs from its redirect cache, so
        they are kept until the configuration changes instead of being consumed.
        """
        with self.lock:
            # Rig detection comes first so it never lands in the plain local path
            anim = _take(self.anim_rig_local, base_url, sticky=sticky)
            if anim is not None:
                return RouteAction.ANIM_RIG, anim
            filtered = _take(self.filtered_cdn_routes, base_url, sticky=sticky)
            if filtered is not None:
                return RouteAction.FILTERED, filtered
            local = _take(self.local_redirects, base_url, sticky=sticky)
            if local is not None:
                return RouteAction.LOCAL, local
            redirect = _take(self.cdn_redirects, base_url, sticky=sticky)
            if redirect is not None:
                return RouteAction.CDN, redirect

            # Injections stay until the SolidModel response consumes them
            injection = _take(self.solid_injections, base_url, sticky=True)
            if injection is not None:
                action = (
                    RouteAction.SOLID_V3 if base_url in self.solid_force_v3 else RouteAction.SOLID
                )
                return action, injection
        return None

    def take_solid_injection(self, cdn_url: str, obj_path: str) -> None:
        """Consume one SolidModel injection once its response was rewritten.

        Only for routes that last for one request, as described in :meth:`take`.
        Only this CDN URL is consumed. Removing every URL mapped to the same OBJ
        left the other SolidModels sharing that replacement unreplaced.
        """
        with self.lock:
            urls = (
                [cdn_url]
                if cdn_url
                else [url for url, path in self.solid_injections.items() if path == obj_path]
            )
            for url in urls:
                self.solid_injections.pop(url, None)
                self.solid_force_v3.discard(url)
