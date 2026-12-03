//! Community Android players on Linux: Cordial, Nightcap and Mocktail

use super::Scan;
use crate::keyscan::openssl::LP64_LAYOUT;
use crate::keyscan::{Memory, ModuleBounds, Region, SecretMap, StopToken, Target};

const CHUNK_SIZE: u64 = 4 * 1024 * 1024;

/// Scans a community Android player for OpenSSL connections, region by
/// region in address order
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
        memory: &dyn Memory,
        regions: &[Region],
        module: Option<ModuleBounds>,
        target: &Target,
        stop: &StopToken,
    ) -> SecretMap {
        let mut scan = Scan::new(memory, target, target.field_offset(&LP64_LAYOUT), stop);
        for &region in regions {
            if scan
                .lp64_chunks(region, self.chunk_size, module, |_| {})
                .is_done()
            {
                break;
            }
        }
        return scan.found;
    }
}
