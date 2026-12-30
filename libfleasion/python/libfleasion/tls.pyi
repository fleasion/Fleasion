"""TLS record protection for the splice proxy, given traffic secrets that were recovered from the client.

Nothing here performs a handshake: `HandshakeMessages`, `ClientHello` and
`ServerHello` only read the clear handshake the proxy relays.
"""

from typing import ClassVar, Final, Self, final

from ._tls_protocols import RecordCipher as RecordCipher

__all__ = [
    'MAX_CIPHERTEXT',
    'MAX_PLAINTEXT',
    'TLS12_SUITES',
    'TLS13_SUITES',
    'AuthenticationError',
    'ClientHello',
    'DecryptedRecord',
    'EncryptedRecordFramer',
    'HandshakeMessage',
    'HandshakeMessages',
    'RecordCipher',
    'ServerHello',
    'Tls12Keys',
    'Tls12RecordCipher',
    'Tls13RecordCipher',
    'Tls13RecordSession',
    'TlsRecordError',
    'TrafficKeys',
    'derive_tls12_keys',
    'expand_label',
]

MAX_PLAINTEXT: Final[int]
"""The most content one TLS record may carry, 2**14 bytes."""

MAX_CIPHERTEXT: Final[int]
"""The most ciphertext one TLS 1.3 record may carry, `MAX_PLAINTEXT` plus 256 bytes."""

TLS13_SUITES: Final[tuple[int, int, int]]
"""The IANA numbers of the supported TLS 1.3 cipher suites: AES-128-GCM, AES-256-GCM and ChaCha20-Poly1305."""

TLS12_SUITES: Final[tuple[int, int, int, int, int, int, int, int]]
"""The IANA numbers of the supported TLS 1.2 ECDHE and RSA AES-GCM cipher suites."""

class TlsRecordError(ValueError):
    """A record cannot be framed, authenticated or decoded safely."""

class AuthenticationError(TlsRecordError):
    """A record failed AEAD authentication with these keys."""

def expand_label(
    secret: bytes, label: bytes, length: int, hash_name: str, context: bytes = b''
) -> bytes:
    """Derive key material with RFC 8446 HKDF-Expand-Label.

    Parameters
    ----------
    secret
        The secret to expand.
    label
        The label without its `tls13 ` prefix, such as `b'key'`.
    length
        How many bytes to derive.
    hash_name
        `'sha384'` for SHA-384; anything else uses SHA-256.
    context
        The hash context, empty by default.

    Returns
    -------
    bytes
        `length` bytes of key material.

    Raises
    ------
    ValueError
        If `length` or the label is too long for HKDF.
    """

def derive_tls12_keys(
    master: bytes, cipher: int, client_random: bytes, server_random: bytes
) -> Tls12Keys:
    """Derive TLS 1.2 AES-GCM write keys from a master secret.

    Parameters
    ----------
    master
        The 48-byte master secret.
    cipher
        The IANA number of a suite in `TLS12_SUITES`.
    client_random, server_random
        The 32-byte hello randoms.

    Returns
    -------
    Tls12Keys
        Both sides' write keys and 4-byte fixed write IVs.

    Raises
    ------
    ValueError
        If the suite is unsupported or an input has the wrong length.
    """

@final
class Tls12Keys:
    """The write keys and fixed write IVs of both sides of a TLS 1.2 connection.

    Compares equal to another set with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @property
    def client_key(self) -> bytes:
        """The key the client encrypts with."""
    @property
    def server_key(self) -> bytes:
        """The key the server encrypts with."""
    @property
    def client_iv(self) -> bytes:
        """The client's 4-byte fixed write IV."""
    @property
    def server_iv(self) -> bytes:
        """The server's 4-byte fixed write IV."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class TrafficKeys:
    """Symmetric TLS 1.3 traffic keys for one direction of a relayed connection.

    Lenient by design: it checks authentication and the inner content type,
    but leaves record framing and post-handshake messages to the caller.
    Satisfies `RecordCipher`.

    Parameters
    ----------
    secret
        The traffic secret.
    cipher
        The IANA number of a suite in `TLS13_SUITES`.

    Raises
    ------
    ValueError
        If the suite is unsupported.
    """

    def __new__(cls, secret: bytes, cipher: int) -> Self: ...
    @property
    def cipher(self) -> int:
        """The IANA number of the cipher suite."""
    @property
    def secret(self) -> bytes:
        """The current traffic secret, which changes on `update`."""
    @property
    def iv(self) -> bytes:
        """The static IV that each record's nonce is derived from."""
    @property
    def sequence(self) -> int:
        """The sequence number of the next record."""
    @sequence.setter
    def sequence(self, value: int) -> None: ...
    def decrypt(self, record: bytes) -> DecryptedRecord:
        """Authenticate and decrypt one framed record.

        Post-handshake messages are left to the caller, so
        `DecryptedRecord.key_update_requested` is always False.

        Raises
        ------
        AuthenticationError
            If the record fails authentication; the sequence does not advance.
        TlsRecordError
            If the inner content type is invalid.
        """
    def encrypt(self, content: bytes, content_type: int = 23, padding: int = 0) -> bytes:
        """Encrypt content into one framed application data record.

        Raises
        ------
        TlsRecordError
            If the content and padding exceed `MAX_PLAINTEXT`, or the
            sequence number is exhausted.
        """
    def update(self) -> None:
        """Move to the next traffic secret, as after a KeyUpdate."""

@final
class DecryptedRecord:
    """One decrypted TLS record.

    Compares equal to another record with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(
        cls, content_type: int, content: bytes, key_update_requested: bool = False
    ) -> Self: ...
    @property
    def content_type(self) -> int:
        """The inner content type."""
    @property
    def content(self) -> bytes:
        """The content without its content type and padding."""
    @property
    def key_update_requested(self) -> bool:
        """Whether this record held a KeyUpdate asking the peer to update too."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class EncryptedRecordFramer:
    """Splits a TCP byte stream into complete TLS 1.3 encrypted records."""

    def __new__(cls) -> Self: ...
    @property
    def buffered_bytes(self) -> int:
        """Bytes held back until the rest of their record arrives."""
    def feed(self, data: bytes) -> list[bytes]:
        """Add received bytes and return every record they complete.

        Raises
        ------
        TlsRecordError
            If a header is malformed, which fails the framer for good.
        """
    def finish(self) -> None:
        """Reject a record cut off by the end of the stream.

        Raises
        ------
        TlsRecordError
            If a partial record is buffered.
        """

@final
class Tls13RecordCipher:
    """One direction of TLS 1.3 application traffic, failing closed.

    It tracks its own sequence numbers and KeyUpdate generations, reassembles
    NewSessionTicket messages and rejects anything else after the handshake.
    After any error it refuses further records. Satisfies `RecordCipher`.

    Parameters
    ----------
    traffic_secret
        An authenticated application traffic secret for this direction, as
        long as the suite's hash.
    suite
        The IANA number of a suite in `TLS13_SUITES`.

    Raises
    ------
    ValueError
        If the suite is unsupported or the secret has the wrong length.
    """

    def __new__(cls, traffic_secret: bytes, suite: int) -> Self: ...
    @property
    def cipher(self) -> int:
        """The IANA number of the cipher suite."""
    @property
    def generation(self) -> int:
        """How many KeyUpdates this direction has gone through."""
    @property
    def failed(self) -> bool:
        """Whether an error has ended this direction."""
    @property
    def sequence(self) -> int:
        """The sequence number of the next record, below 2**64."""
    @sequence.setter
    def sequence(self, value: int) -> None: ...
    def encrypt(self, content: bytes, content_type: int = 23, padding: int = 0) -> bytes:
        """Encrypt one record.

        Raises
        ------
        ValueError
            If the content type is unknown, handshake or alert content is
            empty, an alert is not two bytes, or the record is too long.
        TlsRecordError
            If the direction has failed or its sequence is exhausted.
        """
    def encrypt_application(self, content: bytes) -> bytes:
        """Split a message into application data records, as large as allowed.

        Empty content gives one empty record.
        """
    def decrypt(self, record: bytes) -> DecryptedRecord:
        """Authenticate and decrypt one complete record.

        A received KeyUpdate moves this direction to its next generation.

        Raises
        ------
        AuthenticationError
            If the record fails authentication.
        TlsRecordError
            If the record is malformed or the direction has failed. Either
            error fails the direction.
        """
    def finish(self) -> None:
        """Reject a post-handshake message left unfinished at the end of the stream."""
    def send_key_update(self, *, request_peer_update: bool = False) -> bytes:
        """Send a KeyUpdate, then move to the next generation."""

@final
class Tls13RecordSession:
    """A duplex TLS 1.3 application epoch with independent traffic keys.

    The two secrets must be opposite directions of one authenticated
    session; this neither negotiates nor authenticates TLS. Any error ends
    the whole session.

    Parameters
    ----------
    inbound_secret, outbound_secret
        The receiving and sending traffic secrets.
    suite
        The IANA number of a suite in `TLS13_SUITES`.
    """

    def __new__(cls, *, inbound_secret: bytes, outbound_secret: bytes, suite: int) -> Self: ...
    @property
    def inbound(self) -> Tls13RecordCipher:
        """The receiving direction."""
    @property
    def outbound(self) -> Tls13RecordCipher:
        """The sending direction."""
    @property
    def key_update_response_pending(self) -> bool:
        """Whether the peer asked for a KeyUpdate that has not been sent yet."""
    @property
    def inbound_closed(self) -> bool:
        """Whether the peer has sent close_notify."""
    @property
    def outbound_closed(self) -> bool:
        """Whether close_notify has been sent."""
    @property
    def failed(self) -> bool:
        """Whether an error has ended the session."""
    def receive(self, chunk: bytes) -> list[DecryptedRecord]:
        """Feed received bytes and decrypt every record they complete.

        Raises
        ------
        TlsRecordError
            On malformed or unauthenticated records, a fatal alert, or data
            after close_notify.
        """
    def send_application(self, data: bytes) -> bytes:
        """Encrypt application data, refused while a KeyUpdate response is owed."""
    def send_key_update(self, *, request_peer_update: bool = False) -> bytes:
        """Send a KeyUpdate, which also answers one the peer asked for."""
    def send_close_notify(self) -> bytes:
        """Close the sending direction with an authenticated close_notify."""
    def finish(self) -> None:
        """Reject a truncated record or message at the end of the stream."""

@final
class Tls12RecordCipher:
    """One direction of TLS 1.2 AES-GCM records, with its own sequence number.

    Outgoing records use explicit nonces from a random starting point, so
    forwarding changed plaintext never reuses the original sender's nonces.
    Satisfies `RecordCipher`.

    Parameters
    ----------
    key
        The write key, as long as the suite's AES key.
    iv
        The 4-byte fixed write IV.
    cipher
        The IANA number of a suite in `TLS12_SUITES`.
    sequence
        The sequence number of the next record.

    Raises
    ------
    ValueError
        If the suite is unsupported or the key or IV has the wrong length.
    """

    def __new__(cls, key: bytes, iv: bytes, cipher: int, *, sequence: int = 0) -> Self: ...
    @property
    def cipher(self) -> int:
        """The IANA number of the cipher suite."""
    @property
    def sequence(self) -> int:
        """The sequence number of the next record, below 2**64."""
    @sequence.setter
    def sequence(self, value: int) -> None: ...
    def decrypt(self, record: bytes) -> DecryptedRecord:
        """Authenticate one record and advance the sequence number.

        Raises
        ------
        AuthenticationError
            If the record fails authentication.
        TlsRecordError
            If the record header or length is invalid.
        """
    def encrypt(self, content: bytes, content_type: int = 23, padding: int = 0) -> bytes:
        """Encrypt one record with a fresh explicit nonce.

        Raises
        ------
        TlsRecordError
            If `padding` is not zero, the content is too long, or the content
            type is not alert, handshake or application data.
        """

@final
class HandshakeMessage:
    """One complete handshake message.

    Compares equal to another message with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, kind: int, body: bytes) -> Self: ...
    @property
    def kind(self) -> int:
        """The handshake type, such as 1 for ClientHello or 24 for KeyUpdate."""
    @property
    def body(self) -> bytes:
        """The message body, without its four-byte header."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class HandshakeMessages:
    """Reassembles TLS handshake messages fragmented across records."""

    def __new__(cls) -> Self: ...
    @property
    def buffered_bytes(self) -> int:
        """Bytes held back until the rest of their message arrives."""
    def feed(self, content: bytes) -> list[HandshakeMessage]:
        """Add a handshake record's body and return each message it completes.

        Raises
        ------
        TlsRecordError
            If more than 1 MiB is buffered.
        """

@final
class ClientHello:
    """A ClientHello's random and server name.

    Compares equal to another hello with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @staticmethod
    def parse(body: bytes) -> ClientHello:
        """Read a ClientHello message body.

        Raises
        ------
        TlsRecordError
            If the body is too short for its random.
        """
    @property
    def random(self) -> bytes:
        """The 32-byte client random."""
    @property
    def server_name(self) -> str | None:
        """The DNS host name from SNI in lowercase without a trailing dot.

        `None` without an ASCII one, or when it is empty.
        """
    def __eq__(self, other: object, /) -> bool: ...

@final
class ServerHello:
    """A ServerHello's random and chosen cipher suite.

    Compares equal to another hello with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @staticmethod
    def parse(body: bytes) -> ServerHello:
        """Read a ServerHello message body.

        Raises
        ------
        TlsRecordError
            If the body is too short for its random or cipher suite.
        """
    @property
    def random(self) -> bytes:
        """The 32-byte server random."""
    @property
    def cipher(self) -> int:
        """The IANA number of the chosen cipher suite."""
    def __eq__(self, other: object, /) -> bool: ...
