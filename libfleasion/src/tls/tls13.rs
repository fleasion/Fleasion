//! TLS 1.3 application records: the lenient [`TrafficKeys`] the splice proxy
//! relays with, and the strict [`Tls13RecordCipher`] record layer

use pyo3::prelude::*;

use super::{
    AeadKind, CONTENT_ALERT, CONTENT_APPLICATION, CONTENT_HANDSHAKE, HEADER_SIZE, HashAlgorithm,
    LEGACY_VERSION, MAX_CIPHERTEXT, MAX_PLAINTEXT, NONCE_SIZE, RecordAead, TAG_SIZE, TlsError,
    expand_label, invalid, record_header,
};

/// Every TLS 1.3 cipher suite these records support
pub const TLS13_SUITES: (u16, u16, u16) = (0x1301, 0x1302, 0x1303);

/// The largest inner plaintext: content plus its content type byte
const MAX_INNER: usize = MAX_PLAINTEXT + 1;
const KEY_UPDATE: u8 = 24;
const KEY_UPDATE_HEADER: [u8; 4] = [KEY_UPDATE, 0, 0, 1];
const NEW_SESSION_TICKET: u8 = 4;
const MAX_POST_HANDSHAKE_MESSAGE: usize = 256 * 1024;
const MAX_TICKET_LIFETIME: u32 = 604_800;
const CLOSE_NOTIFY: [u8; 2] = [1, 0];

/// A TLS 1.3 cipher suite
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Tls13Suite {
    Aes128GcmSha256,
    Aes256GcmSha384,
    ChaCha20Poly1305Sha256,
}

impl Tls13Suite {
    fn from_id(id: u16) -> Result<Self, TlsError> {
        return match id {
            0x1301 => Ok(Self::Aes128GcmSha256),
            0x1302 => Ok(Self::Aes256GcmSha384),
            0x1303 => Ok(Self::ChaCha20Poly1305Sha256),
            _ => Err(TlsError::Invalid(format!(
                "unsupported TLS 1.3 cipher suite 0x{id:04x}"
            ))),
        };
    }

    const fn id(self) -> u16 {
        match self {
            Self::Aes128GcmSha256 => 0x1301,
            Self::Aes256GcmSha384 => 0x1302,
            Self::ChaCha20Poly1305Sha256 => 0x1303,
        }
    }

    const fn hash(self) -> HashAlgorithm {
        match self {
            Self::Aes256GcmSha384 => HashAlgorithm::Sha384,
            Self::Aes128GcmSha256 | Self::ChaCha20Poly1305Sha256 => HashAlgorithm::Sha256,
        }
    }

    const fn aead(self) -> AeadKind {
        match self {
            Self::Aes128GcmSha256 => AeadKind::Aes128Gcm,
            Self::Aes256GcmSha384 => AeadKind::Aes256Gcm,
            Self::ChaCha20Poly1305Sha256 => AeadKind::ChaCha20Poly1305,
        }
    }
}

/// The AEAD, static IV and record sequence derived from one traffic secret
struct RecordProtection {
    aead: RecordAead,
    iv: [u8; NONCE_SIZE],
    sequence: u64,
    /// Set once the record at the last sequence number has been used
    exhausted: bool,
}

impl RecordProtection {
    fn new(suite: Tls13Suite, secret: &[u8]) -> Result<Self, TlsError> {
        let hash = suite.hash();
        let key = expand_label(secret, b"key", suite.aead().key_size(), hash, b"")?;
        let iv = expand_label(secret, b"iv", NONCE_SIZE, hash, b"")?;
        let mut fixed = [0; NONCE_SIZE];
        fixed.copy_from_slice(&iv);
        return Ok(Self {
            aead: RecordAead::new(suite.aead(), &key)?,
            iv: fixed,
            sequence: 0,
            exhausted: false,
        });
    }

    /// The static IV XORed with the big-endian sequence number
    fn nonce(&self) -> Result<[u8; NONCE_SIZE], TlsError> {
        if self.exhausted {
            return Err(TlsError::Record("TLS record sequence number exhausted"));
        }
        let mut nonce = self.iv;
        for (byte, counter) in nonce[4..].iter_mut().zip(self.sequence.to_be_bytes()) {
            *byte ^= counter;
        }
        return Ok(nonce);
    }

    fn advance(&mut self) {
        match self.sequence.checked_add(1) {
            Some(next) => self.sequence = next,
            None => self.exhausted = true,
        }
    }

    fn set_sequence(&mut self, sequence: u64) {
        self.sequence = sequence;
        self.exhausted = false;
    }
}

/// Split decrypted inner plaintext into its content type and content, after
/// removing the zero padding
fn strip_padding(mut plaintext: Vec<u8>) -> Option<(u8, Vec<u8>)> {
    let end = plaintext.iter().rposition(|&byte| byte != 0)?;
    let content_type = plaintext[end];
    plaintext.truncate(end);
    return Some((content_type, plaintext));
}

const fn known_content_type(content_type: u8) -> bool {
    matches!(
        content_type,
        CONTENT_ALERT | CONTENT_HANDSHAKE | CONTENT_APPLICATION
    )
}

/// Symmetric TLS 1.3 traffic keys for one direction of a relayed connection
///
/// Lenient by design: it checks authentication and the inner content type,
/// but leaves record framing and post-handshake messages to the caller.
#[pyclass(module = "libfleasion.tls")]
pub struct TrafficKeys {
    suite: Tls13Suite,
    secret: Vec<u8>,
    protection: RecordProtection,
}

#[pymethods]
impl TrafficKeys {
    /// Keys for a traffic secret of the cipher suite with this IANA number
    #[new]
    pub fn new(secret: &[u8], cipher: u16) -> Result<Self, TlsError> {
        let suite = Tls13Suite::from_id(cipher)?;
        return Ok(Self {
            suite,
            secret: secret.to_vec(),
            protection: RecordProtection::new(suite, secret)?,
        });
    }

    /// The IANA number of the cipher suite
    #[getter]
    pub fn cipher(&self) -> u16 {
        self.suite.id()
    }

    /// The current traffic secret, which changes on [`TrafficKeys::update`]
    #[getter]
    pub fn secret(&self) -> &[u8] {
        &self.secret
    }

    /// The static IV that each record's nonce is derived from
    #[getter]
    pub fn iv(&self) -> &[u8] {
        &self.protection.iv
    }

    /// The sequence number of the next record
    #[getter]
    pub fn sequence(&self) -> u64 {
        self.protection.sequence
    }

    #[setter]
    pub fn set_sequence(&mut self, sequence: u64) {
        self.protection.set_sequence(sequence);
    }

    /// Authenticate and decrypt one framed record, returning its inner
    /// content type and content without padding
    pub fn decrypt(&mut self, record: &[u8]) -> Result<(u8, Vec<u8>), TlsError> {
        if record.len() < HEADER_SIZE + TAG_SIZE {
            return Err(TlsError::Authentication);
        }
        let (header, ciphertext) = record.split_at(HEADER_SIZE);
        let plaintext = self
            .protection
            .aead
            .open(self.protection.nonce()?, header, ciphertext)?;
        let (content_type, content) = strip_padding(plaintext)
            .filter(|(content_type, _)| known_content_type(*content_type))
            .ok_or(TlsError::Record("Invalid TLS inner content type"))?;
        self.protection.advance();
        return Ok((content_type, content));
    }

    /// Encrypt content into one framed application data record
    #[pyo3(signature = (content, content_type = CONTENT_APPLICATION, padding = 0))]
    pub fn encrypt(
        &mut self,
        content: &[u8],
        content_type: u8,
        padding: usize,
    ) -> Result<Vec<u8>, TlsError> {
        if content.len() + padding > MAX_PLAINTEXT {
            return Err(TlsError::Record(
                "TLS plaintext exceeds the record size limit",
            ));
        }
        let record = seal_record(&self.protection, content, content_type, padding)?;
        self.protection.advance();
        return Ok(record);
    }

    /// Move to the next traffic secret, as after a KeyUpdate
    pub fn update(&mut self) -> Result<(), TlsError> {
        let hash = self.suite.hash();
        let secret = expand_label(&self.secret, b"traffic upd", hash.digest_size(), hash, b"")?;
        self.protection = RecordProtection::new(self.suite, &secret)?;
        self.secret = secret;
        return Ok(());
    }
}

/// Encrypt one record at the current sequence number, without advancing it
fn seal_record(
    protection: &RecordProtection,
    content: &[u8],
    content_type: u8,
    padding: usize,
) -> Result<Vec<u8>, TlsError> {
    let nonce = protection.nonce()?;
    let mut inner = Vec::with_capacity(content.len() + 1 + padding);
    inner.extend_from_slice(content);
    inner.push(content_type);
    inner.resize(inner.len() + padding, 0);
    let header = record_header(CONTENT_APPLICATION, inner.len() + TAG_SIZE)?;
    let ciphertext = protection.aead.seal(nonce, &header, &inner)?;
    return Ok([header.as_slice(), &ciphertext].concat());
}

/// Whether a header is a TLS 1.3 encrypted record of a plausible length
fn valid_header(header: &[u8]) -> bool {
    let length = usize::from(u16::from_be_bytes([header[3], header[4]]));
    return header[0] == CONTENT_APPLICATION
        && header[1..3] == LEGACY_VERSION
        && TAG_SIZE < length
        && length <= MAX_CIPHERTEXT;
}

/// One decrypted TLS 1.3 record
#[pyclass(module = "libfleasion.tls", frozen, eq, skip_from_py_object)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DecryptedRecord {
    /// The inner content type
    #[pyo3(get)]
    pub content_type: u8,
    /// The content without its content type and padding
    pub content: Vec<u8>,
    /// Whether this record held a KeyUpdate asking the peer to update too
    #[pyo3(get)]
    pub key_update_requested: bool,
}

#[pymethods]
impl DecryptedRecord {
    #[new]
    #[pyo3(signature = (content_type, content, key_update_requested = false))]
    pub fn new(content_type: u8, content: Vec<u8>, key_update_requested: bool) -> Self {
        Self {
            content_type,
            content,
            key_update_requested,
        }
    }

    #[getter]
    fn content(&self) -> &[u8] {
        &self.content
    }
}

/// Splits a TCP byte stream into complete TLS 1.3 encrypted records
#[pyclass(module = "libfleasion.tls", skip_from_py_object)]
#[derive(Clone, Debug, Default)]
pub struct EncryptedRecordFramer {
    pending: Vec<u8>,
    failed: bool,
}

#[pymethods]
impl EncryptedRecordFramer {
    #[new]
    pub fn new() -> Self {
        Self::default()
    }

    /// Bytes held back until the rest of their record arrives
    #[getter]
    pub fn buffered_bytes(&self) -> usize {
        self.pending.len()
    }

    /// Add received bytes and return every record they complete. A malformed
    /// header fails the framer for good
    pub fn feed(&mut self, data: &[u8]) -> Result<Vec<Vec<u8>>, TlsError> {
        if self.failed {
            return Err(TlsError::Record(
                "TLS record framer cannot be reused after malformed input",
            ));
        }
        self.pending.extend_from_slice(data);
        let mut records = Vec::new();
        let mut start = 0;
        while self.pending.len() - start >= HEADER_SIZE {
            let header = &self.pending[start..start + HEADER_SIZE];
            if !valid_header(header) {
                self.pending.clear();
                self.failed = true;
                return Err(TlsError::Record("Invalid TLS 1.3 encrypted record header"));
            }
            let end = start + HEADER_SIZE + usize::from(u16::from_be_bytes([header[3], header[4]]));
            if self.pending.len() < end {
                break;
            }
            records.push(self.pending[start..end].to_vec());
            start = end;
        }
        self.pending.drain(..start);
        return Ok(records);
    }

    /// Reject a record cut off by the end of the stream
    pub fn finish(&mut self) -> Result<(), TlsError> {
        if !self.pending.is_empty() {
            self.pending.clear();
            self.failed = true;
            return Err(TlsError::Record(
                "TLS record stream ended with a truncated record",
            ));
        }
        return Ok(());
    }
}

/// One direction of TLS 1.3 application traffic, failing closed
///
/// Takes an already authenticated application traffic secret for this
/// direction; handshake and early data epochs are out of scope. It tracks
/// its own sequence numbers and KeyUpdate generations, reassembles
/// NewSessionTicket messages and rejects anything else after the handshake.
/// After any error it refuses further records.
#[pyclass(name = "TLS13RecordCipher", module = "libfleasion.tls")]
pub struct Tls13RecordCipher {
    suite: Tls13Suite,
    traffic_secret: Vec<u8>,
    protection: RecordProtection,
    /// How many KeyUpdates this direction has gone through
    #[pyo3(get)]
    pub generation: u64,
    /// Whether an error has ended this direction
    #[pyo3(get)]
    pub failed: bool,
    post_handshake_pending: Vec<u8>,
}

#[pymethods]
impl Tls13RecordCipher {
    /// A direction keyed by a traffic secret of the cipher suite with this
    /// IANA number. The secret must be as long as the suite's hash
    #[new]
    pub fn new(traffic_secret: &[u8], suite: u16) -> Result<Self, TlsError> {
        let suite = Tls13Suite::from_id(suite)?;
        if traffic_secret.len() != suite.hash().digest_size() {
            return Err(invalid(
                "TLS 1.3 traffic secret does not match cipher-suite hash length",
            ));
        }
        return Ok(Self {
            suite,
            traffic_secret: traffic_secret.to_vec(),
            protection: RecordProtection::new(suite, traffic_secret)?,
            generation: 0,
            failed: false,
            post_handshake_pending: Vec::new(),
        });
    }

    /// The IANA number of the cipher suite
    #[getter]
    pub fn cipher(&self) -> u16 {
        self.suite.id()
    }

    /// The sequence number of the next record in this generation
    #[getter]
    pub fn sequence(&self) -> u64 {
        self.protection.sequence
    }

    #[setter]
    pub fn set_sequence(&mut self, sequence: u64) {
        self.protection.set_sequence(sequence);
    }

    /// Encrypt one record. Handshake and alert content must not be empty,
    /// and an alert is exactly two bytes
    #[pyo3(signature = (content, *, content_type = CONTENT_APPLICATION, padding = 0))]
    pub fn encrypt_record(
        &mut self,
        content: &[u8],
        content_type: u8,
        padding: usize,
    ) -> Result<Vec<u8>, TlsError> {
        if !known_content_type(content_type) {
            return Err(invalid("Unsupported TLS inner content type"));
        }
        if content_type != CONTENT_APPLICATION && content.is_empty() {
            return Err(invalid(
                "TLS handshake and alert records cannot have empty content",
            ));
        }
        if content_type == CONTENT_ALERT && content.len() != 2 {
            return Err(invalid("TLS alert must contain exactly two bytes"));
        }
        if padding > 255 || content.len() + 1 + padding > MAX_INNER {
            return Err(invalid(
                "TLS plaintext record length exceeds supported limit",
            ));
        }
        self.check_usable()?;
        let record = seal_record(&self.protection, content, content_type, padding)?;
        self.protection.advance();
        return Ok(record);
    }

    /// Split a whole message into application data records, as large as
    /// allowed, without changing it. Empty content gives one empty record
    pub fn encrypt_application(&mut self, content: &[u8]) -> Result<Vec<u8>, TlsError> {
        if content.is_empty() {
            return self.encrypt_record(b"", CONTENT_APPLICATION, 0);
        }
        let mut wire = Vec::new();
        for chunk in content.chunks(MAX_PLAINTEXT) {
            wire.extend(self.encrypt_record(chunk, CONTENT_APPLICATION, 0)?);
        }
        return Ok(wire);
    }

    /// Authenticate and decrypt one complete record. A received KeyUpdate
    /// moves this direction to its next generation
    pub fn decrypt_record(&mut self, record: &[u8]) -> Result<DecryptedRecord, TlsError> {
        self.check_usable()?;
        let result = self.decrypt_checked(record);
        if result.is_err() {
            self.failed = true;
        }
        return result;
    }

    /// Reject a post-handshake message left unfinished at the end of the
    /// stream
    pub fn finish(&mut self) -> Result<(), TlsError> {
        if !self.post_handshake_pending.is_empty() {
            self.post_handshake_pending.clear();
            self.failed = true;
            return Err(TlsError::Record(
                "TLS stream ended with unfinished post-handshake message",
            ));
        }
        return Ok(());
    }

    /// Send a KeyUpdate, then move to the next generation
    #[pyo3(signature = (*, request_peer_update = false))]
    pub fn send_key_update(&mut self, request_peer_update: bool) -> Result<Vec<u8>, TlsError> {
        let mut message = KEY_UPDATE_HEADER.to_vec();
        message.push(u8::from(request_peer_update));
        let record = self.encrypt_record(&message, CONTENT_HANDSHAKE, 0)?;
        self.next_generation()?;
        return Ok(record);
    }
}

impl Tls13RecordCipher {
    fn check_usable(&self) -> Result<(), TlsError> {
        if self.failed {
            return Err(TlsError::Record(
                "TLS record cipher cannot be reused after a terminal failure",
            ));
        }
        return Ok(());
    }

    fn decrypt_checked(&mut self, record: &[u8]) -> Result<DecryptedRecord, TlsError> {
        if record.len() < HEADER_SIZE {
            return Err(TlsError::Record("Incomplete TLS record header"));
        }
        let (header, ciphertext) = record.split_at(HEADER_SIZE);
        let length = usize::from(u16::from_be_bytes([header[3], header[4]]));
        if !valid_header(header) || length != ciphertext.len() {
            return Err(TlsError::Record("Invalid TLS 1.3 record framing"));
        }
        let plaintext = self
            .protection
            .aead
            .open(self.protection.nonce()?, header, ciphertext)?;
        self.protection.advance();
        if plaintext.len() > MAX_INNER {
            return Err(TlsError::Record(
                "TLS inner plaintext exceeds protocol limit",
            ));
        }

        let (content_type, content) = strip_padding(plaintext)
            .ok_or(TlsError::Record("TLS record has no inner content type"))?;
        if !known_content_type(content_type) {
            return Err(TlsError::Record("Invalid TLS inner content type"));
        }
        if content_type != CONTENT_HANDSHAKE && !self.post_handshake_pending.is_empty() {
            return Err(TlsError::Record(
                "TLS application data interleaved with fragmented handshake message",
            ));
        }
        if content_type != CONTENT_APPLICATION && content.is_empty() {
            return Err(TlsError::Record("Empty TLS handshake or alert record"));
        }
        if content_type == CONTENT_ALERT && content.len() != 2 {
            return Err(TlsError::Record("Invalid TLS alert length"));
        }

        let key_update_requested = if content_type == CONTENT_HANDSHAKE {
            self.receive_post_handshake(&content)?
        } else {
            false
        };
        return Ok(DecryptedRecord {
            content_type,
            content,
            key_update_requested,
        });
    }

    /// Reassemble NewSessionTicket messages and apply a KeyUpdate, which must
    /// end its record. Returns whether the peer asked for an update in turn
    fn receive_post_handshake(&mut self, fragment: &[u8]) -> Result<bool, TlsError> {
        let result = self.parse_post_handshake(fragment);
        if result.is_err() {
            self.post_handshake_pending.clear();
        }
        return result;
    }

    fn parse_post_handshake(&mut self, fragment: &[u8]) -> Result<bool, TlsError> {
        self.post_handshake_pending.extend_from_slice(fragment);
        if self.post_handshake_pending.len() > MAX_POST_HANDSHAKE_MESSAGE + 4 {
            return Err(TlsError::Record(
                "TLS post-handshake message exceeds size limit",
            ));
        }

        let mut offset = 0;
        let mut requested = false;
        while offset < self.post_handshake_pending.len() {
            let pending = &self.post_handshake_pending;
            let kind = pending[offset];
            if kind != NEW_SESSION_TICKET && kind != KEY_UPDATE {
                return Err(TlsError::Record(
                    "Unsupported TLS post-handshake message type",
                ));
            }
            let incomplete = || {
                if kind == KEY_UPDATE {
                    return Err(TlsError::Record(
                        "KeyUpdate must fit entirely within its final record",
                    ));
                }
                return Ok(());
            };
            if pending.len() - offset < 4 {
                incomplete()?;
                break;
            }
            let length = usize::from(pending[offset + 1]) << 16
                | usize::from(pending[offset + 2]) << 8
                | usize::from(pending[offset + 3]);
            if length > MAX_POST_HANDSHAKE_MESSAGE {
                return Err(TlsError::Record(
                    "TLS post-handshake message exceeds size limit",
                ));
            }
            let end = offset + 4 + length;
            if end > pending.len() {
                incomplete()?;
                break;
            }

            if kind == NEW_SESSION_TICKET && !valid_ticket(&pending[offset + 4..end]) {
                return Err(TlsError::Record("Invalid TLS NewSessionTicket structure"));
            }
            if kind == KEY_UPDATE {
                let request = pending.get(offset + 4).copied();
                if length != 1 || !matches!(request, Some(0 | 1)) {
                    return Err(TlsError::Record("Invalid TLS KeyUpdate request byte"));
                }
                if end != pending.len() {
                    return Err(TlsError::Record(
                        "KeyUpdate must end at a TLS record boundary",
                    ));
                }
                requested = request == Some(1);
                self.next_generation()?;
            }
            offset = end;
        }
        self.post_handshake_pending.drain(..offset);
        return Ok(requested);
    }

    fn next_generation(&mut self) -> Result<(), TlsError> {
        let hash = self.suite.hash();
        let secret = expand_label(
            &self.traffic_secret,
            b"traffic upd",
            hash.digest_size(),
            hash,
            b"",
        )?;
        self.protection = RecordProtection::new(self.suite, &secret)?;
        self.traffic_secret = secret;
        self.generation += 1;
        return Ok(());
    }
}

/// Whether a NewSessionTicket body has a sane lifetime and its length
/// prefixed nonce, identity and extensions exactly fill it
fn valid_ticket(data: &[u8]) -> bool {
    if data.len() < 14
        || u32::from_be_bytes([data[0], data[1], data[2], data[3]]) > MAX_TICKET_LIFETIME
    {
        return false;
    }
    let read_u16 = |index: usize| {
        data.get(index..index + 2)
            .map(|bytes| usize::from(u16::from_be_bytes([bytes[0], bytes[1]])))
    };
    let mut index = 9 + usize::from(data[8]);
    let Some(identity_length) = read_u16(index).filter(|&length| length != 0) else {
        return false;
    };
    index += 2 + identity_length;
    return read_u16(index).is_some_and(|extensions| index + 2 + extensions == data.len());
}

/// The connection-level state of a [`Tls13RecordSession`], kept apart from
/// its two directions so Python can hold the directions as objects
#[derive(Clone, Debug, Default)]
pub(crate) struct SessionState {
    framer: EncryptedRecordFramer,
    pub key_update_response_pending: bool,
    pub inbound_closed: bool,
    pub outbound_closed: bool,
    pub failed: bool,
}

impl SessionState {
    fn require_healthy(
        &mut self,
        inbound: &Tls13RecordCipher,
        outbound: &Tls13RecordCipher,
    ) -> Result<(), TlsError> {
        if self.failed || inbound.failed || outbound.failed {
            self.failed = true;
            return Err(TlsError::Record(
                "TLS record session has failed and cannot continue",
            ));
        }
        return Ok(());
    }

    fn require_open_outbound(&self) -> Result<(), TlsError> {
        if self.outbound_closed {
            return Err(TlsError::Record("TLS outbound direction already closed"));
        }
        return Ok(());
    }

    /// Fail the session and its inbound direction if `result` failed
    fn fail_inbound<T>(
        &mut self,
        inbound: &mut Tls13RecordCipher,
        result: Result<T, TlsError>,
    ) -> Result<T, TlsError> {
        if result.is_err() {
            self.failed = true;
            inbound.failed = true;
        }
        return result;
    }

    pub fn receive(
        &mut self,
        inbound: &mut Tls13RecordCipher,
        outbound: &Tls13RecordCipher,
        chunk: &[u8],
    ) -> Result<Vec<DecryptedRecord>, TlsError> {
        self.require_healthy(inbound, outbound)?;
        let result = self.receive_records(inbound, chunk);
        return self.fail_inbound(inbound, result);
    }

    fn receive_records(
        &mut self,
        inbound: &mut Tls13RecordCipher,
        chunk: &[u8],
    ) -> Result<Vec<DecryptedRecord>, TlsError> {
        if self.inbound_closed && !chunk.is_empty() {
            return Err(TlsError::Record("TLS inbound direction already closed"));
        }
        let mut results = Vec::new();
        for record in self.framer.feed(chunk)? {
            if self.inbound_closed {
                return Err(TlsError::Record("TLS record received after close_notify"));
            }
            let decoded = inbound.decrypt_record(&record)?;
            if decoded.key_update_requested {
                self.key_update_response_pending = true;
            }
            if decoded.content_type == CONTENT_ALERT {
                if decoded.content != CLOSE_NOTIFY {
                    return Err(TlsError::Record(
                        "TLS peer sent a fatal or unsupported alert",
                    ));
                }
                self.inbound_closed = true;
            }
            results.push(decoded);
        }
        return Ok(results);
    }

    pub fn send_application(
        &mut self,
        inbound: &Tls13RecordCipher,
        outbound: &mut Tls13RecordCipher,
        data: &[u8],
    ) -> Result<Vec<u8>, TlsError> {
        self.require_healthy(inbound, outbound)?;
        self.require_open_outbound()?;
        if self.key_update_response_pending {
            return Err(TlsError::Record(
                "Peer requested KeyUpdate before further application data",
            ));
        }
        return outbound.encrypt_application(data);
    }

    pub fn send_key_update(
        &mut self,
        inbound: &Tls13RecordCipher,
        outbound: &mut Tls13RecordCipher,
        request_peer_update: bool,
    ) -> Result<Vec<u8>, TlsError> {
        self.require_healthy(inbound, outbound)?;
        self.require_open_outbound()?;
        if self.key_update_response_pending && request_peer_update {
            return Err(TlsError::Record(
                "KeyUpdate response must not request another update",
            ));
        }
        let record = outbound.send_key_update(request_peer_update)?;
        self.key_update_response_pending = false;
        return Ok(record);
    }

    pub fn send_close_notify(
        &mut self,
        inbound: &Tls13RecordCipher,
        outbound: &mut Tls13RecordCipher,
    ) -> Result<Vec<u8>, TlsError> {
        self.require_healthy(inbound, outbound)?;
        self.require_open_outbound()?;
        if self.key_update_response_pending {
            return Err(TlsError::Record(
                "TLS KeyUpdate response must precede close_notify",
            ));
        }
        let record = outbound.encrypt_record(&CLOSE_NOTIFY, CONTENT_ALERT, 0)?;
        self.outbound_closed = true;
        return Ok(record);
    }

    pub fn finish(
        &mut self,
        inbound: &mut Tls13RecordCipher,
        outbound: &Tls13RecordCipher,
    ) -> Result<(), TlsError> {
        self.require_healthy(inbound, outbound)?;
        let result = self.framer.finish().and_then(|()| inbound.finish());
        return self.fail_inbound(inbound, result);
    }
}

/// A duplex TLS 1.3 application epoch with independent traffic keys
///
/// The two secrets must be opposite directions of one authenticated
/// session; this neither negotiates nor authenticates TLS. Any error ends
/// the whole session. In Python the directions are shared objects, so this
/// type is wrapped there.
pub struct Tls13RecordSession {
    pub inbound: Tls13RecordCipher,
    pub outbound: Tls13RecordCipher,
    state: SessionState,
}

impl Tls13RecordSession {
    pub fn new(
        inbound_secret: &[u8],
        outbound_secret: &[u8],
        cipher: u16,
    ) -> Result<Self, TlsError> {
        return Ok(Self {
            inbound: Tls13RecordCipher::new(inbound_secret, cipher)?,
            outbound: Tls13RecordCipher::new(outbound_secret, cipher)?,
            state: SessionState::default(),
        });
    }

    /// Whether the peer asked for a KeyUpdate that has not been sent yet
    pub fn key_update_response_pending(&self) -> bool {
        self.state.key_update_response_pending
    }

    /// Whether the peer has sent close_notify
    pub fn inbound_closed(&self) -> bool {
        self.state.inbound_closed
    }

    /// Feed received bytes and decrypt every record they complete
    pub fn receive(&mut self, chunk: &[u8]) -> Result<Vec<DecryptedRecord>, TlsError> {
        self.state.receive(&mut self.inbound, &self.outbound, chunk)
    }

    /// Encrypt application data, refused while a KeyUpdate response is owed
    pub fn send_application(&mut self, data: &[u8]) -> Result<Vec<u8>, TlsError> {
        self.state
            .send_application(&self.inbound, &mut self.outbound, data)
    }

    /// Send a KeyUpdate, which also answers one the peer asked for
    pub fn send_key_update(&mut self, request_peer_update: bool) -> Result<Vec<u8>, TlsError> {
        self.state
            .send_key_update(&self.inbound, &mut self.outbound, request_peer_update)
    }

    /// Close the sending direction with an authenticated close_notify
    pub fn send_close_notify(&mut self) -> Result<Vec<u8>, TlsError> {
        self.state
            .send_close_notify(&self.inbound, &mut self.outbound)
    }

    /// Reject a truncated record or message at the end of the stream
    pub fn finish(&mut self) -> Result<(), TlsError> {
        self.state.finish(&mut self.inbound, &self.outbound)
    }
}
