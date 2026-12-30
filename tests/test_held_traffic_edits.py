"""What the Proxy tab sends when held traffic is forwarded from its text boxes."""

from __future__ import annotations

import gzip
import os

import pytest

from fleasion.proxy.inspection.preview import PREVIEW_CAPTURE_CAP, capture_preview
from fleasion.proxy.inspection.traffic import TrafficInspector
from fleasion.proxy.types import Direction, InterceptAction

_PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(256)) * 4
_JSON = b'{"name": "caf\xc3\xa9\xc2\xa0bar", "line": "a\xe2\x80\xa8b"}'


def _response(body: bytes, *headers: bytes) -> bytes:
    lines = (b'HTTP/1.1 200 OK', b'Content-Length: ' + str(len(body)).encode(), *headers)
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


def _chunked(body: bytes) -> bytes:
    head = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n'
    return head + f'{len(body):x}'.encode() + b'\r\n' + body + b'\r\n0\r\n\r\n'


def _text_box(text: str) -> str:
    """What a Qt text box returns after the text was put in it."""
    text = text.replace('\r\n', '\n').replace('\xa0', ' ')
    for separator in ('\r', '\u2028', '\u2029'):
        text = text.replace(separator, '\n')
    return text


def _forward(wire: bytes, edit: tuple[str, str] | None = None) -> bytes:
    """Hold a response, show it like the GUI does, and forward the text box."""
    inspector = TrafficInspector()
    entry = inspector.record('fts.rbxcdn.com', 443, 'GET', '/asset', intercepted=True)
    entry['response_raw'] = bytearray(wire[:PREVIEW_CAPTURE_CAP])
    pending = inspector.hold(entry, Direction.RESPONSE, wire)

    # The GUI reads a snapshot of the row, not the live one
    text = _text_box(inspector.response_preview(inspector.entries()[0]))
    if edit is not None:
        assert edit[0] in text
        text = text.replace(*edit)
    assert inspector.submit(entry['id'], Direction.RESPONSE, InterceptAction.FORWARD, text)
    return bytes(pending.data)


@pytest.mark.parametrize(
    'wire',
    [
        _response(_PNG, b'Content-Type: image/png'),
        _response(gzip.compress(_JSON), b'Content-Encoding: gzip'),
        _response(_JSON, b'Content-Type: application/json'),
        _response(b'one\r\ntwo\rthree'),
        _response(os.urandom(PREVIEW_CAPTURE_CAP + 1000)),
        _response(b'text ' * PREVIEW_CAPTURE_CAP),
        _chunked(_PNG),
        _response(b''),
    ],
    ids=['image', 'gzip', 'json', 'newlines', 'large', 'large-text', 'chunked', 'empty'],
)
def test_untouched_traffic_is_forwarded_byte_for_byte(wire: bytes) -> None:
    assert _forward(wire) == wire


@pytest.mark.parametrize(
    ('wire', 'framing'),
    [
        (_response(_PNG, b'X-Test: old'), b'content-length: 1032'),
        (
            _response(gzip.compress(_JSON, mtime=0), b'X-Test: old', b'Content-Encoding: gzip'),
            b'content-encoding: gzip',
        ),
        (
            _chunked(_PNG).replace(b'\r\n\r\n', b'\r\nX-Test: old\r\n\r\n', 1),
            b'transfer-encoding: chunked',
        ),
    ],
    ids=['image', 'gzip', 'chunked'],
)
def test_editing_only_the_headers_keeps_the_body(wire: bytes, framing: bytes) -> None:
    sent = _forward(wire, ('X-Test: old', 'X-Test: new'))
    head, _, body = sent.partition(b'\r\n\r\n')

    assert b'X-Test: new' in head
    assert framing in head.lower().split(b'\r\n')
    assert body == wire.partition(b'\r\n\r\n')[2]


def test_an_edited_body_is_sent_plain() -> None:
    wire = _response(gzip.compress(b'original text'), b'Content-Encoding: gzip')
    sent = _forward(wire, ('original', 'edited'))
    assert sent == b'HTTP/1.1 200 OK\r\ncontent-length: 11\r\n\r\nedited text'


def test_a_request_is_kept_whole_too() -> None:
    inspector = TrafficInspector()
    entry = inspector.record('assetdelivery.roblox.com', 443, 'POST', '/v1', intercepted=True)
    head = b'POST /v1 HTTP/1.1\r\nHost: assetdelivery.roblox.com\r\n'
    wire = head + b'Content-Length: ' + str(len(_PNG)).encode() + b'\r\n\r\n' + _PNG
    entry['request_raw'] = capture_preview(wire, b'')
    pending = inspector.hold(entry, Direction.REQUEST, wire)
    text = _text_box(inspector.request_preview(inspector.entries()[0]))

    assert inspector.submit(entry['id'], Direction.REQUEST, InterceptAction.FORWARD, text)
    assert bytes(pending.data) == wire
