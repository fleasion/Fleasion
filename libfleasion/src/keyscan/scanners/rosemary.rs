//! The macOS player under Rosemary on Linux, whose guest allocator keeps SSL
//! objects in large private arenas

use super::{Piece, Search};
use crate::keyscan::hints::HintStore;
use crate::keyscan::openssl::LP64_LAYOUT;
use crate::keyscan::{Lookup, Memory, ModuleBounds, Region, SecretMap};

const CHUNK_SIZE: u64 = 4 * 1024 * 1024;
const NEARBY_SIZE: u64 = 256 * 1024;
const MAX_HINTED_PROCESSES: usize = 8;
const MAX_HINTS: usize = 8;

/// The arena sizes a cold targeted lookup tries first. Only an ordering:
/// other mappings are always scanned after them
const COLD_ARENA_MIN: u64 = 128 * 1024 * 1024;
const COLD_ARENA_MAX: u64 = 768 * 1024 * 1024;

/// Scans the macOS player under Rosemary for OpenSSL connections
///
/// A targeted lookup first searches small windows around earlier
/// connections, one at a time. Then the lookup's threads share every chunk,
/// regions that held connections first, then for a targeted lookup the
/// arena sizes the guest allocator favours. A miss always reads every
/// region.
#[derive(Debug)]
pub struct RosemaryScanner {
    chunk_size: u64,
    nearby_size: u64,
    regions: HintStore<u32, Region>,
    /// A validated connection: its region and address
    connections: HintStore<u32, (Region, u64)>,
}

impl Default for RosemaryScanner {
    fn default() -> Self {
        Self::new(CHUNK_SIZE, NEARBY_SIZE)
    }
}

impl RosemaryScanner {
    pub const fn new(chunk_size: u64, nearby_size: u64) -> Self {
        Self {
            chunk_size,
            nearby_size,
            regions: HintStore::new(MAX_HINTED_PROCESSES, MAX_HINTS),
            connections: HintStore::new(MAX_HINTED_PROCESSES, MAX_HINTS),
        }
    }

    /// Scan `regions` of process `pid`. With known `module` bounds,
    /// connections must belong to the player
    pub fn scan(
        &self,
        memory: &(dyn Memory + Sync),
        pid: u32,
        regions: &[Region],
        module: Option<ModuleBounds>,
        lookup: &Lookup,
    ) -> SecretMap {
        let search = Search::new(memory, lookup, &LP64_LAYOUT);
        let targeted = lookup.target.is_targeted();
        let regions = self.prioritize(pid, regions, targeted);
        let visit = |search: &Search<'_>, buffer: &mut Vec<u8>, piece: Piece| {
            search.lp64_piece(buffer, piece, self.chunk_size, module, &|address| {
                if piece.region.contains(address) {
                    self.regions.remember(pid, piece.region);
                }
                self.remember_connection(pid, piece.region, address);
            });
        };

        if targeted {
            let windows = self.nearby_windows(pid, &regions);
            if search.in_order(
                windows
                    .into_iter()
                    .map(|(window, region)| Piece::whole(window, region)),
                &visit,
            ) {
                return search.into_found();
            }
        }
        let pieces: Vec<Piece> = regions
            .iter()
            .flat_map(|&region| Piece::split(region, region, self.chunk_size))
            .collect();
        search.shared(&pieces, &visit);
        return search.into_found();
    }

    /// Regions that held connections, then for a targeted lookup the likely
    /// arenas, then the rest in order
    pub(crate) fn prioritize(&self, pid: u32, regions: &[Region], targeted: bool) -> Vec<Region> {
        let mut ordered: Vec<Region> = self
            .regions
            .get(pid)
            .into_iter()
            .filter(|region| regions.contains(region))
            .collect();
        if targeted {
            let likely = regions.iter().filter(|region| {
                (COLD_ARENA_MIN..=COLD_ARENA_MAX).contains(&region.size)
                    && !ordered.contains(region)
            });
            ordered.extend(likely.copied().collect::<Vec<_>>());
        }
        let placed = ordered.clone();
        ordered.extend(regions.iter().filter(|region| !placed.contains(region)));
        return ordered;
    }

    /// Windows around each earlier connection, inside regions still mapped,
    /// with the region each belongs to
    pub(crate) fn nearby_windows(&self, pid: u32, regions: &[Region]) -> Vec<(Region, Region)> {
        let mut windows: Vec<(Region, Region)> = Vec::new();
        for (region, address) in self.connections.get(pid) {
            if !regions.contains(&region) || !region.contains(address) {
                continue;
            }
            let window = region.window_around(address, self.nearby_size);
            if !windows.iter().any(|(seen, _)| *seen == window) {
                windows.push((window, region));
            }
        }
        return windows;
    }

    /// Remember a validated connection, if it lies inside `region`
    pub(crate) fn remember_connection(&self, pid: u32, region: Region, address: u64) {
        if region.contains(address) {
            self.connections.remember(pid, (region, address));
        }
    }

    #[cfg(test)]
    pub(crate) fn remember_region(&self, pid: u32, region: Region) {
        self.regions.remember(pid, region);
    }

    #[cfg(test)]
    pub(crate) fn hinted_regions(&self, pid: u32) -> Vec<Region> {
        self.regions.get(pid)
    }

    #[cfg(test)]
    pub(crate) fn hinted_connections(&self, pid: u32) -> Vec<(Region, u64)> {
        self.connections.get(pid)
    }

    #[cfg(test)]
    pub(crate) fn hinted_processes(&self) -> Vec<u32> {
        self.regions.processes()
    }
}
