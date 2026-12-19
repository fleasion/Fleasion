//! Validation of OpenSSL connection structures read from memory
//!
//! A TLS 1.3 candidate is accepted only when its application traffic,
//! Finished and exporter secrets all rederive from its handshake and master
//! secrets, so random memory never passes. A TLS 1.2 candidate is accepted on
//! structure alone; the splice proxy trusts its master secret only once a
//! record authenticates with it.

use std::borrow::Cow;

use subtle::ConstantTimeEq;

use super::{CLIENT_RANDOM_SIZE, Found, Memory, ModuleBounds, Secrets};
use crate::tls::{HashAlgorithm, expand_label};

/// How much of a connection the TLS 1.3 validator reads
pub const STRUCT_SIZE: usize = 0x900;

pub const TLS12_VERSION: u32 = 0x303;
pub const TLS13_VERSION: u32 = 0x304;

/// A random or secret with fewer distinct bytes than this is not credible
const MIN_DISTINCT_BYTES: usize = 20;

/// The start of an `SSL_SESSION`: its version, master key length and key
const SESSION_KEY_LENGTH_OFFSET: usize = 8;
const SESSION_MASTER_OFFSET: usize = 80;
const TLS12_MASTER_SIZE: usize = 48;
const SESSION_READ_SIZE: usize = SESSION_MASTER_OFFSET + TLS12_MASTER_SIZE;

/// Pointers outside the canonical user address range, or unaligned, are not
/// heap allocations
const MIN_POINTER: u64 = 0x10000;
const MAX_POINTER: u64 = 0x0000_8000_0000_0000;

/// Field offsets of one build's connection: an `SSL_CONNECTION`, or an `SSL`
/// before OpenSSL 3.2
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ConnectionLayout {
    /// The negotiated protocol version, as a little-endian `u32`
    pub version: usize,
    /// The `SSL_METHOD` pointer
    pub method: usize,
    /// The pointer to the `SSL3_STATE` holding the hello randoms, whose
    /// offsets are then within it. Since OpenSSL 3 the connection itself
    /// holds them
    pub state: Option<usize>,
    /// A flags word that is zero on a client connection
    pub flags: usize,
    pub server_random: usize,
    pub client_random: usize,
    pub handshake_secret: usize,
    pub master_secret: usize,
    pub client_finished: usize,
    pub server_finished: usize,
    /// The transcript hash through the server Finished
    pub finished_hash: usize,
    /// The transcript hash through the ServerHello
    pub handshake_hash: usize,
    pub client_traffic: usize,
    pub server_traffic: usize,
    pub exporter: usize,
    /// Where the TLS 1.2 session pointer may be, which varies with build
    /// options
    pub sessions: [usize; 2],
}

impl ConnectionLayout {
    /// How much of a connection the TLS 1.2 validator reads
    pub const fn tls12_size(&self) -> usize {
        let mut size = self.version + 4;
        let fields = [
            self.flags + 4,
            self.client_random + CLIENT_RANDOM_SIZE,
            self.server_random + CLIENT_RANDOM_SIZE,
            self.sessions[0] + 8,
            self.sessions[1] + 8,
        ];
        let mut index = 0;
        while index < fields.len() {
            if fields[index] > size {
                size = fields[index];
            }
            index += 1;
        }
        return size;
    }
}

/// The Windows x64 build of OpenSSL 3.5, in Roblox since 0.688. The first
/// session pointer was verified against Roblox Studio 0.746 in Vinegar; the
/// second covers other build options
pub const WINDOWS_LAYOUT: ConnectionLayout = ConnectionLayout {
    version: 0x48,
    method: 0x18,
    state: None,
    flags: 0x78,
    server_random: 0x164,
    client_random: 0x184,
    handshake_secret: 0x5B4,
    master_secret: 0x5F4,
    client_finished: 0x674,
    server_finished: 0x6B4,
    finished_hash: 0x6F4,
    handshake_hash: 0x734,
    client_traffic: 0x774,
    server_traffic: 0x7B4,
    exporter: 0x7F4,
    sessions: [0x8F8, 0x900],
};

/// The Windows x64 build of OpenSSL 3.4, in Roblox from 0.664 to 0.687. The
/// fields 3.5 added put its randoms 0x40 and its secrets 0x78 bytes earlier
pub const WINDOWS_3_4_LAYOUT: ConnectionLayout = ConnectionLayout {
    version: 0x48,
    method: 0x18,
    state: None,
    flags: 0x78,
    server_random: 0x124,
    client_random: 0x144,
    handshake_secret: 0x53C,
    master_secret: 0x57C,
    client_finished: 0x5FC,
    server_finished: 0x63C,
    finished_hash: 0x67C,
    handshake_hash: 0x6BC,
    client_traffic: 0x6FC,
    server_traffic: 0x73C,
    exporter: 0x77C,
    sessions: [0x880, 0x888],
};

/// The Windows x64 build of OpenSSL 1.1.1, in Roblox until 0.663. Verified in
/// a live 0.621 player
pub const WINDOWS_1_1_LAYOUT: ConnectionLayout = ConnectionLayout {
    version: 0x00,
    method: 0x08,
    state: Some(0xA8),
    flags: 0x38,
    server_random: 0x98,
    client_random: 0xB8,
    handshake_secret: 0x174,
    master_secret: 0x1B4,
    client_finished: 0x234,
    server_finished: 0x274,
    finished_hash: 0x2B4,
    handshake_hash: 0x2F4,
    client_traffic: 0x334,
    server_traffic: 0x374,
    exporter: 0x3B4,
    sessions: [0x508, 0x508],
};

/// Every Windows build Roblox still serves, the current one first
pub const WINDOWS_LAYOUTS: [ConnectionLayout; 3] =
    [WINDOWS_LAYOUT, WINDOWS_3_4_LAYOUT, WINDOWS_1_1_LAYOUT];

/// The LP64 build shared by the macOS and Android players. Its TLS 1.3
/// layout is confirmed in live Mocktail, Sober and Rosemary processes; the
/// TLS 1.2 session pointers are not yet verified
pub const LP64_LAYOUT: ConnectionLayout = ConnectionLayout {
    version: 0x48,
    method: 0x18,
    state: None,
    flags: 0x7C,
    server_random: 0x168,
    client_random: 0x188,
    handshake_secret: 0x5BC,
    master_secret: 0x5FC,
    client_finished: 0x67C,
    server_finished: 0x6BC,
    finished_hash: 0x6FC,
    handshake_hash: 0x73C,
    client_traffic: 0x77C,
    server_traffic: 0x7BC,
    exporter: 0x7FC,
    sessions: [0x900, 0x908],
};

fn u32_at(raw: &[u8], offset: usize) -> Option<u32> {
    let bytes = raw.get(offset..offset + 4)?;
    return Some(u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]));
}

fn u64_at(raw: &[u8], offset: usize) -> Option<u64> {
    let bytes: [u8; 8] = raw.get(offset..offset + 8)?.try_into().ok()?;
    return Some(u64::from_le_bytes(bytes));
}

fn distinct_bytes(bytes: &[u8]) -> usize {
    let mut seen = [false; 256];
    for &byte in bytes {
        seen[usize::from(byte)] = true;
    }
    return seen.iter().filter(|&&present| present).count();
}

fn credible(bytes: &[u8]) -> bool {
    distinct_bytes(bytes) >= MIN_DISTINCT_BYTES
}

/// The heap pointer at `offset`, if it can be one
fn heap_pointer(raw: &[u8], offset: usize) -> Option<u64> {
    return u64_at(raw, offset)
        .filter(|pointer| (MIN_POINTER..MAX_POINTER).contains(pointer) && pointer & 7 == 0);
}

/// The client random of a connection, if both its hello randoms look random
fn hello_randoms(
    raw: &[u8],
    layout: &ConnectionLayout,
    memory: &dyn Memory,
) -> Option<[u8; CLIENT_RANDOM_SIZE]> {
    let Some(state) = layout.state else {
        return credible_randoms(raw, layout);
    };
    let size = layout.client_random.max(layout.server_random) + CLIENT_RANDOM_SIZE;
    return credible_randoms(&memory.read_vec(heap_pointer(raw, state)?, size), layout);
}

/// The client random in the structure that holds the hello randoms, if both
/// look random
pub fn credible_randoms(raw: &[u8], layout: &ConnectionLayout) -> Option<[u8; CLIENT_RANDOM_SIZE]> {
    let client: [u8; CLIENT_RANDOM_SIZE] = raw
        .get(layout.client_random..layout.client_random + CLIENT_RANDOM_SIZE)?
        .try_into()
        .ok()?;
    let server = raw.get(layout.server_random..layout.server_random + CLIENT_RANDOM_SIZE)?;
    return (credible(&client) && credible(server)).then_some(client);
}

/// The method pointer of a connection
fn method(raw: &[u8], layout: &ConnectionLayout) -> Option<u64> {
    u64_at(raw, layout.method)
}

/// The protocol version of a connection
fn version(raw: &[u8], layout: &ConnectionLayout) -> Option<u32> {
    u32_at(raw, layout.version)
}

/// Validate a TLS 1.3 client connection, at least [`STRUCT_SIZE`] bytes, by
/// rederiving its secrets
pub fn validate_tls13(raw: &[u8], layout: &ConnectionLayout, memory: &dyn Memory) -> Option<Found> {
    if raw.len() < STRUCT_SIZE
        || version(raw, layout)? != TLS13_VERSION
        || u32_at(raw, layout.flags)? != 0
    {
        return None;
    }
    let client_random = hello_randoms(raw, layout, memory)?;

    // The hash length shows in how much of each 64-byte transcript hash
    // buffer is used, with zeros after it
    let finished_buffer = raw.get(layout.finished_hash..layout.finished_hash + 64)?;
    let handshake_buffer = raw.get(layout.handshake_hash..layout.handshake_hash + 64)?;
    let size = [32, 48, 64].into_iter().find(|&size| {
        credible(&finished_buffer[..size])
            && credible(&handshake_buffer[..size])
            && finished_buffer[size..].iter().all(|&byte| byte == 0)
            && handshake_buffer[size..].iter().all(|&byte| byte == 0)
    })?;
    let hash = match size {
        32 => HashAlgorithm::Sha256,
        48 => HashAlgorithm::Sha384,
        _ => return None,
    };

    let field = |offset: usize| raw.get(offset..offset + size);
    let derive = |secret: &[u8], label: &[u8], context: &[u8]| {
        expand_label(secret, label, size, hash, context).ok()
    };
    let handshake_secret = field(layout.handshake_secret)?;
    let master_secret = field(layout.master_secret)?;
    let finished_hash = &finished_buffer[..size];
    let handshake_hash = &handshake_buffer[..size];

    let client_handshake = derive(handshake_secret, b"c hs traffic", handshake_hash)?;
    let server_handshake = derive(handshake_secret, b"s hs traffic", handshake_hash)?;
    let client_traffic = field(layout.client_traffic)?;
    let server_traffic = field(layout.server_traffic)?;
    let exporter = field(layout.exporter)?;

    let checks = [
        (
            client_traffic,
            derive(master_secret, b"c ap traffic", finished_hash)?,
        ),
        (
            server_traffic,
            derive(master_secret, b"s ap traffic", finished_hash)?,
        ),
        (
            field(layout.client_finished)?,
            derive(&client_handshake, b"finished", b"")?,
        ),
        (
            field(layout.server_finished)?,
            derive(&server_handshake, b"finished", b"")?,
        ),
        (
            exporter,
            derive(master_secret, b"exp master", finished_hash)?,
        ),
    ];
    if !checks
        .iter()
        .all(|(stored, derived)| bool::from(stored.ct_eq(derived)))
    {
        return None;
    }

    return Some(Found {
        client_random,
        secrets: Secrets::Tls13 {
            client_handshake,
            server_handshake,
            client_traffic: client_traffic.to_vec(),
            server_traffic: server_traffic.to_vec(),
            exporter: exporter.to_vec(),
        },
    });
}

/// Find a credible TLS 1.2 master secret through a client connection's
/// session pointer, reading the session from `memory`
pub fn validate_tls12(raw: &[u8], layout: &ConnectionLayout, memory: &dyn Memory) -> Option<Found> {
    if raw.len() < layout.tls12_size()
        || version(raw, layout)? != TLS12_VERSION
        || u32_at(raw, layout.flags)? != 0
    {
        return None;
    }
    let client_random = hello_randoms(raw, layout, memory)?;

    for offset in layout.sessions {
        let Some(pointer) = heap_pointer(raw, offset) else {
            continue;
        };
        let mut session = [0; SESSION_READ_SIZE];
        if !memory.read_exact(pointer, &mut session) {
            continue;
        }
        if u32_at(&session, 0) != Some(TLS12_VERSION)
            || u64_at(&session, SESSION_KEY_LENGTH_OFFSET) != Some(TLS12_MASTER_SIZE as u64)
        {
            continue;
        }
        let master = &session[SESSION_MASTER_OFFSET..];
        if credible(master) {
            return Some(Found {
                client_random,
                secrets: Secrets::Tls12 {
                    master: master.to_vec(),
                },
            });
        }
    }
    return None;
}

/// Validate a Windows candidate at `address`, reading it from `memory`.
/// Its method pointer must be inside the player executable
pub fn validate_windows_candidate(
    memory: &dyn Memory,
    address: u64,
    layout: &ConnectionLayout,
    module: ModuleBounds,
) -> Option<Found> {
    let mut raw = memory.read_vec(address, STRUCT_SIZE);
    if raw.len() < STRUCT_SIZE {
        return None;
    }
    if version(&raw, layout)? == TLS12_VERSION {
        raw = memory.read_vec(address, layout.tls12_size());
        if raw.len() < layout.tls12_size() {
            return None;
        }
    }
    if !module.contains(method(&raw, layout)?) {
        return None;
    }
    return validate_tls13(&raw, layout, memory).or_else(|| validate_tls12(&raw, layout, memory));
}

/// Validate an LP64 candidate found at `position` in a chunk read from
/// `chunk_address`, where the needle sits `field_offset` bytes into it.
/// With known `module` bounds, its method pointer must be inside them
pub fn validate_lp64_candidate(
    memory: &dyn Memory,
    chunk: &[u8],
    chunk_address: u64,
    position: usize,
    field_offset: u64,
    module: Option<ModuleBounds>,
) -> Option<Found> {
    let address = (chunk_address + position as u64).checked_sub(field_offset)?;

    // The chunk usually holds the whole TLS 1.3 connection already
    let in_chunk = position
        .checked_sub(usize::try_from(field_offset).ok()?)
        .and_then(|start| chunk.get(start..start + STRUCT_SIZE));
    let raw = match in_chunk {
        Some(raw) => Cow::Borrowed(raw),
        None => Cow::Owned(memory.read_vec(address, STRUCT_SIZE)),
    };
    if raw.len() != STRUCT_SIZE {
        return None;
    }
    if module.is_some_and(|module| {
        !method(&raw, &LP64_LAYOUT).is_some_and(|method| module.contains(method))
    }) {
        return None;
    }
    if version(&raw, &LP64_LAYOUT)? != TLS12_VERSION {
        return validate_tls13(&raw, &LP64_LAYOUT, memory);
    }

    // Only a plausible TLS 1.2 connection costs the longer read
    let raw = memory.read_vec(address, LP64_LAYOUT.tls12_size());
    if raw.len() != LP64_LAYOUT.tls12_size() {
        return None;
    }
    return validate_tls12(&raw, &LP64_LAYOUT, memory);
}
