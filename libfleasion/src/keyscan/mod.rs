//! Read-only recovery of TLS secrets from the memory of a running Roblox
//! client, for the splice proxy
//!
//! Roblox links OpenSSL 3.5. Each client's `SSL_CONNECTION` holds the TLS 1.3
//! secrets in a known layout, which [`openssl`] validates by rederiving them
//! from the handshake secret, or a pointer to the TLS 1.2 session and its
//! master secret. A scan looks for connections by their client randoms, or
//! for any TLS 1.3 connection, through a [`Memory`] reader, and only ever
//! reads. A scan for several client randoms ends once it has found them all,
//! so one walk of memory serves several lookups.
//!
//! Every scanner walks memory the same way: first, one at a time, the small
//! places earlier connections were found, then every other piece of memory,
//! which the [`Lookup`]'s threads share in order of likelihood.
//!
//! Each client has its own scanner, as their processes lay out memory
//! differently:
//!
//! - [`WindowsScanner`]: the Windows player, read with `NtReadVirtualMemory`
//! - [`RosemaryScanner`]: the macOS player under Rosemary on Linux or macOS
//! - [`AndroidScanner`]: Android players under Cordial, Nightcap and Mocktail
//! - [`SoberScanner`]: the Android player under Sober
//!
//! Scanners remember where they last validated a connection, never the
//! secrets, so the next lookup in the same process starts nearby. The Python
//! module `libfleasion.keyscan`, built with the `python` feature, runs scans
//! with the GIL released.
//!
//! The other key sources live here too: [`discovery`] finds each Linux
//! client's player process, [`keylog`] reads NSS key logs a client writes
//! itself. On macOS, Fleasion directly reads its owned Rosemary process through Mach.

#[cfg(target_os = "macos")]
mod darwin;
pub mod discovery;
mod hints;
pub mod keylog;
mod memory;
pub mod openssl;
mod platform;
pub mod procfs;
#[cfg(feature = "python")]
pub(crate) mod python;
mod scanners;
#[cfg(test)]
mod tests;

use std::collections::BTreeMap;
use std::fmt;
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

#[cfg(feature = "python")]
use pyo3::prelude::*;

pub use discovery::{AndroidProcess, Client};
pub use keylog::KeyLog;
pub use memory::Memory;
#[cfg(target_os = "linux")]
pub use memory::ProcMemory;
pub use platform::{
    find_android_community_process, find_rosemary_pid, find_sober_pid, find_windows_player_pid,
    find_windows_player_ports, rosemary_memory_ready, scan_android, scan_rosemary, scan_sober,
    scan_windows,
};
pub use scanners::android::AndroidScanner;
pub use scanners::rosemary::RosemaryScanner;
pub use scanners::sober::{
    SkippedArena, SkippedMemory, SoberHeaps, SoberProcess, SoberScan, SoberScanner,
};
pub use scanners::windows::WindowsScanner;

/// The size of a TLS client random
pub const CLIENT_RANDOM_SIZE: usize = 32;

/// The TLS 1.3 version field, as OpenSSL stores it little-endian
const TLS13_VERSION_NEEDLE: [u8; 4] = [0x04, 0x03, 0x00, 0x00];

/// The size of a memory page. Where a system has larger ones, getting past an
/// unreadable page just takes a few more reads
const PAGE_SIZE: u64 = 4096;

/// A range of process memory
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Region {
    pub start: u64,
    pub size: u64,
}

impl Region {
    pub const fn new(start: u64, size: u64) -> Self {
        Self { start, size }
    }

    pub const fn end(self) -> u64 {
        self.start.saturating_add(self.size)
    }

    pub const fn contains(self, address: u64) -> bool {
        self.start <= address && address < self.end()
    }

    /// A window of at most `size` bytes around `address`, kept inside this
    /// region
    pub fn window_around(self, address: u64, size: u64) -> Self {
        let length = size.min(self.size);
        let start = address
            .saturating_sub(length / 2)
            .min(self.end() - length)
            .max(self.start);
        return Self::new(start, length);
    }

    /// The parts of this region the flagged pages cover, merged into runs
    /// in address order, from one flag per page of `page_size` bytes,
    /// starting with the page holding `self.start`
    pub fn page_runs(self, page_size: u64, flags: impl IntoIterator<Item = bool>) -> Vec<Self> {
        let mut runs: Vec<Self> = Vec::new();
        let mut page = self.start / page_size * page_size;
        for flagged in flags {
            if page >= self.end() {
                break;
            }
            if flagged {
                let start = page.max(self.start);
                let end = (page + page_size).min(self.end());
                match runs.last_mut() {
                    Some(run) if run.end() == start => run.size += end - start,
                    _ => runs.push(Self::new(start, end - start)),
                }
            }
            page += page_size;
        }
        return runs;
    }
}

/// The executable that owns a connection's `SSL_METHOD`, which a candidate's
/// method pointer must point into
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ModuleBounds {
    pub start: u64,
    pub end: u64,
}

impl ModuleBounds {
    pub const fn contains(self, address: u64) -> bool {
        self.start <= address && address < self.end
    }
}

/// What a scan looks for
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Target {
    /// Every TLS 1.3 connection, found by its version field
    AnyTls13,
    /// The connections with these client randoms, of either TLS version.
    /// A scan ends once it has found every one, so one walk of memory can
    /// serve several lookups
    ClientRandoms(Vec<[u8; CLIENT_RANDOM_SIZE]>),
}

impl From<Option<[u8; CLIENT_RANDOM_SIZE]>> for Target {
    /// The connection with a client random, or every TLS 1.3 connection
    /// without one
    fn from(client_random: Option<[u8; CLIENT_RANDOM_SIZE]>) -> Self {
        return client_random.map_or(Self::AnyTls13, Self::client_random);
    }
}

impl Target {
    /// The connection with this client random
    pub fn client_random(client_random: [u8; CLIENT_RANDOM_SIZE]) -> Self {
        Self::ClientRandoms(vec![client_random])
    }

    /// The connections with these client randoms, each kept once, in the
    /// order given
    pub fn client_randoms(
        client_randoms: impl IntoIterator<Item = [u8; CLIENT_RANDOM_SIZE]>,
    ) -> Self {
        let mut unique: Vec<[u8; CLIENT_RANDOM_SIZE]> = Vec::new();
        for client_random in client_randoms {
            if !unique.contains(&client_random) {
                unique.push(client_random);
            }
        }
        return Self::ClientRandoms(unique);
    }

    pub const fn is_targeted(&self) -> bool {
        matches!(self, Self::ClientRandoms(_))
    }

    /// The byte strings a scan searches for, all of [`Self::needle_len`]
    fn needles(&self) -> Vec<&[u8]> {
        match self {
            Self::AnyTls13 => vec![&TLS13_VERSION_NEEDLE],
            Self::ClientRandoms(randoms) => randoms.iter().map(<[u8; 32]>::as_slice).collect(),
        }
    }

    /// The length of every needle
    const fn needle_len(&self) -> usize {
        match self {
            Self::AnyTls13 => TLS13_VERSION_NEEDLE.len(),
            Self::ClientRandoms(_) => CLIENT_RANDOM_SIZE,
        }
    }

    /// Where the needle sits inside a connection
    fn field_offset(&self, layout: &openssl::ConnectionLayout) -> u64 {
        let offset = match self {
            Self::AnyTls13 => openssl::VERSION_OFFSET,
            Self::ClientRandoms(_) => layout.client_random,
        };
        return offset as u64;
    }

    /// Whether `found` holds every connection the scan looks for. Never so
    /// for a scan of every TLS 1.3 connection
    fn is_complete(&self, found: &SecretMap) -> bool {
        match self {
            Self::AnyTls13 => false,
            Self::ClientRandoms(randoms) => {
                randoms.iter().all(|random| found.get(random).is_some())
            }
        }
    }
}

/// One scan: what it looks for, the token that stops it, how many threads
/// may read for it, and whether it reads only memory held in RAM
#[derive(Clone, Debug)]
pub struct Lookup {
    pub target: Target,
    pub stop: StopToken,
    /// The most threads reading memory once the likeliest places missed
    pub threads: NonZeroUsize,
    /// Skip pages the process does not hold in RAM, where the reader can
    /// tell, so the scan pages nothing in. A live connection's memory is
    /// in RAM, since the process touches it for every record
    pub resident_only: bool,
}

impl Lookup {
    /// A scan for `target` on one thread, stopped by `stop`
    pub fn new(target: Target, stop: &StopToken) -> Self {
        Self {
            target,
            stop: stop.clone(),
            threads: NonZeroUsize::MIN,
            resident_only: false,
        }
    }

    /// The same scan, read by up to `threads` threads
    #[must_use]
    pub fn with_threads(self, threads: NonZeroUsize) -> Self {
        Self { threads, ..self }
    }

    /// The same scan, reading only memory held in RAM when `resident_only`
    #[must_use]
    pub fn with_resident_only(self, resident_only: bool) -> Self {
        Self {
            resident_only,
            ..self
        }
    }
}

/// Asks a running scan to stop at its next chunk. Shared between threads
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.keyscan", frozen))]
#[derive(Clone, Debug, Default)]
pub struct StopToken {
    flag: Arc<AtomicBool>,
}

impl StopToken {
    pub fn new() -> Self {
        Self::default()
    }
}

#[cfg_attr(feature = "python", pymethods)]
impl StopToken {
    /// Ask every scan holding this token to stop
    pub fn set(&self) {
        self.flag.store(true, Ordering::Relaxed);
    }

    /// Whether the scans should stop
    pub fn is_set(&self) -> bool {
        self.flag.load(Ordering::Relaxed)
    }
}

/// The secrets recovered for one connection
#[derive(Clone, PartialEq, Eq)]
pub enum Secrets {
    /// TLS 1.3 handshake and application traffic secrets
    Tls13 {
        client_handshake: Vec<u8>,
        server_handshake: Vec<u8>,
        client_traffic: Vec<u8>,
        server_traffic: Vec<u8>,
        exporter: Vec<u8>,
    },
    /// A TLS 1.2 master secret. Only an authenticated record proves it
    /// belongs to the connection
    Tls12 { master: Vec<u8> },
}

impl Secrets {
    /// Each secret under its NSS key log label
    pub fn labelled(&self) -> Vec<(&'static str, &[u8])> {
        match self {
            Self::Tls13 {
                client_handshake,
                server_handshake,
                client_traffic,
                server_traffic,
                exporter,
            } => vec![
                ("CLIENT_HANDSHAKE_TRAFFIC_SECRET", client_handshake),
                ("SERVER_HANDSHAKE_TRAFFIC_SECRET", server_handshake),
                ("CLIENT_TRAFFIC_SECRET_0", client_traffic),
                ("SERVER_TRAFFIC_SECRET_0", server_traffic),
                ("EXPORTER_SECRET", exporter),
            ],
            Self::Tls12 { master } => vec![("CLIENT_RANDOM", master)],
        }
    }
}

impl fmt::Debug for Secrets {
    /// The labels only: the secrets themselves never appear in debug output
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let labels: Vec<&str> = self.labelled().iter().map(|(label, _)| *label).collect();
        f.debug_struct("Secrets").field("labels", &labels).finish()
    }
}

/// A validated connection
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Found {
    pub client_random: [u8; CLIENT_RANDOM_SIZE],
    pub secrets: Secrets,
}

/// Recovered secrets by client random. In Python, a dict from the client
/// random to its `Secrets`
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct SecretMap(pub BTreeMap<[u8; CLIENT_RANDOM_SIZE], Secrets>);

impl SecretMap {
    pub fn insert(&mut self, found: Found) {
        self.0.insert(found.client_random, found.secrets);
    }

    pub fn get(&self, client_random: &[u8; CLIENT_RANDOM_SIZE]) -> Option<&Secrets> {
        self.0.get(client_random)
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}
