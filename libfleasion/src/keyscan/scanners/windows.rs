//! The Windows player: private committed memory, read in chunks, starting
//! where earlier connections were validated

use super::Scan;
use crate::keyscan::hints::HintStore;
use crate::keyscan::openssl::{WINDOWS_LAYOUT, validate_windows_candidate};
use crate::keyscan::{Memory, ModuleBounds, Region, SecretMap, StopToken, Target, positions};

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
        let mut scan = Scan::new(memory, target, target.field_offset(&WINDOWS_LAYOUT), stop);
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
                target,
                finder,
                field_offset,
                found,
                buffer,
                ..
            } = scan;
            for position in positions(finder, &buffer[..read]) {
                let Some(address) = (start + position as u64).checked_sub(*field_offset) else {
                    continue;
                };
                if address < floor {
                    continue;
                }
                let Some(connection) = validate_windows_candidate(*memory, address, module) else {
                    continue;
                };
                let chunk = (address - region.start) / self.chunk_size * self.chunk_size;
                self.connections.remember(pid, (region, address));
                self.chunks.remember(pid, (region, chunk));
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
        for region in self.prioritize_regions(pid, regions) {
            for offset in self.prioritize_chunks(pid, region) {
                let length = chunk_length.min(region.size - offset);
                if visit(
                    &mut scan,
                    region.start + offset,
                    region.start,
                    region,
                    length,
                ) {
                    return scan.found;
                }
            }
        }
        return scan.found;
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
    pub(crate) fn remember_chunk(&self, pid: u32, region: Region, offset: u64) {
        self.chunks.remember(pid, (region, offset));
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
