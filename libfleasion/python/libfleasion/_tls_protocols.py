"""The contract every record cipher shares, re-exported by ``libfleasion.tls``.

This mirrors the Rust ``RecordCipher`` trait. ``tls.TrafficKeys``,
``tls.Tls12RecordCipher`` and ``tls.Tls13RecordCipher`` all satisfy it, so code
that only encrypts and decrypts one direction of records takes any of them. It
is runtime checkable, so ``isinstance`` works on it too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from .tls import DecryptedRecord

__all__ = ['RecordCipher']


@runtime_checkable
class RecordCipher(Protocol):
    """One direction of protected TLS records."""

    __module__ = 'libfleasion.tls'

    @property
    def cipher(self) -> int:
        """The IANA number of the cipher suite."""
        ...

    @property
    def sequence(self) -> int:
        """The sequence number of the next record."""
        ...

    @sequence.setter
    def sequence(self, value: int) -> None: ...

    def encrypt(self, content: bytes, content_type: int = 23, padding: int = 0) -> bytes:
        """Encrypt content of `content_type` into one framed record.

        `padding` zero bytes are added where the version allows them.
        """
        ...

    def decrypt(self, record: bytes) -> DecryptedRecord:
        """Authenticate and decrypt one framed record, then advance the sequence number."""
        ...
