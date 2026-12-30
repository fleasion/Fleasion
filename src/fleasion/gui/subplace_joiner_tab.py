"""Subplace Joiner tab - browse and join subplaces of any Roblox experience."""

from __future__ import annotations

import json
import math
import sys
import threading
import time
import traceback
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict, cast, override
from urllib.parse import urlparse

from dateutil import parser as _dateutil_parser
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QImage, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
lazy import requests
lazy from requests.cookies import RequestsCookieJar

from fleasion.config.json_files import set_unreadable_file_aside, write_json
from fleasion.gui.page_margins import PageMargins
from fleasion.gui.subplace_library import LibraryActions, LibraryDialog
from fleasion.localization import tr, tr_count
from fleasion.proxy.addons.joined_games import (
    JoinedGames,
    JoinedPlace,
    join_request_body,
    ready_join_response,
)
from fleasion.proxy.gamejoin import (
    GAMEJOIN_ORIGIN,
    JOIN_GAME,
    JOIN_GAME_INSTANCE,
    PUBLIC_JOIN_PATHS,
)
from fleasion.utils.desktop import is_roblox_running, launch_as_standard_user
from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import CONFIG_DIR
from fleasion.utils.playtime import PLAYTIME
from fleasion.utils.roblox.auth import (
    get_roblosecurity as _get_roblosecurity,
    wait_for_roblosecurity as _wait_for_roblosecurity,
)
from fleasion.widgets.card import Card
from fleasion.widgets.spacing import CONTROL_HEIGHT, GAP, PANEL_MARGINS, panel_page_margins
from fleasion.widgets.tab_footer import TabFooter
from fleasion.widgets.text import style_text
lazy from fleasion.gui.delete_cache import ClearCacheButton
lazy from fleasion.utils.net.verified_direct_https import VerifiedDirectHTTPSAdapter

from .unreadable_files import UnreadableFileNotice
lazy from . import macos_rosemary_launch, rando_stuff_tab
lazy from .prejsons_dialog import (
    THUMB_HEIGHT,
    THUMB_WIDTH,
    make_rounded_pixmap,
    preprocess_thumb_bytes,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QAction, QMouseEvent, QResizeEvent, QShowEvent
    from PySide6.QtWidgets import QLayoutItem

    from fleasion.proxy.flow import ProxyFlow


type _MainCallback = Callable[[], object]
type _PlaceNameCallback = Callable[[str], object]
type _PlaceIdCallback = Callable[[str], object]
type _ButtonCallback = Callable[[bool], object]
type _CardItem = (
    tuple[str, str | None, str | None]
    | tuple[str, str | None, str | None, int | str | None]
    | tuple[str, str | None, str | None, int | str | None, int | str | None]
)
type _CardUpdate = tuple[int | str, str | None, str | None]


class _ServerInfo(TypedDict, total=False):
    id: str
    playing: int
    maxPlayers: int
    ping: int | None


class _RawPlaceRecord(TypedDict, total=False):
    id: int | str
    name: str
    display_name: str
    created: str | None
    updated: str | None
    is_root: bool


class _PlaceRecord(TypedDict):
    id: int | str
    display_name: str
    created: str | None
    updated: str | None
    is_root: bool
    name: NotRequired[str]


class _ThumbnailEntry(TypedDict, total=False):
    targetId: int | str
    imageUrl: str


class _UniverseInfo(TypedDict, total=False):
    universeId: int


class _GameInfo(TypedDict, total=False):
    rootPlaceId: int | str
    name: str


class _RandoTab(Protocol):
    @property
    def account_switched(self) -> bool: ...

    def is_multi_instance_enabled(self) -> bool: ...

    def close_singleton_event(self) -> None: ...

    def selected_launch_account_cookie(self) -> str | None: ...


class _ProxyMaster(Protocol):
    def roblox_env_proxy_url(self) -> str: ...

    def hosts_intercepts_host(self, host: str) -> bool: ...

    def hosts_upstream_ip(self, host: str) -> str | None: ...

    @property
    def joined_games(self) -> JoinedGames: ...


_DEFAULT_THUMB_URL = (
    'https://static.wikia.nocookie.net/roblox/images/5/54/Default_Thumbnail_1_updated.png'
    '/revision/latest/scale-to-width-down/1000?cb=20250523160858'
)
_SETTINGS_FILE = 'subplace_joiner_settings.json'
_ARMED_JOIN_SECONDS = 300.0
_SEARCH_RETRY_SECONDS = 0.5
_MAX_SEARCH_RETRY_SECONDS = 8.0
_MAX_RECENT_PLACES = 50
# The library has no size limit, so opening it must not send every request at once
_NAME_LOOKUPS = threading.Semaphore(8)

_MAX_TIMESTAMP_TRIES = 8
"""How often to ask Roblox for a place's dates while it is too busy to answer."""

# Connecting normally takes milliseconds, so give up early and try again
_SEARCH_TIMEOUT = (3.0, 10.0)
_LEGACY_SETTINGS_FILE = 'settings.json'
_default_thumb_bytes_cache: list[bytes] = []  # single-element list so it's mutable


def _get_default_thumb_bytes() -> bytes | None:
    """Return cached bytes for the default thumbnail, fetching once on first call."""
    if _default_thumb_bytes_cache:
        return _default_thumb_bytes_cache[0]
    try:
        resp = requests.get(_DEFAULT_THUMB_URL, timeout=10)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    _default_thumb_bytes_cache.append(resp.content)
    return resp.content


def _primary_settings_path() -> Path:
    return CONFIG_DIR / _SETTINGS_FILE


def _legacy_settings_path() -> Path:
    return CONFIG_DIR / 'subplace' / _LEGACY_SETTINGS_FILE


# Shared rate-limit tracker for the public servers endpoint.
class _ServerRateLimitState:
    def __init__(self) -> None:
        self.until = 0.0
        self.lock = threading.Lock()

    def current(self) -> float:
        with self.lock:
            return self.until

    def extend(self, delay: float) -> float:
        with self.lock:
            self.until = max(self.until, time.time() + delay)
            return self.until

    def clear(self) -> None:
        with self.lock:
            self.until = 0.0

    def changed_or_elapsed(self, expected: float) -> bool:
        with self.lock:
            return self.until != expected or self.until <= time.time()


_server_rate_limit = _ServerRateLimitState()


# Helpers


def _humanize_elapsed(seconds: float) -> str:
    minutes = int(seconds / 60)
    hours = int(minutes / 60)
    days = int(hours / 24)
    months = int(days / 30)
    years = int(days / 365)
    if seconds < 60:
        return tr('subplace.time.just_now')
    if minutes < 60:
        return tr(
            'subplace.time.minute_ago' if minutes == 1 else 'subplace.time.minutes_ago',
            count=minutes,
        )
    if hours < 24:
        return tr(
            'subplace.time.hour_ago' if hours == 1 else 'subplace.time.hours_ago',
            count=hours,
        )
    if days < 30:
        return tr(
            'subplace.time.day_ago' if days == 1 else 'subplace.time.days_ago',
            count=days,
        )
    if months < 12:
        return tr(
            'subplace.time.month_ago' if months == 1 else 'subplace.time.months_ago',
            count=months,
        )
    return tr(
        'subplace.time.year_ago' if years == 1 else 'subplace.time.years_ago',
        count=years,
    )


def _humanize_time(iso_str: str | None) -> str:
    if not iso_str:
        return tr('subplace.time.unknown')
    try:
        seconds = (datetime.now(UTC) - _dateutil_parser.isoparse(iso_str)).total_seconds()
    except TypeError, ValueError, OverflowError:
        return iso_str
    return _humanize_elapsed(seconds)


def _run_contained[T](
    fn: Callable[[], T],
    on_error: Callable[[Exception], object],
) -> T | None:
    """Run a Qt/thread boundary callback and report unexpected failures."""
    try:
        return fn()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
        on_error(exc)
        return None


def _is_temporary_error(error: Exception) -> bool:
    """Return whether a request that failed like this may work when sent again."""
    if isinstance(error, requests.HTTPError) and error.response is not None:
        status = error.response.status_code
        return status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR

    # A bad certificate or proxy setting fails the same way every time
    if isinstance(error, requests.exceptions.SSLError | requests.exceptions.ProxyError):
        return False
    return isinstance(
        error,
        requests.ConnectionError | requests.Timeout | requests.exceptions.ChunkedEncodingError,
    )


def _roblox_cookies(cookie: str) -> RequestsCookieJar | None:
    """The login as cookies that only Roblox hosts receive, even after a redirect."""
    if not cookie:
        return None
    jar = RequestsCookieJar()
    jar.set('.ROBLOSECURITY', cookie, domain='.roblox.com', secure=True)
    return jar


def _known_ping(server: _ServerInfo, unknown: float) -> float:
    """Return a server's ping, or `unknown` when Roblox doesn't say it."""
    ping = server.get('ping')
    return unknown if ping is None else ping


def _with_recent_place(recent_ids: list[str], place_id: str) -> list[str]:
    """Return the recents with a place moved or added to the front."""
    others = (recent for recent in recent_ids if recent != place_id)
    return [place_id, *others][:_MAX_RECENT_PLACES]


# Main-thread invoker


class _Invoker(QObject):
    call = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.call.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def _run(self, fn: _MainCallback) -> None:
        def _report_error(exc: Exception) -> None:
            log_buffer.log('subplace', f'invoker error: {exc}')
            traceback.print_exception(exc)

        _run_contained(fn, _report_error)


# GameCardWidget (inline, PySide6)


_SUBPLACE_CARD_W = 286
_SUBPLACE_CARD_H = 324


class _JobIdEdit(QLineEdit):
    """QLineEdit with placeholder text for an optional JobId."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(tr('ui.gui.subplace_joiner_tab.jobid_optional'))
        self.setMinimumHeight(CONTROL_HEIGHT)
        style_text(self, point_size=9)

    def get_job_id(self) -> str:
        return self.text().strip()

    def set_job_id(self, job_id: str) -> None:
        self.setText(job_id)


class _CopyPlaceIdLabel(QLabel):
    """Small clickable label that copies its card's placeId."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(tr('subplace.copy_id'), parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(12)
        style_text(self, tone='muted', point_size=7)
        self.setToolTip(tr('ui.gui.subplace_joiner_tab.copy_subplace_id'))

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        card = self.parent()
        place_id = getattr(card, 'place_id', None)
        if place_id is not None:
            QApplication.clipboard().setText(str(place_id))
        super().mousePressEvent(event)


class _PlaceIdButton(QPushButton):
    """Sidebar button that elides its label within the visible scroll viewport."""

    def __init__(self, place_id: str) -> None:
        super().__init__(place_id)
        self.place_id = place_id
        self._full_label = place_id
        # A parented timer cannot outlive the Qt button it updates
        self._relabel_timer = QTimer(self)
        self._relabel_timer.setSingleShot(True)
        self._relabel_timer.timeout.connect(self._update_label)
        self.setObjectName('SubplaceSidebarButton')
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_display_name(self, name: str) -> None:
        self._full_label = name
        self.setToolTip(name)
        self._update_label()

    def _update_label(self) -> None:
        label = self.fontMetrics().elidedText(
            self._full_label, Qt.TextElideMode.ElideRight, max(0, self.width() - 40)
        )
        escaped = label.replace('&', '&&')
        if escaped != self.text():
            self.setText(escaped)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_label()

    @override
    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in {QEvent.Type.FontChange, QEvent.Type.StyleChange}:
            self._relabel_timer.start(0)


class SubplaceGameCard(Card):
    """A constant-size subplace card in every theme and viewport width."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.place_id: int | None = None
        self.is_root: bool = False
        self.created_iso: str | None = None
        self.updated_iso: str | None = None

        self.setObjectName('SubplaceGameCard')
        self.setFixedSize(_SUBPLACE_CARD_W, _SUBPLACE_CARD_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(4)

        self.thumb_label = QLabel(tr('ui.gui.subplace_joiner_tab.loading'))
        self.thumb_label.setFixedHeight(THUMB_HEIGHT)
        self.thumb_label.setMinimumWidth(THUMB_WIDTH)
        self.thumb_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setScaledContents(False)
        self.thumb_label.setStyleSheet(
            'background: palette(alternate-base); border-radius: 4px; color: palette(placeholder-text); font-size: 8pt;'
        )
        layout.addWidget(self.thumb_label)

        self.name_label = QLabel(tr('ui.gui.subplace_joiner_tab.unknown'))
        self.name_label.setWordWrap(True)
        self.name_label.setMaximumHeight(42)
        f = QFont()
        f.setBold(True)
        self.name_label.setFont(f)
        layout.addWidget(self.name_label)

        self.created_label = QLabel('')
        style_text(self.created_label, tone='muted', point_size=8)
        layout.addWidget(self.created_label)

        self.updated_label = QLabel('')
        style_text(self.updated_label, tone='muted', point_size=8)
        layout.addWidget(self.updated_label)

        self.copy_id_label = _CopyPlaceIdLabel(self)
        layout.addWidget(self.copy_id_label, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addStretch()

        self.job_id_edit = _JobIdEdit()
        layout.addWidget(self.job_id_edit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)

        self.join_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.join'))
        self.join_btn.setMinimumHeight(CONTROL_HEIGHT)
        btn_row.addWidget(self.join_btn)

        self.open_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.browser'))
        self.open_btn.setMinimumHeight(CONTROL_HEIGHT)
        btn_row.addWidget(self.open_btn)

        self.fetch_jobs_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.jobids'))
        self.fetch_jobs_btn.setMinimumHeight(CONTROL_HEIGHT)
        btn_row.addWidget(self.fetch_jobs_btn)

        layout.addLayout(btn_row)
        self.setLayout(layout)

    def set_data(self, name: str, created: str = '', updated: str = '') -> None:
        self.name_label.setText(name)
        if created:
            self.created_label.setText(
                tr('ui.gui.subplace_joiner_tab.created_value', value0=created)
            )
        if updated:
            self.updated_label.setText(
                tr('ui.gui.subplace_joiner_tab.updated_value', value0=updated)
            )

    def set_thumbnail(self, pix: QPixmap) -> None:
        if not pix or pix.isNull():
            return
        try:
            baked = make_rounded_pixmap(pix, THUMB_WIDTH, THUMB_HEIGHT, radius=6)
        except OSError, RuntimeError, TypeError, ValueError:
            baked = pix
        self.thumb_label.setPixmap(baked)
        self.thumb_label.setText('')
        self.thumb_label.setStyleSheet('background: transparent;')

    def on_join(self, fn: _ButtonCallback) -> None:
        self.join_btn.clicked.connect(fn)

    def on_open(self, fn: _ButtonCallback) -> None:
        self.open_btn.clicked.connect(fn)

    def on_fetch_jobs(self, fn: _ButtonCallback) -> None:
        self.fetch_jobs_btn.clicked.connect(fn)


# JobId Dialog


class JobIdDialog(QDialog):
    """Fetches and displays public server jobIds for a given placeId."""

    # The request's number, then its servers and next cursor (object so None is allowed)
    _results_ready = Signal(int, list, object)
    _error_ready = Signal(int, str)
    _status_update = Signal(str)

    _PAGE_LIMIT = 25

    @staticmethod
    def _sort_options() -> tuple[tuple[str, str], ...]:
        return (
            (tr('subplace.jobs.sort.players_fewest'), 'playing_asc'),
            (tr('subplace.jobs.sort.players_most'), 'playing_desc'),
            (tr('subplace.jobs.sort.ping_lowest'), 'ping_asc'),
            (tr('subplace.jobs.sort.ping_highest'), 'ping_desc'),
        )

    def __init__(
        self,
        place_id: int | str,
        on_select: Callable[[str], object] | None = None,
        parent: QWidget | None = None,
        cached_servers: list[_ServerInfo] | None = None,
        on_cache_update: Callable[[list[_ServerInfo]], object] | None = None,
    ) -> None:
        super().__init__(parent)
        self._place_id = place_id
        self._on_select = on_select
        self._on_cache_update = on_cache_update
        self._cursor: str | None = None
        self._page_order = 'Asc'
        self._loading = False
        self._request = 0
        self._all_servers: list[_ServerInfo] = list(cached_servers) if cached_servers else []

        self._results_ready.connect(self._on_results)
        self._error_ready.connect(self._on_error)

        self.setWindowTitle(tr('ui.gui.subplace_joiner_tab.jobids_place_value', value0=place_id))
        self.resize(520, 440)

        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel(tr('ui.gui.subplace_joiner_tab.sort_by')))
        self._sort_combo = QComboBox()
        for label, value in self._sort_options():
            self._sort_combo.addItem(label, value)
        self._sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        top.addWidget(self._sort_combo)
        top.addStretch(1)
        layout.addLayout(top)

        self._status_label = QLabel(tr('ui.gui.subplace_joiner_tab.fetching_servers'))
        layout.addWidget(self._status_label)

        self._status_update.connect(self._status_label.setText)

        self._list = QListWidget()
        self._list.itemDoubleClicked.connect(self._on_item_double_clicked)
        layout.addWidget(self._list, 1)

        bottom = QHBoxLayout()
        self._load_more_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.load_more'))
        self._load_more_btn.clicked.connect(self._fetch_page)
        bottom.addWidget(self._load_more_btn)
        bottom.addStretch(1)
        close_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.close'))
        close_btn.clicked.connect(self.close)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)

        if self._all_servers:
            self._apply_results([], None)  # render cached servers immediately
        self._fetch_page()

    def _current_sort(self) -> str:
        return str(self._sort_combo.currentData() or 'playing_asc')

    def _on_sort_changed(self) -> None:
        sort = self._current_sort()
        if sort in {'ping_asc', 'ping_desc'}:
            # Just re-sort existing data
            self._list.clear()
            for s in self._sorted_servers(self._all_servers):
                job_id = s.get('id', '')
                playing = s.get('playing', '?')
                max_players = s.get('maxPlayers', '?')
                ping = s.get('ping')
                ping_str = tr('subplace.jobs.ping_suffix', ping=ping) if ping is not None else ''
                item = QListWidgetItem(
                    tr(
                        'ui.gui.subplace_joiner_tab.value_value_value_players_value',
                        value0=job_id,
                        value1=playing,
                        value2=max_players,
                        value3=ping_str,
                    )
                )
                item.setData(Qt.ItemDataRole.UserRole, job_id)
                self._list.addItem(item)
            return
        # For player sorts: fetch new batch with the new sort order and add to existing.
        # A page still loading belongs to the old order, so it isn't waited for
        self._page_order = 'Asc' if sort == 'playing_asc' else 'Desc'
        self._cursor = None
        self._loading = False
        self._fetch_page()

    def _fetch_page(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._status_label.setText(tr('ui.gui.subplace_joiner_tab.fetching_servers'))
        self._request += 1
        threading.Thread(
            target=self._worker,
            args=(self._request, self._page_order, self._cursor),
            daemon=True,
        ).start()

    def _wait_for_rate_limit(self, wait_until: float) -> None:
        remaining = wait_until - time.time()
        if remaining <= 0:
            return
        for seconds in range(int(remaining) + 1, 0, -1):
            if _server_rate_limit.changed_or_elapsed(wait_until):
                break
            self._status_update.emit(tr('subplace.jobs.rate_limited_retry', seconds=seconds))
            time.sleep(1)
            if time.time() >= wait_until:
                break
        self._status_update.emit(tr('subplace.jobs.retrying'))

    def _fetch_server_page(self, request: int, url: str) -> None:
        rate_limit_wait = 60
        for attempt in range(2):
            self._wait_for_rate_limit(_server_rate_limit.current())
            response = requests.get(url, timeout=15, proxies={})
            if response.status_code == 429:
                wait_until = _server_rate_limit.extend(rate_limit_wait)
                if attempt == 0:
                    self._wait_for_rate_limit(wait_until)
                    continue
                self._error_ready.emit(request, tr('subplace.jobs.too_many_requests'))
                return
            response.raise_for_status()
            _server_rate_limit.clear()
            payload: object = response.json()
            if not isinstance(payload, dict):
                msg = 'Roblox public-server response was not an object'
                raise TypeError(msg)
            data = cast('dict[str, object]', payload)
            servers = cast('list[_ServerInfo]', data.get('data', []))
            next_cursor = cast('str | None', data.get('nextPageCursor'))
            self._results_ready.emit(request, servers, next_cursor)
            return

    def _worker(self, request: int, sort_order: str, cursor: str | None) -> None:
        url = (
            f'https://games.roblox.com/v1/games/{self._place_id}/servers/Public'
            f'?limit={self._PAGE_LIMIT}&sortOrder={sort_order}&excludeFullGames=false'
        )
        if cursor:
            url += f'&cursor={cursor}'

        # Closing the dialog deletes it, and its signals can't be used after that
        with suppress(RuntimeError):
            _run_contained(
                lambda: self._fetch_server_page(request, url),
                lambda exc: self._error_ready.emit(request, str(exc)),
            )

    def _sorted_servers(self, servers: list[_ServerInfo]) -> list[_ServerInfo]:
        sort = self._current_sort()
        if sort == 'playing_asc':
            return sorted(servers, key=lambda s: s.get('playing', 0))
        if sort == 'playing_desc':
            return sorted(servers, key=lambda s: s.get('playing', 0), reverse=True)
        if sort == 'ping_asc':
            return sorted(servers, key=lambda s: _known_ping(s, math.inf))
        if sort == 'ping_desc':
            return sorted(servers, key=lambda s: _known_ping(s, -math.inf), reverse=True)
        return servers

    def _on_results(
        self, request: int, servers: list[_ServerInfo], next_cursor: str | None
    ) -> None:
        if request == self._request:
            self._apply_results(servers, next_cursor)

    def _on_error(self, request: int, err: str) -> None:
        if request == self._request:
            self._apply_error(err)

    def _apply_results(self, servers: list[_ServerInfo], next_cursor: str | None) -> None:
        self._cursor = next_cursor
        self._loading = False
        existing_ids = {s.get('id') for s in self._all_servers}
        self._all_servers.extend(s for s in servers if s.get('id') not in existing_ids)
        if self._on_cache_update:
            self._on_cache_update(list(self._all_servers))

        self._list.clear()
        for s in self._sorted_servers(self._all_servers):
            job_id = s.get('id', '')
            playing = s.get('playing', '?')
            max_players = s.get('maxPlayers', '?')
            ping = s.get('ping')
            ping_str = tr('subplace.jobs.ping_suffix', ping=ping) if ping is not None else ''
            item = QListWidgetItem(
                tr(
                    'ui.gui.subplace_joiner_tab.value_value_value_players_value',
                    value0=job_id,
                    value1=playing,
                    value2=max_players,
                    value3=ping_str,
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, job_id)
            self._list.addItem(item)

        total = self._list.count()
        if next_cursor:
            self._status_label.setText(
                tr('ui.gui.subplace_joiner_tab.value_servers_loaded_more_available', value0=total)
            )
        else:
            self._status_label.setText(
                tr(
                    'ui.gui.subplace_joiner_tab.value_found',
                    value0=tr_count(total, 'count.server.one', 'count.server.other'),
                )
            )

    def _apply_error(self, err: str) -> None:
        self._loading = False
        is_ratelimit = '429' in str(err)
        err_msg = (
            tr('subplace.jobs.ratelimited')
            if is_ratelimit
            else tr('subplace.jobs.error', error=str(err)[:80])
        )
        if self._all_servers:
            self._list.clear()
            for s in self._sorted_servers(self._all_servers):
                job_id = s.get('id', '')
                playing = s.get('playing', '?')
                max_players = s.get('maxPlayers', '?')
                ping = s.get('ping')
                ping_str = tr('subplace.jobs.ping_suffix', ping=ping) if ping is not None else ''
                item = QListWidgetItem(
                    tr(
                        'ui.gui.subplace_joiner_tab.value_value_value_players_value',
                        value0=job_id,
                        value1=playing,
                        value2=max_players,
                        value3=ping_str,
                    )
                )
                item.setData(Qt.ItemDataRole.UserRole, job_id)
                self._list.addItem(item)
            self._status_label.setText(err_msg)
        else:
            self._status_label.setText(err_msg)

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        job_id = item.data(Qt.ItemDataRole.UserRole)
        if self._on_select and job_id:
            self._on_select(job_id)
            self.close()


# Subplace Joiner Tab


@dataclass(frozen=True, slots=True)
class _ArmedJoin:
    """A join started from the tab, waiting for Roblox to ask for it."""

    place_id: str
    job_id: str
    expires_at: float


class SubplaceJoinerTab(QWidget):
    """Subplace Joiner tab - search, browse, and join subplaces."""

    def __init__(
        self,
        parent: QWidget | None = None,
        rando_tab: _RandoTab | None = None,
        proxy_master: _ProxyMaster | None = None,
        *,
        defer_setup: bool = False,
    ) -> None:
        super().__init__(parent)
        self._rando_tab = rando_tab
        self._proxy_master = proxy_master
        self._qt_destroyed = False
        self.destroyed.connect(self._on_qt_destroyed)
        self._invoker = _Invoker(self)
        self._cards: list[SubplaceGameCard] = []
        self._card_by_place_id: dict[int, SubplaceGameCard] = {}
        # Every place of the listed game, main place first
        self._listed_places: list[str] = []
        self.thumb_cache: dict[str, bytes] = {}
        self._search_cancel_event = threading.Event()
        self._armed_join: _ArmedJoin | None = None
        self._jobid_cache: dict[int, list[_ServerInfo]] = {}  # place_id -> cached servers
        self._place_name_cache: dict[str, str] = {}  # place_id -> game name
        self._custom_names: dict[str, str] = {}  # place_id -> user-defined name
        self._settings_unreadable = False
        self._join_lock = threading.Lock()

        self.recent_ids: list[str] = []
        self.favorites: list[str] = []

        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._on_resize_settled)
        self._last_cols = 0

        # Set once the results grid exists. A deferred build runs in steps, and
        # QWidget.render elsewhere in the window delivers this tab's pending
        # resize to it before then, even while it is hidden
        self._ui_ready = False

        if not defer_setup:
            for _ in self.build_ui():
                pass

    def build_ui(self) -> Generator[None]:
        yield from self._build_ui()
        self._load_settings()
        if self._settings_unreadable:
            # The older file is only read when there is no newer one
            path = _primary_settings_path()
            self._settings_notice.explain(path if path.exists() else _legacy_settings_path())
        self._rebuild_recent_buttons()
        self._rebuild_favorite_buttons()
        self._update_favorite_btn()
        self._follow_joined_games()
        threading.Thread(target=self._resolve_current_user, daemon=True).start()

    def _on_qt_destroyed(self, *_: object) -> None:
        self._qt_destroyed = True

    def _resolve_current_user(self) -> None:
        """Background thread: read the active Roblox cookie and resolve the username."""
        cookie = _wait_for_roblosecurity()
        if not cookie:
            return
        session = requests.Session()
        session.trust_env = False
        session.proxies = {}
        try:
            session.cookies.set('.ROBLOSECURITY', cookie, domain='.roblox.com', secure=True)
        except TypeError, ValueError:
            session.headers['Cookie'] = f'.ROBLOSECURITY={cookie};'
        try:
            response = session.get('https://users.roblox.com/v1/users/authenticated', timeout=10)
            if response.status_code != 200:
                return
            payload: object = response.json()
        except requests.RequestException as exc:
            log_buffer.log('subplace', f'Failed to resolve current user: {exc}')
            return
        if not isinstance(payload, dict):
            return
        user_data = cast('dict[str, object]', payload)
        username = user_data.get('name')
        if not isinstance(username, str) or not username:
            return

        def _update(u: str = username) -> None:
            self.set_selected_account(u)

        self._on_main(_update)

    def set_selected_account(self, username: str) -> None:
        """Update the selected-account footer label from external account switches."""
        username = (username or '').strip()
        self._selected_label.setText(
            tr(
                'ui.gui.subplace_joiner_tab.selected_value',
                value0=username or tr('subplace.none'),
            )
        )
        unresolved = set(self.recent_ids) | set(self.favorites)
        for place_id in unresolved:
            if self._place_name_cache.get(place_id) == place_id:
                self._place_name_cache.pop(place_id, None)
        self._rebuild_recent_buttons()
        self._rebuild_favorite_buttons()

    # UI setup

    def _build_ui(self) -> Generator[None]:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        PageMargins(content_layout, panel_page_margins)
        content_layout.setSpacing(GAP)
        root.addWidget(content, 1)

        self._settings_notice = UnreadableFileNotice()
        content_layout.addWidget(self._settings_notice)

        top_frame = QFrame(self)
        top_frame.setObjectName('SubplaceSearchPanel')
        top_frame.setFrameShape(QFrame.Shape.StyledPanel)
        top_frame.setFrameShadow(QFrame.Shadow.Raised)
        top_layout = QVBoxLayout(top_frame)
        top_layout.setContentsMargins(*PANEL_MARGINS)
        top_layout.setSpacing(GAP)

        row0 = QHBoxLayout()
        row0.setSpacing(GAP)
        placeid_lbl = QLabel(tr('ui.gui.subplace_joiner_tab.placeid'))
        row0.addWidget(placeid_lbl, 0)
        self.PlaceID_search = QLineEdit()
        self.PlaceID_search.setPlaceholderText(tr('ui.gui.subplace_joiner_tab.place_id_to_search'))
        self.PlaceID_search.returnPressed.connect(self.on_search_clicked)
        self.PlaceID_search.textChanged.connect(self._update_favorite_btn)
        row0.addWidget(self.PlaceID_search, 1)
        self.search_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.search'))
        self.search_btn.clicked.connect(self.on_search_clicked)
        row0.addWidget(self.search_btn, 0)
        top_layout.addLayout(row0)
        yield

        row1 = QHBoxLayout()
        row1.setSpacing(GAP)
        search_lbl = QLabel(tr('ui.gui.subplace_joiner_tab.search_2'))
        search_lbl.setMinimumWidth(placeid_lbl.sizeHint().width())
        row1.addWidget(search_lbl, 0)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr('ui.gui.subplace_joiner_tab.filter_by_name_or_id'))
        self.search_input.textChanged.connect(self.apply_search_and_sort)
        row1.addWidget(self.search_input, 1)
        self.favorite_btn = QPushButton(tr('ui.gui.subplace_joiner_tab.favorite'))
        self.favorite_btn.clicked.connect(self.on_favorite_clicked)
        row1.addWidget(self.favorite_btn, 0)
        library_btn = QPushButton(tr('library.title'))
        library_btn.clicked.connect(self._show_library)
        row1.addWidget(library_btn, 0)
        sort_combo = QComboBox()
        for label, value in (
            (tr('subplace.sort.place_id_asc'), 'place_id_asc'),
            (tr('subplace.sort.place_id_desc'), 'place_id_desc'),
            (tr('subplace.sort.created_asc'), 'created_asc'),
            (tr('subplace.sort.created_desc'), 'created_desc'),
            (tr('subplace.sort.updated_asc'), 'updated_asc'),
            (tr('subplace.sort.updated_desc'), 'updated_desc'),
        ):
            sort_combo.addItem(label, value)
        self.sort_combo = sort_combo
        sort_combo.currentIndexChanged.connect(self.apply_search_and_sort)
        row1.addWidget(sort_combo, 0)
        top_layout.addLayout(row1)

        content_layout.addWidget(top_frame)
        yield

        main_layout = QHBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(8)

        # Left sidebar
        sidebar = QVBoxLayout()
        sidebar.setSpacing(8)

        recent_label = QLabel(tr('ui.gui.subplace_joiner_tab.recent_placeids'))
        recent_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sidebar.addWidget(recent_label)

        self._recent_scroll = QScrollArea()
        self._recent_scroll.setObjectName('SubplaceRecentScroll')
        self._recent_scroll.setFixedWidth(216)
        self._recent_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._recent_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._recent_scroll.setWidgetResizable(True)
        self.recent_contents = QWidget()
        self.recent_contents.setObjectName('RecentPlaceIdsContents')
        self.recent_contents.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.recent_contents.setAutoFillBackground(True)
        self.recent_contents.setBackgroundRole(QPalette.ColorRole.Base)
        self.recent_layout = QVBoxLayout(self.recent_contents)
        self.recent_layout.setContentsMargins(9, 8, 9, 8)
        self.recent_layout.setSpacing(1)
        self._recent_scroll.setWidget(self.recent_contents)
        sidebar.addWidget(self._recent_scroll, 1)
        yield

        fav_label = QLabel(tr('ui.gui.subplace_joiner_tab.favorited_placeids'))
        fav_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sidebar.addWidget(fav_label)

        self._fav_scroll = QScrollArea()
        self._fav_scroll.setObjectName('SubplaceFavoritesScroll')
        self._fav_scroll.setFixedWidth(216)
        self._fav_scroll.setWidgetResizable(True)
        self.fav_contents = QWidget()
        self.fav_contents.setObjectName('FavoritedPlaceIdsContents')
        self.fav_contents.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.fav_contents.setAutoFillBackground(True)
        self.fav_contents.setBackgroundRole(QPalette.ColorRole.Base)
        self.fav_layout = QVBoxLayout(self.fav_contents)
        self.fav_layout.setContentsMargins(9, 8, 9, 8)
        self.fav_layout.setSpacing(1)
        self._fav_scroll.setWidget(self.fav_contents)
        sidebar.addWidget(self._fav_scroll, 1)

        main_layout.addLayout(sidebar)
        yield

        # Results area
        self.results_scroll = QScrollArea()
        self.results_scroll.setObjectName('SubplaceResultsScroll')
        self.results_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.results_scroll.setWidgetResizable(True)

        self.results_container = QWidget()
        self.results_container.setObjectName('resultsContainer')
        self.results_container.setAutoFillBackground(True)
        self.results_container.setBackgroundRole(QPalette.ColorRole.Base)
        self.results_grid = QGridLayout(self.results_container)
        self.results_grid.setContentsMargins(8, 8, 8, 8)
        self.results_grid.setSpacing(8)
        self.results_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.results_scroll.setWidget(self.results_container)
        main_layout.addWidget(self.results_scroll, 1)

        content_layout.addLayout(main_layout, 1)
        yield

        footer_widget = TabFooter()
        footer_widget.setObjectName('SubplaceFooter')
        footer_layout = footer_widget.content_layout
        self._selected_label = QLabel(tr('ui.gui.subplace_joiner_tab.selected_none'))
        style_text(self._selected_label, tone='muted', point_size=9)
        footer_layout.addWidget(self._selected_label)
        self._join_notice = QLabel(tr('subplace.join_unreadable'))
        style_text(self._join_notice, tone='warning', point_size=9)
        self._join_notice.hide()
        footer_layout.addWidget(self._join_notice)
        footer_layout.addStretch()
        clear_cache_btn = ClearCacheButton()
        clear_cache_btn.setObjectName('SubplaceClearCacheButton')
        footer_layout.addWidget(clear_cache_btn)
        root.addWidget(footer_widget)

        self._ui_ready = True

    # Settings persistence

    @staticmethod
    def _read_settings_file(path: Path) -> tuple[list[str], list[str], dict[str, str]]:
        with path.open(encoding='utf-8') as file:
            payload: object = json.load(file)
        if not isinstance(payload, dict):
            msg = 'Subplace settings must contain a JSON object'
            raise TypeError(msg)
        data = cast('dict[str, object]', payload)
        raw_recent = data.get('recent_ids', [])
        raw_favorites = data.get('favorites', [])
        raw_names = data.get('custom_names', {})
        if not isinstance(raw_recent, list) or not isinstance(raw_favorites, list):
            msg = 'Subplace recent_ids and favorites must contain JSON arrays'
            raise TypeError(msg)
        if not isinstance(raw_names, dict):
            msg = 'Subplace custom_names must contain a JSON object'
            raise TypeError(msg)
        recent_values = cast('list[object]', raw_recent)
        favorite_values = cast('list[object]', raw_favorites)
        recent_ids = [str(value) for value in recent_values if str(value).strip()]
        favorites = [str(value) for value in favorite_values if str(value).strip()]
        custom_names = {
            str(key): str(value) for key, value in cast('dict[object, object]', raw_names).items()
        }
        return recent_ids, favorites, custom_names

    @classmethod
    def _find_settings(
        cls, paths: tuple[Path, Path]
    ) -> tuple[Path, list[str], list[str], dict[str, str]] | None:
        for path in paths:
            try:
                recent_ids, favorites, custom_names = cls._read_settings_file(path)
            except FileNotFoundError:
                continue
            return path, recent_ids, favorites, custom_names
        return None

    def _load_settings(self) -> None:
        primary_path = _primary_settings_path()
        try:
            loaded = self._find_settings((primary_path, _legacy_settings_path()))
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            log_buffer.log('subplace', f'Failed to load settings: {exc}')
            self.recent_ids = []
            self.favorites = []
            self._custom_names = {}
            self._settings_unreadable = True
            return
        if loaded is None:
            return
        loaded_from, self.recent_ids, self.favorites, self._custom_names = loaded
        if loaded_from != primary_path:
            self._save_settings()

    def _recover_settings_file(self) -> bool:
        """Read the file again, and return whether it can be saved over now."""
        primary_path = _primary_settings_path()
        try:
            loaded = self._find_settings((primary_path, _legacy_settings_path()))
        except OSError as exc:
            log_buffer.log('subplace', f'Did not save over unread settings: {type(exc).__name__}')
            return False
        except TypeError, ValueError:
            return set_unreadable_file_aside(primary_path, 'subplace')
        if loaded is None:
            return True

        # What was added in the meantime is newer than what the file holds
        _, recent_ids, favorites, custom_names = loaded
        self.recent_ids = [*dict.fromkeys([*self.recent_ids, *recent_ids])][:_MAX_RECENT_PLACES]
        self.favorites = [*dict.fromkeys([*self.favorites, *favorites])]
        self._custom_names = {**custom_names, **self._custom_names}
        self._rebuild_recent_buttons()
        self._rebuild_favorite_buttons()
        self._update_favorite_btn()
        return True

    def _save_settings(self) -> None:
        if self._settings_unreadable and not self._recover_settings_file():
            return
        self._settings_unreadable = False
        self._write_settings(self.recent_ids, self.favorites, self._custom_names)

    @classmethod
    def save_recent_place_id(cls, place_id: str) -> None:
        """Add a place to the saved recents while no tab is open to do it."""
        try:
            loaded = cls._find_settings((_primary_settings_path(), _legacy_settings_path()))
        except (OSError, TypeError, ValueError) as exc:
            log_buffer.log('subplace', f'Failed to load settings: {exc}')
            return
        _, recent_ids, favorites, custom_names = loaded or (None, [], [], {})
        cls._write_settings(_with_recent_place(recent_ids, place_id), favorites, custom_names)

    @staticmethod
    def _write_settings(
        recent_ids: list[str], favorites: list[str], custom_names: dict[str, str]
    ) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            write_json(
                _primary_settings_path(),
                {
                    'recent_ids': [*recent_ids],
                    'favorites': [*favorites],
                    'custom_names': {**custom_names},
                },
            )
        except (OSError, TypeError, ValueError) as exc:
            log_buffer.log('subplace', f'Failed to save settings: {exc}')

    # Recent / Favorites sidebar

    def _clear_layout_buttons(self, layout: QVBoxLayout) -> None:
        if not layout:
            return
        while layout.count():
            item = cast('QLayoutItem', layout.takeAt(0))
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _fetch_place_name(self, place_id: str, callback: _PlaceNameCallback) -> None:
        if place_id in self._custom_names:
            name = self._custom_names[place_id]
            self._place_name_cache[place_id] = name
            callback(name)
            return
        if place_id in self._place_name_cache:
            callback(self._place_name_cache[place_id])
            return

        def _worker() -> None:
            def _resolve() -> str | None:
                cookie = _get_roblosecurity(include_keychain_browsers=True) or ''
                with _NAME_LOOKUPS:
                    return self._resolve_place_name(place_id, cookie)

            name = _run_contained(
                _resolve,
                lambda exc: log_buffer.log(
                    'subplace', f'Failed to resolve recent PlaceID {place_id}: {exc}'
                ),
            )
            if not name:
                return
            self._place_name_cache[place_id] = name
            self._on_main(lambda n=name: callback(n))

        threading.Thread(target=_worker, daemon=True).start()

    def _resolve_authenticated_place_name(
        self, place_id: str, cookie: str, errors: list[str]
    ) -> str | None:
        try:
            response = self._get(
                f'https://games.roblox.com/v1/games/multiget-place-details?placeIds={place_id}',
                timeout=10,
                cookies=_roblox_cookies(cookie),
            )
            payload: object = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            errors.append(f'multiget {type(exc).__name__}: {exc}')
            return None
        if response.status_code != 200:
            errors.append(f'multiget status {response.status_code}')
            return None
        if not isinstance(payload, list) or not payload:
            return None
        records = cast('list[object]', payload)
        first = records[0]
        if not isinstance(first, dict):
            return None
        name = cast('dict[str, object]', first).get('name')
        return name if isinstance(name, str) and name else None

    @staticmethod
    def _universe_id_from_payload(payload: object, errors: list[str]) -> int | str | None:
        if not isinstance(payload, dict):
            errors.append('universe response was not an object')
            return None
        universe_id = cast('dict[str, object]', payload).get('universeId')
        if not isinstance(universe_id, int | str) or not str(universe_id).strip():
            errors.append('universe missing universeId')
            return None
        return universe_id

    @staticmethod
    def _game_name_from_payload(payload: object, place_id: str) -> str | None:
        if not isinstance(payload, dict):
            return None
        games = cast('dict[str, object]', payload).get('data', [])
        if not isinstance(games, list) or not games:
            return None
        first = cast('list[object]', games)[0]
        if not isinstance(first, dict):
            return None
        name = cast('dict[str, object]', first).get('name')
        if isinstance(name, str) and name and name not in {'[TITLE UNAVAILABLE]', place_id}:
            return name
        return None

    def _resolve_public_universe_id(self, place_id: str, errors: list[str]) -> str | None:
        try:
            response = self._get(
                f'https://apis.roblox.com/universes/v1/places/{place_id}/universe',
                timeout=10,
            )
            payload: object = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            errors.append(f'public fallback {type(exc).__name__}: {exc}')
            return None
        if response.status_code != 200:
            errors.append(f'universe status {response.status_code}')
            return None
        if not isinstance(payload, dict):
            errors.append('universe response was not an object')
            return None
        universe_id = cast('dict[str, object]', payload).get('universeId')
        if not isinstance(universe_id, int | str) or not str(universe_id).strip():
            errors.append('universe missing universeId')
            return None
        return str(universe_id)

    @staticmethod
    def _game_name_from_details_payload(payload: object, place_id: str) -> str | None:
        if not isinstance(payload, dict):
            return None
        games = cast('dict[str, object]', payload).get('data', [])
        if not isinstance(games, list) or not games:
            return None
        first = cast('list[object]', games)[0]
        if not isinstance(first, dict):
            return None
        name = cast('dict[str, object]', first).get('name')
        if isinstance(name, str) and name and name not in {'[TITLE UNAVAILABLE]', place_id}:
            return name
        return None

    def _resolve_public_place_name(self, place_id: str, errors: list[str]) -> str | None:
        universe_id = self._resolve_public_universe_id(place_id, errors)
        if universe_id is None:
            return None
        try:
            details = self._get(
                f'https://games.roblox.com/v1/games?universeIds={universe_id}',
                timeout=10,
            )
            payload: object = details.json() if details.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            errors.append(f'public fallback {type(exc).__name__}: {exc}')
            return None
        if details.status_code != 200:
            errors.append(f'games status {details.status_code}')
            return None
        return self._game_name_from_details_payload(payload, place_id)

    def _resolve_place_name(self, place_id: str, cookie: str = '') -> str | None:
        errors: list[str] = []
        if cookie:
            name = self._resolve_authenticated_place_name(place_id, cookie, errors)
            if name:
                return name
        else:
            errors.append('missing cookie')

        name = self._resolve_public_place_name(place_id, errors)
        if name:
            return name
        log_buffer.log(
            'subplace',
            f'Could not resolve recent PlaceID {place_id}: {"; ".join(errors)}',
        )
        return None

    def _make_placeid_button(self, place_id: str, handler: _PlaceIdCallback) -> QPushButton:
        btn = _PlaceIdButton(place_id)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _=False, pid=place_id: handler(pid))
        btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def _show_context_menu(pos: QPoint, pid: str = place_id, b: QPushButton = btn) -> None:
            self._show_sidebar_context_menu(pid, b, pos)

        btn.customContextMenuRequested.connect(_show_context_menu)

        def _set_name(name: str, b: _PlaceIdButton = btn) -> None:
            try:
                b.set_display_name(name)
            except RuntimeError:
                pass

        self._fetch_place_name(place_id, _set_name)
        return btn

    def _show_sidebar_context_menu(self, place_id: str, btn: QPushButton, pos: QPoint) -> None:
        menu = QMenu(self)
        rename_action = menu.addAction(tr('ui.gui.subplace_joiner_tab.rename'))
        remove_recent_action = None
        remove_fav_action = None
        if place_id in self.recent_ids:
            remove_recent_action = menu.addAction(
                tr('ui.gui.subplace_joiner_tab.remove_from_recents')
            )
        if place_id in self.favorites:
            remove_fav_action = menu.addAction(
                tr('ui.gui.subplace_joiner_tab.remove_from_favorites')
            )
        action = cast('QAction | None', menu.exec(btn.mapToGlobal(pos)))
        if action is None:
            return
        if action == rename_action:
            self._rename_sidebar_entry(place_id)
        elif remove_recent_action and action == remove_recent_action:
            self.recent_ids.remove(place_id)
            self._save_settings()
            self._rebuild_recent_buttons()
        elif remove_fav_action and action == remove_fav_action:
            self.favorites.remove(place_id)
            self._save_settings()
            self._rebuild_favorite_buttons()
            self._update_favorite_btn()

    def _rename_sidebar_entry(self, place_id: str) -> None:
        current = self._custom_names.get(place_id) or self._place_name_cache.get(place_id, place_id)
        name, ok = QInputDialog.getText(
            self,
            tr('ui.gui.subplace_joiner_tab.rename'),
            tr('ui.gui.subplace_joiner_tab.name_for_value', value0=place_id),
            text=current,
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        self._custom_names[place_id] = name
        self._place_name_cache[place_id] = name
        self._save_settings()

        # The place may be both a recent and a favorite
        for button in self.findChildren(_PlaceIdButton):
            if button.place_id == place_id:
                button.set_display_name(name)

    def _rebuild_recent_buttons(self) -> None:
        self._clear_layout_buttons(self.recent_layout)
        for pid in self.recent_ids:
            self.recent_layout.addWidget(self._make_placeid_button(pid, self._on_recent_clicked))
        self.recent_layout.addStretch(1)

    def _rebuild_favorite_buttons(self) -> None:
        self._clear_layout_buttons(self.fav_layout)
        for pid in self.favorites:
            self.fav_layout.addWidget(self._make_placeid_button(pid, self._on_favorite_clicked))
        self.fav_layout.addStretch(1)

    def _on_recent_clicked(self, place_id: str) -> None:
        self.PlaceID_search.setText(place_id)
        self.on_search_clicked()

    def _on_favorite_clicked(self, place_id: str) -> None:
        self.PlaceID_search.setText(place_id)
        self.on_search_clicked()

    def _show_library(self) -> None:
        actions = LibraryActions(
            listed=lambda: [*self.recent_ids, *self.favorites],
            favorites=self.favorites,
            name_of=self._library_name,
            on_open=self._on_recent_clicked,
            on_add=self._library_add,
            on_remove=self._library_remove,
        )
        LibraryDialog(self, actions).exec()

    def _library_name(self, place_id: str, callback: _PlaceNameCallback) -> None:
        if name := self._custom_names.get(place_id):
            callback(name)
        else:
            self._fetch_place_name(place_id, callback)

    def _library_add(self, text: str) -> str:
        place_id = self._extract_place_id(text)
        if not place_id.isdigit():
            return ''
        PLAYTIME.add(place_id)
        self.add_recent_place_id(place_id)
        return place_id

    def _library_remove(self, places: list[str]) -> None:
        self.recent_ids = [p for p in self.recent_ids if p not in places]
        self._save_settings()
        self._rebuild_recent_buttons()

    def add_recent_place_id(self, place_id: str) -> None:
        place_id = (place_id or '').strip()
        if not place_id.isdigit():
            return
        self.recent_ids = _with_recent_place(self.recent_ids, place_id)
        PLAYTIME.show([place_id])
        self._save_settings()
        self._rebuild_recent_buttons()

    def _update_favorite_btn(self) -> None:
        pid = self._extract_place_id(self.PlaceID_search.text())
        self.favorite_btn.setText(
            tr('ui.gui.subplace_joiner_tab.unfavorite')
            if pid in self.favorites
            else tr('ui.gui.subplace_joiner_tab.favorite')
        )

    def on_favorite_clicked(self) -> None:
        place_id = self._extract_place_id(self.PlaceID_search.text())
        if not place_id.isdigit():
            return
        if place_id in self.favorites:
            self.favorites.remove(place_id)
        else:
            self.favorites.insert(0, place_id)
            PLAYTIME.show([place_id])
        self._save_settings()
        self._rebuild_favorite_buttons()
        self._update_favorite_btn()

    # Search

    @staticmethod
    def _extract_place_id(text: str) -> str:
        """Extract numeric place ID from a raw ID or a Roblox game URL."""
        text = text.strip()
        if text.isdigit():
            return text
        # e.g. https://www.roblox.com/games/537413528/some-name
        try:
            parts = urlparse(text).path.strip('/').split('/')
        except ValueError:
            return text
        if 'games' not in parts:
            return text
        index = parts.index('games')
        candidate = parts[index + 1] if index + 1 < len(parts) else ''
        return candidate if candidate.isdigit() else text

    def on_search_clicked(self) -> None:
        place_id = self._extract_place_id(self.PlaceID_search.text())
        if not place_id.isdigit():
            log_buffer.log('subplace', 'Invalid Place ID')
            return
        self.PlaceID_search.setText(place_id)

        log_buffer.log('subplace', f'Searching for Place ID: {place_id}')
        self.add_recent_place_id(place_id)

        self._search_cancel_event.set()
        self.clear_results()
        self._card_by_place_id.clear()
        self._listed_places = []
        self._search_cancel_event = threading.Event()

        threading.Thread(
            target=self._search_worker,
            args=(place_id, self._search_cancel_event),
            daemon=True,
        ).start()

    def _fetch_asset_timestamps(
        self, place_id: int | str | None, cookie: str, cancel_event: threading.Event
    ) -> tuple[str | None, str | None]:
        delay = _SEARCH_RETRY_SECONDS
        for _ in range(_MAX_TIMESTAMP_TRIES):
            try:
                response = self._get(
                    f'https://economy.roblox.com/v2/assets/{place_id}/details',
                    cookies=_roblox_cookies(cookie),
                    timeout=10,
                )
                response.raise_for_status()
                payload: object = response.json()
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status not in {429, 500, 502, 503, 504}:
                    return None, None
                if cancel_event.wait(delay) or self._qt_destroyed:
                    return None, None
                delay = min(delay * 2, _MAX_SEARCH_RETRY_SECONDS)
                continue
            except requests.RequestException, TypeError, ValueError:
                return None, None
            if not isinstance(payload, dict):
                return None, None
            details = cast('dict[str, object]', payload)
            created = details.get('Created')
            updated = details.get('Updated')
            return (
                created if isinstance(created, str) else None,
                updated if isinstance(updated, str) else None,
            )
        return None, None

    def _load_timestamps(
        self, all_places: list[_PlaceRecord], cookie: str, cancel_event: threading.Event
    ) -> None:
        updated: list[_PlaceRecord] = []
        for i, p in enumerate(all_places):
            if cancel_event.is_set() or self._qt_destroyed:
                return
            p['created'], p['updated'] = self._fetch_asset_timestamps(
                p.get('id'), cookie, cancel_event
            )
            updated.append(p)
            if (i + 1) % 5 == 0 or i == len(all_places) - 1:
                pc: list[_CardUpdate] = [
                    (p['id'], p.get('created'), p.get('updated')) for p in updated.copy()
                ]
                self._on_main_guarded(lambda x=pc: self._update_cards(x), cancel_event)

    def _queue_thumbnail(
        self, place_id: int, image_bytes: bytes, cancel_event: threading.Event
    ) -> None:
        processed = preprocess_thumb_bytes(image_bytes, THUMB_WIDTH, THUMB_HEIGHT)
        if processed is None:
            return
        rgba, width, height = processed

        def apply_pix() -> None:
            card = self._card_by_place_id.get(place_id)
            if card is None:
                return
            image = QImage(rgba, width, height, QImage.Format.Format_RGBA8888)
            card.thumb_label.setPixmap(QPixmap.fromImage(image))
            card.thumb_label.setText('')
            card.thumb_label.setStyleSheet('background: transparent;')

        self._on_main_guarded(apply_pix, cancel_event)

    def _queue_default_thumbnails(
        self, place_ids: list[int | str], cancel_event: threading.Event
    ) -> None:
        fallback = _get_default_thumb_bytes()
        if fallback is None:
            return
        processed = preprocess_thumb_bytes(fallback, THUMB_WIDTH, THUMB_HEIGHT)
        if processed is None:
            return
        rgba, width, height = processed
        for place_id in place_ids:
            pid = int(place_id)

            def apply_fallback(pid: int = pid) -> None:
                card = self._card_by_place_id.get(pid)
                if card is None:
                    return
                image = QImage(rgba, width, height, QImage.Format.Format_RGBA8888)
                card.thumb_label.setPixmap(QPixmap.fromImage(image))
                card.thumb_label.setText('')
                card.thumb_label.setStyleSheet('background: transparent;')

            self._on_main_guarded(apply_fallback, cancel_event)

    def _load_thumbnails(
        self, all_places: list[_PlaceRecord], cancel_event: threading.Event
    ) -> None:
        batch_size = 100
        pending = [p for p in all_places if p.get('id')]
        for chunk_start in range(0, len(pending), batch_size):
            if cancel_event.is_set():
                return
            chunk = pending[chunk_start : chunk_start + batch_size]
            place_ids = [p['id'] for p in chunk]
            try:
                thumb_map = self._fetch_thumb_bytes_batch(place_ids)
            except (requests.RequestException, TypeError, ValueError) as exc:
                log_buffer.log('subplace', f'Batch thumbnail fetch failed: {exc}')
                thumb_map = {}
            for pid_val, img_bytes in thumb_map.items():
                if img_bytes:
                    self._queue_thumbnail(int(pid_val), img_bytes, cancel_event)
            missing_ids = [pid for pid in place_ids if not thumb_map.get(str(pid))]
            if missing_ids:
                self._queue_default_thumbnails(missing_ids, cancel_event)

    def _run_search(self, place_id: str, cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            return

        u = self._get(
            f'https://apis.roblox.com/universes/v1/places/{place_id}/universe',
            timeout=_SEARCH_TIMEOUT,
        )
        u.raise_for_status()
        universe_data = cast('_UniverseInfo', u.json())
        universe_id = universe_data.get('universeId')
        if not universe_id:
            msg = 'Invalid Place ID or universe not found'
            raise RuntimeError(msg)

        details = self._get(
            f'https://games.roblox.com/v1/games?universeIds={universe_id}',
            timeout=_SEARCH_TIMEOUT,
        )
        details.raise_for_status()
        details_data = cast('dict[str, object]', details.json())
        games_data = cast('list[_GameInfo]', details_data.get('data', []))
        root_place_id = cast(
            'int | str', games_data[0].get('rootPlaceId') if games_data else int(place_id)
        )

        all_places: list[_PlaceRecord] = []
        cursor: str | None = None
        seen: set[int | str | None] = set()

        while True:
            if cancel_event.is_set():
                return
            url = f'https://develop.roblox.com/v1/universes/{universe_id}/places?limit=100'
            if cursor:
                url += f'&cursor={cursor}'
            r = self._get(url, timeout=_SEARCH_TIMEOUT)
            r.raise_for_status()
            page_data = cast('dict[str, object]', r.json())
            batch = cast('list[_RawPlaceRecord]', page_data.get('data', []))
            if not batch:
                break
            for p in batch:
                pid = p.get('id')
                if pid in seen:
                    continue
                seen.add(pid)
                p['display_name'] = p.get('name') or f'Place {pid}'
                p['created'] = None
                p['updated'] = None
                p['is_root'] = int(cast('int | str', pid)) == int(root_place_id)
                all_places.append(cast('_PlaceRecord', p))
            cursor = cast('str | None', page_data.get('nextPageCursor'))
            if not cursor:
                break

        log_buffer.log('subplace', f'Found {len(all_places)} places')

        items: list[_CardItem] = [
            (
                p['display_name'],
                p.get('created'),
                p.get('updated'),
                p['id'],
                root_place_id,
            )
            for p in all_places
        ]
        self._on_main_guarded(lambda: self._add_new_cards(items), cancel_event)

        # Thumbnails need no login, so they don't wait for one to be found
        threading.Thread(
            target=self._load_thumbnails,
            args=(all_places, cancel_event),
            daemon=True,
        ).start()

        cookie = _get_roblosecurity(include_keychain_browsers=True) or ''
        threading.Thread(
            target=self._load_timestamps,
            args=(all_places, cookie, cancel_event),
            daemon=True,
        ).start()

    def _search_worker(self, place_id: str, cancel_event: threading.Event) -> None:
        """List a place's game, trying again until it loads or another search replaces it."""
        delay = _SEARCH_RETRY_SECONDS
        while not (cancel_event.is_set() or self._qt_destroyed):
            errors: list[Exception] = []
            _run_contained(lambda: self._run_search(place_id, cancel_event), errors.append)
            if not errors:
                return
            log_buffer.log('subplace', f'Search failed: {errors[0]}')
            if not _is_temporary_error(errors[0]):
                return
            cancel_event.wait(delay)
            delay = min(delay * 2, _MAX_SEARCH_RETRY_SECONDS)

    def _fetch_thumbnail_entries(self, url: str, attempt: int) -> list[_ThumbnailEntry] | None:
        try:
            response = self._get(url, timeout=15)
        except (requests.RequestException, TypeError, ValueError) as exc:
            log_buffer.log('subplace', f'Thumbnail batch failed (attempt {attempt + 1}): {exc}')
            return None
        if response.status_code == 429:
            log_buffer.log(
                'subplace',
                f'Thumbnail batch 429 rate-limited (attempt {attempt + 1}), retrying…',
            )
            return None
        try:
            response.raise_for_status()
            payload: object = response.json()
        except (requests.RequestException, TypeError, ValueError) as exc:
            log_buffer.log('subplace', f'Thumbnail batch failed (attempt {attempt + 1}): {exc}')
            return None
        if not isinstance(payload, dict):
            return None
        raw_entries = cast('dict[str, object]', payload).get('data', [])
        if not isinstance(raw_entries, list):
            return None
        entries = cast('list[object]', raw_entries)
        return [cast('_ThumbnailEntry', entry) for entry in entries if isinstance(entry, dict)]

    def _fetch_thumb_bytes_batch(self, place_ids: list[int | str]) -> dict[str, bytes]:
        """Fetch thumbnail image bytes for a batch of place IDs.

        Uses v1/places/gameicons with comma-separated IDs — more reliable than
        v1/batch which has a known bug returning placeholder images for game icons.

        Returns {str(place_id): bytes} for all successfully fetched entries.
        Already-cached entries are returned from cache without a network call.
        Retries the metadata request on 429/5xx and retries failed image downloads.
        """
        str_ids = [str(pid) for pid in place_ids]
        uncached = [sid for sid in str_ids if sid not in self.thumb_cache]
        result = {sid: self.thumb_cache[sid] for sid in str_ids if sid in self.thumb_cache}

        if not uncached:
            return result

        ids_param = ','.join(uncached)
        url = (
            f'https://thumbnails.roblox.com/v1/places/gameicons'
            f'?placeIds={ids_param}&size=512x512&format=Png'
        )

        entries: list[_ThumbnailEntry] = []
        for attempt in range(3):
            if attempt > 0:
                time.sleep(2**attempt)
            fetched_entries = self._fetch_thumbnail_entries(url, attempt)
            if fetched_entries is not None:
                entries = fetched_entries
                break

        # Collect image URLs to download
        to_download: dict[str, str] = {}  # sid → img_url
        for entry in entries:
            target_id = entry.get('targetId')
            img_url = entry.get('imageUrl')
            if target_id and img_url:
                to_download[str(target_id)] = img_url

        # Download image bytes; retry failures once
        failed: dict[str, str] = {}
        for sid, img_url in to_download.items():
            try:
                img_resp = self._get(img_url, timeout=10)
                img_resp.raise_for_status()
                img_bytes = img_resp.content
                self.thumb_cache[sid] = img_bytes
                result[sid] = img_bytes
            except requests.RequestException:
                failed[sid] = img_url

        if failed:
            time.sleep(1)
            for sid, img_url in failed.items():
                try:
                    img_resp = self._get(img_url, timeout=10)
                    img_resp.raise_for_status()
                    img_bytes = img_resp.content
                    self.thumb_cache[sid] = img_bytes
                    result[sid] = img_bytes
                except requests.RequestException as exc:
                    log_buffer.log('subplace', f'Thumbnail download failed for {sid}: {exc}')

        log_buffer.log(
            'subplace',
            f'Batch thumbs: {len(uncached)} requested, {len(entries)} returned, {len(result)} resolved',
        )
        return result

    # Cards

    def _add_new_cards(self, items: list[_CardItem]) -> None:
        added_any = False

        for item in items:
            if len(item) == 5:
                name, created, updated, pid, root = item
            elif len(item) == 4:
                name, created, updated, pid = item
                root = None
            else:
                name, created, updated = item
                pid = root = None

            # A search that is tried again lists the same places, and names repeat within a game
            if pid is not None and int(pid) in self._card_by_place_id:
                continue

            card = SubplaceGameCard(self.results_container)
            card.set_data(name=name, created=created or '', updated=updated or '')
            card.place_id = int(pid) if pid is not None else None
            card.is_root = bool(root is not None and pid is not None and int(pid) == int(root))
            card.created_iso = created
            card.updated_iso = updated

            if pid is not None:
                card.on_join(
                    lambda _, c=card, place_id=pid, root_id=root: self._join_place(
                        place_id, root_id, job_id=c.job_id_edit.get_job_id()
                    )
                )
                card.on_open(
                    lambda _, pid_val=pid: QDesktopServices.openUrl(
                        QUrl(f'https://www.roblox.com/games/{pid_val}')
                    )
                )
                card.on_fetch_jobs(lambda _, pid_val=pid, c=card: self._open_job_ids(pid_val, c))
            else:
                card.join_btn.setEnabled(False)
                card.fetch_jobs_btn.setEnabled(False)
                card.job_id_edit.setEnabled(False)
                card.join_btn.setToolTip(
                    tr('ui.gui.subplace_joiner_tab.join_unavailable_placeid_is_missing_for_this')
                )
                card.fetch_jobs_btn.setToolTip(
                    tr('ui.gui.subplace_joiner_tab.jobids_unavailable_placeid_is_missing_for_this')
                )
                log_buffer.log(
                    'subplace',
                    f'Card created without placeId; join disabled (name={name})',
                )

            self._cards.append(card)
            if pid is not None:
                self._card_by_place_id[int(pid)] = card
            added_any = True

        places = [str(item[3]) for item in items if len(item) > 3 and item[3] is not None]
        roots = {str(item[4]) for item in items if len(item) > 4}
        self._listed_places = sorted(places, key=lambda place: place not in roots)
        PLAYTIME.link(self._listed_places)
        # The place searched for may only now be known to belong to a removed game
        PLAYTIME.show(self.recent_ids)
        if added_any:
            self.apply_search_and_sort()

    def _update_cards(self, items: list[_CardUpdate]) -> None:
        for place_id, created, updated in items:
            card = self._card_by_place_id.get(int(place_id))
            if card is None:
                continue
            card.created_iso = created
            card.updated_iso = updated
            card.set_data(card.name_label.text(), _humanize_time(created), _humanize_time(updated))
        self.apply_search_and_sort()

    def clear_results(self) -> None:
        for card in self._cards:
            self.results_grid.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()

    def apply_search_and_sort(self) -> None:
        text = (self.search_input.text() or '').strip().lower()

        for card in self._cards:
            name = (card.name_label.text() or '').lower()
            pid = getattr(card, 'place_id', None)
            match = not text or (text in name) or (pid is not None and text in str(pid))
            card.setVisible(match)

        mode = str(self.sort_combo.currentData() or 'place_id_asc')

        # A card in a hidden tab is never visible, so ask whether it was filtered out
        visible = [c for c in self._cards if not c.isHidden()]

        def _iso_ts(iso: str | None) -> float:
            try:
                if not iso:
                    return float('-inf')
                return _dateutil_parser.isoparse(iso).timestamp()
            except TypeError, ValueError, OverflowError:
                return float('-inf')

        if mode.startswith('place_id_'):
            visible.sort(
                key=lambda c: getattr(c, 'place_id', 0) or 0,
                reverse=mode.endswith('_desc'),
            )
        elif mode.startswith('created_'):
            visible.sort(
                key=lambda c: _iso_ts(getattr(c, 'created_iso', None)),
                reverse=mode.endswith('_desc'),
            )
        elif mode.startswith('updated_'):
            visible.sort(
                key=lambda c: _iso_ts(getattr(c, 'updated_iso', None)),
                reverse=mode.endswith('_desc'),
            )

        self._cards = visible + [c for c in self._cards if c.isHidden()]
        self._place_cards(visible)

    def _get_cols(self) -> int:
        vp = self.results_scroll.viewport()
        available = vp.width() if vp else (self.width() - 30)
        margins = self.results_grid.contentsMargins()
        available -= margins.left() + margins.right()
        spacing = self.results_grid.spacing()
        return max(1, (available + spacing) // (_SUBPLACE_CARD_W + spacing))

    def _place_cards(self, visible: list[SubplaceGameCard]) -> None:
        for card in self._cards:
            self.results_grid.removeWidget(card)

        cols = self._get_cols()
        self._last_cols = cols
        for c in range(self.results_grid.columnCount() + 1):
            self.results_grid.setColumnStretch(c, 0)

        for i, card in enumerate(visible):
            self.results_grid.addWidget(
                card, i // cols, i % cols, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
            )

    def _on_resize_settled(self) -> None:
        cols = self._get_cols()
        if cols == self._last_cols:
            return
        self._place_cards([c for c in self._cards if not c.isHidden()])

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)

        # Nothing to lay out before the results grid is built
        if self._ui_ready:
            self._resize_timer.start(60)

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._cards:
            self.apply_search_and_sort()
        elif self.recent_ids and not self.PlaceID_search.text():
            # Pick up where the last session left off
            self.PlaceID_search.setText(self.recent_ids[0])
            self.on_search_clicked()

    # Join

    def _open_job_ids(self, place_id: int | str, card: SubplaceGameCard | None = None) -> None:
        pid = int(place_id)

        def _on_select(job_id: str) -> None:
            if card is not None:
                card.job_id_edit.set_job_id(job_id)

        def _on_cache_update(servers: list[_ServerInfo]) -> None:
            self._jobid_cache[pid] = servers

        dlg = JobIdDialog(
            place_id,
            on_select=_on_select,
            parent=self,
            cached_servers=self._jobid_cache.get(pid),
            on_cache_update=_on_cache_update,
        )
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()

    def _join_place(
        self, place_id: int | str, root_place_id: int | str | None = None, job_id: str = ''
    ) -> None:
        log_buffer.log(
            'subplace',
            f'Joining place ID: {place_id}' + (f' with jobId: {job_id}' if job_id else ''),
        )
        selected_cookie: str | None = None
        if self._rando_tab is not None:
            selected_account = getattr(self._rando_tab, 'selected_launch_account_cookie', None)
            if callable(selected_account):
                try:
                    value = selected_account()
                    if value is not None and not isinstance(value, str):
                        log_buffer.log(
                            'subplace', 'Selected account returned an invalid token type'
                        )
                        return
                    selected_cookie = value
                except ValueError as exc:
                    log_buffer.log('subplace', f'Cannot use selected account for join: {exc}')
                    return
        new_instance = (
            self._rando_tab is not None
            and self._rando_tab.is_multi_instance_enabled()
            and self._rando_tab.account_switched
        )
        if not self._join_lock.acquire(blocking=False):
            log_buffer.log('subplace', 'Another join is still being started')
            return

        # Roblox may take many seconds to answer, which must not freeze the window
        def _launch() -> None:
            try:
                self._launch_join(
                    place_id, root_place_id, job_id, selected_cookie, new_instance=new_instance
                )
            finally:
                self._join_lock.release()

        threading.Thread(target=_launch, daemon=True).start()

    def _launch_join(
        self,
        place_id: int | str,
        root_place_id: int | str | None,
        job_id: str,
        selected_cookie: str | None,
        *,
        new_instance: bool,
    ) -> None:
        # A join ticket signs the client in as this account, so only its own will do
        cookie = selected_cookie or _get_roblosecurity(selected_client_only=True)
        if root_place_id and int(place_id) != int(root_place_id):
            ok = self._join_root(root_place_id, cookie)
            log_buffer.log(
                'subplace',
                f'Pre-seed join {"succeeded" if ok else "failed"} for root {root_place_id}',
            )

        new_instance = new_instance and is_roblox_running()
        if new_instance and self._rando_tab is not None:
            log_buffer.log(
                'subplace',
                'Account switched + multi-instance on — launching new Roblox instance then joining',
            )
            self._rando_tab.close_singleton_event()

        self._arm_join(place_id, job_id)
        if not (new_instance or job_id or selected_cookie):
            log_buffer.log('subplace', f'Launching Roblox deeplink to placeId={place_id}')
            if not self._launch_roblox_uri(f'roblox://experiences/start?placeId={place_id}'):
                log_buffer.log('subplace', 'Failed to launch Roblox deeplink without elevation')
            return

        ticket = rando_stuff_tab.get_auth_ticket(cookie) if cookie else None
        if cookie is None or not ticket:
            log_buffer.log(
                'subplace',
                'Cannot join a specific job or selected account: auth ticket unavailable'
                if cookie
                else 'Cannot join a specific job or selected account without a login token',
            )
            return
        target = rando_stuff_tab.build_auth_ticket_place_uri(ticket, str(place_id), job_id=job_id)
        if sys.platform == 'darwin':
            launched = self._launch_roblox_uri(target, retry_cookie=cookie)
        else:
            launched = self._launch_roblox_uri(target)
        if not launched:
            log_buffer.log('subplace', 'Failed to launch authenticated Roblox join URI')

    def _launch_roblox_uri(self, target: str, *, retry_cookie: str | None = None) -> bool:
        """Launch user-requested joins with the active managed platform client."""
        if sys.platform == 'darwin':
            refresh = (
                (lambda: rando_stuff_tab.refresh_authenticated_launch_uri(target, retry_cookie))
                if retry_cookie is not None
                else None
            )
            try:
                self._invoker.call.emit(
                    lambda: macos_rosemary_launch.launch_from_feature(
                        self, target, refresh_launch_uri=refresh
                    )
                )
            except RuntimeError as exc:
                log_buffer.log('subplace', f'Could not queue managed Roblox launch: {exc}')
                return False
            return True
        return launch_as_standard_user(target)

    def _post_root_join(self, root_place_id: int | str, cookie: str) -> requests.Response:
        sess = self._new_session(cookie)
        payload = {
            'placeId': int(root_place_id),
            'isTeleport': True,
            'isImmersiveAdsTeleport': False,
            'gameJoinAttemptId': str(uuid.uuid4()),
        }
        join_url = f'{GAMEJOIN_ORIGIN}{JOIN_GAME}'
        return sess.post(
            join_url,
            json=payload,
            timeout=15,
            verify=self._request_verify(join_url),
        )

    def _join_root(self, root_place_id: int | str, cookie: str | None = None) -> bool:
        resolved_cookie = cookie if cookie is not None else _get_roblosecurity()
        if not resolved_cookie:
            return False
        try:
            response = self._post_root_join(root_place_id, resolved_cookie)
            payload: object = response.json() if response.status_code == 200 else None
        except (requests.RequestException, TypeError, ValueError) as exc:
            log_buffer.log('subplace', f'Pre-seed join error: {exc}')
            return False
        if not isinstance(payload, dict):
            return False
        return cast('dict[str, object]', payload).get('status') == 2

    def _new_session(self, cookie: str | None) -> requests.Session:
        sess = requests.Session()
        sess.trust_env = False
        sess.proxies = {}
        self._mount_hosts_origin(sess, f'{GAMEJOIN_ORIGIN}{JOIN_GAME}')
        self._mount_hosts_origin(sess, 'https://auth.roblox.com/v2/logout')
        sess.headers.update(
            {
                'User-Agent': 'Roblox/WinInet',
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'Referer': 'https://www.roblox.com/',
                'Origin': 'https://www.roblox.com',
            }
        )
        if cookie:
            sess.headers['Cookie'] = f'.ROBLOSECURITY={cookie};'
        try:
            r = sess.post('https://auth.roblox.com/v2/logout', timeout=10)
            token = r.headers.get('x-csrf-token') or r.headers.get('X-CSRF-TOKEN')
            if token:
                sess.headers['X-CSRF-TOKEN'] = token
        except requests.RequestException:
            pass
        return sess

    # HTTP helpers

    def _mount_hosts_origin(self, session: requests.Session, url: str) -> None:
        """Keep app-initiated HTTPS off the Roblox-only TLS splice listener."""
        host = (urlparse(url).hostname or '').strip().lower().rstrip('.')
        proxy_master = self._proxy_master
        if proxy_master is None or not proxy_master.hosts_intercepts_host(host):
            return
        address = proxy_master.hosts_upstream_ip(host)
        if address is None:
            message = f'Cannot contact {host}: no verified upstream address before hosts redirect'
            raise requests.exceptions.ConnectionError(message)
        session.mount(f'https://{host}/', VerifiedDirectHTTPSAdapter(host, address))

    def _request_verify(self, url: str) -> bool:
        # Hosts File interception uses TLS splicing, not Fleasion's leaf CA.
        # The pre-redirect upstream adapter retains the real server's normal
        # public-CA validation. No verify=False and no local proxy CA trust.
        del url
        return True

    def _get(
        self,
        url: str,
        timeout: float | tuple[float, float] = 10,
        headers: dict[str, str] | None = None,
        cookies: RequestsCookieJar | None = None,
    ) -> requests.Response:
        host = (urlparse(url).hostname or '').strip().lower().rstrip('.')
        proxy_master = self._proxy_master
        if proxy_master is None or not proxy_master.hosts_intercepts_host(host):
            return requests.get(
                url,
                timeout=timeout,
                proxies={},
                cookies=cookies,
                headers=headers,
                verify=True,
            )
        with requests.Session() as session:
            session.trust_env = False
            self._mount_hosts_origin(session, url)
            return session.get(url, timeout=timeout, cookies=cookies, headers=headers, verify=True)

    def _on_main(self, fn: _MainCallback) -> bool:
        if self._qt_destroyed:
            return False
        invoker = getattr(self, '_invoker', None)
        if invoker is None:
            return False
        try:
            invoker.call.emit(fn)
        except RuntimeError:
            self._qt_destroyed = True
            return False
        return True

    def _on_main_guarded(self, fn: _MainCallback, cancel_event: threading.Event) -> None:
        """Post fn to the main thread, but skip execution if cancel_event is set by then."""

        def wrapped() -> None:
            if not cancel_event.is_set():
                fn()

        self._on_main(wrapped)

    # Proxy interceptor hooks (called by ProxyMaster on gamejoin traffic)

    def _arm_join(self, place_id: int | str, job_id: str) -> None:
        """Turn the next join of this place into a teleport, for a limited time."""
        self._armed_join = _ArmedJoin(str(place_id), job_id, time.monotonic() + _ARMED_JOIN_SECONDS)
        self._on_main(self._join_notice.hide)

    def _armed_join_for(self, body: dict[str, object]) -> _ArmedJoin | None:
        """Return the armed join when this request is for its place."""
        armed = self._armed_join
        if armed is None:
            return None
        if time.monotonic() >= armed.expires_at:
            self._armed_join = None
            return None
        return armed if str(body.get('placeId')) == armed.place_id else None

    def request(self, flow: ProxyFlow) -> None:
        content_type = flow.request.headers.get('Content-Type', '').lower()
        if (
            urlparse(flow.request.pretty_url).path not in PUBLIC_JOIN_PATHS
            or 'application/json' not in content_type
        ):
            return
        body = join_request_body(flow)
        armed = self._armed_join_for(body)
        if armed is None:
            return
        if body.get('isTeleport') is not True:
            body['isTeleport'] = True
            log_buffer.log('subplace', 'Added isTeleport flag')
        if armed.job_id:
            body['gameId'] = armed.job_id
            flow.request.url = f'{GAMEJOIN_ORIGIN}{JOIN_GAME_INSTANCE}'
            log_buffer.log(
                'subplace',
                f'Redirecting to join-game-instance with jobId: {armed.job_id}',
            )
        flow.request.raw_content = json.dumps(body, separators=(',', ':')).encode()

    def response(self, flow: ProxyFlow) -> None:
        if ready_join_response(flow) is None:
            return
        if self._armed_join_for(join_request_body(flow)) is not None:
            self._armed_join = None
            self._on_main(self._join_notice.hide)

    def join_unreadable(self) -> None:
        """Say so when Fleasion could not read, and so not change, an armed join."""
        armed = self._armed_join
        if armed is None or time.monotonic() >= armed.expires_at:
            return

        # Roblox may still ask over another connection, so the join stays armed
        log_buffer.log('subplace', f'Could not change the join of place {armed.place_id}')
        self._on_main(self._join_notice.show)

    # Joined games

    def _follow_joined_games(self) -> None:
        """List the game joined while no tab was open, and each one joined from here on."""
        if self._proxy_master is None:
            return
        joined_games = self._proxy_master.joined_games
        joined_games.listener = self._on_game_joined
        if joined_games.unlisted:
            self._show_joined_place(JoinedPlace(joined_games.unlisted))
            joined_games.unlisted = ''

    def _on_game_joined(self, joined: JoinedPlace) -> bool:
        # Its places could not be grouped when they were listed if none had been played
        if joined.place_id in self._listed_places:
            PLAYTIME.link(self._listed_places)
        # Joined from its card, so its game is already in the recents
        if self._armed_join_for({'placeId': joined.place_id}) is not None:
            return True
        return self._on_main(lambda: self._show_joined_place(joined))

    def _show_joined_place(self, joined: JoinedPlace) -> None:
        """Add a joined game to the recents and list its places."""
        if int(joined.place_id) not in self._card_by_place_id:
            self.PlaceID_search.setText(joined.place_id)
            self.on_search_clicked()
        elif not joined.teleported:
            # Its game is already listed, so reloading would only lose the scroll position
            self.add_recent_place_id(joined.place_id)
