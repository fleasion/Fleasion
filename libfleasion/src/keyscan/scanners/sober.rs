//! The Android player under Sober, whose sparse guest memory needs care: a
//! mapping can start with an unreadable page, reads can stop short at a
//! hole, and resident memory is not a prefix of a mapping

use std::sync::{Mutex, PoisonError};

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::{Piece, Search};
use crate::keyscan::hints::HintStore;
use crate::keyscan::openssl::LP64_LAYOUT;
use crate::keyscan::{Lookup, Memory, ModuleBounds, Region, SecretMap};

const CHUNK_SIZE: u64 = 1024 * 1024;

/// Chunks in each piece the lookup's threads share, so the page probes
/// that skip a hole stay within one thread
const PIECE_CHUNKS: u64 = 8;

/// How much of a mostly empty heap is asked about at once, to find what it
/// holds in RAM
const RESIDENT_WINDOW: u64 = 64 * 1024 * 1024;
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

/// Whole heaps of a Sober process, for a targeted retry
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct SoberHeaps {
    /// Those to read from end to end
    pub whole: Vec<Region>,
    /// Those too large and empty for that, to read only where they are in
    /// RAM
    pub sparse: Vec<Region>,
}

/// What the Sober scanner reads about a process besides its memory
pub trait SoberProcess {
    /// When the process started, which tells a reused PID apart
    fn start_ticks(&self) -> Option<u64>;
    /// Where libroblox and libssl are mapped
    fn module_bounds(&self) -> Option<ModuleBounds>;
    /// Heaps to scan first, each about as long as its resident memory
    fn regions(&self) -> Vec<Region>;
    /// Whole heaps for a targeted retry, all from one look at the process,
    /// as a heap that grows between two could be missing from both lists
    fn heaps(&self) -> SoberHeaps;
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

/// The parts of `region` held in RAM, in address order, or none where the
/// reader cannot tell. Asked in windows, as a region may span terabytes
fn resident_runs(search: &Search<'_>, region: Region) -> Vec<Region> {
    let mut runs: Vec<Region> = Vec::new();
    for piece in Piece::split(region, region, RESIDENT_WINDOW) {
        if search.is_done() {
            break;
        }
        for run in search.memory.resident(piece.window).unwrap_or_default() {
            match runs.last_mut() {
                Some(last) if last.end() == run.start => last.size += run.size,
                _ => runs.push(run),
            }
        }
    }
    return runs;
}

/// One process generation: its PID and start time
type Generation = (u32, u64);

/// Scans the Sober Android player for OpenSSL connections
///
/// A targeted lookup first searches windows around connections validated
/// earlier in the same process generation, one at a time, which needs no
/// `/proc` reads. Then the lookup's threads share each heap's resident-sized
/// prefix, the rest of every heap, and finally what the heaps too large and
/// empty to read whole hold in RAM.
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
        memory: &(dyn Memory + Sync),
        process: &dyn SoberProcess,
        pid: u32,
        lookup: &Lookup,
    ) -> SoberScan {
        let search = Search::new(memory, lookup, &LP64_LAYOUT);
        let generation = process.start_ticks().map(|ticks| (pid, ticks));
        let targeted = lookup.target.is_targeted();

        // Search a piece with the module bounds it was found with,
        // remembering each valid connection
        let search_with = |module: Option<ModuleBounds>| {
            move |search: &Search<'_>, buffer: &mut Vec<u8>, piece: Piece| {
                self.scan_piece(search, buffer, piece, module, &|address| {
                    if let Some(generation) = generation
                        && piece.region.contains(address)
                    {
                        self.validated.remember(
                            generation,
                            ValidatedLocation {
                                region: piece.region,
                                address,
                                module,
                            },
                        );
                    }
                });
            }
        };

        if targeted && let Some(generation) = generation {
            for (window, hint) in self.nearby_windows(generation) {
                if search.in_order(
                    [Piece::whole(window, hint.region)],
                    &search_with(hint.module),
                ) {
                    return SoberScan::found(search.into_found());
                }
            }
        }

        let module = process.module_bounds();
        let visit = search_with(module);
        let piece_size = self.chunk_size * PIECE_CHUNKS;
        let regions = process.regions();
        let mut scanned_regions = regions.len();
        let mut scanned_bytes: u64 = regions.iter().map(|region| region.size).sum();
        let pieces: Vec<Piece> = regions
            .iter()
            .flat_map(|&region| Piece::split(region, region, piece_size))
            .collect();
        if search.shared(&pieces, &visit) || !targeted {
            return SoberScan::found(search.into_found());
        }

        // Resume each heap where its fast prefix ended, overlapping enough
        // to catch a client random across the boundary
        let heaps = process.heaps();
        let mut tails: Vec<Piece> = Vec::new();
        for region in heaps.whole {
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
            tails.extend(Piece::split(tail, region, piece_size));
        }
        if search.shared(&tails, &visit) {
            return SoberScan::found(search.into_found());
        }

        // A huge mapping can hold a connection on one of its few resident
        // pages, far past its fast prefix
        let mut sparse: Vec<Piece> = Vec::new();
        for region in heaps.sparse {
            for run in resident_runs(&search, region) {
                scanned_bytes += run.size;
                sparse.extend(Piece::split(run, region, piece_size));
            }
        }
        if search.shared(&sparse, &visit) {
            return SoberScan::found(search.into_found());
        }

        let skipped = if search.is_stopped() {
            None
        } else {
            generation.and_then(|generation| {
                self.skipped_memory(process, generation, scanned_regions, scanned_bytes)
            })
        };
        return SoberScan {
            secrets: search.into_found(),
            skipped,
        };
    }

    /// Search one piece, probing past unreadable pages and revisiting the
    /// overlap after a short read
    fn scan_piece(
        &self,
        search: &Search<'_>,
        buffer: &mut Vec<u8>,
        piece: Piece,
        module: Option<ModuleBounds>,
        on_valid: &impl Fn(u64),
    ) {
        let window = piece.window;
        let mut offset = 0;
        let mut page_probes = 0;
        while offset < window.size && !search.is_done() {
            let address = window.start + offset;
            let length = piece.read_length(
                address,
                self.chunk_size.min(window.size - offset),
                search.overlap(),
            );
            let read = search.read(buffer, address, length);

            if read == 0 {
                // A small mapping may start with an unreadable page right
                // before live allocations, so step one page at a time
                if piece.span.size <= SMALL_MAPPING_MAX || page_probes < LARGE_MAPPING_PAGE_PROBES {
                    page_probes += 1;
                    offset = (address / self.page_size + 1) * self.page_size - window.start;
                } else {
                    offset = (offset / self.chunk_size + 1) * self.chunk_size;
                    page_probes = 0;
                }
                continue;
            }
            page_probes = 0;

            search.check_lp64(&buffer[..read], address, module, on_valid);

            // A short read reached a hole before the chunk's end
            offset += if (read as u64) < length {
                (read as u64).saturating_sub(SCAN_OVERLAP).max(1)
            } else {
                (read as u64).min(self.chunk_size)
            };
        }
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
