"""The clear TLS handshake the splice proxy relays: message framing and hellos."""

from __future__ import annotations

import pickle

import pytest

from libfleasion.tls import ClientHello, HandshakeMessage, HandshakeMessages, ServerHello, TlsRecordError


def _client_hello(server_name: bytes | None) -> bytes:
    extensions = b'\x00\x17\x00\x00'
    if server_name is not None:
        names = b'\x00' + len(server_name).to_bytes(2, 'big') + server_name
        value = len(names).to_bytes(2, 'big') + names
        extensions += b'\x00\x00' + len(value).to_bytes(2, 'big') + value
    return (
        b'\x03\x03' + bytes(range(32)) + b'\x00' + b'\x00\x02\x13\x01' + b'\x01\x00'
        + len(extensions).to_bytes(2, 'big') + extensions
    )


def test_client_hello_server_name_is_normalized() -> None:
    hello = ClientHello.parse(_client_hello(b'Assetdelivery.Roblox.com.'))
    assert hello.random == bytes(range(32))
    assert hello.server_name == 'assetdelivery.roblox.com'
    assert repr(hello) == "ClientHello(server_name='assetdelivery.roblox.com')"
    assert hello == ClientHello.parse(_client_hello(b'assetdelivery.roblox.com'))
    assert ClientHello.parse(_client_hello(None)).server_name is None
    assert ClientHello.parse(_client_hello('café'.encode())).server_name is None
    assert ClientHello.parse(_client_hello(b'')).server_name is None
    with pytest.raises(TlsRecordError, match='Truncated TLS hello'):
        ClientHello.parse(b'\x03\x03')


def test_server_hello_cipher_and_random() -> None:
    body = b'\x03\x03' + b'\x09' * 32 + b'\x01\xaa' + b'\x13\x03' + b'\x00'
    hello = ServerHello.parse(body)
    assert (hello.random, hello.cipher) == (b'\x09' * 32, 0x1303)
    assert repr(hello) == 'ServerHello(cipher=0x1303)'
    with pytest.raises(TlsRecordError, match='cipher suite'):
        ServerHello.parse(body[:37])


def test_handshake_messages_span_records() -> None:
    messages = HandshakeMessages()
    assert messages.feed(b'\x01\x00\x00\x03ab') == []
    assert messages.buffered_bytes == 6
    assert messages.feed(b'c\x14\x00\x00\x00') == [HandshakeMessage(1, b'abc'), HandshakeMessage(20, b'')]
    with pytest.raises(TlsRecordError, match='buffer limit'):
        messages.feed(bytes(1024 * 1024 + 1))


def test_handshake_messages_are_named_values() -> None:
    message = HandshakeMessage(24, b'\x01')
    assert (message.kind, message.body) == (24, b'\x01')
    assert repr(message) == 'HandshakeMessage(kind=24, body=<1 bytes>)'
    assert pickle.loads(pickle.dumps(message)) == message
