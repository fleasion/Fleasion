//! The private key channel to a Fleasion-launched macOS player under
//! Rosemary, which scans its own guest memory and only ever answers with
//! validated TLS secrets
//!
//! Each request is a 13-byte header, an opcode, a zero address and a payload
//! length, then the payload. Each reply is a status byte and a payload
//! length, then the payload.

use std::fmt;
use std::io::{self, Read, Write};
use std::sync::{Mutex, PoisonError};
use std::time::Duration;

use super::keylog::{KeyLog, decode_hex};
use super::{CLIENT_RANDOM_SIZE, Secrets};

const OP_PING: u8 = b'P';
const OP_KEYS: u8 = b'K';
const REPLY_SIZE: usize = 5;

/// The largest reply: a version, kind and secret length, then five
/// SHA-384 secrets
const MAX_REPLY: usize = 3 + 5 * 48;

const STATUS_OK: u8 = 0;
const STATUS_UNAVAILABLE: u8 = 1;
const PROTOCOL_VERSION: u8 = 1;
const KIND_TLS13: u8 = 1;
const KIND_TLS12: u8 = 2;

/// Why a key request failed
#[derive(Debug)]
pub enum ChannelError {
    /// The channel is closed, or the reply broke its framing. Raised in
    /// Python as `ConnectionError`
    Closed(&'static str),
    /// Rosemary answered but its scanner failed. Raised in Python as `OSError`
    Unavailable,
    /// The socket failed or timed out, which closes the channel
    Io(io::Error),
    /// The request or reply payload is malformed. Raised in Python as
    /// `ValueError`
    Invalid(&'static str),
}

impl fmt::Display for ChannelError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Closed(message) | Self::Invalid(message) => f.write_str(message),
            Self::Unavailable => f.write_str("Rosemary TLS key scanner unavailable"),
            Self::Io(error) => error.fmt(f),
        }
    }
}

impl std::error::Error for ChannelError {}

/// A byte stream the channel speaks over: a Unix socket, or a fake in tests
pub trait Stream: Read + Write + Send {}

impl<T: Read + Write + Send> Stream for T {}

/// One request and reply at a time over a capability-bound socket, never a
/// listener anyone else can reach. Any broken reply closes it for good, so
/// a late answer is never attributed to another connection
pub struct KeyChannel {
    stream: Mutex<Option<Box<dyn Stream>>>,
}

impl fmt::Debug for KeyChannel {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("KeyChannel")
            .field("closed", &self.is_closed())
            .finish()
    }
}

impl KeyChannel {
    pub fn new(stream: Box<dyn Stream>) -> Self {
        Self {
            stream: Mutex::new(Some(stream)),
        }
    }

    pub fn is_closed(&self) -> bool {
        self.lock().is_none()
    }

    pub fn close(&self) {
        self.lock().take();
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Option<Box<dyn Stream>>> {
        self.stream.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Send one request and read its reply, closing the channel when the
    /// reply cannot be trusted
    fn request(&self, op: u8, payload: &[u8]) -> Result<(u8, Vec<u8>), ChannelError> {
        let mut guard = self.lock();
        let Some(stream) = guard.as_mut() else {
            return Err(ChannelError::Closed("Rosemary key channel is closed"));
        };
        let length = u32::try_from(payload.len()).unwrap_or(u32::MAX);
        let mut message = Vec::with_capacity(13 + payload.len());
        message.push(op);
        message.extend_from_slice(&0_u64.to_le_bytes());
        message.extend_from_slice(&length.to_le_bytes());
        message.extend_from_slice(payload);
        stream.write_all(&message).map_err(ChannelError::Io)?;

        let result = read_reply(stream.as_mut());
        if result.is_err() {
            guard.take();
        }
        return result;
    }

    /// Check that Rosemary's key service answers, without touching memory
    pub fn ping(&self) -> Result<(), ChannelError> {
        let (status, payload) = self.request(OP_PING, b"")?;
        if status != STATUS_OK || !payload.is_empty() {
            self.close();
            return Err(ChannelError::Closed("Rosemary key-only IPC is unavailable"));
        }
        return Ok(());
    }

    /// The validated secrets of the connection with this client random in
    /// hex, or none while Rosemary has not found it
    pub fn secrets_for(&self, client_random: &str) -> Result<KeyLog, ChannelError> {
        let random = (client_random.len() == CLIENT_RANDOM_SIZE * 2)
            .then(|| decode_hex(client_random))
            .flatten()
            .ok_or(ChannelError::Invalid("TLS client random must be 32 bytes"))?;
        let (status, payload) = self.request(OP_KEYS, &random)?;
        if status == STATUS_UNAVAILABLE {
            return Err(ChannelError::Unavailable);
        }
        let mut log = KeyLog::default();
        if payload.is_empty() {
            return Ok(log);
        }
        let secrets = parse_secrets(&payload)?;
        for (label, secret) in secrets.labelled() {
            log.insert(&random, label, secret.to_vec());
        }
        return Ok(log);
    }
}

/// Read a reply, rejecting an unknown status or an oversized payload
fn read_reply(stream: &mut dyn Stream) -> Result<(u8, Vec<u8>), ChannelError> {
    let mut header = [0; REPLY_SIZE];
    read_exact(stream, &mut header)?;
    let status = header[0];
    let length = u32::from_le_bytes([header[1], header[2], header[3], header[4]]) as usize;
    let valid = match status {
        STATUS_OK => length <= MAX_REPLY,
        STATUS_UNAVAILABLE => length == 0,
        _ => false,
    };
    if !valid {
        return Err(ChannelError::Closed("Malformed Rosemary TLS key reply"));
    }
    let mut payload = vec![0; length];
    read_exact(stream, &mut payload)?;
    return Ok((status, payload));
}

fn read_exact(stream: &mut dyn Stream, buffer: &mut [u8]) -> Result<(), ChannelError> {
    return stream.read_exact(buffer).map_err(|error| {
        if error.kind() == io::ErrorKind::UnexpectedEof {
            return ChannelError::Closed("Rosemary closed its private TLS key channel");
        }
        // A receive timeout surfaces as EAGAIN
        if error.kind() == io::ErrorKind::WouldBlock {
            return ChannelError::Io(io::Error::new(io::ErrorKind::TimedOut, "timed out"));
        }
        return ChannelError::Io(error);
    });
}

/// The secrets in a non-empty key payload
fn parse_secrets(payload: &[u8]) -> Result<Secrets, ChannelError> {
    if payload.len() < 3 || payload[0] != PROTOCOL_VERSION {
        return Err(ChannelError::Invalid(
            "Unsupported Rosemary TLS key protocol",
        ));
    }
    let (kind, size, body) = (payload[1], usize::from(payload[2]), &payload[3..]);
    if kind == KIND_TLS13 && matches!(size, 32 | 48) && body.len() == 5 * size {
        let mut parts = body.chunks(size).map(<[u8]>::to_vec);
        let mut next = || parts.next().unwrap_or_default();
        return Ok(Secrets::Tls13 {
            client_handshake: next(),
            server_handshake: next(),
            client_traffic: next(),
            server_traffic: next(),
            exporter: next(),
        });
    }
    if kind == KIND_TLS12 && size == 48 && body.len() == 48 {
        return Ok(Secrets::Tls12 {
            master: body.to_vec(),
        });
    }
    return Err(ChannelError::Invalid("Malformed Rosemary TLS key payload"));
}

/// A channel over the connected Unix socket with this descriptor, which it
/// takes ownership of, with a timeout on every send and receive
#[cfg(unix)]
pub fn from_fd(fd: i32, timeout: Duration) -> io::Result<KeyChannel> {
    use std::os::fd::{FromRawFd, OwnedFd};
    use std::os::unix::net::UnixStream;

    if fd < 0 {
        return Err(io::Error::from(io::ErrorKind::InvalidInput));
    }
    // SAFETY: the caller hands over a descriptor it no longer uses
    let stream = UnixStream::from(unsafe { OwnedFd::from_raw_fd(fd) });
    let timeout = Some(timeout).filter(|timeout| !timeout.is_zero());
    stream.set_read_timeout(timeout)?;
    stream.set_write_timeout(timeout)?;
    return Ok(KeyChannel::new(Box::new(stream)));
}

#[cfg(not(unix))]
pub fn from_fd(_fd: i32, _timeout: Duration) -> io::Result<KeyChannel> {
    Err(io::Error::new(
        io::ErrorKind::Unsupported,
        "Rosemary key channels need Unix sockets",
    ))
}
