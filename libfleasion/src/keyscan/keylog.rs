//! NSS key log files, which a client writes itself when asked to through
//! `SSLKEYLOGFILE`

use std::collections::BTreeMap;
use std::fmt;
use std::fs;
use std::io::{self, BufRead, BufReader, Seek, SeekFrom};
use std::path::Path;

use super::CLIENT_RANDOM_SIZE;

/// The most of a key log that is read, over 1,000 connections of it.
/// Clients append to it, so the end of a larger one holds the newest, and a
/// lookup rereads it several times a second
const MAX_KEYLOG_SIZE: u64 = 1024 * 1024;

/// Secrets by client random, then by NSS label. A log may hold only some of
/// a connection's secrets, as clients write them as they go. In Python, the
/// same dict as a scan returns
#[derive(Clone, Default, PartialEq, Eq)]
pub struct KeyLog(pub BTreeMap<[u8; CLIENT_RANDOM_SIZE], BTreeMap<String, Vec<u8>>>);

impl fmt::Debug for KeyLog {
    /// The labels only: the secrets themselves never appear in debug output
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let labels = self.0.iter().map(|(client_random, secrets)| {
            return (client_random, secrets.keys().collect::<Vec<_>>());
        });
        f.debug_map().entries(labels).finish()
    }
}

impl KeyLog {
    pub fn insert(
        &mut self,
        client_random: [u8; CLIENT_RANDOM_SIZE],
        label: &str,
        secret: Vec<u8>,
    ) {
        self.0
            .entry(client_random)
            .or_default()
            .insert(label.to_owned(), secret);
    }

    pub fn get(
        &self,
        client_random: &[u8; CLIENT_RANDOM_SIZE],
    ) -> Option<&BTreeMap<String, Vec<u8>>> {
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
        let Ok(random) = random.try_into() else {
            return;
        };
        if matches!(secret.len(), 32 | 48) {
            self.insert(random, label, secret);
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

    /// Read the last 1 MiB of a key log file, from the first whole line in
    /// it. A symlink or an unreadable file gives no secrets, and a line
    /// that is not ASCII ends the read
    pub fn read(path: &Path) -> Self {
        let mut log = Self::default();
        let Ok(metadata) = fs::symlink_metadata(path) else {
            return log;
        };
        if metadata.file_type().is_symlink() {
            return log;
        }
        let Ok(reader) = open_newest(path, metadata.len()) else {
            return log;
        };
        for line in reader.split(b'\n') {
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

/// Open a file of `size` bytes at the first line that starts within its last
/// [`MAX_KEYLOG_SIZE`] bytes
fn open_newest(path: &Path, size: u64) -> io::Result<BufReader<fs::File>> {
    let mut reader = BufReader::new(fs::File::open(path)?);
    if size > MAX_KEYLOG_SIZE {
        // Starting on the byte before finds the end of the line before, so a
        // line starting right at the limit is kept
        reader.seek(SeekFrom::Start(size - MAX_KEYLOG_SIZE - 1))?;
        reader.skip_until(b'\n')?;
    }
    return Ok(reader);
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
