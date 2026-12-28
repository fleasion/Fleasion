//! One scanner per client, and the search they share
//!
//! A scan searches pieces of memory: first the likeliest ones one at a
//! time, then every other piece, which up to the lookup's threads take in
//! order. Each finished piece or found connection is checked against the
//! target, so every thread stops once the target is complete or the scan is
//! stopped.

pub mod android;
pub mod rosemary;
pub mod sober;
pub mod windows;

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Mutex, PoisonError};
use std::thread;

use aho_corasick::{AhoCorasick, FindOverlappingIter};
use memchr::memmem::Finder;

use super::openssl::{ConnectionLayout, validate_lp64_candidate};
use super::{Found, Lookup, Memory, ModuleBounds, Region, SecretMap, Target};

/// How far a read moves on past an unreadable page. Larger pages just take
/// a few more reads
const PAGE_SIZE: u64 = 4096;

/// What a scan searches each chunk for: one needle, or several client
/// randoms at once
#[derive(Debug)]
pub(crate) enum Needles {
    One(Box<Finder<'static>>),
    Many(AhoCorasick),
}

impl Needles {
    pub fn new(target: &Target) -> Self {
        let needles = target.needles();
        if let [needle] = needles.as_slice() {
            return Self::One(Box::new(Finder::new(needle).into_owned()));
        }
        // A few dozen fixed-length patterns stay far below every automaton
        // size limit, and get a packed SIMD searcher
        return Self::Many(AhoCorasick::new(&needles).expect("client randoms always build"));
    }

    /// Every position of a needle in `haystack`, including overlapping ones
    pub fn positions<'a>(&'a self, haystack: &'a [u8]) -> Positions<'a> {
        match self {
            Self::One(finder) => Positions::One {
                finder,
                haystack,
                from: 0,
            },
            Self::Many(searcher) => Positions::Many(searcher.find_overlapping_iter(haystack)),
        }
    }
}

/// The positions [`Needles::positions`] gives
pub(crate) enum Positions<'a> {
    One {
        finder: &'a Finder<'static>,
        haystack: &'a [u8],
        from: usize,
    },
    Many(FindOverlappingIter<'a, 'a>),
}

impl Iterator for Positions<'_> {
    type Item = usize;

    fn next(&mut self) -> Option<usize> {
        match self {
            Self::One {
                finder,
                haystack,
                from,
            } => {
                let position = *from + finder.find(haystack.get(*from..)?)?;
                *from = position + 1;
                return Some(position);
            }
            Self::Many(matches) => matches.next().map(|found| found.start()),
        }
    }
}

/// One piece of memory to search
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Piece {
    /// What the piece searches
    pub window: Region,
    /// The memory it was cut from: reads may run past the window into it,
    /// so a needle across the window's end is found whole, and connections
    /// may not start before it
    pub span: Region,
    /// The mapped region holding it, which hints name
    pub region: Region,
}

impl Piece {
    /// All of `span`, inside `region`
    pub const fn whole(span: Region, region: Region) -> Self {
        Self {
            window: span,
            span,
            region,
        }
    }

    /// The `size` bytes of `span` from `offset`, inside `region`
    pub fn at(span: Region, region: Region, offset: u64, size: u64) -> Self {
        Self {
            window: Region::new(span.start + offset, size.min(span.size - offset)),
            span,
            region,
        }
    }

    /// `span` cut into pieces of `size` bytes, inside `region`
    pub fn split(span: Region, region: Region, size: u64) -> impl Iterator<Item = Self> {
        let step = usize::try_from(size.max(1)).unwrap_or(usize::MAX);
        return (0..span.size)
            .step_by(step)
            .map(move |offset| Self::at(span, region, offset, size));
    }

    /// The bytes to read from `address` for `size` bytes of the window,
    /// with `overlap` more where the span goes on
    pub fn read_length(&self, address: u64, size: u64, overlap: u64) -> u64 {
        (size + overlap).min(self.span.end().saturating_sub(address))
    }
}

/// One scan in progress, shared by every thread reading for it
pub(crate) struct Search<'a> {
    pub memory: &'a (dyn Memory + Sync),
    pub target: &'a Target,
    pub needles: Needles,
    /// Where the needle sits inside a connection
    pub field_offset: u64,
    lookup: &'a Lookup,
    found: Mutex<SecretMap>,
    /// Set once nothing is left to look for, or nowhere is left to look
    over: AtomicBool,
}

impl<'a> Search<'a> {
    pub fn new(
        memory: &'a (dyn Memory + Sync),
        lookup: &'a Lookup,
        layout: &ConnectionLayout,
    ) -> Self {
        let target = &lookup.target;
        Self {
            memory,
            target,
            needles: Needles::new(target),
            field_offset: target.field_offset(layout),
            lookup,
            found: Mutex::new(SecretMap::default()),
            over: AtomicBool::new(target.is_complete(&SecretMap::default())),
        }
    }

    /// Bytes read past a piece so a needle across its end is found whole
    pub fn overlap(&self) -> u64 {
        self.target.needle_len() as u64 - 1
    }

    /// Whether the scan has found every connection it looks for, was stopped,
    /// or outlived the process
    pub fn is_done(&self) -> bool {
        self.over.load(Ordering::Relaxed) || self.lookup.stop.is_set()
    }

    pub fn is_stopped(&self) -> bool {
        self.lookup.stop.is_set()
    }

    /// Keep a valid connection. True once the scan is complete
    pub fn keep(&self, connection: Found) -> bool {
        let mut found = self.found.lock().unwrap_or_else(PoisonError::into_inner);
        found.insert(connection);
        if self.target.is_complete(&found) {
            self.over.store(true, Ordering::Relaxed);
            return true;
        }
        return false;
    }

    /// Read `length` bytes from `address` into `buffer`, returning how many
    /// were read. For a lookup of resident memory only, pages the process
    /// does not hold in RAM read as zeros, which no client random matches
    pub fn read(&self, buffer: &mut Vec<u8>, address: u64, length: u64) -> usize {
        buffer.resize(usize::try_from(length).unwrap_or(usize::MAX), 0);
        if !self.lookup.resident_only {
            return self.read_memory(address, buffer);
        }
        let Some(runs) = self.memory.resident(Region::new(address, length)) else {
            return self.read_memory(address, buffer);
        };
        let mut cursor = 0;
        for run in runs {
            let start = usize::try_from(run.start - address).unwrap_or(usize::MAX);
            let end = start.saturating_add(usize::try_from(run.size).unwrap_or(usize::MAX));
            if cursor > start || end > buffer.len() {
                break;
            }
            buffer[cursor..start].fill(0);
            let read = self.read_memory(run.start, &mut buffer[start..end]);
            if read < end - start {
                return start + read;
            }
            cursor = end;
        }
        if let Some(rest) = buffer.get_mut(cursor..) {
            rest.fill(0);
        }
        return buffer.len();
    }

    /// Fill `buffer` from `address`, returning how many bytes were read. Ends
    /// the scan when the process has quit
    fn read_memory(&self, address: u64, buffer: &mut [u8]) -> usize {
        let read = self.memory.read(address, buffer);
        if read == 0 && self.memory.has_quit() {
            self.over.store(true, Ordering::Relaxed);
        }
        return read;
    }

    /// Read `length` bytes from `address` into `buffer`, passing each
    /// readable part and its address to `check`. A read stops at a page that
    /// was unmapped or guarded since the regions were listed, so another one
    /// starts after it. Failing on every page of a chunk takes about as long
    /// as reading it
    pub fn read_parts(
        &self,
        buffer: &mut Vec<u8>,
        address: u64,
        length: u64,
        mut check: impl FnMut(&[u8], u64),
    ) {
        let end = address + length;
        let mut start = address;
        while start < end && !self.is_done() {
            let read = self.read(buffer, start, end - start);
            if read > 0 {
                check(&buffer[..read], start);
            }
            let stopped = start + read as u64;
            if stopped >= end {
                break;
            }
            start = (stopped / PAGE_SIZE + 1) * PAGE_SIZE;
        }
    }

    /// Search `pieces` one at a time, in order. True once the scan is done
    pub fn in_order(
        &self,
        pieces: impl IntoIterator<Item = Piece>,
        visit: &impl Fn(&Self, &mut Vec<u8>, Piece),
    ) -> bool {
        let mut buffer = Vec::new();
        for piece in pieces {
            if self.is_done() {
                break;
            }
            visit(self, &mut buffer, piece);
        }
        return self.is_done();
    }

    /// Search `pieces` with up to the lookup's threads, each taking the
    /// next piece in order. True once the scan is done
    pub fn shared(
        &self,
        pieces: &[Piece],
        visit: &(impl Fn(&Self, &mut Vec<u8>, Piece) + Sync),
    ) -> bool {
        let threads = self.lookup.threads.get().min(pieces.len());
        if threads <= 1 {
            return self.in_order(pieces.iter().copied(), visit);
        }
        let next = AtomicUsize::new(0);
        thread::scope(|scope| {
            for _ in 0..threads {
                scope.spawn(|| {
                    let mut buffer = Vec::new();
                    while !self.is_done() {
                        let Some(&piece) = pieces.get(next.fetch_add(1, Ordering::Relaxed)) else {
                            break;
                        };
                        visit(self, &mut buffer, piece);
                    }
                });
            }
        });
        return self.is_done();
    }

    /// Every connection found
    pub fn into_found(self) -> SecretMap {
        self.found
            .into_inner()
            .unwrap_or_else(PoisonError::into_inner)
    }

    /// Validate every LP64 candidate in `chunk`, read from `address`,
    /// passing each valid connection's address to `on_valid`
    pub fn check_lp64(
        &self,
        chunk: &[u8],
        address: u64,
        module: Option<ModuleBounds>,
        on_valid: &impl Fn(u64),
    ) {
        for position in self.needles.positions(chunk) {
            let Some(connection) = validate_lp64_candidate(
                self.memory,
                chunk,
                address,
                position,
                self.field_offset,
                module,
            ) else {
                continue;
            };
            on_valid(address + position as u64 - self.field_offset);
            if self.keep(connection) {
                return;
            }
        }
    }

    /// Search `piece` for LP64 connections, reading `chunk_size` bytes at
    /// a time
    pub fn lp64_piece(
        &self,
        buffer: &mut Vec<u8>,
        piece: Piece,
        chunk_size: u64,
        module: Option<ModuleBounds>,
        on_valid: &impl Fn(u64),
    ) {
        let window = piece.window;
        let mut offset = 0;
        while offset < window.size && !self.is_done() {
            let address = window.start + offset;
            let length = piece.read_length(
                address,
                chunk_size.min(window.size - offset),
                self.overlap(),
            );
            self.read_parts(buffer, address, length, |chunk, address| {
                self.check_lp64(chunk, address, module, on_valid);
            });
            offset += chunk_size;
        }
    }
}
