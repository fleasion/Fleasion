//! Community Android players on Linux: Cordial, Nightcap and Mocktail

use super::{Piece, Search};
use crate::keyscan::openssl::LP64_LAYOUT;
use crate::keyscan::{Lookup, Memory, ModuleBounds, Region, SecretMap};

const CHUNK_SIZE: u64 = 4 * 1024 * 1024;

/// Scans a community Android player for OpenSSL connections. It keeps no
/// hints, so the lookup's threads share every chunk, in address order
#[derive(Clone, Copy, Debug)]
pub struct AndroidScanner {
    chunk_size: u64,
}

impl Default for AndroidScanner {
    fn default() -> Self {
        Self::new(CHUNK_SIZE)
    }
}

impl AndroidScanner {
    pub const fn new(chunk_size: u64) -> Self {
        Self { chunk_size }
    }

    /// Scan `regions`. With known `module` bounds, connections must belong
    /// to libroblox
    pub fn scan(
        &self,
        memory: &(dyn Memory + Sync),
        regions: &[Region],
        module: Option<ModuleBounds>,
        lookup: &Lookup,
    ) -> SecretMap {
        let search = Search::new(memory, lookup, &LP64_LAYOUT);
        let pieces: Vec<Piece> = regions
            .iter()
            .flat_map(|&region| Piece::split(region, region, self.chunk_size))
            .collect();
        search.shared(&pieces, &|search: &Search<'_>,
                                 buffer: &mut Vec<u8>,
                                 piece: Piece| {
            search.lp64_piece(buffer, piece, self.chunk_size, module, &|_| {});
        });
        return search.into_found();
    }
}
