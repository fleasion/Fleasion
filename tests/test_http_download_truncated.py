"""A download that ends early is an error, never a short file."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING

import pytest

from fleasion.utils.net import http

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class _Handler(BaseHTTPRequestHandler):
    """Sends 100 bytes, and promises more for every path but /whole."""

    protocol_version = 'HTTP/1.1'

    def do_GET(self) -> None:
        self.close_connection = True
        self.send_response(200)
        if self.path == '/chunked':
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            self.wfile.write(b'3e8\r\n' + b'x' * 100)
            return
        self.send_header('Content-Length', '100' if self.path == '/whole' else '1000')
        self.end_headers()
        self.wfile.write(b'x' * 100)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def server() -> Iterator[str]:
    with HTTPServer(('127.0.0.1', 0), _Handler) as listener:
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        yield f'http://127.0.0.1:{listener.server_port}'
        listener.shutdown()


def test_a_short_download_raises(
    server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    http.http_download_to(f'{server}/whole', tmp_path / 'whole')
    assert (tmp_path / 'whole').stat().st_size == 100

    with pytest.raises(RuntimeError, match='closed 900 bytes early'):
        http.http_download_to(f'{server}/short', tmp_path / 'short')

    with pytest.raises(RuntimeError, match='IncompleteRead'):
        http.http_download_to(f'{server}/chunked', tmp_path / 'chunked')

    # Without curl there is no second try
    monkeypatch.setattr(http.shutil, 'which', lambda _name: None)
    with pytest.raises(OSError, match='closed 900 bytes early'):
        http.http_download_to(f'{server}/short', tmp_path / 'short')
