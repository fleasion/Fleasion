//! NSS key log files, which a client writes itself when asked to through
//! `SSLKEYLOGFILE`

use std::collections::BTreeMap;
use std::fmt::Write;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::Path;

use super::CLIENT_RANDOM_SIZE;

/// Larger files are not key logs Fleasion asked for, and are ignored
const MAX_KEYLOG_SIZE: u64 = 8 * 1024 * 1024;

/// Secrets by client random in lowercase hex, then by NSS label. In Python,
/// the same dict as a scan returns
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct KeyLog(pub BTreeMap<String, BTreeMap<String, Vec<u8>>>);

impl KeyLog {
    pub fn insert(&mut self, client_random: &[u8], label: &str, secret: Vec<u8>) {
        let hex = encode_hex(client_random);
        self.0
            .entry(hex)
            .or_default()
            .insert(label.to_owned(), secret);
    }

    pub fn get(&self, client_random: &str) -> Option<&BTreeMap<String, Vec<u8>>> {
        self.0.get(client_random)
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Add one `LABEL client_random secret` line. Comments, malformed lines
    /// and secrets of implausible length are skipped
    pub fn add_line(&mut self, line: &str) {
        let parts: Vec<&str> = line.split_whitespace().collect();
        let [label, random, secret] = parts[..] else {
            return;
        };
        if label.starts_with('#') {
            return;
        }
        let (Some(random), Some(secret)) = (decode_hex(random), decode_hex(secret)) else {
            return;
        };
        if random.len() == CLIENT_RANDOM_SIZE && matches!(secret.len(), 32 | 48) {
            self.insert(&random, label, secret);
        }
    }

    /// Parse key log text
    pub fn parse(text: &str) -> Self {
        let mut log = Self::default();
        for line in text.lines() {
            log.add_line(line);
        }
        return log;
    }

    /// Read a key log file. A symlink, a file over 8 MiB or an unreadable
    /// file gives no secrets, and a line that is not ASCII ends the read
    pub fn read(path: &Path) -> Self {
        let mut log = Self::default();
        let Ok(metadata) = fs::symlink_metadata(path) else {
            return log;
        };
        if metadata.file_type().is_symlink() || metadata.len() > MAX_KEYLOG_SIZE {
            return log;
        }
        let Ok(file) = fs::File::open(path) else {
            return log;
        };
        for line in BufReader::new(file).split(b'\n') {
            let Ok(line) = line else {
                break;
            };
            if !line.is_ascii() {
                break;
            }
            log.add_line(&String::from_utf8_lossy(&line));
        }
        return log;
    }
}

/// Encode bytes as lowercase hex
pub fn encode_hex(bytes: &[u8]) -> String {
    let mut text = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        let _ = write!(text, "{byte:02x}");
    }
    return text;
}

/// Decode hex in either case, or `None`
pub fn decode_hex(text: &str) -> Option<Vec<u8>> {
    if !text.len().is_multiple_of(2) || !text.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return None;
    }
    let (pairs, _) = text.as_bytes().as_chunks::<2>();
    return pairs
        .iter()
        .map(|pair| u8::from_str_radix(std::str::from_utf8(pair).ok()?, 16).ok())
        .collect();
}
