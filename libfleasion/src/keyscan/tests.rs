//! Rust tests for key scanning, against synthetic connections in fake
//! process memory

use std::cell::RefCell;
use std::io::{Error, ErrorKind};
use std::num::NonZeroUsize;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

use super::openssl::{
    ConnectionLayout, LP64_LAYOUT, STRUCT_SIZE, TLS12_VERSION, TLS13_VERSION, WINDOWS_LAYOUT,
    validate_lp64_candidate, validate_tls12, validate_tls13,
};
use super::procfs::{self, MapsEntry};
use super::{
    AndroidProcess, AndroidScanner, Client, KeyLog, Lookup, Memory, ModuleBounds, Region,
    RosemaryScanner, SecretMap, Secrets, SkippedArena, SoberHeaps, SoberProcess, SoberScanner,
    StopToken, Target, WindowsScanner,
};
use super::{discovery, platform};
use crate::tls::{HashAlgorithm, expand_label};

const KIB: u64 = 1024;
const MIB: u64 = 1024 * 1024;

/// A distinct, credible 32-byte client random
fn random(seed: u8) -> [u8; 32] {
    std::array::from_fn(|index| seed.wrapping_add(index as u8))
}

fn put_u32(raw: &mut [u8], offset: usize, value: u32) {
    raw[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
}

fn put_u64(raw: &mut [u8], offset: usize, value: u64) {
    raw[offset..offset + 8].copy_from_slice(&value.to_le_bytes());
}

fn derive(secret: &[u8], label: &[u8], context: &[u8]) -> Vec<u8> {
    expand_label(secret, label, 32, HashAlgorithm::Sha256, context).expect("valid label")
}

/// A cryptographically consistent TLS 1.3 connection
fn tls13_connection(layout: &ConnectionLayout, client_random: [u8; 32], method: u64) -> Vec<u8> {
    let mut raw = vec![0; STRUCT_SIZE];
    put_u64(&mut raw, 0x18, method);
    put_u32(&mut raw, 0x48, TLS13_VERSION);
    raw[layout.client_random..layout.client_random + 32].copy_from_slice(&client_random);
    raw[layout.server_random..layout.server_random + 32].copy_from_slice(&random(33));
    let finished_hash = random(10);
    let handshake_hash = random(42);
    let handshake_secret = random(100);
    let master_secret = random(132);
    let mut set = |offset: usize, value: &[u8]| raw[offset..offset + 32].copy_from_slice(value);
    set(layout.finished_hash, &finished_hash);
    set(layout.handshake_hash, &handshake_hash);
    set(layout.handshake_secret, &handshake_secret);
    set(layout.master_secret, &master_secret);
    let client_handshake = derive(&handshake_secret, b"c hs traffic", &handshake_hash);
    let server_handshake = derive(&handshake_secret, b"s hs traffic", &handshake_hash);
    set(
        layout.client_traffic,
        &derive(&master_secret, b"c ap traffic", &finished_hash),
    );
    set(
        layout.server_traffic,
        &derive(&master_secret, b"s ap traffic", &finished_hash),
    );
    set(
        layout.exporter,
        &derive(&master_secret, b"exp master", &finished_hash),
    );
    set(
        layout.client_finished,
        &derive(&client_handshake, b"finished", b""),
    );
    set(
        layout.server_finished,
        &derive(&server_handshake, b"finished", b""),
    );
    return raw;
}

/// A TLS 1.2 connection pointing at a session through `session_offset`,
/// with the session and its master secret
fn tls12_connection(
    layout: &ConnectionLayout,
    session_offset: usize,
    pointer: u64,
    method: u64,
) -> (Vec<u8>, Vec<u8>, Vec<u8>) {
    let mut raw = vec![0; layout.tls12_size()];
    put_u64(&mut raw, 0x18, method);
    put_u32(&mut raw, 0x48, TLS12_VERSION);
    raw[layout.client_random..layout.client_random + 32].copy_from_slice(&random(10));
    raw[layout.server_random..layout.server_random + 32].copy_from_slice(&random(42));
    put_u64(&mut raw, session_offset, pointer);
    let master: Vec<u8> = (86..134).collect();
    let mut session = vec![0; 128];
    put_u32(&mut session, 0, TLS12_VERSION);
    put_u64(&mut session, 8, 48);
    session[80..].copy_from_slice(&master);
    return (raw, session, master);
}

/// Fake process memory made of separate regions, recording each read.
/// Every page is resident unless paged out
#[derive(Default)]
struct FakeMemory {
    regions: Mutex<Vec<(u64, Vec<u8>)>>,
    reads: Mutex<Vec<(u64, usize)>>,
    paged_out: Mutex<Vec<Region>>,
}

impl FakeMemory {
    fn with_regions(regions: &[Region]) -> Self {
        let memory = Self::default();
        for region in regions {
            memory.add_region(region.start, region.size);
        }
        return memory;
    }

    fn add_region(&self, start: u64, size: u64) {
        self.regions
            .lock()
            .expect("fake memory lock")
            .push((start, vec![0; size as usize]));
    }

    fn remove_region(&self, start: u64) {
        self.regions
            .lock()
            .expect("fake memory lock")
            .retain(|(region, _)| *region != start);
    }

    fn clear_region(&self, start: u64) {
        for (region, data) in self.regions.lock().expect("fake memory lock").iter_mut() {
            if *region == start {
                data.fill(0);
            }
        }
    }

    fn write(&self, address: u64, bytes: &[u8]) {
        for (start, data) in self.regions.lock().expect("fake memory lock").iter_mut() {
            let end = *start + data.len() as u64;
            if *start <= address && address + bytes.len() as u64 <= end {
                let offset = (address - *start) as usize;
                data[offset..offset + bytes.len()].copy_from_slice(bytes);
                return;
            }
        }
        panic!("write outside fake memory at {address:#x}");
    }

    fn read_addresses(&self) -> Vec<u64> {
        self.reads
            .lock()
            .expect("fake memory lock")
            .iter()
            .map(|(address, _)| *address)
            .collect()
    }

    fn take_reads(&self) -> Vec<(u64, usize)> {
        std::mem::take(&mut *self.reads.lock().expect("fake memory lock"))
    }

    /// Mark `region`, in whole pages, as not held in RAM
    fn page_out(&self, region: Region) {
        self.paged_out
            .lock()
            .expect("fake memory lock")
            .push(region);
    }

    /// Whether any read touched `region`
    fn read_inside(&self, region: Region) -> bool {
        self.reads
            .lock()
            .expect("fake memory lock")
            .iter()
            .any(|&(address, size)| address < region.end() && region.start < address + size as u64)
    }
}

impl Memory for FakeMemory {
    fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
        self.reads
            .lock()
            .expect("fake memory lock")
            .push((address, buffer.len()));
        for (start, data) in self.regions.lock().expect("fake memory lock").iter() {
            if *start <= address && address < *start + data.len() as u64 {
                let offset = (address - *start) as usize;
                let length = buffer.len().min(data.len() - offset);
                buffer[..length].copy_from_slice(&data[offset..offset + length]);
                return length;
            }
        }
        return 0;
    }

    fn resident(&self, window: Region) -> Option<Vec<Region>> {
        let paged_out = self.paged_out.lock().expect("fake memory lock");
        let first = window.start / 4096 * 4096;
        let pages = (first..window.end()).step_by(4096).map(|page| {
            !paged_out
                .iter()
                .any(|region| region.start <= page && page < region.end())
        });
        return Some(window.page_runs(4096, pages));
    }
}

/// Memory whose reads go through a function, to model holes and short reads
struct FnMemory<F: Fn(u64, &mut [u8]) -> usize> {
    read: F,
}

impl<F: Fn(u64, &mut [u8]) -> usize> Memory for FnMemory<F> {
    fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
        (self.read)(address, buffer)
    }
}

fn targeted(seed: u8) -> Target {
    Target::client_random(random(seed))
}

/// A scan for `target` on one thread that is never stopped
fn lookup(target: Target) -> Lookup {
    Lookup::new(target, &StopToken::new())
}

fn has(found: &SecretMap, seed: u8) -> bool {
    found.get(&random(seed)).is_some()
}

// Targets and regions

#[test]
fn targets_come_from_an_optional_client_random() {
    assert_eq!(Target::from(None), Target::AnyTls13);
    assert_eq!(
        Target::from(Some([0xAB; 32])),
        Target::ClientRandoms(vec![[0xAB; 32]])
    );
}

#[test]
fn several_client_randoms_are_each_kept_once_in_order() {
    assert_eq!(
        Target::client_randoms([random(3), random(1), random(3)]),
        Target::ClientRandoms(vec![random(3), random(1)])
    );
}

#[test]
fn page_runs_merge_flagged_pages_and_stay_inside_the_region() {
    let window = Region::new(0x1064, 0x5000);
    let runs = window.page_runs(0x1000, [true, true, false, true, true, true, true]);
    assert_eq!(
        runs,
        [
            Region::new(0x1064, 0x3000 - 0x1064),
            Region::new(0x4000, 0x6064 - 0x4000)
        ]
    );
    assert!(window.page_runs(0x1000, [false; 6]).is_empty());
}

#[test]
fn windows_around_an_address_stay_inside_their_region() {
    let region = Region::new(0x30_0000, MIB);
    assert_eq!(
        region.window_around(region.start + 1, 256 * KIB),
        Region::new(region.start, 256 * KIB)
    );
    assert_eq!(
        region.window_around(region.end() - 1, 256 * KIB),
        Region::new(region.end() - 256 * KIB, 256 * KIB)
    );
    assert_eq!(region.window_around(region.start + 10, 2 * MIB), region);
}

// OpenSSL validation

#[test]
fn tls13_connections_validate_in_both_layouts() {
    for layout in [&WINDOWS_LAYOUT, &LP64_LAYOUT] {
        let raw = tls13_connection(layout, random(1), 0);
        let found = validate_tls13(&raw, layout).expect("valid connection");
        assert_eq!(found.client_random, random(1));
        let Secrets::Tls13 { client_traffic, .. } = &found.secrets else {
            panic!("expected TLS 1.3 secrets");
        };
        assert_eq!(
            client_traffic,
            &raw[layout.client_traffic..layout.client_traffic + 32]
        );
        let labels: Vec<&str> = found
            .secrets
            .labelled()
            .iter()
            .map(|(label, _)| *label)
            .collect();
        assert_eq!(
            labels,
            [
                "CLIENT_HANDSHAKE_TRAFFIC_SECRET",
                "SERVER_HANDSHAKE_TRAFFIC_SECRET",
                "CLIENT_TRAFFIC_SECRET_0",
                "SERVER_TRAFFIC_SECRET_0",
                "EXPORTER_SECRET",
            ]
        );
    }
}

#[test]
fn tls13_validation_rejects_truncated_wrong_version_and_corrupted_connections() {
    let raw = tls13_connection(&LP64_LAYOUT, random(1), 0);
    assert!(validate_tls13(&raw[..STRUCT_SIZE - 1], &LP64_LAYOUT).is_none());
    // The other layout's fields do not line up
    assert!(validate_tls13(&raw, &WINDOWS_LAYOUT).is_none());

    let mut wrong_version = raw.clone();
    put_u32(&mut wrong_version, 0x48, TLS12_VERSION);
    assert!(validate_tls13(&wrong_version, &LP64_LAYOUT).is_none());

    let mut corrupted = raw.clone();
    corrupted[LP64_LAYOUT.client_traffic..LP64_LAYOUT.client_traffic + 32].fill(b'B');
    assert!(validate_tls13(&corrupted, &LP64_LAYOUT).is_none());

    let mut server_side = raw;
    put_u32(&mut server_side, LP64_LAYOUT.flags, 1);
    assert!(validate_tls13(&server_side, &LP64_LAYOUT).is_none());
}

#[test]
fn tls12_master_secret_is_found_through_either_session_pointer() {
    let pointer = 0x1_0000_0000;
    for layout in [&WINDOWS_LAYOUT, &LP64_LAYOUT] {
        for offset in layout.sessions {
            let (raw, session, master) = tls12_connection(layout, offset, pointer, 0);
            let memory = FakeMemory::default();
            memory.add_region(pointer, 4096);
            memory.write(pointer, &session);
            let found = validate_tls12(&raw, layout, &memory).expect("valid session");
            assert_eq!(found.client_random, random(10));
            assert_eq!(found.secrets, Secrets::Tls12 { master });
        }
    }
}

#[test]
fn debug_output_never_shows_secrets() {
    let raw = tls13_connection(&LP64_LAYOUT, random(1), 0);
    let found = validate_tls13(&raw, &LP64_LAYOUT).expect("valid connection");
    let mut secrets = SecretMap::default();
    secrets.insert(found.clone());
    let mut log = KeyLog::default();
    log.insert(random(1), "CLIENT_TRAFFIC_SECRET_0", random(200).to_vec());

    // The client random is public, and both print bytes in decimal
    let shown = [
        format!("{found:?}"),
        format!("{secrets:?}"),
        format!("{log:?}"),
    ];
    let mut hidden: Vec<Vec<u8>> = found
        .secrets
        .labelled()
        .iter()
        .map(|(_, secret)| secret.to_vec())
        .collect();
    hidden.push(random(200).to_vec());
    for text in &shown {
        assert!(text.contains("CLIENT_TRAFFIC_SECRET_0"), "{text}");
        for secret in &hidden {
            let listed = format!("{:?}", &secret[..8]);
            assert!(!text.contains(listed.trim_matches(['[', ']'])), "{text}");
        }
    }
}

/// Breaks a TLS 1.2 connection or its session
type Defect = fn(&mut Vec<u8>, &mut Vec<u8>);

#[test]
fn tls12_validation_rejects_implausible_sessions() {
    let pointer = 0x1_0000_0000;
    let defects: [Defect; 5] = [
        |_, session| put_u32(session, 0, TLS13_VERSION),
        |_, session| put_u64(session, 8, 32),
        |_, session| session[80..].fill(0),
        |raw, _| put_u64(raw, 0x900, 0),
        |raw, _| put_u32(raw, 0x48, TLS13_VERSION),
    ];
    for defect in defects {
        let (mut raw, mut session, _) = tls12_connection(&WINDOWS_LAYOUT, 0x900, pointer, 0);
        defect(&mut raw, &mut session);
        let memory = FakeMemory::default();
        memory.add_region(pointer, 4096);
        memory.write(pointer, &session);
        assert!(validate_tls12(&raw, &WINDOWS_LAYOUT, &memory).is_none());
    }
}

#[test]
fn lp64_candidates_read_tls12_sessions_and_check_the_method_pointer() {
    let address = 0x200_0000;
    let pointer = 0x300_0000;
    let (raw, session, master) = tls12_connection(&LP64_LAYOUT, 0x900, pointer, 0x70_0100);
    let memory = FakeMemory::default();
    memory.add_region(address, 64 * KIB);
    memory.add_region(pointer, 4096);
    memory.write(address, &raw);
    memory.write(pointer, &session);

    let field = LP64_LAYOUT.client_random as u64;
    let chunk = &raw[..STRUCT_SIZE];
    let inside = ModuleBounds {
        start: 0x70_0000,
        end: 0x80_0000,
    };
    let found =
        validate_lp64_candidate(&memory, chunk, address, field as usize, field, Some(inside))
            .expect("valid TLS 1.2 candidate");
    assert_eq!(found.secrets, Secrets::Tls12 { master });

    let outside = ModuleBounds {
        start: 0x80_0000,
        end: 0x90_0000,
    };
    assert!(
        validate_lp64_candidate(
            &memory,
            chunk,
            address,
            field as usize,
            field,
            Some(outside)
        )
        .is_none()
    );
}

// Windows

const WINDOWS_REGION_SIZE: u64 = 4 * 4096;
const WINDOWS_REGIONS: [u64; 3] = [0x10_0000, 0x20_0000, 0x30_0000];
const WINDOWS_MODULE: ModuleBounds = ModuleBounds {
    start: 0x40_0000,
    end: 0x60_0000,
};

/// Without nearby windows, so chunk locality alone decides the order
fn windows_fixture() -> (WindowsScanner, FakeMemory, Vec<Region>) {
    let regions: Vec<Region> = WINDOWS_REGIONS
        .iter()
        .map(|&start| Region::new(start, WINDOWS_REGION_SIZE))
        .collect();
    return (
        WindowsScanner::new(4096, 0),
        FakeMemory::with_regions(&regions),
        regions,
    );
}

fn install_windows(memory: &FakeMemory, address: u64, seed: u8) {
    memory.write(
        address,
        &tls13_connection(&WINDOWS_LAYOUT, random(seed), 0x50_0000),
    );
}

fn scan_windows(
    scanner: &WindowsScanner,
    memory: &FakeMemory,
    pid: u32,
    regions: &[Region],
    seed: u8,
) -> SecretMap {
    scanner.scan(
        memory,
        pid,
        regions,
        WINDOWS_MODULE,
        &lookup(targeted(seed)),
    )
}

fn threads(count: usize) -> NonZeroUsize {
    NonZeroUsize::new(count).expect("a positive thread count")
}

#[test]
fn windows_scans_the_last_validated_chunk_first() {
    let (scanner, memory, regions) = windows_fixture();
    let hot = WINDOWS_REGIONS[2];
    install_windows(&memory, hot + 2 * 4096, 1);
    assert!(has(&scan_windows(&scanner, &memory, 101, &regions, 1), 1));
    assert_eq!(memory.read_addresses()[0], WINDOWS_REGIONS[0]);

    memory.clear_region(hot);
    install_windows(&memory, hot + 2 * 4096, 65);
    memory.take_reads();
    assert!(has(&scan_windows(&scanner, &memory, 101, &regions, 65), 65));
    assert_eq!(memory.read_addresses()[0], hot + 2 * 4096);
}

#[test]
fn windows_stale_hint_falls_back_and_learns_the_new_location() {
    let (scanner, memory, regions) = windows_fixture();
    let (cold, hot) = (WINDOWS_REGIONS[0], WINDOWS_REGIONS[2]);
    install_windows(&memory, hot + 2 * 4096, 1);
    assert!(has(&scan_windows(&scanner, &memory, 102, &regions, 1), 1));

    install_windows(&memory, cold + 3 * 4096, 65);
    memory.take_reads();
    assert!(has(&scan_windows(&scanner, &memory, 102, &regions, 65), 65));
    assert_eq!(memory.read_addresses()[0], hot + 2 * 4096);
    assert!(memory.read_addresses().contains(&(cold + 3 * 4096)));

    memory.clear_region(cold);
    install_windows(&memory, cold + 3 * 4096, 97);
    memory.take_reads();
    assert!(has(&scan_windows(&scanner, &memory, 102, &regions, 97), 97));
    assert_eq!(memory.read_addresses()[0], cold + 3 * 4096);
}

#[test]
fn windows_ignores_hints_for_regions_that_disappeared() {
    let (scanner, memory, regions) = windows_fixture();
    install_windows(&memory, WINDOWS_REGIONS[2] + 4096, 1);
    assert!(has(&scan_windows(&scanner, &memory, 103, &regions, 1), 1));

    memory.remove_region(WINDOWS_REGIONS[2]);
    install_windows(&memory, WINDOWS_REGIONS[1] + 4096, 65);
    memory.take_reads();
    assert!(has(
        &scan_windows(&scanner, &memory, 103, &regions[..2], 65),
        65
    ));
    assert_eq!(memory.read_addresses()[0], WINDOWS_REGIONS[0]);
}

#[test]
fn windows_hints_are_per_process_and_bounded() {
    let (scanner, memory, regions) = windows_fixture();
    install_windows(&memory, WINDOWS_REGIONS[2] + 4096, 1);
    assert!(has(&scan_windows(&scanner, &memory, 104, &regions, 1), 1));
    install_windows(&memory, WINDOWS_REGIONS[0], 65);
    memory.take_reads();
    assert!(has(&scan_windows(&scanner, &memory, 105, &regions, 65), 65));
    assert_eq!(memory.read_addresses()[0], WINDOWS_REGIONS[0]);

    for index in 0..16 {
        scanner.remember_chunk(104, regions[0], index * 4096);
    }
    assert_eq!(scanner.hinted_chunks(104).len(), 8);
    for pid in 200..220 {
        scanner.remember_chunk(pid, regions[0], 0);
    }
    assert_eq!(scanner.hinted_processes().len(), 8);
    assert!(!scanner.hinted_processes().contains(&104));
}

#[test]
fn windows_rejects_connections_outside_the_player_and_does_not_remember_them() {
    let (scanner, memory, regions) = windows_fixture();
    let address = WINDOWS_REGIONS[2] + 4096;
    let mut raw = tls13_connection(&WINDOWS_LAYOUT, random(1), 0x90_0000);
    put_u64(&mut raw, 0x18, 0x90_0000);
    memory.write(address, &raw);
    assert!(scan_windows(&scanner, &memory, 106, &regions, 1).is_empty());
    assert!(scanner.hinted_chunks(106).is_empty());
}

#[test]
fn windows_stopped_scans_read_nothing() {
    let (scanner, memory, regions) = windows_fixture();
    let stop = StopToken::new();
    stop.set();
    assert!(
        scanner
            .scan(
                &memory,
                107,
                &regions,
                WINDOWS_MODULE,
                &Lookup::new(targeted(1), &stop).with_threads(threads(4)),
            )
            .is_empty()
    );
    assert!(memory.read_addresses().is_empty());
}

#[test]
fn windows_finds_several_client_randoms_in_one_walk() {
    for count in [1, 2, 4] {
        let (scanner, memory, regions) = windows_fixture();
        install_windows(&memory, WINDOWS_REGIONS[0] + 4096, 1);
        install_windows(&memory, WINDOWS_REGIONS[1] + 2 * 4096, 65);
        install_windows(&memory, WINDOWS_REGIONS[2] + 3 * 4096, 97);
        let scan = |seeds: &[u8]| {
            let target = Target::client_randoms(seeds.iter().map(|&seed| random(seed)));
            scanner.scan(
                &memory,
                108,
                &regions,
                WINDOWS_MODULE,
                &lookup(target).with_threads(threads(count)),
            )
        };

        let found = scan(&[1, 65, 97]);
        assert_eq!(found.len(), 3, "{count} threads");
        assert!([1, 65, 97].iter().all(|&seed| has(&found, seed)));

        // A random nowhere in memory reads every chunk and keeps the rest
        memory.take_reads();
        let found = scan(&[65, 200]);
        assert_eq!(found.len(), 1, "{count} threads");
        assert!(has(&found, 65));
        for region in &regions {
            for offset in (0..WINDOWS_REGION_SIZE).step_by(4096) {
                assert!(
                    memory.read_addresses().contains(&(region.start + offset)),
                    "{count} threads skipped {:#x}",
                    region.start + offset
                );
            }
        }
    }
}

#[test]
fn windows_threads_learn_hints_for_the_next_lookup() {
    let (scanner, memory, regions) = windows_fixture();
    let hot = WINDOWS_REGIONS[2] + 3 * 4096;
    install_windows(&memory, hot, 1);
    let found = scanner.scan(
        &memory,
        109,
        &regions,
        WINDOWS_MODULE,
        &lookup(targeted(1)).with_threads(threads(4)),
    );
    assert!(has(&found, 1));
    assert_eq!(scanner.hinted_chunks(109), [(regions[2], 3 * 4096)]);

    // The hinted chunk is read alone, before any thread starts
    memory.clear_region(WINDOWS_REGIONS[2]);
    install_windows(&memory, hot, 65);
    memory.take_reads();
    let found = scanner.scan(
        &memory,
        109,
        &regions,
        WINDOWS_MODULE,
        &lookup(targeted(65)).with_threads(threads(4)),
    );
    assert!(has(&found, 65));
    assert!(
        memory
            .read_addresses()
            .iter()
            .all(|&address| address == hot)
    );
}

#[test]
fn windows_nearby_window_finds_a_neighbour_with_one_small_read() {
    for nearby in [true, false] {
        let region = Region::new(0x100_0000, 2 * 4 * MIB);
        let scanner = WindowsScanner::new(4 * MIB, 256 * KIB);
        let memory = FakeMemory::with_regions(&[region]);
        let known = region.start + 0x12_0000;
        let target = if nearby {
            known + 4096
        } else {
            region.start + 0x70_0000
        };
        install_windows(&memory, target, 1);
        scanner.remember_connection(97_531, region, known);

        assert!(has(
            &scan_windows(&scanner, &memory, 97_531, &[region], 1),
            1
        ));
        let reads = memory.take_reads();
        assert_eq!(reads[0].1, 256 * 1024);
        if nearby {
            // The window read, then the candidate's own reads
            assert!(reads[1..].iter().all(|&(address, _)| address == target));
        } else {
            assert!(reads.iter().any(|&(_, size)| size >= 4 * 1024 * 1024));
        }
    }
}

#[test]
fn windows_resident_only_scans_never_read_paged_out_memory() {
    for count in [1, 4] {
        let (scanner, memory, regions) = windows_fixture();
        install_windows(&memory, WINDOWS_REGIONS[0] + 4096, 1);
        install_windows(&memory, WINDOWS_REGIONS[2] + 2 * 4096, 65);
        let out = Region::new(WINDOWS_REGIONS[2], WINDOWS_REGION_SIZE);
        memory.page_out(out);
        let target = Target::client_randoms([random(1), random(65)]);
        let scan = |pid: u32, resident_only: bool| {
            let lookup = lookup(target.clone())
                .with_threads(threads(count))
                .with_resident_only(resident_only);
            return scanner.scan(&memory, pid, &regions, WINDOWS_MODULE, &lookup);
        };

        let found = scan(110, true);
        assert!(has(&found, 1) && !has(&found, 65), "{count} threads");
        assert!(
            !memory.read_inside(out),
            "{count} threads read paged-out memory"
        );

        // Reading everything pages it in, and finds what it held
        assert!(has(&scan(111, false), 65), "{count} threads");
        assert!(memory.read_inside(out));
    }
}

#[test]
fn windows_scan_reads_tls12_sessions() {
    let region = Region::new(0x6000_0000, 64 * KIB);
    let pointer = 0x1_0000_0000;
    let (raw, session, master) = tls12_connection(&WINDOWS_LAYOUT, 0x900, pointer, 0x10_0200);
    let memory = FakeMemory::with_regions(&[region]);
    memory.add_region(pointer, 4096);
    memory.write(region.start + 4096, &raw);
    memory.write(pointer, &session);
    let module = ModuleBounds {
        start: 0x10_0000,
        end: 0x10_8000,
    };
    let found =
        WindowsScanner::default().scan(&memory, 7, &[region], module, &lookup(targeted(10)));
    assert_eq!(found.get(&random(10)), Some(&Secrets::Tls12 { master }));
}

// Rosemary

fn install_lp64(memory: &FakeMemory, address: u64, seed: u8) {
    memory.write(address, &tls13_connection(&LP64_LAYOUT, random(seed), 0));
}

fn scan_rosemary(
    scanner: &RosemaryScanner,
    memory: &FakeMemory,
    pid: u32,
    regions: &[Region],
    target: &Target,
) -> SecretMap {
    scanner.scan(memory, pid, regions, None, &lookup(target.clone()))
}

/// Region starts in the order the scanner first read them
fn region_order(memory: &FakeMemory, regions: &[Region]) -> Vec<u64> {
    let mut order = Vec::new();
    for address in memory.read_addresses() {
        if let Some(region) = regions.iter().find(|region| region.contains(address))
            && order.last() != Some(&region.start)
        {
            order.push(region.start);
        }
    }
    return order;
}

#[test]
fn rosemary_follow_up_prefers_the_region_that_held_a_connection() {
    let regions = [
        Region::new(0x1_0000, 16 * KIB),
        Region::new(0x2_0000, 16 * KIB),
        Region::new(0x3_0000, 16 * KIB),
    ];
    let scanner = RosemaryScanner::new(4 * MIB, 0);
    let memory = FakeMemory::with_regions(&regions);
    install_lp64(&memory, 0x3_0000, 1);
    assert!(has(
        &scan_rosemary(&scanner, &memory, 565_656, &regions, &targeted(1)),
        1
    ));
    assert_eq!(
        region_order(&memory, &regions),
        [0x1_0000, 0x2_0000, 0x3_0000]
    );

    memory.clear_region(0x3_0000);
    install_lp64(&memory, 0x3_0000, 2);
    memory.take_reads();
    assert!(has(
        &scan_rosemary(&scanner, &memory, 565_656, &regions, &targeted(2)),
        2
    ));
    assert_eq!(region_order(&memory, &regions), [0x3_0000]);

    // Hints belong to one process
    memory.take_reads();
    assert!(has(
        &scan_rosemary(&scanner, &memory, 565_657, &regions, &targeted(2)),
        2
    ));
    assert_eq!(
        region_order(&memory, &regions),
        [0x1_0000, 0x2_0000, 0x3_0000]
    );
}

#[test]
fn rosemary_stale_hints_fall_back_and_learn_the_new_region() {
    let regions = [
        Region::new(0x1_0000, 16 * KIB),
        Region::new(0x2_0000, 16 * KIB),
        Region::new(0x3_0000, 16 * KIB),
    ];
    let scanner = RosemaryScanner::new(4 * MIB, 0);
    let memory = FakeMemory::with_regions(&regions);
    install_lp64(&memory, 0x3_0000, 1);
    assert!(has(
        &scan_rosemary(&scanner, &memory, 123_456, &regions, &targeted(1)),
        1
    ));

    install_lp64(&memory, 0x1_0000, 2);
    memory.take_reads();
    assert!(has(
        &scan_rosemary(&scanner, &memory, 123_456, &regions, &targeted(2)),
        2
    ));
    assert_eq!(region_order(&memory, &regions), [0x3_0000, 0x1_0000]);

    memory.take_reads();
    assert!(has(
        &scan_rosemary(&scanner, &memory, 123_456, &regions, &targeted(2)),
        2
    ));
    assert_eq!(region_order(&memory, &regions), [0x1_0000]);

    // A region that is no longer mapped cannot hide live ones
    let remapped = [regions[0], Region::new(0x4_0000, 16 * KIB)];
    memory.add_region(0x4_0000, 16 * KIB);
    memory.clear_region(0x1_0000);
    install_lp64(&memory, 0x4_0000, 3);
    memory.take_reads();
    assert!(has(
        &scan_rosemary(&scanner, &memory, 123_456, &remapped, &targeted(3)),
        3
    ));
    assert_eq!(region_order(&memory, &remapped), [0x1_0000, 0x4_0000]);
}

#[test]
fn rosemary_region_hints_are_bounded() {
    let regions: Vec<Region> = (1..=16)
        .map(|index| Region::new(index * 0x1_0000, 16 * KIB))
        .collect();
    let scanner = RosemaryScanner::new(4 * MIB, 0);
    let memory = FakeMemory::with_regions(&regions);
    for (index, region) in regions.iter().enumerate() {
        install_lp64(&memory, region.start, index as u8 * 8);
    }
    assert_eq!(
        scan_rosemary(&scanner, &memory, 888_111, &regions, &Target::AnyTls13).len(),
        16
    );
    let hinted = scanner.hinted_regions(888_111);
    assert_eq!(hinted.len(), 8);
    assert_eq!(hinted[0], regions[15]);

    for pid in 888_112..888_126 {
        scanner.remember_region(pid, regions[0]);
    }
    assert_eq!(scanner.hinted_processes().len(), 8);
    assert!(!scanner.hinted_processes().contains(&888_111));
}

#[test]
fn rosemary_neighbour_uses_a_narrow_window_and_a_moved_connection_still_works() {
    let pid = 771_234;
    let region = Region::new(0x10_0000, 20 * MIB);
    let first = region.start + 8 * MIB;
    let nearby = first + 8192;
    let moved = region.start + 18 * MIB;
    let scanner = RosemaryScanner::default();
    let memory = FakeMemory::with_regions(&[region]);
    install_lp64(&memory, first, 1);
    install_lp64(&memory, nearby, 40);
    install_lp64(&memory, moved, 80);

    assert!(has(
        &scan_rosemary(&scanner, &memory, pid, &[region], &targeted(1)),
        1
    ));
    assert_eq!(scanner.hinted_connections(pid)[0], (region, first));

    memory.take_reads();
    assert!(has(
        &scan_rosemary(&scanner, &memory, pid, &[region], &targeted(40)),
        40
    ));
    let reads = memory.take_reads();
    assert_eq!(reads[0].1, 256 * 1024);
    assert!(reads[0].0 <= nearby && nearby < reads[0].0 + 256 * 1024);
    assert!(reads.iter().all(|&(_, size)| size <= 256 * 1024 + 31));

    assert!(has(
        &scan_rosemary(&scanner, &memory, pid, &[region], &targeted(80)),
        80
    ));
    assert!(
        memory
            .take_reads()
            .iter()
            .any(|&(address, size)| address == region.start && size > 256 * 1024 + 31)
    );
    assert_eq!(scanner.hinted_connections(pid)[0], (region, moved));
}

#[test]
fn rosemary_unvalidated_candidates_leave_no_hint() {
    let region = Region::new(0x1_0000, MIB);
    let scanner = RosemaryScanner::default();
    let memory = FakeMemory::with_regions(&[region]);
    memory.write(region.start + 8192 + 0x188, &random(1));
    assert!(scan_rosemary(&scanner, &memory, 67_112, &[region], &targeted(1)).is_empty());
    assert!(scanner.hinted_connections(67_112).is_empty());
}

#[test]
fn rosemary_cold_lookups_try_likely_arenas_first_without_omitting_others() {
    let pid = 778_100;
    let tiny = Region::new(0x10_0000, 2 * MIB);
    let giant = Region::new(0x1000_0000, 1024 * MIB);
    let arena_256 = Region::new(0x5000_0000, 256 * MIB);
    let mid = Region::new(0x7000_0000, 64 * MIB);
    let arena_512 = Region::new(0x8000_0000, 512 * MIB);
    let regions = [tiny, giant, arena_256, mid, arena_512];
    let scanner = RosemaryScanner::default();
    assert_eq!(scanner.prioritize(pid, &regions, false), regions);
    assert_eq!(
        scanner.prioritize(pid, &regions, true),
        [arena_256, arena_512, tiny, giant, mid]
    );

    // Validated regions stay ahead of the size heuristic
    scanner.remember_region(pid, tiny);
    assert_eq!(
        scanner.prioritize(pid, &regions, true),
        [tiny, arena_256, arena_512, giant, mid]
    );
}

#[test]
fn rosemary_cold_heuristic_falls_back_to_a_small_mapping() {
    let pid = 778_101;
    let small = Region::new(0x10_0000, MIB);
    let likely = Region::new(0x1000_0000, 256 * MIB);
    let giant = Region::new(0x6000_0000, 1024 * MIB);
    let regions = [small, giant, likely];
    let inner = FakeMemory::with_regions(&[small]);
    install_lp64(&inner, small.start + 1024, 1);
    let memory = FnMemory {
        read: |address: u64, buffer: &mut [u8]| {
            if small.contains(address) {
                return inner.read(address, buffer);
            }
            // The large arenas read as zeros, without allocating them
            buffer.fill(0);
            return buffer.len();
        },
    };
    let scanner = RosemaryScanner::default();
    assert!(has(
        &scanner.scan(&memory, pid, &regions, None, &lookup(targeted(1))),
        1
    ));
    assert_eq!(scanner.hinted_regions(pid), [small]);

    // Once a connection was validated there, its window comes first
    inner.take_reads();
    assert!(has(
        &scanner.scan(&memory, pid, &regions, None, &lookup(targeted(1))),
        1
    ));
    assert_eq!(inner.take_reads()[0], (small.start, 256 * 1024));
}

#[test]
fn rosemary_unreadable_later_region_keeps_earlier_results() {
    let regions = [Region::new(0x1000, 16 * KIB), Region::new(0x8000, 16 * KIB)];
    let inner = FakeMemory::with_regions(&regions[..1]);
    install_lp64(&inner, 0x1000, 1);
    let memory = FnMemory {
        read: |address: u64, buffer: &mut [u8]| inner.read(address, buffer),
    };
    let found = RosemaryScanner::default().scan(
        &memory,
        999_111,
        &regions,
        None,
        &lookup(Target::AnyTls13),
    );
    assert!(has(&found, 1));
}

#[test]
fn rosemary_nearby_windows_ignore_stale_regions_and_other_processes() {
    let pid = 66_112;
    let region = Region::new(0x30_0000, MIB);
    let scanner = RosemaryScanner::default();
    scanner.remember_connection(pid, region, region.start + 1);
    assert_eq!(
        scanner.nearby_windows(pid, &[region]),
        [(Region::new(region.start, 256 * KIB), region)]
    );
    assert!(
        scanner
            .nearby_windows(pid, &[Region::new(region.end(), MIB)])
            .is_empty()
    );
    assert!(scanner.nearby_windows(pid + 1, &[region]).is_empty());

    // An address outside its region is not remembered
    scanner.remember_connection(pid, region, region.end());
    assert_eq!(scanner.nearby_windows(pid, &[region]).len(), 1);
}

// Unreadable pages

/// Reads from `inner` that stop at `hole`, as they do where a page was
/// unmapped or guarded after the regions were listed
fn read_up_to_hole(inner: &FakeMemory, hole: Region, address: u64, buffer: &mut [u8]) -> usize {
    if hole.contains(address) {
        return 0;
    }
    let mut length = buffer.len();
    if address < hole.start {
        length = length.min((hole.start - address) as usize);
    }
    return inner.read(address, &mut buffer[..length]);
}

#[test]
fn an_unreadable_page_does_not_hide_the_rest_of_its_chunk() {
    let region = Region::new(0x100_0000, 4 * MIB);
    let holes = [
        Region::new(region.start, 4096),
        Region::new(region.start + 64 * KIB, 4096),
        Region::new(region.start + 64 * KIB, 256 * KIB),
    ];
    let mut missed = Vec::new();
    for hole in holes {
        for resident_only in [false, true] {
            let lookup = lookup(targeted(1)).with_resident_only(resident_only);

            let inner = FakeMemory::with_regions(&[region]);
            install_lp64(&inner, region.start + MIB + 64, 1);
            let memory = FnMemory {
                read: |address: u64, buffer: &mut [u8]| {
                    read_up_to_hole(&inner, hole, address, buffer)
                },
            };
            let rosemary = RosemaryScanner::default().scan(&memory, 1, &[region], None, &lookup);
            let android = AndroidScanner::default().scan(&memory, &[region], None, &lookup);

            let inner = FakeMemory::with_regions(&[region]);
            install_windows(&inner, region.start + MIB + 64, 1);
            let memory = FnMemory {
                read: |address: u64, buffer: &mut [u8]| {
                    read_up_to_hole(&inner, hole, address, buffer)
                },
            };
            let windows =
                WindowsScanner::default().scan(&memory, 1, &[region], WINDOWS_MODULE, &lookup);

            for (name, found) in [
                ("Rosemary", rosemary),
                ("Android", android),
                ("Windows", windows),
            ] {
                if !has(&found, 1) {
                    missed.push((name, hole, resident_only));
                }
            }
        }
    }
    assert!(missed.is_empty(), "{missed:?}");
}

// Community Android

#[test]
fn android_finds_connections_untargeted_and_targeted_inside_libroblox() {
    let region = Region::new(0x10_0000, 8 * MIB);
    let memory = FakeMemory::with_regions(&[region]);
    let mut raw = tls13_connection(&LP64_LAYOUT, random(1), 0x70_0100);
    memory.write(region.start + 5 * MIB - 100, &raw);
    put_u64(&mut raw, 0x18, 0x90_0000);
    raw[LP64_LAYOUT.client_random..LP64_LAYOUT.client_random + 32].copy_from_slice(&random(2));
    memory.write(region.start + 6 * MIB, &raw);

    let module = Some(ModuleBounds {
        start: 0x70_0000,
        end: 0x80_0000,
    });
    let scanner = AndroidScanner::default();
    let all = scanner.scan(&memory, &[region], module, &lookup(Target::AnyTls13));
    assert_eq!(all.len(), 1);
    assert!(has(&all, 1));
    assert!(has(
        &scanner.scan(&memory, &[region], module, &lookup(targeted(1))),
        1
    ));
    // Without known bounds the method pointer is not checked
    assert_eq!(
        scanner
            .scan(&memory, &[region], None, &lookup(Target::AnyTls13))
            .len(),
        2
    );
}

#[test]
fn android_finds_several_client_randoms_in_one_scan() {
    let regions = [
        Region::new(0x10_0000, 4 * MIB),
        Region::new(0x80_0000, 4 * MIB),
    ];
    let memory = FakeMemory::with_regions(&regions);
    install_lp64(&memory, regions[0].start + MIB, 1);
    install_lp64(&memory, regions[1].start + 3 * MIB, 2);
    let scanner = AndroidScanner::default();
    let both = Target::client_randoms([random(2), random(1)]);
    let found = scanner.scan(&memory, &regions, None, &lookup(both));
    assert!(has(&found, 1) && has(&found, 2));

    // Once every target is found the scan ends, leaving later regions unread
    memory.take_reads();
    let found = scanner.scan(&memory, &regions, None, &lookup(targeted(1)));
    assert!(has(&found, 1));
    assert!(
        memory
            .read_addresses()
            .iter()
            .all(|&address| regions[0].contains(address))
    );
}

// Sober

/// A Sober process whose `/proc` reads are recorded
#[derive(Default)]
struct FakeSober {
    ticks: Option<u64>,
    regions: Vec<Region>,
    heaps: SoberHeaps,
    skipped: Vec<(String, u64)>,
    calls: RefCell<Vec<&'static str>>,
}

impl SoberProcess for FakeSober {
    fn start_ticks(&self) -> Option<u64> {
        self.ticks
    }

    fn module_bounds(&self) -> Option<ModuleBounds> {
        self.calls.borrow_mut().push("bounds");
        None
    }

    fn regions(&self) -> Vec<Region> {
        self.calls.borrow_mut().push("regions");
        self.regions.clone()
    }

    fn heaps(&self) -> SoberHeaps {
        self.calls.borrow_mut().push("heaps");
        self.heaps.clone()
    }

    fn skipped_anon_rss(&self) -> Vec<(String, u64)> {
        self.calls.borrow_mut().push("skipped");
        self.skipped.clone()
    }
}

/// Heaps a retry reads from end to end
fn whole(whole: Vec<Region>) -> SoberHeaps {
    return SoberHeaps {
        whole,
        ..SoberHeaps::default()
    };
}

fn scan_sober(
    scanner: &SoberScanner,
    memory: &(dyn Memory + Sync),
    process: &FakeSober,
    seed: u8,
) -> super::SoberScan {
    scanner.scan(memory, process, 123, &lookup(targeted(seed)))
}

#[test]
fn sober_targeted_scan_falls_back_to_allocations_past_the_resident_prefix() {
    let start = 0x10_0000;
    let prefix = 2 * MIB;
    let memory = FakeMemory::with_regions(&[Region::new(start, 4 * MIB)]);
    install_lp64(&memory, start + 3 * MIB, 1);
    let process = FakeSober {
        regions: vec![Region::new(start, prefix)],
        heaps: whole(vec![Region::new(start, 4 * MIB)]),
        ..FakeSober::default()
    };
    assert!(has(
        &scan_sober(&SoberScanner::default(), &memory, &process, 1).secrets,
        1
    ));
    assert!(
        memory
            .read_addresses()
            .iter()
            .any(|&address| address > start + prefix)
    );
}

#[test]
fn sober_finds_a_client_random_across_the_prefix_boundary() {
    let start = 0x10_0000;
    let prefix = 2 * MIB;
    let memory = FakeMemory::with_regions(&[Region::new(start, 4 * MIB)]);
    install_lp64(&memory, start + prefix - 0x188 - 15, 33);
    let process = FakeSober {
        regions: vec![Region::new(start, prefix)],
        heaps: whole(vec![Region::new(start, 4 * MIB)]),
        ..FakeSober::default()
    };
    assert!(has(
        &scan_sober(&SoberScanner::default(), &memory, &process, 33).secrets,
        33
    ));
}

#[test]
fn sober_nearby_validated_connection_skips_proc_reads_until_the_pid_is_reused() {
    let start = 0x10_0000;
    let size = 8 * MIB;
    let first = start + 5 * MIB;
    let memory = FakeMemory::with_regions(&[Region::new(start, size)]);
    install_lp64(&memory, first, 1);
    install_lp64(&memory, first + 8192, 40);
    install_lp64(&memory, start + 7 * MIB, 80);
    let mut process = FakeSober {
        ticks: Some(100),
        regions: vec![Region::new(start, size)],
        ..FakeSober::default()
    };
    let scanner = SoberScanner::default();

    assert!(has(&scan_sober(&scanner, &memory, &process, 1).secrets, 1));
    assert_eq!(*process.calls.borrow(), ["bounds", "regions"]);

    process.calls.borrow_mut().clear();
    memory.take_reads();
    assert!(has(
        &scan_sober(&scanner, &memory, &process, 40).secrets,
        40
    ));
    assert!(process.calls.borrow().is_empty());
    assert_eq!(memory.take_reads()[0].1, 512 * 1024);

    // A connection outside every window still gets the full scan
    assert!(has(
        &scan_sober(&scanner, &memory, &process, 80).secrets,
        80
    ));
    assert_eq!(*process.calls.borrow(), ["bounds", "regions"]);

    // A reused PID must not inherit its predecessor's addresses
    process.ticks = Some(101);
    process.calls.borrow_mut().clear();
    assert!(has(
        &scan_sober(&scanner, &memory, &process, 40).secrets,
        40
    ));
    assert_eq!(*process.calls.borrow(), ["bounds", "regions"]);
}

#[test]
fn sober_hints_are_bounded_and_need_a_known_generation() {
    let scanner = SoberScanner::default();
    let region = Region::new(0x10_0000, MIB);
    for index in 0..32 {
        scanner.remember((4001, 10), region, region.start + index * 4096);
    }
    assert_eq!(scanner.hint_count((4001, 10)), 12);
    for pid in 5000..5020 {
        scanner.remember((pid, 10), region, region.start);
    }
    assert_eq!(scanner.hinted_generations().len(), 8);
    assert!(!scanner.hinted_generations().contains(&(4001, 10)));

    // Without a start time nothing is remembered
    let memory = FakeMemory::with_regions(&[region]);
    install_lp64(&memory, region.start, 1);
    let process = FakeSober {
        regions: vec![region],
        ..FakeSober::default()
    };
    let scanner = SoberScanner::default();
    assert!(has(&scan_sober(&scanner, &memory, &process, 1).secrets, 1));
    assert!(scanner.hinted_generations().is_empty());
}

#[test]
fn sober_steps_past_an_unreadable_first_page() {
    for target in [targeted(1), Target::AnyTls13] {
        let start = 0x30_0000;
        let region = Region::new(start, 384 * KIB);
        let inner = FakeMemory::with_regions(&[region]);
        install_lp64(&inner, start + 16 * KIB, 1);
        let probed = Mutex::new(Vec::new());
        let memory = FnMemory {
            read: |address: u64, buffer: &mut [u8]| {
                probed.lock().expect("probe log").push(address);
                if address < start + 4096 {
                    return 0;
                }
                return inner.read(address, buffer);
            },
        };
        let process = FakeSober {
            regions: vec![region],
            ..FakeSober::default()
        };
        let found = SoberScanner::default().scan(&memory, &process, 1, &lookup(target));
        assert!(has(&found.secrets, 1));
        assert_eq!(
            probed.lock().expect("probe log")[..2],
            [start, start + 4096]
        );
    }
}

#[test]
fn sober_short_read_does_not_skip_later_pages() {
    let start = 0x80_0000;
    let region = Region::new(start, 2 * MIB);
    let inner = FakeMemory::with_regions(&[region]);
    install_lp64(&inner, start + 16 * KIB, 32);
    let first = AtomicBool::new(true);
    let memory = FnMemory {
        read: |address: u64, buffer: &mut [u8]| {
            if first.swap(false, Ordering::Relaxed) {
                let length = buffer.len().min(8 * 1024);
                return inner.read(address, &mut buffer[..length]);
            }
            return inner.read(address, buffer);
        },
    };
    let process = FakeSober {
        regions: vec![region],
        ..FakeSober::default()
    };
    assert!(has(
        &scan_sober(&SoberScanner::default(), &memory, &process, 32).secrets,
        32
    ));
}

#[test]
fn sober_large_sparse_mappings_keep_page_probes_bounded() {
    let calls = AtomicUsize::new(0);
    let memory = FnMemory {
        read: |_: u64, _: &mut [u8]| {
            calls.fetch_add(1, Ordering::Relaxed);
            return 0;
        },
    };
    let process = FakeSober {
        regions: vec![Region::new(0x10_0000, 32 * MIB)],
        ..FakeSober::default()
    };
    let found = SoberScanner::default().scan(&memory, &process, 1, &lookup(Target::AnyTls13));
    assert!(found.secrets.is_empty());
    let calls = calls.load(Ordering::Relaxed);
    assert!(32 < calls && calls <= 32 * 18);
}

#[test]
fn sober_miss_reports_coverage_and_skipped_arenas_once_per_generation() {
    let start = 0x10_0000;
    let other = 0x80_0000;
    let size = 4 * MIB;
    let prefix = MIB;
    let memory = FakeMemory::with_regions(&[Region::new(start, size)]);
    let mut process = FakeSober {
        ticks: Some(7),
        regions: vec![Region::new(start, prefix)],
        heaps: whole(vec![Region::new(start, size), Region::new(other, size)]),
        skipped: vec![
            ("[anon:big]".to_owned(), 2048 * 1024),
            ("[anon:tiny]".to_owned(), 4),
        ],
        ..FakeSober::default()
    };
    let scanner = SoberScanner::default();

    let scan = scan_sober(&scanner, &memory, &process, 1);
    assert!(scan.secrets.is_empty());
    let skipped = scan.skipped.expect("a skipped memory report");
    assert_eq!(
        skipped.arenas,
        [SkippedArena {
            name: "[anon:big]".to_owned(),
            size: 2048 * MIB
        }]
    );
    assert_eq!(skipped.scanned_regions, 2);
    assert_eq!(skipped.scanned_bytes, prefix + (size - prefix + 31) + size);

    // Once per generation, and smaps is read once
    assert!(scan_sober(&scanner, &memory, &process, 1).skipped.is_none());
    assert_eq!(
        process
            .calls
            .borrow()
            .iter()
            .filter(|&&call| call == "skipped")
            .count(),
        1
    );

    // Never without a start time
    process.ticks = None;
    assert!(
        scan_sober(&SoberScanner::default(), &memory, &process, 1)
            .skipped
            .is_none()
    );
}

/// A private mapping of this process, unmapped when dropped
#[cfg(target_os = "linux")]
struct Mapping {
    start: *mut u8,
    size: usize,
}

#[cfg(target_os = "linux")]
impl Mapping {
    /// A mapping without huge pages, so writing to it makes only the pages
    /// written resident
    fn new(size: usize) -> Self {
        // SAFETY: a fresh private anonymous mapping, unmapped on drop
        let start = unsafe {
            let start = libc::mmap(
                std::ptr::null_mut(),
                size,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_PRIVATE | libc::MAP_ANONYMOUS | libc::MAP_NORESERVE,
                -1,
                0,
            );
            assert_ne!(start, libc::MAP_FAILED);
            libc::madvise(start, size, libc::MADV_NOHUGEPAGE);
            start.cast::<u8>()
        };
        return Self { start, size };
    }

    fn write(&self, offset: usize, bytes: &[u8]) {
        assert!(offset + bytes.len() <= self.size);
        // SAFETY: the bytes land inside the mapping, which nothing borrows
        unsafe {
            std::ptr::copy_nonoverlapping(bytes.as_ptr(), self.start.add(offset), bytes.len());
        }
    }
}

#[cfg(target_os = "linux")]
impl Drop for Mapping {
    fn drop(&mut self) {
        // SAFETY: the mapping made in `new`, unmapped once
        unsafe { libc::munmap(self.start.cast(), self.size) };
    }
}

#[cfg(target_os = "linux")]
#[test]
fn sober_finds_a_connection_in_a_large_mostly_empty_mapping() {
    use super::ProcMemory;

    // The seed is this test's own, as every other test shares this process,
    // and the only whole copy of the connection is the one in the mapping
    let seed = 177;
    let mapping = Mapping::new(256 * MIB as usize);
    let mut raw = tls13_connection(&LP64_LAYOUT, random(seed), 0);
    mapping.write(160 * MIB as usize + 512, &raw);
    raw.fill(0);
    std::hint::black_box(&raw);

    let pid = std::process::id();
    let memory = ProcMemory::open(pid, true).expect("own memory");
    let process = procfs::ProcDir::for_pid(pid);
    let scan = SoberScanner::default().scan(&memory, &process, pid, &lookup(targeted(seed)));
    assert!(has(&scan.secrets, seed));
}

#[test]
fn sober_reads_only_the_resident_parts_of_a_mostly_empty_heap() {
    let region = Region::new(0x1000_0000, 160 * MIB);
    let memory = FakeMemory::with_regions(&[region]);
    let window = region.start + 64 * MIB;

    // Its client random crosses from one window of the page map to the next
    let connection = window - LP64_LAYOUT.client_random as u64 - 16;
    install_lp64(&memory, connection, 1);
    let resident = Region::new(window - 4096, 2 * 4096);
    memory.page_out(Region::new(region.start, resident.start - region.start));
    memory.page_out(Region::new(resident.end(), region.end() - resident.end()));
    let process = FakeSober {
        heaps: SoberHeaps {
            sparse: vec![region],
            ..SoberHeaps::default()
        },
        ..FakeSober::default()
    };
    let scan = scan_sober(&SoberScanner::default(), &memory, &process, 1);
    assert!(has(&scan.secrets, 1));
    assert_eq!(memory.take_reads()[0], (resident.start, 2 * 4096));
}

/// A Sober process with one heap over 8 MiB, which passes 1 MiB in RAM
/// between two looks at it
struct GrowingSober {
    heap: Region,
    looks: AtomicUsize,
}

impl GrowingSober {
    fn smaps(&self) -> Vec<(MapsEntry, u64)> {
        let looks = self.looks.fetch_add(1, Ordering::Relaxed) as u64;
        let resident = 900 + looks * 200;
        return procfs::parse_smaps(&format!(
            "{:x}-{:x} rw-p 00000000 00:00 0\nRss: {resident} kB\n",
            self.heap.start,
            self.heap.end(),
        ));
    }
}

impl SoberProcess for GrowingSober {
    fn start_ticks(&self) -> Option<u64> {
        None
    }

    fn module_bounds(&self) -> Option<ModuleBounds> {
        None
    }

    fn regions(&self) -> Vec<Region> {
        vec![Region::new(self.heap.start, 2 * MIB)]
    }

    fn heaps(&self) -> SoberHeaps {
        procfs::sober_heaps(&self.smaps())
    }

    fn skipped_anon_rss(&self) -> Vec<(String, u64)> {
        Vec::new()
    }
}

#[test]
fn sober_searches_all_of_a_heap_that_grows_during_the_scan() {
    let heap = Region::new(0x1000_0000, 32 * MIB);
    let memory = FakeMemory::with_regions(&[heap]);
    install_lp64(&memory, heap.start + 20 * MIB, 1);
    let process = GrowingSober {
        heap,
        looks: AtomicUsize::new(0),
    };
    let scan = SoberScanner::default().scan(&memory, &process, 1, &lookup(targeted(1)));
    assert!(has(&scan.secrets, 1));
}

/// A process's memory, counting how often it is read
#[cfg(target_os = "linux")]
struct CountedMemory {
    inner: super::ProcMemory,
    reads: AtomicUsize,
}

#[cfg(target_os = "linux")]
impl Memory for CountedMemory {
    fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
        self.reads.fetch_add(1, Ordering::Relaxed);
        return self.inner.read(address, buffer);
    }

    fn has_quit(&self) -> bool {
        return self.inner.has_quit();
    }
}

#[cfg(target_os = "linux")]
#[test]
fn scans_end_when_the_process_quits() {
    let mut child = std::process::Command::new("sleep")
        .arg("60")
        .spawn()
        .expect("a child process");
    let pid = child.id();
    let open = super::ProcMemory::open(pid, true).expect("the child's memory");
    let vm_readv = super::ProcMemory::vm_readv_only(pid);
    child.kill().expect("a running child");
    child.wait().expect("a stopped child");

    // Each of the 16 chunks has 1,024 pages that could be tried on their own
    let regions = [Region::new(0x1000_0000, 64 * MIB)];
    for inner in [open, vm_readv] {
        let memory = CountedMemory {
            inner,
            reads: AtomicUsize::new(0),
        };
        let lookup = lookup(targeted(1)).with_threads(threads(4));
        let found = AndroidScanner::default().scan(&memory, &regions, None, &lookup);
        assert!(found.is_empty());
        let reads = memory.reads.load(Ordering::Relaxed);
        assert!((1..=4).contains(&reads), "{reads} reads");
    }
}

// Windows and macOS process state

#[test]
fn windows_pages_trimmed_from_the_working_set_are_still_in_ram() {
    let location = |location: usize| location << 22;
    assert!(platform::page_in_ram(1));
    assert!(platform::page_in_ram(location(1)));
    // Never touched, in the page file, and a location not in use
    for attributes in [0, location(2), location(3)] {
        assert!(!platform::page_in_ram(attributes));
    }
    // A valid page's bits there hold its NUMA node and whether it is locked
    assert!(platform::page_in_ram(1 | location(2)));
}

#[test]
fn a_macos_process_that_quit_is_not_a_permission_problem() {
    let refused = || Error::from(ErrorKind::PermissionDenied);
    let denied = platform::mach_error(7, false, refused());
    assert_eq!(denied.kind(), ErrorKind::PermissionDenied);
    assert!(platform::empty_if_quit::<Vec<Region>>(Err(denied)).is_err());

    let quit = platform::mach_error(7, true, refused());
    assert_eq!(quit.kind(), ErrorKind::NotFound);
    assert!(platform::empty_if_quit::<Vec<Region>>(Err(quit)).is_ok_and(|found| found.is_empty()));
}

// /proc parsing

#[test]
fn maps_pathnames_with_spaces_stay_whole() {
    let memfd = MapsEntry::parse("1000-3000 rw-p 00000000 00:01 42        /memfd: (deleted)")
        .expect("valid line");
    assert_eq!(
        (memfd.start, memfd.end, memfd.pathname.as_str()),
        (0x1000, 0x3000, "/memfd: (deleted)")
    );
    assert!(memfd.private_writable() && !memfd.sober_heap());
    let anonymous = MapsEntry::parse("1000-2000 rw-p 00000000 00:00 0").expect("valid line");
    assert!(anonymous.pathname.is_empty() && anonymous.sober_heap());
    let shared = MapsEntry::parse("1000-2000 rw-s 00000000 00:00 0").expect("valid line");
    assert!(!shared.private_writable() && !shared.sober_heap());

    let maps = procfs::parse_maps(
        "100000-500000 rw-p 00000000 00:00 0          [anon:mimalloc]\n\
         500000-600000 rw-p 00000000 00:01 42         /memfd: (deleted)\n\
         600000-700000 rw-s 00000000 00:00 0\n\
         700000-800000 rw-p 00000000 00:00 0\n",
    );
    assert_eq!(
        procfs::sober_maps_regions(&maps),
        [
            Region::new(0x10_0000, 0x40_0000),
            Region::new(0x70_0000, 0x10_0000)
        ]
    );
}

#[test]
fn smaps_resident_size_bounds_only_the_fast_scan() {
    let smaps = procfs::parse_smaps(
        "100000-500000 rw-p 00000000 00:00 0                    [anon:mimalloc]\n\
         Size:               4096 kB\n\
         Rss:                1280 kB\n\
         500000-600000 rw-p 00000000 00:00 0          [anon:other]\n\
         Size:               1024 kB\n\
         Rss:                1024 kB\n",
    );
    assert_eq!(
        procfs::sober_smaps_regions(&smaps, false, 0),
        [Region::new(0x10_0000, (1280 + 256) * KIB)]
    );
    assert_eq!(
        procfs::sober_smaps_regions(&smaps, true, 1024),
        [Region::new(0x10_0000, 4 * MIB)]
    );
}

#[test]
fn sober_fallback_is_budgeted_and_includes_small_sparse_mappings() {
    let gib = 1024 * MIB;
    let smaps = procfs::parse_smaps(&format!(
        "100000-{:x} rw-p 00000000 00:00 0\nRss:                   4 kB\n\
         900000000-{:x} rw-p 00000000 00:00 0\nRss:                4096 kB\n\
         c00000000-{:x} rw-p 00000000 00:00 0\nRss:                4096 kB\n\
         d00000000-{:x} rw-p 00000000 00:00 0\nRss:                   4 kB\n",
        0x10_0000 + 2 * gib,
        0x9_0000_0000 + 3 * gib,
        0xC_0000_0000 + 7 * gib,
        0xD_0000_0000 + 4 * MIB,
    ));
    let heaps = procfs::sober_heaps(&smaps);
    assert_eq!(
        heaps.whole,
        [
            Region::new(0x9_0000_0000, 3 * gib),
            Region::new(0xD_0000_0000, 4 * MIB)
        ]
    );

    // What it leaves out is still searched, where it is resident
    assert_eq!(
        heaps.sparse,
        [
            Region::new(0x10_0000, 2 * gib),
            Region::new(0xC_0000_0000, 7 * gib)
        ]
    );
}

#[test]
fn skipped_named_arenas_are_totalled_by_name() {
    let smaps = procfs::parse_smaps(
        "100000-500000 rw-p 00000000 00:00 0          [anon:mimalloc]\nRss:                4096 kB\n\
         500000-600000 rw-p 00000000 00:00 0          [anon:new heap]\nRss:                1024 kB\n\
         600000-700000 rw-p 00000000 00:00 0          [anon:new heap]\nRss:                 512 kB\n\
         700000-800000 rw-s 00000000 00:00 0          [anon:shared]\nRss:                1024 kB\n\
         800000-900000 rw-p 00000000 00:00 0\nRss:                1024 kB\n",
    );
    assert_eq!(
        procfs::skipped_anon_rss(&smaps),
        [("[anon:new heap]".to_owned(), 1536)]
    );
}

#[test]
fn module_bounds_and_regions_follow_each_client() {
    let maps = procfs::parse_maps(
        "10000-20000 r-xp 00000000 08:01 7 /opt/Roblox.app/Contents/MacOS/RobloxPlayer\n\
         20000-30000 rw-p 00000000 08:01 7 /opt/Roblox.app/Contents/MacOS/RobloxPlayer\n\
         30000-40000 rw-p 00000000 00:00 0\n\
         40000-50000 rw-p 00000000 00:00 0 [heap]\n\
         50000-60000 r-xp 00000000 08:01 9 /data/app/lib/libroblox.so\n\
         60000-70000 rw-p 00000000 08:01 9 /data/app/lib/libroblox.so\n\
         70000-80000 r-xp 00000000 08:01 11 /usr/lib/libssl.so.3\n",
    );
    assert_eq!(
        procfs::rosemary_module(&maps),
        Some(ModuleBounds {
            start: 0x1_0000,
            end: 0x2_0000 + 0x2000_0000
        })
    );
    assert_eq!(
        procfs::rosemary_regions(&maps),
        [
            Region::new(0x2_0000, 0x1_0000),
            Region::new(0x3_0000, 0x1_0000)
        ]
    );
    assert_eq!(
        procfs::android_module(&maps),
        Some(ModuleBounds {
            start: 0x5_0000,
            end: 0x7_0000
        })
    );
    assert_eq!(
        procfs::android_regions(&maps),
        [
            Region::new(0x3_0000, 0x1_0000),
            Region::new(0x6_0000, 0x1_0000)
        ]
    );
    assert_eq!(
        procfs::sober_module(&maps),
        Some(ModuleBounds {
            start: 0x5_0000,
            end: 0x8_0000
        })
    );
}

#[test]
fn start_ticks_skip_process_names_with_spaces_and_parentheses() {
    let stat =
        "1234 (Roblox (main) x) S 1 1234 1234 0 -1 4194560 100 0 0 0 5 3 0 0 20 0 30 0 987654 0";
    assert_eq!(procfs::parse_start_ticks(stat), Some(987_654));
    assert_eq!(procfs::parse_start_ticks("garbage"), None);
}

// Memory backends

#[cfg(target_os = "linux")]
#[test]
fn proc_memory_reads_this_process_through_both_backends() {
    use super::ProcMemory;

    let data: Vec<u8> = (0..=255).cycle().take(2 * 1024 * 1024 + 31).collect();
    let address = data.as_ptr() as u64;
    let pid = std::process::id();
    for memory in [
        ProcMemory::open(pid, false).expect("own memory"),
        ProcMemory::vm_readv_only(pid),
    ] {
        // A chunk with its overlap arrives whole
        assert_eq!(memory.read_vec(address, data.len()), data);
        let mut small = [0; 32];
        assert!(memory.read_exact(address + 7, &mut small));
        assert_eq!(small[..], data[7..39]);
        assert_eq!(memory.read(0, &mut small), 0);
    }
}

#[cfg(target_os = "linux")]
#[test]
fn proc_memory_tells_which_pages_are_resident() {
    use super::ProcMemory;

    // SAFETY: sysconf takes a plain value
    let page = usize::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).expect("page size");
    let size = 16 * page;
    // SAFETY: a fresh private anonymous mapping, unmapped below. Too small
    // for a transparent huge page, so untouched pages stay absent
    let base = unsafe {
        libc::mmap(
            std::ptr::null_mut(),
            size,
            libc::PROT_READ | libc::PROT_WRITE,
            libc::MAP_PRIVATE | libc::MAP_ANONYMOUS,
            -1,
            0,
        )
    };
    assert_ne!(base, libc::MAP_FAILED);
    // SAFETY: both pages lie inside the mapping
    unsafe {
        base.cast::<u8>().write(1);
        base.cast::<u8>().add(5 * page).write(1);
    }
    let start = base as u64;
    let page = page as u64;
    let memory = ProcMemory::open(std::process::id(), false).expect("own memory");
    let runs = memory.resident(Region::new(start, 16 * page));
    // SAFETY: the mapping made above, unmapped once
    unsafe { libc::munmap(base, size) };
    assert_eq!(
        runs.expect("own page map"),
        [
            Region::new(start, page),
            Region::new(start + 5 * page, page)
        ]
    );
    assert!(
        ProcMemory::vm_readv_only(std::process::id())
            .resident(Region::new(start, page))
            .is_none()
    );
}

// Process discovery

/// A directory removed when dropped
struct TempDir(std::path::PathBuf);

impl TempDir {
    fn new() -> Self {
        static NEXT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let index = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!("libfleasion-{}-{index}", std::process::id()));
        std::fs::create_dir_all(&path).expect("temporary directory");
        return Self(path);
    }

    fn path(&self) -> &std::path::Path {
        &self.0
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// One fake `/proc/<pid>` entry, built field by field
struct FakeProcess(std::path::PathBuf);

impl FakeProcess {
    fn new(root: &TempDir, pid: u32) -> Self {
        let path = root.path().join(pid.to_string());
        std::fs::create_dir_all(&path).expect("process directory");
        return Self(path).file("status", "Name:\tMain\nState:\tS (sleeping)\n");
    }

    fn file(self, name: &str, contents: impl AsRef<[u8]>) -> Self {
        std::fs::write(self.0.join(name), contents).expect("process file");
        self
    }

    fn cmdline(self, args: &[&str]) -> Self {
        let mut bytes = Vec::new();
        for arg in args {
            bytes.extend_from_slice(arg.as_bytes());
            bytes.push(0);
        }
        self.file("cmdline", bytes)
    }

    fn rss(self, pages: u64) -> Self {
        self.file("statm", format!("{} {pages} 0 0 0 0 0\n", pages + 200))
    }

    fn zombie(self) -> Self {
        self.file("status", "Name:\tMain\nState:\tZ (zombie)\n")
    }

    #[cfg(unix)]
    fn exe(self, target: &str) -> Self {
        std::os::unix::fs::symlink(target, self.0.join("exe")).expect("exe link");
        self
    }

    fn libroblox(self, mapped: bool) -> Self {
        let path = if mapped {
            "/game/libroblox.so"
        } else {
            "/usr/lib/libc.so"
        };
        self.file(
            "maps",
            format!("1000-2000 r-xp 00000000 00:01 123 {path}\n"),
        )
    }
}

#[test]
fn rosemary_discovery_skips_studio_zombies_and_unrelated_processes() {
    let root = TempDir::new();
    let player = [
        "/usr/bin/rosemary",
        "run",
        "/Applications/Roblox.app/Contents/MacOS/RobloxPlayer",
    ];
    FakeProcess::new(&root, 100)
        .cmdline(&[
            "/usr/bin/rosemary",
            "run",
            "/Applications/RobloxStudio.app/Contents/MacOS/RobloxStudio",
        ])
        .rss(5000);
    FakeProcess::new(&root, 200)
        .cmdline(&player)
        .rss(5000)
        .zombie();
    FakeProcess::new(&root, 300).cmdline(&player).rss(800);
    FakeProcess::new(&root, 301).cmdline(&player).rss(500);
    FakeProcess::new(&root, 400)
        .cmdline(&["/bin/bash"])
        .rss(9000);
    FakeProcess::new(&root, 500).cmdline(&player);
    std::fs::create_dir_all(root.path().join("self")).expect("non-numeric entry");
    assert_eq!(discovery::find_rosemary(root.path()), Some(300));
    assert_eq!(discovery::find_rosemary(&root.path().join("missing")), None);
}

#[test]
fn rosemary_discovery_reads_the_launch_target_and_not_the_whole_command_line() {
    let root = TempDir::new();
    let bundle = "/home/studio/Rosemary Studio/Roblox.app";
    // Processes that only mention the client, or run something else in it
    let others: [&[&str]; 5] = [
        &["/usr/bin/tail", "-f", "/var/log/rosemary/RobloxPlayer.log"],
        &[
            "/usr/bin/bash",
            "-c",
            "rosemary run /Applications/Roblox.app",
        ],
        &[
            "/usr/bin/rosemary",
            "run",
            "/usr/bin/open",
            "/Applications/Roblox.app",
        ],
        &["/usr/bin/rosemary", "--version"],
        &["/usr/bin/rosemary", "run", "/Applications/RobloxStudio.app"],
    ];
    for (pid, args) in (100..).zip(others) {
        FakeProcess::new(&root, pid).cmdline(args).rss(9000);
    }
    assert_eq!(discovery::find_rosemary(root.path()), None);

    let executable = format!("{bundle}/Contents/MacOS/RobloxPlayer");
    let players: [&[&str]; 6] = [
        &["rosemary", "run", "--emulated=x86-64-strict", bundle],
        &["rosemary", "run", "-n", bundle],
        &["/opt/studio/rosemary", "run", bundle],
        &["rosemary", bundle, "roblox-player:1+launchmode:play"],
        &["rosemary", "run", "--native", "--new-instance", &executable],
        &["rosemary", "/Volumes/Host/games/RobloxPlayer.app/"],
    ];
    for (pid, args) in (200..).zip(players) {
        FakeProcess::new(&root, pid)
            .cmdline(args)
            .rss(u64::from(pid));
        assert_eq!(discovery::find_rosemary(root.path()), Some(pid), "{args:?}");
    }
}

#[cfg(unix)]
#[test]
fn clients_are_still_found_after_an_update_replaces_their_executable() {
    let root = TempDir::new();
    let uid = owner_uid(&root);
    FakeProcess::new(&root, 100)
        .cmdline(&["/usr/bin/mocktail"])
        .exe("/usr/bin/mocktail (deleted)")
        .libroblox(true)
        .rss(800);
    FakeProcess::new(&root, 200)
        .cmdline(&["/usr/bin/cordial-run"])
        .exe("/usr/bin/cordial-run (deleted)")
        .libroblox(true)
        .rss(900);
    FakeProcess::new(&root, 300)
        .file("comm", "Main\n")
        .exe("/opt/sober/sober (deleted)")
        .rss(700);
    for (client, pid) in [(Client::Mocktail, 100), (Client::Cordial, 200)] {
        assert_eq!(
            discovery::find_android(root.path(), uid, &[client], || false),
            Some(AndroidProcess { pid, client })
        );
    }
    assert_eq!(discovery::find_sober(root.path()), Some(300));

    // Their own data mappings carry the same mark
    let maps = procfs::parse_maps(
        "10000-20000 rw-p 00000000 08:01 7 /opt/Roblox.app/Contents/MacOS/RobloxPlayer (deleted)\n\
         20000-30000 rw-p 00000000 08:01 9 /data/app/lib/libroblox.so (deleted)\n",
    );
    assert_eq!(
        procfs::rosemary_regions(&maps),
        [Region::new(0x1_0000, 0x1_0000)]
    );
    assert_eq!(
        procfs::android_regions(&maps),
        [Region::new(0x2_0000, 0x1_0000)]
    );
}

#[test]
fn rosemary_module_skips_other_files_of_the_player_bundle() {
    let maps = procfs::parse_maps(
        "10000-20000 r--s 00000000 08:01 5 /p/RobloxPlayer.app/Contents/Resources/fonts.ttf\n\
         7f0000000000-7f0000010000 r-xp 00000000 08:01 7 /p/RobloxPlayer.app/Contents/MacOS/RobloxPlayer\n\
         7f0010000000-7f0010010000 r-xp 00000000 08:01 8 /p/RobloxPlayer.app/Contents/MacOS/libmimalloc.3.dylib\n",
    );
    assert_eq!(
        procfs::rosemary_module(&maps),
        Some(ModuleBounds {
            start: 0x7f00_0000_0000,
            end: 0x7f00_0001_0000 + 0x2000_0000
        })
    );
}

#[cfg(unix)]
#[test]
fn sober_discovery_prefers_the_main_thread_group() {
    let root = TempDir::new();
    let sober = "0::/user.slice/app-flatpak-org.vinegarhq.Sober-123.scope\n";
    let entry = |pid, comm: &str| {
        FakeProcess::new(&root, pid)
            .file("cgroup", sober)
            .file("comm", format!("{comm}\n"))
    };
    entry(100, "Main").rss(200_000);
    entry(200, "sober").rss(400_000);
    entry(300, "Main").rss(900_000).zombie();
    FakeProcess::new(&root, 400)
        .file("cgroup", "0::/user.slice/session.scope\n")
        .file("comm", "bash\n")
        .rss(990_000);
    assert_eq!(discovery::find_sober(root.path()), Some(100));

    // A native Sober executable counts without the Flatpak cgroup
    FakeProcess::new(&root, 500)
        .file("cgroup", "0::/user.slice/session.scope\n")
        .file("comm", "Main\n")
        .exe("/opt/sober/sober")
        .rss(300_000);
    assert_eq!(discovery::find_sober(root.path()), Some(500));
}

#[test]
fn sober_discovery_ignores_a_command_line_that_only_mentions_sober() {
    let root = TempDir::new();
    FakeProcess::new(&root, 123)
        .file("comm", "Main\n")
        .file("cgroup", "0::/user.slice/session.scope\n")
        .cmdline(&["/usr/bin/python3", "/tmp/fleasion-sober-debugger.py"])
        .rss(100);
    assert_eq!(discovery::find_sober(root.path()), None);
}

#[cfg(unix)]
fn owner_uid(root: &TempDir) -> u32 {
    use std::os::unix::fs::MetadataExt;

    return std::fs::metadata(root.path()).expect("metadata").uid();
}

#[cfg(unix)]
#[test]
fn android_discovery_needs_libroblox_a_live_process_and_the_selected_client() {
    let root = TempDir::new();
    let uid = owner_uid(&root);
    FakeProcess::new(&root, 100)
        .cmdline(&["/usr/bin/mocktail"])
        .exe("/usr/bin/mocktail")
        .libroblox(true)
        .rss(800);
    FakeProcess::new(&root, 200)
        .cmdline(&["/usr/bin/cordial-run"])
        .exe("/usr/bin/cordial-run")
        .libroblox(false)
        .rss(900);
    FakeProcess::new(&root, 300)
        .cmdline(&["/usr/bin/mocktail"])
        .exe("/usr/bin/mocktail")
        .libroblox(true)
        .rss(900)
        .zombie();
    // A helper whose first argument is not the engine
    FakeProcess::new(&root, 400)
        .cmdline(&["/usr/bin/sh", "mocktail"])
        .exe("/usr/bin/mocktail")
        .libroblox(true)
        .rss(999);
    let all = Client::ALL;
    assert_eq!(
        discovery::find_android(root.path(), uid, &all, || false),
        Some(AndroidProcess {
            pid: 100,
            client: Client::Mocktail
        })
    );
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Mocktail], || false),
        Some(AndroidProcess {
            pid: 100,
            client: Client::Mocktail
        })
    );
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Cordial], || false),
        None
    );
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Nightcap], || false),
        None
    );
    // A native Nightcap install claims the shared binary
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Nightcap], || true),
        Some(AndroidProcess {
            pid: 100,
            client: Client::Nightcap
        })
    );
    // Another user's processes are never read
    assert_eq!(
        discovery::find_android(root.path(), uid + 1, &all, || false),
        None
    );
}

#[cfg(unix)]
#[test]
fn android_identity_never_confuses_flatpak_nightcap_with_mocktail() {
    let root = TempDir::new();
    let uid = owner_uid(&root);
    let engine = |pid, rss, cgroup: &str| {
        FakeProcess::new(&root, pid)
            .cmdline(&["/app/bin/mocktail"])
            .exe("/app/bin/mocktail")
            .file("cgroup", cgroup)
            .libroblox(true)
            .rss(rss);
    };
    engine(
        101,
        500,
        "0::/app-flatpak-io.github.CoderDayton.nightcap-123.scope",
    );
    engine(102, 400, "0::/app-flatpak-space.bigrat.mocktail-456.scope");
    engine(103, 900, "0::/app-flatpak-com.example.unknown-789.scope");
    let mut asked = 0;
    let mut native = || {
        asked += 1;
        return true;
    };
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Nightcap], &mut native),
        Some(AndroidProcess {
            pid: 101,
            client: Client::Nightcap
        })
    );
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Mocktail], &mut native),
        Some(AndroidProcess {
            pid: 102,
            client: Client::Mocktail
        })
    );
    // Flatpak identities never consult the native desktop files
    assert_eq!(asked, 0);

    FakeProcess::new(&root, 104)
        .cmdline(&["/usr/bin/cordial-run", "--profile"])
        .exe("/usr/bin/cordial-run")
        .libroblox(true)
        .rss(100);
    assert_eq!(
        discovery::find_android(root.path(), uid, &[Client::Cordial], || false),
        Some(AndroidProcess {
            pid: 104,
            client: Client::Cordial
        })
    );
}

#[test]
fn native_nightcap_desktop_needs_a_native_exec_line_without_mocktail_beside_it() {
    let home = TempDir::new();
    let data = TempDir::new();
    let local = home.path().join(".local/share/applications");
    let shared = data.path().join("applications");
    std::fs::create_dir_all(&local).expect("local applications");
    std::fs::create_dir_all(&shared).expect("shared applications");
    let data_dirs = [data.path()];
    let nightcap = "io.github.CoderDayton.nightcap.desktop";
    assert!(!discovery::native_nightcap_desktop(home.path(), &data_dirs));

    std::fs::write(
        local.join(nightcap),
        "[Desktop Entry]\nExec=flatpak run io.github.CoderDayton.nightcap mocktail\n",
    )
    .expect("desktop file");
    assert!(!discovery::native_nightcap_desktop(home.path(), &data_dirs));

    std::fs::write(
        shared.join(nightcap),
        "[Desktop Entry]\nExec=/usr/bin/mocktail %u\n",
    )
    .expect("desktop file");
    assert!(discovery::native_nightcap_desktop(home.path(), &data_dirs));
    assert!(!discovery::native_nightcap_desktop(
        home.path(),
        &[] as &[&Path]
    ));

    std::fs::write(
        shared.join("space.bigrat.mocktail.desktop"),
        "[Desktop Entry]\n",
    )
    .expect("desktop file");
    assert!(!discovery::native_nightcap_desktop(home.path(), &data_dirs));
}

#[test]
fn data_dirs_fall_back_to_the_xdg_defaults() {
    let defaults = [
        PathBuf::from("/usr/local/share"),
        PathBuf::from("/usr/share"),
    ];
    assert_eq!(discovery::data_dirs(None), defaults);
    assert_eq!(discovery::data_dirs(Some(":")), defaults);
    assert_eq!(
        discovery::data_dirs(Some("/opt/share::/usr/share")),
        [PathBuf::from("/opt/share"), PathBuf::from("/usr/share")]
    );
}

// Key logs

#[test]
fn keylog_lines_need_a_label_a_client_random_and_a_plausible_secret() {
    let random = "AB".repeat(32);
    let text = format!(
        "# comment\nCLIENT_TRAFFIC_SECRET_0 {random} {}\nSERVER_TRAFFIC_SECRET_0 {random} {}\n\
         CLIENT_RANDOM {random} {}\nSHORT {random} {}\nBAD {random} zz{}\n#X {random} {}\n\
         TOO MANY {random} {}\nCLIENT_RANDOM {} {}\n",
        "11".repeat(32),
        "22".repeat(48),
        "33".repeat(48),
        "44".repeat(16),
        "55".repeat(31),
        "66".repeat(32),
        "77".repeat(32),
        "+a".repeat(32),
        "88".repeat(48),
    );
    let log = KeyLog::parse(&text);
    assert_eq!(log.len(), 1);
    let secrets = log.get(&[0xAB; 32]).expect("client random in either case");
    let labels: Vec<&str> = secrets.keys().map(String::as_str).collect();
    assert_eq!(
        labels,
        [
            "CLIENT_RANDOM",
            "CLIENT_TRAFFIC_SECRET_0",
            "SERVER_TRAFFIC_SECRET_0"
        ]
    );
    assert_eq!(secrets["CLIENT_TRAFFIC_SECRET_0"], vec![0x11; 32]);
}

#[test]
fn keylog_files_skip_symlinks_large_files_and_stop_at_non_ascii() {
    let dir = TempDir::new();
    let path = dir.path().join("keys.log");
    let line = |seed: &str| {
        format!(
            "CLIENT_TRAFFIC_SECRET_0 {} {}\n",
            seed.repeat(32),
            "11".repeat(32)
        )
    };
    std::fs::write(&path, format!("{}caf\u{e9}\n{}", line("aa"), line("bb"))).expect("key log");
    let log = KeyLog::read(&path);
    assert!(log.get(&[0xAA; 32]).is_some());
    assert!(log.get(&[0xBB; 32]).is_none());
    assert!(KeyLog::read(&dir.path().join("missing")).is_empty());

    #[cfg(unix)]
    {
        let link = dir.path().join("link.log");
        std::os::unix::fs::symlink(&path, &link).expect("link");
        assert!(KeyLog::read(&link).is_empty());
    }

    let large = dir.path().join("large.log");
    let file = std::fs::File::create(&large).expect("large file");
    file.set_len(MIB + 1).expect("length");
    assert!(KeyLog::read(&large).is_empty());
}

#[test]
fn large_keylogs_give_their_newest_secrets() {
    let limit = MIB as usize;
    let dir = TempDir::new();
    let path = dir.path().join("keys.log");
    let line = |seed: u8| {
        format!(
            "CLIENT_TRAFFIC_SECRET_0 {} {}\n",
            format!("{seed:02x}").repeat(32),
            "11".repeat(32)
        )
    };

    // Old secrets, then as many newer bytes as are read, exactly
    let newest = line(3);
    let first_kept = line(2);
    let filler = "#".repeat(limit - first_kept.len() - newest.len() - 1);
    let tail = format!("{first_kept}{filler}\n{newest}");
    assert_eq!(tail.len(), limit);
    std::fs::write(&path, format!("{}{tail}", line(1))).expect("key log");
    let log = KeyLog::read(&path);
    assert!(log.get(&[1; 32]).is_none());
    assert!(log.get(&[2; 32]).is_some());
    assert!(log.get(&[3; 32]).is_some());

    // A line cut by where reading starts is left out, not misread
    std::fs::write(&path, format!("{}{first_kept}{filler}#\n{newest}", line(1))).expect("key log");
    let log = KeyLog::read(&path);
    assert!(log.get(&[2; 32]).is_none());
    assert!(log.get(&[3; 32]).is_some());
}

// Every scanner

#[test]
fn every_scanner_finds_the_same_connections_with_any_thread_count() {
    let regions = [
        Region::new(0x100_0000, 8 * MIB),
        Region::new(0x200_0000, 12 * MIB),
    ];
    let memory = FakeMemory::with_regions(&regions);

    // One client random straddles a chunk boundary, so only the overlap
    // read past that chunk finds it whole
    let client_random = LP64_LAYOUT.client_random as u64;
    install_lp64(&memory, regions[0].start + 4 * MIB - client_random - 16, 1);
    install_lp64(&memory, regions[1].start + 9 * MIB, 2);
    let process = FakeSober {
        regions: regions.to_vec(),
        ..FakeSober::default()
    };

    for count in [1, 2, 4] {
        let scan = |target: Target| -> [SecretMap; 3] {
            let lookup = lookup(target).with_threads(threads(count));
            return [
                RosemaryScanner::default().scan(&memory, 1, &regions, None, &lookup),
                AndroidScanner::default().scan(&memory, &regions, None, &lookup),
                SoberScanner::default()
                    .scan(&memory, &process, 1, &lookup)
                    .secrets,
            ];
        };
        for found in scan(Target::client_randoms([random(1), random(2)])) {
            assert!(has(&found, 1) && has(&found, 2), "{count} threads");
        }

        // A random nowhere in memory keeps what the walk passed
        for found in scan(Target::client_randoms([random(2), random(200)])) {
            assert_eq!(found.len(), 1, "{count} threads");
            assert!(has(&found, 2), "{count} threads");
        }
        for found in scan(Target::AnyTls13) {
            assert_eq!(found.len(), 2, "{count} threads");
        }
    }

    // Resident-only scans skip what is not in RAM, and never read it
    memory.page_out(regions[1]);
    memory.take_reads();
    let lookup = lookup(Target::client_randoms([random(1), random(2)]))
        .with_threads(threads(4))
        .with_resident_only(true);
    for found in [
        RosemaryScanner::default().scan(&memory, 2, &regions, None, &lookup),
        AndroidScanner::default().scan(&memory, &regions, None, &lookup),
        SoberScanner::default()
            .scan(&memory, &process, 2, &lookup)
            .secrets,
    ] {
        assert!(has(&found, 1) && !has(&found, 2));
    }
    assert!(!memory.read_inside(regions[1]));
}

#[test]
fn android_regions_include_mimalloc_arenas() {
    let maps = procfs::parse_maps(
        "7f0000000000-7f0040000000 rw-p 00000000 00:00 0    [anon:mimalloc]\n\
         7f0050000000-7f0050001000 rw-p 00000000 00:00 0    [stack]\n",
    );
    assert_eq!(
        procfs::android_regions(&maps),
        vec![Region::new(0x7f00_0000_0000, 0x4000_0000)]
    );
}
