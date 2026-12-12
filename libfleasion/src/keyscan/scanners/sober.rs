//! The Android player under Sober, whose sparse guest memory needs care: a
//! mapping can start with an unreadable page, reads can stop short at a
//! hole, and resident memory is not a prefix of a mapping

use std::sync::{Mutex, PoisonError};

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::Scan;
use crate::keyscan::hints::HintStore;
use crate::keyscan::openssl::LP64_LAYOUT;
use crate::keyscan::{Memory, ModuleBounds, Outcome, Region, SecretMap, StopToken, Target};

const CHUNK_SIZE: u64 = 1024 * 1024;
const NEARBY_SIZE: u64 = 512 * 1024;
const PAGE_SIZE: u64 = 4096;
const MAX_HINTED_PROCESSES: usize = 8;
const MAX_HINTS: usize = 12;

/// A short read revisits this much, so a client random cut by a hole is
/// still found whole
const SCAN_OVERLAP: u64 = 31;

/// Unreadable pages probed in a large mapping before skipping the rest of a
/// chunk, so huge sparse reservations stay cheap
const LARGE_MAPPING_PAGE_PROBES: u32 = 16;
const SMALL_MAPPING_MAX: u64 = 8 * 1024 * 1024;

/// Skipped arenas reported after a miss, largest first, and how large they
/// must be
const MAX_REPORTED_ARENAS: usize = 5;
const REPORTED_ARENA_MIN_KIB: u64 = 1024;

/// What the Sober scanner reads about a process besides its memory
pub trait SoberProcess {
    /// When the process started, which tells a reused PID apart
    fn start_ticks(&self) -> Option<u64>;
    /// Where libroblox and libssl are mapped
    fn module_bounds(&self) -> Option<ModuleBounds>;
    /// Heaps to scan first, each about as long as its resident memory
    fn regions(&self) -> Vec<Region>;
    /// Whole heaps for a targeted retry
    fn fallback_regions(&self) -> Vec<Region>;
    /// Resident KiB of each named arena that scans skip
    fn skipped_anon_rss(&self) -> Vec<(String, u64)>;
}

/// Where a connection was validated, and the module bounds it was checked
/// against, so a nearby lookup needs no `/proc` reads
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct ValidatedLocation {
    region: Region,
    address: u64,
    module: Option<ModuleBounds>,
}

/// One large named arena a missed lookup skipped
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.keyscan", frozen, eq, get_all)
)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SkippedArena {
    /// The arena's name, such as `[anon:scudo:primary]`
    pub name: String,
    /// Its resident bytes
    pub size: u64,
}

/// Large named arenas a missed lookup skipped, which usually means an
/// allocator renamed its heap
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.keyscan", frozen, get_all)
)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SkippedMemory {
    /// The arenas, largest first
    pub arenas: Vec<SkippedArena>,
    /// How many regions the lookup scanned
    pub scanned_regions: usize,
    /// How many bytes the lookup scanned
    pub scanned_bytes: u64,
}

/// The result of a Sober scan
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.keyscan", frozen))]
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct SoberScan {
    /// The secrets found, by client random
    pub secrets: SecretMap,
    /// Set on the first targeted miss in a process that skipped large arenas
    pub skipped: Option<SkippedMemory>,
}

impl SoberScan {
    const fn found(secrets: SecretMap) -> Self {
        Self {
            secrets,
            skipped: None,
        }
    }
}

/// One process generation: its PID and start time
type Generation = (u32, u64);

/// Scans the Sober Android player for OpenSSL connections
///
/// A targeted lookup first searches windows around connections validated
/// earlier in the same process generation, which needs no `/proc` reads.
/// Then it scans each heap's resident-sized prefix, and finally whole heaps
/// within a budget.
#[derive(Debug)]
pub struct SoberScanner {
    chunk_size: u64,
    nearby_size: u64,
    page_size: u64,
    validated: HintStore<Generation, ValidatedLocation>,
    reported: Mutex<Vec<Generation>>,
}

impl Default for SoberScanner {
    fn default() -> Self {
        Self::new(CHUNK_SIZE, NEARBY_SIZE, PAGE_SIZE)
    }
}

impl SoberScanner {
    pub const fn new(chunk_size: u64, nearby_size: u64, page_size: u64) -> Self {
        Self {
            chunk_size,
            nearby_size,
            page_size,
            validated: HintStore::new(MAX_HINTED_PROCESSES, MAX_HINTS),
            reported: Mutex::new(Vec::new()),
        }
    }

    pub fn scan(
        &self,
        memory: &dyn Memory,
        process: &dyn SoberProcess,
        pid: u32,
        target: &Target,
        stop: &StopToken,
    ) -> SoberScan {
        let mut scan = Scan::new(memory, target, target.field_offset(&LP64_LAYOUT), stop);
        let generation = process.start_ticks().map(|ticks| (pid, ticks));

        // Search a window of `region`, remembering each valid connection
        let search =
            |scan: &mut Scan<'_>, window: Region, region: Region, module: Option<ModuleBounds>| {
                self.scan_region(scan, window, module, |address| {
                    if let Some(generation) = generation
                        && region.contains(address)
                    {
                        self.validated.remember(
                            generation,
                            ValidatedLocation {
                                region,
                                address,
                                module,
                            },
                        );
                    }
                })
            };

        if target.is_targeted()
            && let Some(generation) = generation
        {
            for (window, hint) in self.nearby_windows(generation) {
                if search(&mut scan, window, hint.region, hint.module).is_done() {
                    return SoberScan::found(scan.found);
                }
            }
        }

        let module = process.module_bounds();
        let regions = process.regions();
        let mut scanned_regions = regions.len();
        let mut scanned_bytes: u64 = regions.iter().map(|region| region.size).sum();
        for &region in &regions {
            if search(&mut scan, region, region, module).is_done() {
                return SoberScan::found(scan.found);
            }
        }
        if !target.is_targeted() || stop.is_set() {
            return SoberScan::found(scan.found);
        }

        // Resume each heap where its fast prefix ended, overlapping enough
        // to catch a client random across the boundary
        for region in process.fallback_regions() {
            let fast = regions.iter().find(|fast| fast.start == region.start);
            let scanned = fast.map_or(0, |fast| fast.size.min(region.size));
            if scanned >= region.size {
                continue;
            }
            let resume = scanned.saturating_sub(SCAN_OVERLAP);
            if fast.is_none() {
                scanned_regions += 1;
            }
            scanned_bytes += region.size - resume;
            let tail = Region::new(region.start + resume, region.size - resume);
            if search(&mut scan, tail, region, module).is_done() {
                return SoberScan::found(scan.found);
            }
        }

        let skipped = if stop.is_set() {
            None
        } else {
            generation.and_then(|generation| {
                self.skipped_memory(process, generation, scanned_regions, scanned_bytes)
            })
        };
        return SoberScan {
            secrets: scan.found,
            skipped,
        };
    }

    /// Search one window, probing past unreadable pages and revisiting the
    /// overlap after a short read
    fn scan_region(
        &self,
        scan: &mut Scan<'_>,
        window: Region,
        module: Option<ModuleBounds>,
        mut on_valid: impl FnMut(u64),
    ) -> Outcome {
        let mut offset = 0;
        let mut page_probes = 0;
        while offset < window.size {
            if scan.stop.is_set() {
                return Outcome::Stopped;
            }
            let address = window.start + offset;
            let length = (self.chunk_size + scan.overlap()).min(window.size - offset);
            let read = scan.read_chunk(address, length);

            if read == 0 {
                // A small mapping may start with an unreadable page right
                // before live allocations, so step one page at a time
                if window.size <= SMALL_MAPPING_MAX || page_probes < LARGE_MAPPING_PAGE_PROBES {
                    page_probes += 1;
                    offset = (address / self.page_size + 1) * self.page_size - window.start;
                } else {
                    offset = (offset / self.chunk_size + 1) * self.chunk_size;
                    page_probes = 0;
                }
                continue;
            }
            page_probes = 0;

            if scan.check_lp64_chunk(address, read, module, &mut on_valid) == Outcome::Matched {
                return Outcome::Matched;
            }

            // A short read reached a hole before the chunk's end
            offset += if (read as u64) < length {
                (read as u64).saturating_sub(SCAN_OVERLAP).max(1)
            } else {
                (read as u64).min(self.chunk_size)
            };
        }
        return Outcome::Exhausted;
    }

    /// Windows around connections validated in this generation
    fn nearby_windows(&self, generation: Generation) -> Vec<(Region, ValidatedLocation)> {
        let mut windows: Vec<(Region, ValidatedLocation)> = Vec::new();
        for hint in self.validated.get(generation) {
            let window = hint.region.window_around(hint.address, self.nearby_size);
            if !windows.iter().any(|(seen, _)| *seen == window) {
                windows.push((window, hint));
            }
        }
        return windows;
    }

    /// The large skipped arenas, reported once per generation. The report
    /// is claimed before smaps is read, so concurrent misses read it once
    fn skipped_memory(
        &self,
        process: &dyn SoberProcess,
        generation: Generation,
        scanned_regions: usize,
        scanned_bytes: u64,
    ) -> Option<SkippedMemory> {
        {
            let mut reported = self.reported.lock().unwrap_or_else(PoisonError::into_inner);
            if reported.contains(&generation) {
                return None;
            }
            if reported.len() >= MAX_HINTED_PROCESSES {
                reported.clear();
            }
            reported.push(generation);
        }

        let mut arenas: Vec<SkippedArena> = process
            .skipped_anon_rss()
            .into_iter()
            .filter(|(_, rss)| *rss >= REPORTED_ARENA_MIN_KIB)
            .map(|(name, rss)| SkippedArena {
                name,
                size: rss * 1024,
            })
            .collect();
        arenas.sort_by(|a, b| b.size.cmp(&a.size).then_with(|| b.name.cmp(&a.name)));
        arenas.truncate(MAX_REPORTED_ARENAS);
        if arenas.is_empty() {
            return None;
        }
        return Some(SkippedMemory {
            arenas,
            scanned_regions,
            scanned_bytes,
        });
    }

    #[cfg(test)]
    pub(crate) fn hinted_generations(&self) -> Vec<Generation> {
        self.validated.processes()
    }

    #[cfg(test)]
    pub(crate) fn hint_count(&self, generation: Generation) -> usize {
        self.validated.get(generation).len()
    }

    #[cfg(test)]
    pub(crate) fn remember(&self, generation: Generation, region: Region, address: u64) {
        if region.contains(address) {
            self.validated.remember(
                generation,
                ValidatedLocation {
                    region,
                    address,
                    module: None,
                },
            );
        }
    }
}
