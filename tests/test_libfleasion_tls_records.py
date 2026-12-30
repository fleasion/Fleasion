"""TLS 1.3 application record conformance with public and synthetic test inputs."""

from __future__ import annotations

import itertools

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from libfleasion.tls import (
    MAX_PLAINTEXT,
    TLS13_SUITES,
    EncryptedRecordFramer,
    Tls13RecordCipher,
    Tls13RecordSession,
    TlsRecordError,
    TrafficKeys,
    expand_label,
)

_TEST_SECRET_256 = bytes(range(32))
_TEST_SECRET_384 = bytes(range(48))


@pytest.mark.parametrize('sequence', [0, 1, 255, 256, (1 << 64) - 1])
def test_tls13_nonce_matches_bytewise_xor(sequence: int) -> None:
    keys = TrafficKeys(_TEST_SECRET_256, 0x1301)
    cipher = Tls13RecordCipher(_TEST_SECRET_256, 0x1301)
    keys.sequence = cipher.sequence = sequence
    counter = sequence.to_bytes(12, 'big')
    nonce = bytes(a ^ b for a, b in zip(keys.iv, counter, strict=True))
    aead = AESGCM(expand_label(_TEST_SECRET_256, b'key', 16, 'sha256'))
    for record in (keys.encrypt(b'data'), cipher.encrypt(b'data')):
        assert aead.decrypt(nonce, record[5:], record[:5]) == b'data\x17'


def test_tls13_sequence_is_exhausted_after_the_last_record() -> None:
    cipher = Tls13RecordCipher(_TEST_SECRET_256, 0x1301)
    cipher.sequence = (1 << 64) - 1
    cipher.encrypt(b'last')
    with pytest.raises(TlsRecordError, match='exhausted'):
        cipher.encrypt(b'one more')
    with pytest.raises(OverflowError):
        cipher.sequence = 1 << 64


def _pair(suite: int) -> tuple[Tls13RecordCipher, Tls13RecordCipher]:
    secret = _TEST_SECRET_384 if suite == 0x1302 else _TEST_SECRET_256
    return Tls13RecordCipher(secret, suite), Tls13RecordCipher(secret, suite)


@pytest.mark.parametrize('suite', list(TLS13_SUITES))
def test_roundtrip_across_cipher_suites(suite: int) -> None:
    sender, receiver = _pair(suite)
    for data in (b'', b'hello', bytes(range(256)) * 4):
        encrypted = sender.encrypt(data, padding=12)
        assert encrypted[:3] == b'\x17\x03\x03'
        assert encrypted[5:] != data
        decrypted = receiver.decrypt(encrypted)
        assert decrypted.content_type == 23
        assert decrypted.content == data
    assert sender.sequence == receiver.sequence == 3


def test_rfc8448_client_application_key_and_iv() -> None:
    # RFC 8448 section 3: client application-data traffic secret and expand values
    traffic_secret = bytes.fromhex(
        '9e40646ce79a7f9dc05af8889bce6552875afa0b06df0087f792ebb7c17504a5'
    )
    assert expand_label(traffic_secret, b'key', 16, 'sha256') == bytes.fromhex(
        '17422dda596ed5d9acd890e3c63f5051'
    )
    assert expand_label(traffic_secret, b'iv', 12, 'sha256') == bytes.fromhex(
        '5b78923dee08579033e523d9'
    )
    assert TrafficKeys(traffic_secret, 0x1301).iv == bytes.fromhex('5b78923dee08579033e523d9')


@pytest.mark.parametrize('suite', list(TLS13_SUITES))
def test_tcp_framer_handles_every_split_position(suite: int) -> None:
    sender, _receiver = _pair(suite)
    first = sender.encrypt(b'one')
    second = sender.encrypt(b'two', padding=17)
    combined = first + second
    for split in range(len(combined) + 1):
        framer = EncryptedRecordFramer()
        records = framer.feed(combined[:split]) + framer.feed(combined[split:])
        assert records == [first, second]
        assert framer.buffered_bytes == 0
        framer.finish()


def test_arbitrary_tcp_fragmentation_reassembles_ordered_records() -> None:
    sender, receiver = _pair(0x1302)
    payloads = [bytes([n]) * (n * 13) for n in range(1, 16)]
    wire = b''.join(sender.encrypt(payload) for payload in payloads)
    framer = EncryptedRecordFramer()
    results: list[bytes] = []
    sizes = itertools.cycle((1, 2, 7, 19, 3, 41, 5))
    position = 0
    while position < len(wire):
        width = next(sizes)
        results.extend(framer.feed(wire[position : position + width]))
        position += width
    assert [receiver.decrypt(record).content for record in results] == payloads
    framer.finish()


def test_large_application_data_splits_on_record_boundary() -> None:
    sender, receiver = _pair(0x1301)
    original = b'abcd' * 20000
    wire = sender.encrypt_application(original)
    records = EncryptedRecordFramer().feed(wire)
    assert len(records) == 5
    assert b''.join(receiver.decrypt(record).content for record in records) == original


def test_tampered_ciphertext_fails_closed_and_never_advances() -> None:
    sender, receiver = _pair(0x1303)
    record = sender.encrypt(b'authentic')
    tampered = bytearray(record)
    tampered[-1] ^= 1
    with pytest.raises(TlsRecordError, match='authentication'):
        receiver.decrypt(bytes(tampered))
    assert receiver.sequence == 0
    assert receiver.failed
    with pytest.raises(TlsRecordError, match='cannot be reused'):
        receiver.decrypt(record)


def test_distinct_traffic_secrets_cannot_decrypt_same_record() -> None:
    sender, _receiver = _pair(0x1301)
    receiver = Tls13RecordCipher(b'x' * 32, 0x1301)
    with pytest.raises(TlsRecordError, match='authentication'):
        receiver.decrypt(sender.encrypt(b'private'))


def test_replayed_tls_record_is_rejected() -> None:
    sender, receiver = _pair(0x1301)
    record = sender.encrypt(b'first')
    assert receiver.decrypt(record).content == b'first'
    with pytest.raises(TlsRecordError, match='authentication'):
        receiver.decrypt(record)


@pytest.mark.parametrize('mutated', [b'\x16', b'\x15', b'\x14'])
def test_non_application_outer_type_rejected(mutated: bytes) -> None:
    sender, receiver = _pair(0x1301)
    record = sender.encrypt(b'ciphertext')
    malformed = mutated + record[1:]
    with pytest.raises(TlsRecordError, match='framing'):
        receiver.decrypt(malformed)
    with pytest.raises(TlsRecordError, match='header'):
        EncryptedRecordFramer().feed(malformed)


def test_invalid_legacy_version_and_length_are_rejected() -> None:
    sender, receiver = _pair(0x1301)
    record = bytearray(sender.encrypt(b'test'))
    record[2] ^= 1
    with pytest.raises(TlsRecordError, match='framing'):
        receiver.decrypt(bytes(record))
    too_large = b'\x17\x03\x03\xff\xff'
    framer = EncryptedRecordFramer()
    with pytest.raises(TlsRecordError, match='header'):
        framer.feed(too_large)
    with pytest.raises(TlsRecordError, match='cannot be reused'):
        framer.feed(sender.encrypt(b'next'))


def test_partial_record_is_rejected_at_eof() -> None:
    sender, _receiver = _pair(0x1301)
    wire = sender.encrypt(b'longer-data')
    framer = EncryptedRecordFramer()
    assert framer.feed(wire[:-2]) == []
    with pytest.raises(TlsRecordError, match='truncated'):
        framer.finish()


def test_traffic_secret_wrong_length_fails_early() -> None:
    with pytest.raises(ValueError, match='hash length'):
        Tls13RecordCipher(b'bad', 0x1302)


def test_body_padding_and_maximum_length_validation() -> None:
    sender, receiver = _pair(0x1301)
    record = sender.encrypt(b'content', padding=255)
    assert receiver.decrypt(record).content == b'content'
    with pytest.raises(ValueError, match='length'):
        sender.encrypt(b'x' * ((1 << 14) + 1))
    with pytest.raises(ValueError, match='length'):
        sender.encrypt(b'', padding=256)


@pytest.mark.parametrize('suite', list(TLS13_SUITES))
def test_post_handshake_key_update_resets_record_sequence(suite: int) -> None:
    sender, receiver = _pair(suite)
    first = sender.encrypt(b'epoch-0')
    assert receiver.decrypt(first).content == b'epoch-0'
    update = sender.send_key_update()
    assert sender.generation == 1 and sender.sequence == 0
    result = receiver.decrypt(update)
    assert result.content_type == 22
    assert result.content == b'\x18\x00\x00\x01\x00'
    assert receiver.generation == 1 and receiver.sequence == 0
    second = sender.encrypt(b'epoch-1')
    assert receiver.decrypt(second).content == b'epoch-1'
    assert sender.sequence == receiver.sequence == 1


def test_key_update_request_requires_response_before_new_application_data() -> None:
    outbound, inbound = _pair(0x1301)
    message = outbound.send_key_update(request_peer_update=True)
    decoded = inbound.decrypt(message)
    assert decoded.content.endswith(b'\x01')
    assert decoded.key_update_requested
    # The response belongs to the endpoint's independent sending direction
    response_sender = Tls13RecordCipher(b'z' * 32, 0x1301)
    update = response_sender.send_key_update()
    assert response_sender.generation == 1
    assert len(update) > 20


def test_unsupported_post_handshake_message_fails_closed() -> None:
    sender, receiver = _pair(0x1301)
    record = sender.encrypt(b'\x04\x00\x00\x00', content_type=22)
    with pytest.raises(TlsRecordError, match='NewSessionTicket'):
        receiver.decrypt(record)
    assert receiver.failed


def test_invalid_key_update_byte_fails_closed() -> None:
    sender, receiver = _pair(0x1301)
    record = sender.encrypt(b'\x18\x00\x00\x01\x02', content_type=22)
    with pytest.raises(TlsRecordError, match='KeyUpdate request byte'):
        receiver.decrypt(record)
    assert receiver.failed


def test_duplex_key_update_response_uses_opposite_direction() -> None:
    suite = 0x1301
    client_secret, server_secret = b'c' * 32, b's' * 32
    client = Tls13RecordSession(
        inbound_secret=server_secret, outbound_secret=client_secret, suite=suite
    )
    server = Tls13RecordSession(
        inbound_secret=client_secret, outbound_secret=server_secret, suite=suite
    )
    wire = client.send_application(b'hello')
    assert [item.content for item in server.receive(wire)] == [b'hello']
    key_update = client.send_key_update(request_peer_update=True)
    assert server.receive(key_update)[0].content == b'\x18\x00\x00\x01\x01'
    assert server.key_update_response_pending
    with pytest.raises(TlsRecordError, match='KeyUpdate'):
        server.send_application(b'not yet')
    with pytest.raises(TlsRecordError, match='must not request'):
        server.send_key_update(request_peer_update=True)
    response = server.send_key_update()
    assert not server.key_update_response_pending
    assert client.receive(response)[0].content == b'\x18\x00\x00\x01\x00'
    assert client.inbound.generation == client.outbound.generation == 1
    assert server.inbound.generation == server.outbound.generation == 1
    assert [item.content for item in client.receive(server.send_application(b'back'))] == [b'back']
    assert [item.content for item in server.receive(client.send_application(b'forward'))] == [
        b'forward'
    ]
    client.finish()
    server.finish()


def test_maximum_tls_plaintext_record_is_supported_without_padding() -> None:
    sender, receiver = _pair(0x1301)
    data = b'a' * (1 << 14)
    wire = sender.encrypt(data)
    assert len(wire) == 5 + len(data) + 1 + 16
    assert receiver.decrypt(wire).content == data
    with pytest.raises(ValueError, match='length'):
        sender.encrypt(data, padding=1)


@pytest.mark.parametrize('padding', [MAX_PLAINTEXT, 2**64 - 1])
def test_traffic_keys_reject_padding_past_the_record_limit(padding: int) -> None:
    keys = TrafficKeys(bytes(32), 0x1301)
    with pytest.raises(TlsRecordError, match='record size limit'):
        keys.encrypt(b'x', padding=padding)
    assert keys.sequence == 0


def test_received_key_update_is_independent_of_outbound_secret() -> None:
    inbound_secret = b'i' * 32
    outbound_secret = b'o' * 32
    session = Tls13RecordSession(
        inbound_secret=inbound_secret,
        outbound_secret=outbound_secret,
        suite=0x1301,
    )
    sender = Tls13RecordCipher(inbound_secret, 0x1301)
    session.receive(sender.send_key_update())
    assert session.inbound.generation == 1
    assert session.outbound.generation == 0
    assert not session.key_update_response_pending
    assert session.outbound.sequence == 0


def test_record_session_rejects_truncated_ciphertext_on_finish() -> None:
    sender = Tls13RecordCipher(_TEST_SECRET_256, 0x1301)
    session = Tls13RecordSession(
        inbound_secret=_TEST_SECRET_256,
        outbound_secret=b'o' * 32,
        suite=0x1301,
    )
    record = sender.encrypt(b'record-cut')
    assert session.receive(record[:-1]) == []
    with pytest.raises(TlsRecordError, match='truncated'):
        session.finish()
