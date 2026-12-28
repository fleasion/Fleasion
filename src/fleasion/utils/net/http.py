"""Small urllib helpers for verified HTTPS downloads."""

from __future__ import annotations

import http.client
import shutil
import socket
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from typing import TYPE_CHECKING

import certifi

from fleasion import __version__
from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from pathlib import Path

_USER_AGENT = f'Fleasion/{__version__}'


def _validate_http_url(url: str) -> None:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in {'http', 'https'}:
        msg = f'Unsupported URL scheme: {scheme or "missing"}'
        raise ValueError(msg)


def _log_http(message: str) -> None:
    log_buffer.log('HTTP', message)


def create_ssl_context() -> ssl.SSLContext:
    """Build a client context that trusts the system's roots and certifi's bundle.

    Windows fills its root store lazily: a root arrives the first time Windows
    itself builds a chain through it, and Python's `ssl` reads only the roots
    already there. On a fresh or LTSC install, Roblox's Sectigo chain can end
    at a root, USERTrust RSA, that the store does not hold yet, so every
    verified connection to Roblox fails. certifi's bundle covers those roots.
    The system's roots stay, for corporate and antivirus roots certifi lacks.

    Returns
    -------
    ssl.SSLContext
        A new context, which verifies certificates and hostnames, for the
        caller to configure.
    """
    context = ssl.create_default_context()
    try:
        context.load_verify_locations(cafile=certifi.where())
    except (OSError, ssl.SSLError) as exc:
        _log_http(f'Could not load the certifi root bundle: {exc}')
    return context


@lru_cache(maxsize=1)
def shared_ssl_context() -> ssl.SSLContext:
    """Return the verified context shared by callers that never change it.

    Building one parses certifi's bundle, which takes several milliseconds, so
    callers that only wrap sockets with it share this one. Callers that set
    ALPN, or hand it to urllib3, which may turn off its hostname check, build
    their own with `create_ssl_context`.
    """
    return create_ssl_context()


@lru_cache(maxsize=1)
def _shared_tls12_context() -> ssl.SSLContext:
    """The context for retrying a download whose TLS 1.3 records failed."""
    context = create_ssl_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    return context


def _is_tls_record_layer_error(exc: BaseException) -> bool:
    text = str(exc).upper()
    return 'RECORD_LAYER_FAILURE' in text or 'RECORD LAYER FAILURE' in text


def _request(
    url: str, headers: dict[str, str], *, method: str | None = None
) -> urllib.request.Request:
    _validate_http_url(url)
    return urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage] - scheme validated above
        url,
        headers=headers,
        method=method,
    )


def _configure_connection_socket(
    sock: socket.socket,
    timeout: object,
    source_address: tuple[str, int] | None,
) -> None:
    if timeout is None:
        sock.settimeout(None)
    elif isinstance(timeout, int | float):
        sock.settimeout(float(timeout))
    if source_address:
        sock.bind(source_address)


def _create_connection_ipv4_first(
    address: tuple[str, int],
    timeout: object,
    source_address: tuple[str, int] | None,
) -> socket.socket:
    """Connect using IPv4 candidates before IPv6 while retaining IPv6 fallback."""
    host, port = address
    addrinfos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    addrinfos.sort(key=lambda result: result[0] != socket.AF_INET)

    last_exc: OSError | None = None
    for family, socktype, proto, _canonname, sockaddr in addrinfos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype, proto)
            _configure_connection_socket(sock, timeout, source_address)
            sock.connect(sockaddr)
        except OSError as exc:
            last_exc = exc
            if sock is not None:
                sock.close()
        else:
            return sock

    if last_exc is not None:
        raise last_exc
    msg = 'getaddrinfo returned an empty list'
    raise OSError(msg)


class _IPv4FirstHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self._create_connection = _create_connection_ipv4_first
        super().connect()


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        self._create_connection = _create_connection_ipv4_first
        super().connect()


class _IPv4FirstHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_IPv4FirstHTTPConnection, req)


class _IPv4FirstHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, *, context: ssl.SSLContext | None) -> None:
        super().__init__(context=context)
        # The base class keeps it as _context, which typeshed does not declare
        self._ipv4_context = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_IPv4FirstHTTPSConnection, req, context=self._ipv4_context)


def _urlopen(
    req: urllib.request.Request,
    *,
    timeout: int,
    context: ssl.SSLContext | None = None,
) -> http.client.HTTPResponse:
    _validate_http_url(req.full_url)
    opener = urllib.request.build_opener(
        _IPv4FirstHTTPHandler(),
        _IPv4FirstHTTPSHandler(context=context),
    )
    return opener.open(req, timeout=timeout)


def _open_verified(
    req: urllib.request.Request,
    url: str,
    timeout: int,
):
    try:
        return _urlopen(req, timeout=timeout, context=shared_ssl_context())
    except urllib.error.URLError as exc:
        if not url.lower().startswith('https://') or not _is_tls_record_layer_error(exc):
            raise
        _log_http(f'TLS record layer failure for {url}; retrying with TLS 1.2')
        return _urlopen(req, timeout=timeout, context=_shared_tls12_context())


def http_get(url: str, timeout: int = 15, headers: dict[str, str] | None = None) -> bytes:
    _validate_http_url(url)
    request_headers = {'User-Agent': _USER_AGENT}
    if headers:
        request_headers.update(headers)
    req = _request(url, request_headers)

    with _open_verified(req, url, timeout) as resp:
        return resp.read()


def http_head_status(url: str, timeout: int = 15, headers: dict[str, str] | None = None) -> int:
    _validate_http_url(url)
    request_headers = {'User-Agent': _USER_AGENT}
    if headers:
        request_headers.update(headers)
    req = _request(url, request_headers, method='HEAD')

    with _open_verified(req, url, timeout) as resp:
        return resp.status


def http_download_to(
    url: str,
    dest: Path,
    timeout: int = 15,
    headers: dict[str, str] | None = None,
) -> None:
    _validate_http_url(url)
    request_headers = {'User-Agent': _USER_AGENT}
    if headers:
        request_headers.update(headers)
    req = _request(url, request_headers)

    try:
        with _open_verified(req, url, timeout) as resp, dest.open('wb') as out:
            shutil.copyfileobj(resp, out)

            # A connection that closes early ends the copy without an error
            if resp.length:
                msg = f'the connection closed {resp.length} bytes early'
                raise OSError(msg)
    except (http.client.HTTPException, OSError) as exc:
        _curl_download_to(url, dest, timeout, request_headers, exc)


def _curl_download_to(
    url: str,
    dest: Path,
    timeout: int,
    headers: dict[str, str],
    original_exc: Exception,
) -> None:
    _validate_http_url(url)
    curl = shutil.which('curl')
    if curl is None:
        raise original_exc

    _log_http(f'urllib download failed for {url}; retrying with curl')
    tmp = dest.with_name(f'{dest.name}.download')
    # Like urllib's timeout, the limits cover connecting and stalling, so a large
    # download may take as long as it needs
    timeout_seconds = str(max(1, int(timeout)))
    cmd = [
        curl,
        '--fail',
        '--location',
        '--silent',
        '--show-error',
        '--connect-timeout',
        timeout_seconds,
        '--speed-limit',
        '1',
        '--speed-time',
        timeout_seconds,
        '--output',
        str(tmp),
    ]
    for key, value in headers.items():
        if key.lower() == 'user-agent':
            cmd.extend(['--user-agent', value])
        else:
            cmd.extend(['--header', f'{key}: {value}'])
    cmd.extend(['--', url])

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            text=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()
            raise RuntimeError(detail or f'curl exited with code {result.returncode}')
        tmp.replace(dest)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        tmp.unlink(missing_ok=True)
        msg = f'urllib download failed: {original_exc}; curl fallback failed: {exc}'
        raise RuntimeError(msg) from original_exc
