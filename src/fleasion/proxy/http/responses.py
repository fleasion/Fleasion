"""Builders for the HTTP/1 messages the proxy writes itself."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .message import Headers

# Headers that only describe one connection and never travel past the proxy
_HOP_BY_HOP = frozenset(
    {
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
        b'transfer-encoding',
    }
)

# A rewritten body invalidates its framing, encoding and anything signed over it
_STALE_AFTER_RESPONSE_EDIT = _HOP_BY_HOP | {
    b'content-length',
    b'content-encoding',
    b'content-md5',
    b'etag',
    b'x-signature-ed25519',
}
_STALE_AFTER_REQUEST_EDIT = _HOP_BY_HOP | {b'content-length', b'content-encoding'}

_LOCAL_REASONS = {
    200: 'OK',
    204: 'No Content',
    400: 'Bad Request',
    403: 'Forbidden',
    404: 'Not Found',
    405: 'Method Not Allowed',
    410: 'Gone',
    413: 'Content Too Large',
    500: 'Internal Server Error',
}
_PROXY_ERROR_REASONS = {
    400: 'Bad Request',
    403: 'Forbidden',
    404: 'Not Found',
    502: 'Bad Gateway',
    503: 'Service Unavailable',
    504: 'Gateway Timeout',
}


def _join(first_line: bytes, header_lines: list[bytes], body: bytes) -> bytes:
    return b'\r\n'.join((first_line, *header_lines)) + b'\r\n\r\n' + body


def _kept_headers(headers: Headers, dropped: frozenset[bytes]) -> list[bytes]:
    return [name + b': ' + value for name, value in headers.items() if name not in dropped]


def _content_length(body: bytes) -> bytes:
    return b'content-length: ' + str(len(body)).encode()


#
# Rewritten messages
#


def modified_response(
    status_line: bytes,
    headers: Headers,
    body: bytes,
    content_encoding: bytes | None = None,
) -> bytes:
    """Build a response carrying a rewritten body with an explicit length.

    Rewritten bodies are normally sent without a content encoding. A ``dcz``
    ClientSettings body keeps its encoding, because the client advertised the
    shared dictionary it was compressed with.
    """
    lines = _kept_headers(headers, _STALE_AFTER_RESPONSE_EDIT)
    if content_encoding is not None:
        lines.append(b'content-encoding: ' + content_encoding)
    lines.append(_content_length(body))
    return _join(status_line, lines, body)


def modified_request(
    request_line: bytes, headers: Headers, body: bytes, content_encoding: bytes | None = None
) -> bytes:
    """Build a request carrying a rewritten body, uncompressed unless an encoding is named."""
    lines = _kept_headers(headers, _STALE_AFTER_REQUEST_EDIT)
    if content_encoding is not None:
        lines.append(b'content-encoding: ' + content_encoding)
    lines.append(_content_length(body))
    return _join(request_line, lines, body)


#
# Re-framed messages
#


def reassembled_response(
    status_line: bytes,
    headers: Headers,
    body: bytes,
    *,
    bodyless: bool = False,
) -> bytes:
    """Rebuild a response around its original, already dechunked body.

    The content encoding is preserved. Chunked framing becomes a Content-Length.
    """
    lines = _kept_headers(headers, _HOP_BY_HOP)
    if not bodyless and b'content-length' not in headers:
        lines.append(_content_length(body))
    return _join(status_line, lines, body)


def reassembled_request(request_line: bytes, headers: Headers, body: bytes) -> bytes:
    """Rebuild a request around its original, already dechunked body.

    A bodyless request only gets ``Content-Length: 0`` if it was framed to
    begin with, which keeps the request shape the client chose.
    """
    lines = _kept_headers(headers, _HOP_BY_HOP | {b'content-length'})
    had_body_framing = b'content-length' in headers or b'transfer-encoding' in headers
    if body or had_body_framing:
        lines.append(_content_length(body))
    return _join(request_line, lines, body)


#
# Answers the proxy gives on its own
#


def local_response(status_code: int = 204, body: bytes = b'') -> bytes:
    """Answer the client directly, with an optional JSON body."""
    reason = _LOCAL_REASONS.get(status_code, 'OK')
    status_line = f'HTTP/1.1 {status_code} {reason}\r\n'.encode('ascii')
    if not body:
        return status_line + b'Content-Length: 0\r\nConnection: keep-alive\r\n\r\n'
    return (
        status_line
        + b'Content-Type: application/json\r\n'
        + f'Content-Length: {len(body)}\r\n'.encode('ascii')
        + b'Connection: keep-alive\r\n\r\n'
        + body
    )


def redirect_response(target_url: str) -> bytes:
    """Send the client to *target_url* with a 302."""
    return (
        b'HTTP/1.1 302 Found\r\nLocation: '
        + target_url.encode()
        + b'\r\nContent-Length: 0\r\nConnection: keep-alive\r\n\r\n'
    )


def proxy_error_response(status_code: int, message: str) -> bytes:
    """Explain a proxy-side failure in plain text and close the connection."""
    reason = _PROXY_ERROR_REASONS.get(status_code, 'Proxy Error')
    body = message.encode('utf-8', errors='replace')
    return (
        f'HTTP/1.1 {status_code} {reason}\r\n'
        'Content-Type: text/plain; charset=utf-8\r\n'
        f'Content-Length: {len(body)}\r\n'
        'Connection: close\r\n'
        '\r\n'
    ).encode('ascii') + body
