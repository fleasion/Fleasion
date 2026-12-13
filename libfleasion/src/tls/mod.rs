//! TLS record protection for the splice proxy, given traffic secrets that were
//! recovered from the client
//!
//! Nothing here performs a handshake. [`HandshakeMessages`], [`ClientHello`]
//! and [`ServerHello`] read the clear handshake the proxy relays.
//! [`TrafficKeys`] and
//! [`Tls12RecordCipher`] protect one direction of an established TLS 1.3 or
//! TLS 1.2 connection, and [`expand_label`] and [`derive_tls12_keys`] derive
//! keys from its secrets. [`Tls13RecordCipher`] and [`Tls13RecordSession`] are
//! a strict TLS 1.3 record layer for controlled sessions, with KeyUpdate,
//! NewSessionTicket and close_notify handling. All three ciphers implement
//! [`RecordCipher`], so code that only encrypts and decrypts records takes
//! any of them.
//!
//! ```
//! use libfleasion::tls::{CONTENT_APPLICATION, RecordCipher, TrafficKeys};
//!
//! let secret = [7; 32];
//! let mut writer = TrafficKeys::new(&secret, 0x1301)?;
//! let mut reader = TrafficKeys::new(&secret, 0x1301)?;
//! let record = writer.encrypt(b"hello", CONTENT_APPLICATION, 0)?;
//! let decrypted = reader.decrypt(&record)?;
//! assert_eq!(decrypted.content_type, CONTENT_APPLICATION);
//! assert_eq!(decrypted.content, b"hello");
//! # Ok::<(), libfleasion::tls::TlsError>(())
//! ```
//!
//! With the `python` feature, every class here is also a Python class, in
//! `libfleasion.tls`.

mod handshake;
#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;
mod tls12;
mod tls13;

use std::fmt;

use aes_gcm::aead::{Aead, KeyInit, Payload};
use aes_gcm::{Aes128Gcm, Aes256Gcm};
use chacha20poly1305::ChaCha20Poly1305;
use hmac::{Hmac, Mac};
use sha2::{Sha256, Sha384};

pub use handshake::{ClientHello, HandshakeMessage, HandshakeMessages, ServerHello};
pub use tls12::{TLS12_SUITES, Tls12Keys, Tls12RecordCipher, derive_tls12_keys};
pub use tls13::{
    DecryptedRecord, EncryptedRecordFramer, TLS13_SUITES, Tls13RecordCipher, Tls13RecordSession,
    TrafficKeys,
};

/// One direction of protected TLS records, as [`TrafficKeys`],
/// [`Tls12RecordCipher`] and [`Tls13RecordCipher`] all keep it
pub trait RecordCipher {
    /// The IANA number of the cipher suite
    fn cipher(&self) -> u16;

    /// The sequence number of the next record
    fn sequence(&self) -> u64;

    /// Continue from another sequence number, as when taking over a
    /// connection partway through
    fn set_sequence(&mut self, sequence: u64);

    /// Encrypt content of `content_type` into one framed record, with
    /// `padding` zero bytes where the version allows them
    fn encrypt(
        &mut self,
        content: &[u8],
        content_type: u8,
        padding: usize,
    ) -> Result<Vec<u8>, TlsError>;

    /// Authenticate and decrypt one framed record, then advance the
    /// sequence number
    fn decrypt(&mut self, record: &[u8]) -> Result<DecryptedRecord, TlsError>;
}

/// The most plaintext one TLS record may carry
pub const MAX_PLAINTEXT: usize = 1 << 14;

/// The most ciphertext one TLS 1.3 record may carry, after its header
pub const MAX_CIPHERTEXT: usize = MAX_PLAINTEXT + 256;

/// Content type of an alert record
pub const CONTENT_ALERT: u8 = 21;

/// Content type of a handshake record
pub const CONTENT_HANDSHAKE: u8 = 22;

/// Content type of an application data record
pub const CONTENT_APPLICATION: u8 = 23;

const HEADER_SIZE: usize = 5;
const LEGACY_VERSION: [u8; 2] = [3, 3];
const TAG_SIZE: usize = 16;
const NONCE_SIZE: usize = 12;

/// Why a record could not be built, protected or read
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TlsError {
    /// The record is malformed, out of order, or arrived on a failed
    /// direction. Raised in Python as `TlsRecordError`
    Record(&'static str),
    /// The record failed AEAD authentication. Raised in Python as
    /// `AuthenticationError`, a subclass of `TlsRecordError`
    Authentication,
    /// An argument the protocol never allows, such as an unknown cipher
    /// suite. Raised in Python as `ValueError`
    Invalid(String),
}

impl fmt::Display for TlsError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Record(message) => f.write_str(message),
            Self::Authentication => f.write_str("TLS record authentication failed"),
            Self::Invalid(message) => f.write_str(message),
        }
    }
}

impl std::error::Error for TlsError {}

fn invalid(message: &str) -> TlsError {
    TlsError::Invalid(message.to_owned())
}

/// The hash a cipher suite derives its keys with
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HashAlgorithm {
    Sha256,
    Sha384,
}

impl HashAlgorithm {
    /// SHA-384 for `sha384` or `sha-384` in any case, otherwise SHA-256
    pub fn from_name(name: &str) -> Self {
        if name.eq_ignore_ascii_case("sha384") || name.eq_ignore_ascii_case("sha-384") {
            return Self::Sha384;
        }
        return Self::Sha256;
    }

    pub const fn digest_size(self) -> usize {
        match self {
            Self::Sha256 => 32,
            Self::Sha384 => 48,
        }
    }

    /// HMAC of the concatenated `parts`
    pub(crate) fn hmac(self, key: &[u8], parts: &[&[u8]]) -> Vec<u8> {
        fn digest<M: Mac + KeyInit>(key: &[u8], parts: &[&[u8]]) -> Vec<u8> {
            let mut mac =
                <M as KeyInit>::new_from_slice(key).expect("HMAC accepts keys of any length");
            for part in parts {
                mac.update(part);
            }
            return mac.finalize().into_bytes().to_vec();
        }

        match self {
            Self::Sha256 => digest::<Hmac<Sha256>>(key, parts),
            Self::Sha384 => digest::<Hmac<Sha384>>(key, parts),
        }
    }
}

/// RFC 5869 HKDF-Expand, taking `prk` as is, whatever its length
fn hkdf_expand(hash: HashAlgorithm, prk: &[u8], info: &[u8], length: usize) -> Vec<u8> {
    let mut output = Vec::with_capacity(length);
    let mut block = Vec::new();
    let mut counter = 1u8;
    while output.len() < length {
        block = hash.hmac(prk, &[&block, info, &[counter]]);
        output.extend_from_slice(&block);
        counter = counter.wrapping_add(1);
    }
    output.truncate(length);
    return output;
}

/// RFC 8446 HKDF-Expand-Label: derive `length` bytes from `secret`, with
/// `label` given without its `tls13 ` prefix
pub fn expand_label(
    secret: &[u8],
    label: &[u8],
    length: usize,
    hash: HashAlgorithm,
    context: &[u8],
) -> Result<Vec<u8>, TlsError> {
    let full_label = [b"tls13 ".as_slice(), label].concat();
    let label_length = u8::try_from(full_label.len())
        .map_err(|_| invalid("HKDF label must be at most 249 bytes"))?;
    let context_length = u8::try_from(context.len())
        .map_err(|_| invalid("HKDF context must be at most 255 bytes"))?;
    let output_length = u16::try_from(length)
        .ok()
        .filter(|_| length <= 255 * hash.digest_size())
        .ok_or_else(|| invalid("HKDF output is longer than 255 hash blocks"))?;

    let mut info = Vec::with_capacity(4 + full_label.len() + context.len());
    info.extend_from_slice(&output_length.to_be_bytes());
    info.push(label_length);
    info.extend_from_slice(&full_label);
    info.push(context_length);
    info.extend_from_slice(context);
    return Ok(hkdf_expand(hash, secret, &info, length));
}

/// The AEAD a cipher suite protects records with
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum AeadKind {
    Aes128Gcm,
    Aes256Gcm,
    ChaCha20Poly1305,
}

impl AeadKind {
    const fn key_size(self) -> usize {
        match self {
            Self::Aes128Gcm => 16,
            Self::Aes256Gcm | Self::ChaCha20Poly1305 => 32,
        }
    }
}

/// An AEAD keyed for one direction. Boxed, as the expanded AES keys are large
enum RecordAead {
    Aes128(Box<Aes128Gcm>),
    Aes256(Box<Aes256Gcm>),
    ChaCha(Box<ChaCha20Poly1305>),
}

impl RecordAead {
    fn new(kind: AeadKind, key: &[u8]) -> Result<Self, TlsError> {
        let wrong_size = |_| invalid("AEAD key length does not match the cipher suite");
        return Ok(match kind {
            AeadKind::Aes128Gcm => Self::Aes128(Box::new(
                Aes128Gcm::new_from_slice(key).map_err(wrong_size)?,
            )),
            AeadKind::Aes256Gcm => Self::Aes256(Box::new(
                Aes256Gcm::new_from_slice(key).map_err(wrong_size)?,
            )),
            AeadKind::ChaCha20Poly1305 => Self::ChaCha(Box::new(
                ChaCha20Poly1305::new_from_slice(key).map_err(wrong_size)?,
            )),
        });
    }

    fn seal(&self, nonce: [u8; NONCE_SIZE], aad: &[u8], msg: &[u8]) -> Result<Vec<u8>, TlsError> {
        let payload = Payload { msg, aad };
        let sealed = match self {
            Self::Aes128(aead) => aead.encrypt(&nonce.into(), payload),
            Self::Aes256(aead) => aead.encrypt(&nonce.into(), payload),
            Self::ChaCha(aead) => aead.encrypt(&nonce.into(), payload),
        };
        return sealed.map_err(|_| TlsError::Record("TLS record is too long to encrypt"));
    }

    fn open(&self, nonce: [u8; NONCE_SIZE], aad: &[u8], msg: &[u8]) -> Result<Vec<u8>, TlsError> {
        let payload = Payload { msg, aad };
        let opened = match self {
            Self::Aes128(aead) => aead.decrypt(&nonce.into(), payload),
            Self::Aes256(aead) => aead.decrypt(&nonce.into(), payload),
            Self::ChaCha(aead) => aead.decrypt(&nonce.into(), payload),
        };
        return opened.map_err(|_| TlsError::Authentication);
    }
}

/// A record header: the outer content type, the legacy version and a length
fn record_header(content_type: u8, length: usize) -> Result<[u8; HEADER_SIZE], TlsError> {
    let length = u16::try_from(length).map_err(|_| TlsError::Record("TLS record is too long"))?;
    let [high, low] = length.to_be_bytes();
    return Ok([
        content_type,
        LEGACY_VERSION[0],
        LEGACY_VERSION[1],
        high,
        low,
    ]);
}
