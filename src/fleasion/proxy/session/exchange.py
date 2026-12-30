"""One request and its response as they move through a session."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING

from fleasion.proxy.http.message import keep_alive, request_target

if TYPE_CHECKING:
    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.http.message import Headers, HttpBody, HttpHead
    from fleasion.proxy.types import ProxyRequestLogEntry

NO_REPLACEMENTS: ReplacementMaps = ({}, set(), {}, {})


class Verdict(Enum):
    """What the session does with a request after a feature prepared it."""

    FORWARD = auto()
    """Carry on, and eventually send the request upstream."""

    ANSWERED = auto()
    """A local response was sent. Continue if the request allows keep-alive."""

    CLOSE = auto()
    """End the session."""


@dataclass(slots=True)
class UpstreamResponse:
    """The response Roblox sent, and what the features turned it into.

    Attributes
    ----------
    head, body : HttpHead, HttpBody
        The response exactly as read.
    headers : Headers
        The headers to send, which features may replace.
    payload : bytes
        The body to send. Still encoded unless ``modified`` is set.
    modified : bool
        Whether a feature rewrote the body, which is then sent re-framed.
    content_encoding : bytes | None
        The encoding of a rewritten body, kept only for ``dcz`` ClientSettings.
    local_answer : bytes | None
        A complete response sent instead, such as a redirect to a filtered CDN
        replacement or an error for a removed animation.
    """

    head: HttpHead
    body: HttpBody
    status: int
    has_body: bool
    close_delimited: bool
    headers: Headers = field(init=False)
    payload: bytes = field(init=False)
    modified: bool = False
    content_encoding: bytes | None = None
    local_answer: bytes | None = None

    def __post_init__(self) -> None:
        self.headers = self.head.headers
        self.payload = self.body.payload

    @property
    def first_line(self) -> bytes:
        return self.head.first_line

    @property
    def is_success(self) -> bool:
        return 200 <= self.status < 300

    @property
    def outgoing_encoding(self) -> bytes | None:
        """The encoding to declare for a re-framed body."""
        # The proxy cannot decode every encoding, and those bodies are still compressed
        if self.payload == self.body.payload:
            return self.headers.get(b'content-encoding')
        return self.content_encoding

    def replace_payload(self, payload: bytes) -> None:
        """Send *payload* instead, as a plain body with fresh framing."""
        self.payload = payload
        self.modified = True


@dataclass(slots=True)
class Exchange:
    """A request as features see it, plus the upstream response once there is one.

    Features rewrite the request by replacing ``head`` and ``body`` before it
    is forwarded, or adjust only what is sent upstream through
    ``upstream_first_line``, ``upstream_headers`` and ``outgoing``.
    """

    host: str
    head: HttpHead
    body: HttpBody
    sent_continue: bool
    """Whether the proxy already answered ``Expect: 100-continue`` itself."""

    # The request as it arrived, before any feature touched it
    original_head_wire: bytes = field(init=False)
    original_body_wire: bytes = field(init=False)
    had_trailers: bool = field(init=False)

    # Per-request context shared between features
    log_entry: ProxyRequestLogEntry | None = None
    replacements: ReplacementMaps = NO_REPLACEMENTS

    # What is sent upstream. ``outgoing`` replaces the default re-framing entirely
    upstream_first_line: bytes = field(init=False)
    upstream_headers: Headers = field(init=False)
    outgoing: bytes | None = None

    response: UpstreamResponse | None = None

    def __post_init__(self) -> None:
        self.original_head_wire = self.head.wire
        self.original_body_wire = self.body.wire
        self.had_trailers = self.body.has_trailers
        self.upstream_first_line = self.head.first_line
        self.upstream_headers = self.head.headers

    @property
    def first_line(self) -> bytes:
        return self.head.first_line

    @property
    def headers(self) -> Headers:
        return self.head.headers

    @property
    def method(self) -> str:
        return request_target(self.head.first_line)[0]

    @property
    def path(self) -> str:
        return request_target(self.head.first_line)[1]

    @property
    def keep_alive(self) -> bool:
        return keep_alive(self.head.first_line, self.head.headers)

    @property
    def wire(self) -> bytes:
        """The current request exactly as framed, for byte-preserving forwards."""
        return self.head.wire + self.body.wire

    def replace_request(self, head: HttpHead, body: HttpBody) -> None:
        """Adopt a rewritten request, which is then also what goes upstream."""
        self.head = head
        self.body = body
        self.upstream_first_line = head.first_line
        self.upstream_headers = head.headers

    def require_response(self) -> UpstreamResponse:
        if self.response is None:
            msg = 'The exchange has no upstream response yet'
            raise RuntimeError(msg)
        return self.response
