//! Linux `/proc/<pid>` mappings, and which of them each client's scanner
//! reads
//!
//! Parsing works on any platform, so it is tested everywhere; only reading
//! a live process needs Linux.

use std::fs;
use std::path::PathBuf;

use super::{ModuleBounds, Region};
use crate::keyscan::scanners::sober::{SoberHeaps, SoberProcess};

/// The name mimalloc gives its arenas, on kernels that can name anonymous
/// memory. On others they are unnamed
const MIMALLOC_ARENA: &str = "[anon:mimalloc]";

/// Sober's SSL objects live in anonymous memory, the brk heap or its
/// mimalloc arenas
const SOBER_HEAP_NAMES: [&str; 3] = ["", "[heap]", MIMALLOC_ARENA];

/// Allocators name their arenas with `PR_SET_VMA_ANON_NAME`
const ANON_NAME_PREFIX: &str = "[anon:";

/// Sober runs libroblox from a memfd at least this large
const LARGE_MEMFD_MIN_SIZE: u64 = 10 * 1024 * 1024;

/// A fast Sober scan reads this much past a mapping's resident size
const RSS_SLACK_KIB: u64 = 256;

/// The targeted Sober fallback expands mappings with at least this much
/// resident, or small ones with any
const FALLBACK_MIN_RSS_KIB: u64 = 1024;
const FALLBACK_SMALL_MAPPING_MAX: u64 = 8 * 1024 * 1024;
const FALLBACK_MAX_VIRTUAL_BYTES: u64 = 8 * 1024 * 1024 * 1024;

/// What Linux adds to the path of a file that was deleted or replaced while
/// a process still runs or maps it, as a package update does
const DELETED_MARK: &str = " (deleted)";

/// A path from `/proc` without the mark of a deleted file
pub fn without_deleted_mark(path: &str) -> &str {
    path.strip_suffix(DELETED_MARK).unwrap_or(path)
}

/// One line of `/proc/<pid>/maps`, which `smaps` also uses as each
/// mapping's header
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MapsEntry {
    pub start: u64,
    pub end: u64,
    pub perms: String,
    pub inode: String,
    /// The backing path or pseudo-name, which may contain spaces, or empty
    pub pathname: String,
}

impl MapsEntry {
    /// Parse a maps line: range, perms, offset, device, inode and an
    /// optional pathname
    pub fn parse(line: &str) -> Option<Self> {
        let mut rest = line.trim_end_matches(['\n', '\r']);
        let mut fields = [""; 5];
        for field in &mut fields {
            rest = rest.trim_start();
            let end = rest.find(char::is_whitespace).unwrap_or(rest.len());
            (*field, rest) = rest.split_at(end);
        }
        let [range, perms, _offset, _device, inode] = fields;
        let (start, end) = range.split_once('-')?;
        let start = u64::from_str_radix(start, 16).ok()?;
        let end = u64::from_str_radix(end, 16).ok()?;
        if perms.is_empty() || inode.is_empty() || end < start {
            return None;
        }
        return Some(Self {
            start,
            end,
            perms: perms.to_owned(),
            inode: inode.to_owned(),
            pathname: rest.trim().to_owned(),
        });
    }

    pub const fn size(&self) -> u64 {
        self.end - self.start
    }

    pub const fn region(&self) -> Region {
        Region::new(self.start, self.size())
    }

    /// Readable, writable and copy-on-write, as heaps are
    pub fn private_writable(&self) -> bool {
        self.perms.starts_with("rw") && self.perms.contains('p')
    }

    /// Whether the Sober scanner reads this mapping
    pub fn sober_heap(&self) -> bool {
        self.private_writable() && SOBER_HEAP_NAMES.contains(&self.pathname.as_str())
    }
}

/// Parse a whole maps file, skipping lines that do not parse
pub fn parse_maps(text: &str) -> Vec<MapsEntry> {
    text.lines().filter_map(MapsEntry::parse).collect()
}

/// Parse an smaps file into each mapping and its resident size in KiB
pub fn parse_smaps(text: &str) -> Vec<(MapsEntry, u64)> {
    // A header's first token is an address range, never a `Field:` name, and
    // Rss appears once per mapping
    let mut mappings = Vec::new();
    let mut current: Option<MapsEntry> = None;
    for line in text.lines() {
        let (field, value) = line.split_once(' ').unwrap_or((line, ""));
        if !field.ends_with(':') {
            current = MapsEntry::parse(line);
        } else if field == "Rss:" {
            let rss = value
                .split_whitespace()
                .next()
                .and_then(|kib| kib.parse().ok());
            if let (Some(entry), Some(rss)) = (current.take(), rss) {
                mappings.push((entry, rss));
            }
        }
    }
    return mappings;
}

/// Anonymous, mimalloc and executable-backed writable mappings, the only
/// ones that can hold heap allocations. `executable` names the backing file
/// to keep
fn private_heaps(maps: &[MapsEntry], executable: &str) -> Vec<Region> {
    maps.iter()
        .filter(|entry| entry.private_writable())
        .filter(|entry| {
            entry.pathname.is_empty()
                || entry.pathname == MIMALLOC_ARENA
                || without_deleted_mark(&entry.pathname)
                    .to_lowercase()
                    .ends_with(executable)
        })
        .map(MapsEntry::region)
        .collect()
}

/// The span of every mapping that matches
fn span(maps: &[MapsEntry], matches: impl Fn(&MapsEntry) -> bool) -> Option<ModuleBounds> {
    let mut matching = maps.iter().filter(|entry| matches(entry));
    let first = matching.next()?;
    return Some(matching.fold(
        ModuleBounds {
            start: first.start,
            end: first.end,
        },
        |bounds, entry| ModuleBounds {
            start: bounds.start.min(entry.start),
            end: bounds.end.max(entry.end),
        },
    ));
}

/// Rosemary reads the macOS player's anonymous memory, mimalloc arenas and
/// its own data
pub fn rosemary_regions(maps: &[MapsEntry]) -> Vec<Region> {
    private_heaps(maps, "robloxplayer")
}

/// The macOS player image, with room for the method tables Rosemary maps
/// after it. Other files of a `RobloxPlayer.app` bundle can be mapped below
/// the image, so only the executable itself counts
pub fn rosemary_module(maps: &[MapsEntry]) -> Option<ModuleBounds> {
    let entry = maps.iter().find(|entry| {
        without_deleted_mark(&entry.pathname)
            .to_lowercase()
            .ends_with("robloxplayer")
    })?;
    return Some(ModuleBounds {
        start: entry.start,
        end: entry.end + 0x2000_0000,
    });
}

/// Community Android players keep connections in anonymous memory, mimalloc
/// arenas or the data of libroblox.so
pub fn android_regions(maps: &[MapsEntry]) -> Vec<Region> {
    private_heaps(maps, "libroblox.so")
}

/// Every mapping of libroblox
pub fn android_module(maps: &[MapsEntry]) -> Option<ModuleBounds> {
    span(maps, |entry| {
        entry.pathname.to_lowercase().contains("libroblox")
    })
}

/// Sober's libroblox memfd and libssl mappings
pub fn sober_module(maps: &[MapsEntry]) -> Option<ModuleBounds> {
    let memfd_inode = maps
        .iter()
        .find(|entry| entry.pathname.starts_with("/memfd:") && entry.size() >= LARGE_MEMFD_MIN_SIZE)
        .map(|entry| entry.inode.as_str());
    return span(maps, |entry| {
        let pathname = entry.pathname.to_lowercase();
        memfd_inode == Some(entry.inode.as_str())
            || pathname.contains("libroblox")
            || pathname.contains("libssl")
    });
}

/// Sober heaps with at least `min_rss_kib` resident, and at least one page.
/// A fast scan reads only about as much as is resident, unless `full`
pub fn sober_smaps_regions(
    smaps: &[(MapsEntry, u64)],
    full: bool,
    min_rss_kib: u64,
) -> Vec<Region> {
    smaps
        .iter()
        .filter(|(entry, rss)| entry.sober_heap() && *rss >= min_rss_kib.max(1))
        .map(|(entry, rss)| {
            let size = if full {
                entry.size()
            } else {
                entry.size().min((rss + RSS_SLACK_KIB) * 1024)
            };
            Region::new(entry.start, size)
        })
        .collect()
}

/// Every Sober heap from maps, for when smaps is unreadable
pub fn sober_maps_regions(maps: &[MapsEntry]) -> Vec<Region> {
    maps.iter()
        .filter(|entry| entry.sober_heap())
        .map(MapsEntry::region)
        .collect()
}

/// Every Sober heap with anything resident, sorted by how a targeted retry
/// reads it: large resident arenas whole, then small mappings whole, within
/// a total budget, and only what is resident of the rest
///
/// Resident size is a total, not a prefix, so a connection may lie past
/// what the fast scan read. Android reserves sparse mappings, where one
/// resident page of a small mapping can hold a connection.
pub fn sober_heaps(smaps: &[(MapsEntry, u64)]) -> SoberHeaps {
    let (mut large, mut small, mut sparse) = (Vec::new(), Vec::new(), Vec::new());
    for (entry, rss) in smaps {
        if !entry.sober_heap() || *rss == 0 {
            continue;
        }
        let kind = if *rss >= FALLBACK_MIN_RSS_KIB {
            &mut large
        } else if entry.size() <= FALLBACK_SMALL_MAPPING_MAX {
            &mut small
        } else {
            &mut sparse
        };
        kind.push(entry.region());
    }

    let mut whole = Vec::new();
    let mut total = 0;
    for region in large.into_iter().chain(small) {
        if total + region.size > FALLBACK_MAX_VIRTUAL_BYTES {
            sparse.push(region);
        } else {
            total += region.size;
            whole.push(region);
        }
    }
    return SoberHeaps { whole, sparse };
}

/// Resident KiB of each named private arena that Sober scans skip
pub fn skipped_anon_rss(smaps: &[(MapsEntry, u64)]) -> Vec<(String, u64)> {
    let mut totals: Vec<(String, u64)> = Vec::new();
    for (entry, rss) in smaps {
        if entry.pathname.starts_with(ANON_NAME_PREFIX)
            && entry.private_writable()
            && !entry.sober_heap()
        {
            match totals.iter_mut().find(|(name, _)| *name == entry.pathname) {
                Some((_, total)) => *total += rss,
                None => totals.push((entry.pathname.clone(), *rss)),
            }
        }
    }
    return totals;
}

/// The jiffy a process started at, field 22 of its stat line, which tells a
/// reused PID apart
pub fn parse_start_ticks(stat: &str) -> Option<u64> {
    let (_, after_name) = stat.rsplit_once(')')?;
    return after_name.split_whitespace().nth(19)?.parse().ok();
}

/// A process's `/proc` directory
#[derive(Clone, Debug)]
pub struct ProcDir {
    path: PathBuf,
}

impl ProcDir {
    /// `/proc/<pid>`
    pub fn for_pid(pid: u32) -> Self {
        Self::at(PathBuf::from(format!("/proc/{pid}")))
    }

    /// A directory laid out like `/proc/<pid>`, as in tests
    pub fn at(path: PathBuf) -> Self {
        Self { path }
    }

    fn read(&self, name: &str) -> Option<String> {
        let bytes = fs::read(self.path.join(name)).ok()?;
        return Some(String::from_utf8_lossy(&bytes).into_owned());
    }

    /// Every mapping, or none when maps is unreadable
    pub fn maps(&self) -> Vec<MapsEntry> {
        self.read("maps")
            .map(|text| parse_maps(&text))
            .unwrap_or_default()
    }

    /// Every mapping with its resident KiB, or none when smaps is unreadable
    pub fn smaps(&self) -> Vec<(MapsEntry, u64)> {
        self.read("smaps")
            .map(|text| parse_smaps(&text))
            .unwrap_or_default()
    }
}

impl SoberProcess for ProcDir {
    fn start_ticks(&self) -> Option<u64> {
        parse_start_ticks(&self.read("stat")?)
    }

    fn module_bounds(&self) -> Option<ModuleBounds> {
        sober_module(&self.maps())
    }

    fn regions(&self) -> Vec<Region> {
        let regions = sober_smaps_regions(&self.smaps(), false, 0);
        if regions.is_empty() {
            return sober_maps_regions(&self.maps());
        }
        return regions;
    }

    fn heaps(&self) -> SoberHeaps {
        sober_heaps(&self.smaps())
    }

    fn skipped_anon_rss(&self) -> Vec<(String, u64)> {
        skipped_anon_rss(&self.smaps())
    }
}
