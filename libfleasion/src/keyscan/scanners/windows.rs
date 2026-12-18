//! The Windows player: private committed memory, read in chunks, starting
//! where earlier connections were validated

use memchr::memmem::Finder;

use super::Scan;
use crate::keyscan::hints::HintStore;
use crate::keyscan::openssl::{
    ConnectionLayout, WINDOWS_LAYOUTS, credible_randoms, validate_windows_candidate,
};
use crate::keyscan::{
    CLIENT_RANDOM_SIZE, Found, Memory, ModuleBounds, Region, SecretMap, StopToken, Target,
    positions,
};

const CHUNK_SIZE: u64 = 4 * 1024 * 1024;
const NEARBY_SIZE: u64 = 256 * 1024;
const MAX_HINTED_PROCESSES: usize = 8;
const MAX_HINTS: usize = 8;

/// Scans the Windows player for OpenSSL connections
///
/// It remembers which chunks held validated connections and scans those
/// first, and for a targeted lookup first searches a small window around
/// each earlier connection. A miss always falls back to every region.
#[derive(Debug)]
pub struct WindowsScanner {
    chunk_size: u64,
    nearby_size: u64,
    /// A chunk that held a connection: its region and offset
    chunks: HintStore<u32, (Region, u64)>,
    /// A validated connection: its region and address
    connections: HintStore<u32, (Region, u64)>,
}

impl Default for WindowsScanner {
    fn default() -> Self {
        Self::new(CHUNK_SIZE, NEARBY_SIZE)
    }
}

impl WindowsScanner {
    /// A scanner reading `chunk_size` bytes at a time, and `nearby_size`
    /// bytes around earlier connections
    pub const fn new(chunk_size: u64, nearby_size: u64) -> Self {
        Self {
            chunk_size,
            nearby_size,
            chunks: HintStore::new(MAX_HINTED_PROCESSES, MAX_HINTS),
            connections: HintStore::new(MAX_HINTED_PROCESSES, MAX_HINTS),
        }
    }

    /// Scan `regions` of process `pid`. Connections must belong to the
    /// player executable at `module`
    pub fn scan(
        &self,
        memory: &dyn Memory,
        pid: u32,
        regions: &[Region],
        module: ModuleBounds,
        target: &Target,
        stop: &StopToken,
    ) -> SecretMap {
        let mut scan = Scan::new(memory, target, stop);
        let chunk_length = self.chunk_size + scan.overlap();

        // Check every needle in a chunk read from `start`, for connections
        // that begin at or after `floor`. True once the target is found or
        // the scan is stopped
        let visit = |scan: &mut Scan<'_>, start: u64, floor: u64, region: Region, length: u64| {
            if scan.stop.is_set() {
                return true;
            }
            let read = scan.read_chunk(start, length);
            let Scan {
                memory,
                finder,
                found,
                buffer,
                ..
            } = scan;
            let candidates = positions(finder, &buffer[..read]).flat_map(|position| {
                let needle = start + position as u64;
                WINDOWS_LAYOUTS.iter().filter_map(move |layout| {
                    let address = needle.checked_sub(target.field_offset(layout))?;
                    return (address >= floor).then_some((address, layout));
                })
            });
            for (address, layout) in candidates {
                let connection = if target.is_targeted() && layout.state.is_some() {
                    self.find_state_owner(*memory, pid, regions, address, layout, module, stop)
                } else {
                    validate_windows_candidate(*memory, address, layout, module)
                };
                let Some(connection) = connection else {
                    continue;
                };
                self.connections.remember(pid, (region, address));
                self.remember_chunk(pid, region, address - region.start);
                let matched = target.is_match(&connection.client_random);
                found.insert(connection);
                if matched {
                    return true;
                }
            }
            return false;
        };

        if target.is_targeted() {
            for (window, region) in self.nearby_windows(pid, regions) {
                if visit(&mut scan, window.start, window.start, region, window.size) {
                    return scan.found;
                }
            }
        }
        for (region, offset) in self.prioritize(pid, regions) {
            let length = chunk_length.min(region.size - offset);
            let start = region.start + offset;
            if visit(&mut scan, start, region.start, region, length) {
                return scan.found;
            }
        }
        return scan.found;
    }

    /// The connection whose hello randoms are in the separate state at
    /// `state`, found by searching for the pointer to it
    #[expect(clippy::too_many_arguments, reason = "one scan's whole context")]
    fn find_state_owner(
        &self,
        memory: &dyn Memory,
        pid: u32,
        regions: &[Region],
        state: u64,
        layout: &ConnectionLayout,
        module: ModuleBounds,
        stop: &StopToken,
    ) -> Option<Found> {
        // The client random is also in handshake buffers, which nothing
        // points to; the server random before it tells the state apart
        let size = layout.client_random + CLIENT_RANDOM_SIZE;
        credible_randoms(&memory.read_vec(state, size), layout)?;

        let pointer = state.to_le_bytes();
        let finder = Finder::new(&pointer);
        let field = layout.state? as u64;
        for (region, offset) in self.prioritize(pid, regions) {
            if stop.is_set() {
                return None;
            }
            let start = region.start + offset;
            let length = (self.chunk_size + pointer.len() as u64 - 1).min(region.size - offset);
            let chunk = memory.read_vec(start, usize::try_from(length).unwrap_or(usize::MAX));
            for position in positions(&finder, &chunk) {
                let Some(address) = (start + position as u64).checked_sub(field) else {
                    continue;
                };
                if let Some(found) = validate_windows_candidate(memory, address, layout, module) {
                    self.remember_chunk(pid, region, offset);
                    return Some(found);
                }
            }
        }
        return None;
    }

    /// Every chunk of `regions` by its region and offset, those that held
    /// connections first
    fn prioritize(&self, pid: u32, regions: &[Region]) -> impl Iterator<Item = (Region, u64)> {
        return self
            .prioritize_regions(pid, regions)
            .into_iter()
            .flat_map(move |region| {
                self.prioritize_chunks(pid, region)
                    .into_iter()
                    .map(move |offset| (region, offset))
            });
    }

    /// Remember the chunk holding `offset` in `region`
    pub(crate) fn remember_chunk(&self, pid: u32, region: Region, offset: u64) {
        let chunk = offset / self.chunk_size * self.chunk_size;
        self.chunks.remember(pid, (region, chunk));
    }

    /// Regions that held connections first, then the rest in order
    fn prioritize_regions(&self, pid: u32, regions: &[Region]) -> Vec<Region> {
        let mut ordered: Vec<Region> = Vec::with_capacity(regions.len());
        for (region, _) in self.chunks.get(pid) {
            if regions.contains(&region) && !ordered.contains(&region) {
                ordered.push(region);
            }
        }
        let hinted = ordered.clone();
        ordered.extend(regions.iter().filter(|region| !hinted.contains(region)));
        return ordered;
    }

    /// Chunk offsets in `region` that held connections first, then the rest
    fn prioritize_chunks(&self, pid: u32, region: Region) -> Vec<u64> {
        let mut ordered = Vec::new();
        for (hinted, offset) in self.chunks.get(pid) {
            if hinted == region
                && offset < region.size
                && offset % self.chunk_size == 0
                && !ordered.contains(&offset)
            {
                ordered.push(offset);
            }
        }
        let hinted = ordered.clone();
        let chunk_size = usize::try_from(self.chunk_size).unwrap_or(usize::MAX);
        ordered.extend(
            (0..region.size)
                .step_by(chunk_size)
                .filter(|offset| !hinted.contains(offset)),
        );
        return ordered;
    }

    /// Windows from each earlier connection onwards, inside regions still
    /// mapped, with the region each belongs to
    fn nearby_windows(&self, pid: u32, regions: &[Region]) -> Vec<(Region, Region)> {
        let mut windows: Vec<(Region, Region)> = Vec::new();
        for (region, address) in self.connections.get(pid) {
            if !regions.contains(&region) || !region.contains(address) {
                continue;
            }
            let start = address
                .saturating_sub(self.nearby_size / 2)
                .max(region.start);
            let window = Region::new(start, self.nearby_size.min(region.end() - start));
            if window.size > 0 && !windows.iter().any(|(seen, _)| *seen == window) {
                windows.push((window, region));
            }
        }
        return windows;
    }

    #[cfg(test)]
    pub(crate) fn remember_connection(&self, pid: u32, region: Region, address: u64) {
        self.connections.remember(pid, (region, address));
    }

    #[cfg(test)]
    pub(crate) fn hinted_chunks(&self, pid: u32) -> Vec<(Region, u64)> {
        self.chunks.get(pid)
    }

    #[cfg(test)]
    pub(crate) fn hinted_processes(&self) -> Vec<u32> {
        self.chunks.processes()
    }
}
