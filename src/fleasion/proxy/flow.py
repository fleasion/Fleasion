"""The small mitmproxy-style flow object handed to module interceptors."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, cast
from urllib.parse import urlparse

from .errors import run_isolated

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonValue

    from .http.message import Headers
    from .types import ModuleInterceptor

log = logging.getLogger(__name__)


class FlowHeaders:
    """Case-insensitive header access with text keys and values."""

    def __init__(self, headers: Headers) -> None:
        self._headers: Headers = {name.lower(): value for name, value in headers.items()}

    @staticmethod
    def _key(name: str) -> bytes:
        return name.lower().encode('ascii', errors='replace')

    def get(self, key: str, default: str = '') -> str:
        value = self._headers.get(self._key(key))
        return default if value is None else value.decode('ascii', errors='replace')

    def __getitem__(self, key: str) -> str:
        return self._headers[self._key(key)].decode('ascii', errors='replace')

    def __setitem__(self, key: str, value: str | bytes) -> None:
        encoded = value.encode('ascii', errors='replace') if isinstance(value, str) else value
        self._headers[self._key(key)] = encoded

    def to_bytes_dict(self) -> Headers:
        return dict(self._headers)


class FlowRequest:
    """The request half of a flow. Interceptors may change its URL path and body."""

    def __init__(self, first_line: bytes, headers: Headers, body: bytes, host: str) -> None:
        parts = first_line.split(b' ', 2)
        self._method: bytes = parts[0] if parts else b'POST'
        self._original_path = parts[1].decode('ascii', errors='replace') if len(parts) > 1 else '/'
        self._path = self._original_path
        self._host = host
        self._body = body
        self.headers = FlowHeaders(headers)

    @property
    def content(self) -> bytes:
        return self._body

    @property
    def raw_content(self) -> bytes:
        return self._body

    @raw_content.setter
    def raw_content(self, value: bytes) -> None:
        self._body = value

    @property
    def pretty_url(self) -> str:
        return f'https://{self._host}{self._path}'

    @property
    def url(self) -> str:
        return f'https://{self._host}{self._path}'

    @url.setter
    def url(self, value: str) -> None:
        self._path = urlparse(value).path

    def get_modified_first_line(self, original: bytes) -> bytes:
        """Return *original* pointed at the path an interceptor chose, if it chose one."""
        if self._path == self._original_path:
            return original
        parts = original.split(b' ', 2)
        if len(parts) < 3:
            return original
        return parts[0] + b' ' + self._path.encode('ascii') + b' ' + parts[2]


class FlowResponse:
    """The response half of a flow. Interceptors replace ``content`` to rewrite it."""

    def __init__(self, status_line: bytes, body: bytes) -> None:
        parts = status_line.split(b' ', 2)
        try:
            self.status_code = int(parts[1])
        except IndexError, ValueError:
            self.status_code = 200
        self.content = body

    def json(self) -> JsonValue:
        return cast('JsonValue', json.loads(self.content))


class ProxyFlow:
    """One intercepted exchange, as module interceptors see it.

    A request hook may set ``drop_request`` to answer locally with
    ``drop_status_code`` and ``drop_body`` instead of contacting Roblox.
    """

    def __init__(self, first_line: bytes, headers: Headers, body: bytes, host: str) -> None:
        self.request = FlowRequest(first_line, headers, body, host)
        self.response: FlowResponse | None = None
        self.drop_request = False
        self.drop_status_code = 204
        self.drop_body = b''


def response_after_hooks(flow: ProxyFlow) -> FlowResponse | None:
    """Read the response back after interceptors ran.

    Interceptors may have replaced or cleared it, which a type checker cannot
    see through the call, so the read goes through this function.
    """
    return flow.response


def call_interceptor(interceptor: ModuleInterceptor, flow: ProxyFlow, *, response: bool) -> None:
    """Run one interceptor hook, logging instead of raising when it fails."""
    stage = 'response' if response else 'request'
    callback = interceptor.response if response else interceptor.request
    run_isolated(
        lambda: callback(flow),
        lambda exc: log.debug('Module interceptor %s error: %s', stage, exc),
    )
