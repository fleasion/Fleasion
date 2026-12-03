//! One scanner per client, and the chunked search they share

pub mod android;
pub mod rosemary;
pub mod sober;
pub mod windows;

use memchr::memmem::Finder;

use super::openssl::validate_lp64_candidate;
use super::{Memory, ModuleBounds, Outcome, Region, SecretMap, StopToken, Target, positions};

/// One scan in progress: what it looks for, where it reads from and what it
/// has found so far
pub(crate) struct Scan<'a> {
    pub memory: &'a dyn Memory,
    pub target: &'a Target,
    pub finder: Finder<'a>,
    /// Where the needle sits inside a connection
    pub field_offset: u64,
    pub stop: &'a StopToken,
    pub found: SecretMap,
    /// Reused for every chunk
    pub buffer: Vec<u8>,
}

impl<'a> Scan<'a> {
    pub fn new(
        memory: &'a dyn Memory,
        target: &'a Target,
        field_offset: u64,
        stop: &'a StopToken,
    ) -> Self {
        Self {
            memory,
            target,
            finder: Finder::new(target.needle()),
            field_offset,
            stop,
            found: SecretMap::default(),
            buffer: Vec::new(),
        }
    }

    /// Bytes added to each chunk so a needle across a chunk boundary is
    /// still found whole
    pub fn overlap(&self) -> u64 {
        self.target.needle().len() as u64 - 1
    }

    /// Read up to `length` bytes at `address` into the buffer, returning how
    /// many were read
    pub fn read_chunk(&mut self, address: u64, length: u64) -> usize {
        self.buffer
            .resize(usize::try_from(length).unwrap_or(usize::MAX), 0);
        return self.memory.read(address, &mut self.buffer);
    }

    /// Validate every LP64 candidate in the first `read` bytes of a chunk
    /// read from `address`, passing each valid connection's address to
    /// `on_valid`
    pub fn check_lp64_chunk(
        &mut self,
        address: u64,
        read: usize,
        module: Option<ModuleBounds>,
        on_valid: &mut impl FnMut(u64),
    ) -> Outcome {
        let Self {
            memory,
            target,
            finder,
            field_offset,
            found,
            buffer,
            ..
        } = self;
        let chunk = &buffer[..read];
        for position in positions(finder, chunk) {
            let Some(connection) =
                validate_lp64_candidate(*memory, chunk, address, position, *field_offset, module)
            else {
                continue;
            };
            on_valid(address + position as u64 - *field_offset);
            let matched = target.is_match(&connection.client_random);
            found.insert(connection);
            if matched {
                return Outcome::Matched;
            }
        }
        return Outcome::Exhausted;
    }

    /// Search `window` for LP64 connections in fixed chunks
    pub fn lp64_chunks(
        &mut self,
        window: Region,
        chunk_size: u64,
        module: Option<ModuleBounds>,
        mut on_valid: impl FnMut(u64),
    ) -> Outcome {
        let mut offset = 0;
        while offset < window.size {
            if self.stop.is_set() {
                return Outcome::Stopped;
            }
            let address = window.start + offset;
            let read = self.read_chunk(
                address,
                (chunk_size + self.overlap()).min(window.size - offset),
            );
            if self.check_lp64_chunk(address, read, module, &mut on_valid) == Outcome::Matched {
                return Outcome::Matched;
            }
            offset += chunk_size;
        }
        return Outcome::Exhausted;
    }
}
