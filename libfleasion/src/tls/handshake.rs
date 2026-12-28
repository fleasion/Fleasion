//! The clear part of a TLS handshake that the splice proxy relays: framing
//! handshake messages, and reading what it needs from each hello

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::TlsError;

/// Handshake messages buffered across records are capped at this size
const MAX_BUFFERED: usize = 1024 * 1024;

const MESSAGE_HEADER_SIZE: usize = 4;

/// A hello's version and random, plus the session ID length byte
const HELLO_PREFIX_SIZE: usize = 35;

const RANDOM_OFFSET: usize = 2;
const RANDOM_SIZE: usize = 32;
const EXTENSION_SERVER_NAME: u64 = 0;
const SERVER_NAME_PREFIX_SIZE: usize = 5;

/// One complete handshake message
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.tls", frozen, eq, get_all)
)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HandshakeMessage {
    /// The handshake type, such as 1 for ClientHello or 24 for KeyUpdate
    pub kind: u8,
    /// The message body, without its four-byte header
    pub body: Vec<u8>,
}

/// Reassembles TLS handshake messages fragmented across records
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.tls"))]
#[derive(Clone, Debug, Default)]
pub struct HandshakeMessages {
    buffer: Vec<u8>,
}

impl HandshakeMessages {
    pub fn new() -> Self {
        Self::default()
    }

    /// Bytes held back until the rest of their message arrives
    pub fn buffered_bytes(&self) -> usize {
        self.buffer.len()
    }
}

#[cfg_attr(feature = "python", pymethods)]
impl HandshakeMessages {
    /// Add a handshake record's body and return each message it completes
    pub fn feed(&mut self, content: &[u8]) -> Result<Vec<HandshakeMessage>, TlsError> {
        self.buffer.extend_from_slice(content);
        if self.buffer.len() > MAX_BUFFERED {
            return Err(TlsError::Record(
                "TLS handshake message exceeds the splice buffer limit",
            ));
        }
        let mut messages = Vec::new();
        let mut start = 0;
        while self.buffer.len() - start >= MESSAGE_HEADER_SIZE {
            let header = &self.buffer[start..start + MESSAGE_HEADER_SIZE];
            let size =
                usize::from(header[1]) << 16 | usize::from(header[2]) << 8 | usize::from(header[3]);
            let end = start + MESSAGE_HEADER_SIZE + size;
            if self.buffer.len() < end {
                break;
            }
            messages.push(HandshakeMessage {
                kind: header[0],
                body: self.buffer[start + MESSAGE_HEADER_SIZE..end].to_vec(),
            });
            start = end;
        }
        self.buffer.drain(..start);
        return Ok(messages);
    }
}

/// The big-endian value of the bytes at `offset`, of which there may be
/// fewer than `width` near the end
fn number(bytes: &[u8], offset: usize, width: usize) -> u64 {
    let start = offset.min(bytes.len());
    let end = offset.saturating_add(width).min(bytes.len());
    return bytes[start..end]
        .iter()
        .fold(0, |value, &byte| value << 8 | u64::from(byte));
}

fn random(body: &[u8]) -> Result<[u8; RANDOM_SIZE], TlsError> {
    if body.len() < HELLO_PREFIX_SIZE {
        return Err(TlsError::Record("Truncated TLS hello message"));
    }
    let mut random = [0; RANDOM_SIZE];
    random.copy_from_slice(&body[RANDOM_OFFSET..RANDOM_OFFSET + RANDOM_SIZE]);
    return Ok(random);
}

/// A ClientHello's random and server name
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.tls", frozen, eq))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ClientHello {
    pub random: [u8; RANDOM_SIZE],
    /// The DNS host name from SNI, in lowercase without a trailing dot, or
    /// `None` without an ASCII one or when it is empty
    pub server_name: Option<String>,
}

impl ClientHello {
    /// Read a ClientHello message body
    pub fn parse(body: &[u8]) -> Result<Self, TlsError> {
        return Ok(Self {
            random: random(body)?,
            server_name: server_name(body),
        });
    }

    /// The 32-byte client random
    pub fn random(&self) -> &[u8] {
        &self.random
    }
}

/// The SNI host name, walking past the session ID, cipher suites and
/// compression methods to the extensions, as RFC 8446 lays them out
fn server_name(hello: &[u8]) -> Option<String> {
    let mut offset = 34;
    for width in [1, 2, 1] {
        let size = number(hello, offset, width) as usize;
        offset = offset.saturating_add(width + size);
    }
    let end = offset
        .saturating_add(2)
        .saturating_add(number(hello, offset, 2) as usize);
    offset = offset.saturating_add(2);
    let limit = end.min(hello.len());
    while offset.saturating_add(4) <= limit {
        let kind = number(hello, offset, 2);
        let size = number(hello, offset + 2, 2) as usize;
        let start = offset + 4;
        let value = &hello[start.min(hello.len())..(start + size).min(hello.len())];
        if kind == EXTENSION_SERVER_NAME && value.len() >= SERVER_NAME_PREFIX_SIZE && value[2] == 0
        {
            let length = number(value, 3, 2) as usize;
            let name = &value
                [SERVER_NAME_PREFIX_SIZE..(SERVER_NAME_PREFIX_SIZE + length).min(value.len())];
            // A host name is ASCII; anything else is no usable name
            if !name.is_ascii() {
                return None;
            }
            let name = String::from_utf8_lossy(name).to_ascii_lowercase();
            let name = name.trim_end_matches('.');
            return (!name.is_empty()).then(|| name.to_owned());
        }
        offset = start + size;
    }
    return None;
}

/// A ServerHello's random and chosen cipher suite
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.tls", frozen, eq))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ServerHello {
    pub random: [u8; RANDOM_SIZE],
    /// The IANA number of the chosen cipher suite
    pub cipher: u16,
}

impl ServerHello {
    /// Read a ServerHello message body
    pub fn parse(body: &[u8]) -> Result<Self, TlsError> {
        let random = random(body)?;
        let offset = HELLO_PREFIX_SIZE + usize::from(body[HELLO_PREFIX_SIZE - 1]);
        let Some(cipher) = body.get(offset..offset + 2) else {
            return Err(TlsError::Record("Truncated TLS ServerHello cipher suite"));
        };
        return Ok(Self {
            random,
            cipher: u16::from_be_bytes([cipher[0], cipher[1]]),
        });
    }

    /// The 32-byte server random
    pub fn random(&self) -> &[u8] {
        &self.random
    }
}
