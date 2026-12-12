"""Every TLS record cipher satisfies the shared `RecordCipher` contract."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from libfleasion.tls import (
    DecryptedRecord,
    RecordCipher,
    Tls12Keys,
    Tls12RecordCipher,
    Tls13RecordCipher,
    TrafficKeys,
    derive_tls12_keys,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_SECRET = bytes(range(32))
_KEYS = derive_tls12_keys(bytes(48), 0xC02F, bytes(32), bytes(range(32)))

_CIPHERS: dict[str, Callable[[], RecordCipher]] = {
    'TrafficKeys': lambda: TrafficKeys(_SECRET, 0x1301),
    'Tls13RecordCipher': lambda: Tls13RecordCipher(_SECRET, 0x1301),
    'Tls12RecordCipher': lambda: Tls12RecordCipher(_KEYS.client_key, _KEYS.client_iv, 0xC02F),
}


@pytest.mark.parametrize('make', _CIPHERS.values(), ids=_CIPHERS.keys())
def test_cipher_satisfies_record_cipher(make: Callable[[], RecordCipher]) -> None:
    sender, receiver = make(), make()
    assert isinstance(sender, RecordCipher)
    assert sender.cipher == receiver.cipher

    for content in (b'first', b'second'):
        decrypted = receiver.decrypt(sender.encrypt(content))
        assert decrypted == DecryptedRecord(23, content)
    assert sender.sequence == receiver.sequence == 2

    # Taking over partway through
    sender.sequence = receiver.sequence = 7
    assert receiver.decrypt(sender.encrypt(b'later', 23, 0)).content == b'later'
    assert receiver.sequence == 8


def test_record_cipher_rejects_other_objects() -> None:
    assert not isinstance(b'record', RecordCipher)
    assert not isinstance(_KEYS, RecordCipher)


def test_tls12_keys_are_named_values() -> None:
    again = derive_tls12_keys(bytes(48), 0xC02F, bytes(32), bytes(range(32)))
    assert isinstance(_KEYS, Tls12Keys)
    assert again == _KEYS
    assert (len(_KEYS.client_key), len(_KEYS.client_iv)) == (16, 4)
    assert _KEYS.client_key != _KEYS.server_key
    # Key material stays out of the repr
    assert _KEYS.client_key.hex() not in repr(_KEYS)
