//! The Windows player: private committed memory, read in chunks, starting
//! where earlier connections were validated

use super::{Piece, Search};
use crate::keyscan::hints::HintStore;
use crate::keyscan::openssl::{WINDOWS_LAYOUT, validate_windows_candidate};
use crate::keyscan::{Lookup, Memory, ModuleBounds, Region, SecretMap};

const CHUNK_SIZE: u64 = 4 * 1024 * 1024;
const NEARBY_SIZE: u64 = 256 * 1024;
const MAX_HINTED_PROCESSES: usize = 8;
const MAX_HINTS: usize = 8;

/// Scans the Windows player for OpenSSL connections
///
/// A targeted lookup first searches a small window around each earlier
/// connection, then the chunks that held connections, one at a time. Then
/// the lookup's threads share every other chunk, regions that held
/// connections first. A miss always reads every region.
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
        memory: &(dyn Memory + Sync),
        pid: u32,
        regions: &[Region],
        module: ModuleBounds,
        lookup: &Lookup,
    ) -> SecretMap {
        let search = Search::new(memory, lookup, &WINDOWS_LAYOUT);
        let visit = |search: &Search<'_>, buffer: &mut Vec<u8>, piece: Piece| {
            self.visit(search, buffer, piece, pid, module);
        };

        // Small windows around earlier connections, then the chunks that
        // held them, since one usually holds the target
        if lookup.target.is_targeted() {
            let windows = self.nearby_windows(pid, regions);
            if search.in_order(
                windows
                    .into_iter()
                    .map(|(window, region)| Piece::whole(window, region)),
                &visit,
            ) {
                return search.into_found();
            }
        }
        let (hinted, rest) = self.pieces(pid, regions);
        if !search.in_order(hinted, &visit) {
            search.shared(&rest, &visit);
        }
        return search.into_found();
    }

    /// Read one piece and check every candidate in it
    fn visit(
        &self,
        search: &Search<'_>,
        buffer: &mut Vec<u8>,
        piece: Piece,
        pid: u32,
        module: ModuleBounds,
    ) {
        let start = piece.window.start;
        let length = piece.read_length(start, piece.window.size, search.overlap());
        search.read_parts(buffer, start, length, |chunk, start| {
            self.check(search, chunk, start, piece, pid, module);
        });
    }

    /// Check every candidate in `chunk`, read from `start`, remembering
    /// where each valid connection was
    fn check(
        &self,
        search: &Search<'_>,
        chunk: &[u8],
        start: u64,
        piece: Piece,
        pid: u32,
        module: ModuleBounds,
    ) {
        for position in search.needles.positions(chunk) {
            let Some(address) = (start + position as u64).checked_sub(search.field_offset) else {
                continue;
            };
            if address < piece.span.start {
                continue;
            }
            let Some(connection) = validate_windows_candidate(search.memory, address, module)
            else {
                continue;
            };
            let region = piece.region;
            let chunk = (address - region.start) / self.chunk_size * self.chunk_size;
            self.connections.remember(pid, (region, address));
            self.chunks.remember(pid, (region, chunk));
            if search.keep(connection) {
                return;
            }
        }
    }

    /// The chunks that held connections, newest first, then every other
    /// chunk, starting with the regions that held connections
    fn pieces(&self, pid: u32, regions: &[Region]) -> (Vec<Piece>, Vec<Piece>) {
        let mut hinted: Vec<Piece> = Vec::new();
        for (region, offset) in self.chunks.get(pid) {
            let piece = Piece::at(region, region, offset, self.chunk_size);
            if regions.contains(&region)
                && offset < region.size
                && offset % self.chunk_size == 0
                && !hinted.contains(&piece)
            {
                hinted.push(piece);
            }
        }
        let rest = self
            .prioritize_regions(pid, regions)
            .into_iter()
            .flat_map(|region| Piece::split(region, region, self.chunk_size))
            .filter(|piece| !hinted.contains(piece))
            .collect();
        return (hinted, rest);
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
