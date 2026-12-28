//! Scans of live processes, each with one scanner shared by every call so
//! its hints carry over between lookups

use std::collections::HashMap;
use std::io;

use super::discovery::{AndroidProcess, Client};
use super::{
    AndroidScanner, Lookup, RosemaryScanner, SecretMap, SoberScan, SoberScanner, WindowsScanner,
};

static WINDOWS: WindowsScanner = WindowsScanner::new(4 * 1024 * 1024, 256 * 1024);
static ROSEMARY: RosemaryScanner = RosemaryScanner::new(4 * 1024 * 1024, 256 * 1024);
static ANDROID: AndroidScanner = AndroidScanner::new(4 * 1024 * 1024);
static SOBER: SoberScanner = SoberScanner::new(1024 * 1024, 512 * 1024, 4096);

/// Whether a page is in RAM, from its `QueryWorkingSetEx` attributes
///
/// Windows takes pages out of a minimised player's working set but leaves
/// them in RAM, on its standby and modified lists. An entry whose valid bit
/// is clear has the page's location in bits 22 and 23, as `phnt` documents
/// `MEMORY_WORKING_SET_EX_BLOCK`. Versions of Windows that do not report a
/// location leave them zero.
#[cfg(any(windows, test))]
pub(super) const fn page_in_ram(attributes: usize) -> bool {
    const VALID: usize = 1;
    const LOCATION_SHIFT: usize = 22;
    const LOCATION_MASK: usize = 0b11;
    const LOCATION_RESIDENT: usize = 1;

    return attributes & VALID != 0
        || attributes >> LOCATION_SHIFT & LOCATION_MASK == LOCATION_RESIDENT;
}

/// Why Mach refused to inspect a process. Mach gives the same status for one
/// that has quit as for one it does not let us inspect, so `quit` tells them
/// apart, and a process that quit is [`io::ErrorKind::NotFound`]
#[cfg(any(target_os = "macos", test))]
pub(super) fn mach_error(pid: i32, quit: bool, refused: io::Error) -> io::Error {
    if quit {
        return io::Error::new(
            io::ErrorKind::NotFound,
            format!("Rosemary process {pid} has quit"),
        );
    }
    return refused;
}

/// The result for a process, or an empty one when it has quit
#[cfg(any(target_os = "macos", test))]
pub(super) fn empty_if_quit<T: Default>(result: io::Result<T>) -> io::Result<T> {
    return match result {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(T::default()),
        result => result,
    };
}

/// Scan the Windows player with this PID. Empty off Windows, or when the
/// process cannot be opened
pub fn scan_windows(pid: u32, lookup: &Lookup) -> SecretMap {
    #[cfg(windows)]
    {
        let Some(process) = win32::Process::open(pid) else {
            return SecretMap::default();
        };
        let Some(module) = process.main_module() else {
            return SecretMap::default();
        };
        return WINDOWS.scan(&process, pid, &process.private_regions(), module, lookup);
    }
    #[cfg(not(windows))]
    {
        let _ = (&WINDOWS, pid, lookup);
        return SecretMap::default();
    }
}

/// The PID of the running Windows player, or of the one using the most
/// memory when several run. Never on other platforms
pub fn find_windows_player_pid() -> Option<u32> {
    #[cfg(windows)]
    return win32::find_player_pid();
    #[cfg(not(windows))]
    return None;
}

/// The PID of the Windows player behind each TCP connection to this
/// computer, by the connection's local port. Never on other platforms
pub fn find_windows_player_ports() -> HashMap<u16, u32> {
    #[cfg(windows)]
    return win32::find_player_ports();
    #[cfg(not(windows))]
    return HashMap::new();
}

/// The macOS player under Rosemary with the most resident memory, never
/// Roblox Studio. Never off Linux
pub fn find_rosemary_pid() -> Option<u32> {
    #[cfg(target_os = "linux")]
    return super::discovery::find_rosemary(std::path::Path::new("/proc"));
    #[cfg(not(target_os = "linux"))]
    return None;
}

/// Sober's game process. Never off Linux
pub fn find_sober_pid() -> Option<u32> {
    #[cfg(target_os = "linux")]
    return super::discovery::find_sober(std::path::Path::new("/proc"));
    #[cfg(not(target_os = "linux"))]
    return None;
}

/// This user's community Android player, of `client` or of any community
/// client, with the client it runs. Never off Linux
pub fn find_android_community_process(client: Option<Client>) -> Option<AndroidProcess> {
    let targets = client.map_or_else(|| Client::ALL.to_vec(), |client| vec![client]);
    #[cfg(target_os = "linux")]
    {
        // SAFETY: getuid cannot fail
        let uid = unsafe { libc::getuid() };
        return super::discovery::find_android(
            std::path::Path::new("/proc"),
            uid,
            &targets,
            || {
                let home = std::env::home_dir().unwrap_or_default();
                let data_dirs = std::env::var("XDG_DATA_DIRS").ok();
                let data_dirs = super::discovery::data_dirs(data_dirs.as_deref());
                return super::discovery::native_nightcap_desktop(&home, &data_dirs);
            },
        );
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = targets;
        return None;
    }
}

/// Scan the macOS player under Rosemary with this PID. Fails only when its
/// memory may not be read, as under Yama's ptrace restrictions; other
/// failures give an empty map
pub fn scan_rosemary(pid: u32, lookup: &Lookup) -> io::Result<SecretMap> {
    #[cfg(target_os = "linux")]
    {
        use super::{ProcMemory, procfs};

        let maps = procfs::ProcDir::for_pid(pid).maps();
        let memory = match ProcMemory::open(pid, false) {
            Ok(memory) => memory,
            Err(error) if error.kind() == io::ErrorKind::PermissionDenied => return Err(error),
            Err(_) => return Ok(SecretMap::default()),
        };
        let regions = procfs::rosemary_regions(&maps);
        let module = procfs::rosemary_module(&maps);
        return Ok(ROSEMARY.scan(&memory, pid, &regions, module, lookup));
    }
    #[cfg(target_os = "macos")]
    {
        use super::darwin::DarwinProcess;

        let scan = || {
            let process = DarwinProcess::open(pid)?;
            let regions = process.private_regions()?;
            return Ok(ROSEMARY.scan(&process, pid, &regions, None, lookup));
        };
        return empty_if_quit(scan());
    }
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    {
        let _ = (&ROSEMARY, pid, lookup);
        return Ok(SecretMap::default());
    }
}

/// Verify that a managed macOS Rosemary process permits reading its guest
/// heap. False once it has quit
pub fn rosemary_memory_ready(pid: u32) -> io::Result<bool> {
    #[cfg(target_os = "macos")]
    {
        let regions =
            super::darwin::DarwinProcess::open(pid).and_then(|process| process.private_regions());
        return Ok(!empty_if_quit(regions)?.is_empty());
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = pid;
        return Ok(false);
    }
}

/// Scan a community Android player with this PID. Empty off Linux, or
/// when its memory cannot be read
pub fn scan_android(pid: u32, lookup: &Lookup) -> SecretMap {
    #[cfg(target_os = "linux")]
    {
        use super::{ProcMemory, procfs};

        let maps = procfs::ProcDir::for_pid(pid).maps();
        let Ok(memory) = ProcMemory::open(pid, false) else {
            return SecretMap::default();
        };
        let regions = procfs::android_regions(&maps);
        return ANDROID.scan(&memory, &regions, procfs::android_module(&maps), lookup);
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (&ANDROID, pid, lookup);
        return SecretMap::default();
    }
}

/// Scan the Sober player with this PID, falling back to
/// `process_vm_readv` where `/proc/<pid>/mem` cannot be read. Empty off
/// Linux
pub fn scan_sober(pid: u32, lookup: &Lookup) -> SoberScan {
    #[cfg(target_os = "linux")]
    {
        use super::{ProcMemory, procfs};

        let Ok(memory) = ProcMemory::open(pid, true) else {
            return SoberScan::default();
        };
        return SOBER.scan(&memory, &procfs::ProcDir::for_pid(pid), pid, lookup);
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (&SOBER, pid, lookup);
        return SoberScan::default();
    }
}

#[cfg(windows)]
mod win32 {
    use std::collections::HashMap;
    use std::ffi::c_void;
    use std::mem::{size_of, zeroed};
    use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
    use std::ptr::null_mut;

    use windows_sys::Win32::Foundation::{
        CloseHandle, ERROR_INSUFFICIENT_BUFFER, HANDLE, HMODULE, INVALID_HANDLE_VALUE, NO_ERROR,
        STILL_ACTIVE,
    };
    use windows_sys::Win32::NetworkManagement::IpHelper::{
        GetExtendedTcpTable, MIB_TCP6ROW_OWNER_PID, MIB_TCPROW_OWNER_PID,
        TCP_TABLE_OWNER_PID_CONNECTIONS,
    };
    use windows_sys::Win32::Networking::WinSock::{AF_INET, AF_INET6};
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
        TH32CS_SNAPPROCESS,
    };
    use windows_sys::Win32::System::Memory::{
        MEM_COMMIT, MEM_PRIVATE, MEMORY_BASIC_INFORMATION, PAGE_GUARD, PAGE_NOACCESS,
        VirtualQueryEx,
    };
    use windows_sys::Win32::System::ProcessStatus::{
        EnumProcessModulesEx, GetModuleInformation, GetProcessMemoryInfo, LIST_MODULES_ALL,
        MODULEINFO, PROCESS_MEMORY_COUNTERS, PSAPI_WORKING_SET_EX_BLOCK,
        PSAPI_WORKING_SET_EX_INFORMATION, QueryWorkingSetEx,
    };
    use windows_sys::Win32::System::Threading::{
        GetExitCodeProcess, OpenProcess, PROCESS_QUERY_INFORMATION, PROCESS_VM_READ,
    };

    use crate::keyscan::{Memory, ModuleBounds, Region};

    windows_link::link!("ntdll.dll" "system" fn NtReadVirtualMemory(
        process : HANDLE,
        address : *const c_void,
        buffer : *mut c_void,
        size : usize,
        read : *mut usize
    ) -> i32);

    /// Readable page protections: read-only, read-write, and the execute
    /// variants of both, plus write-copy
    const READABLE: [u32; 5] = [0x02, 0x04, 0x20, 0x40, 0x80];

    const PLAYER_EXECUTABLE: &str = "robloxplayerbeta.exe";

    /// Times to size and read a TCP table that keeps growing
    const TCP_TABLE_ATTEMPTS: usize = 4;

    /// The status of a read that stopped at an unreadable page after
    /// copying some bytes
    const STATUS_PARTIAL_COPY: i32 = 0x8000_000D_u32 as i32;

    /// The page size `QueryWorkingSetEx` reports in
    const PAGE_SIZE: u64 = 4096;

    /// A process opened to query and read memory, closed on drop
    pub struct Process {
        handle: HANDLE,
    }

    // SAFETY: a process handle is a kernel object any thread may use, and
    // Process only reads through it, so threads can share one
    unsafe impl Send for Process {}
    // SAFETY: as above
    unsafe impl Sync for Process {}

    impl Process {
        pub fn open(pid: u32) -> Option<Self> {
            // SAFETY: OpenProcess takes plain values and returns a handle or null
            let handle =
                unsafe { OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, 0, pid) };
            return (!handle.is_null()).then_some(Self { handle });
        }

        /// The bounds of the process's executable image
        pub fn main_module(&self) -> Option<ModuleBounds> {
            let mut modules: [HMODULE; 1024] = [null_mut(); 1024];
            let mut needed = 0;
            let mut info = MODULEINFO {
                lpBaseOfDll: null_mut(),
                SizeOfImage: 0,
                EntryPoint: null_mut(),
            };
            // SAFETY: both buffers are valid for the sizes passed
            let listed = unsafe {
                EnumProcessModulesEx(
                    self.handle,
                    modules.as_mut_ptr(),
                    size_of::<[HMODULE; 1024]>() as u32,
                    &raw mut needed,
                    LIST_MODULES_ALL,
                ) != 0
                    && GetModuleInformation(
                        self.handle,
                        modules[0],
                        &raw mut info,
                        size_of::<MODULEINFO>() as u32,
                    ) != 0
            };
            let start = info.lpBaseOfDll as u64;
            if !listed || start == 0 {
                return None;
            }
            return Some(ModuleBounds {
                start,
                end: start + u64::from(info.SizeOfImage),
            });
        }

        /// Committed, private, readable regions without guard pages
        pub fn private_regions(&self) -> Vec<Region> {
            let mut regions = Vec::new();
            let mut address: usize = 0;
            loop {
                // SAFETY: an all-zero MEMORY_BASIC_INFORMATION is valid
                let mut info: MEMORY_BASIC_INFORMATION = unsafe { zeroed() };
                // SAFETY: `info` is valid for its size
                let written = unsafe {
                    VirtualQueryEx(
                        self.handle,
                        address as *const c_void,
                        &raw mut info,
                        size_of::<MEMORY_BASIC_INFORMATION>(),
                    )
                };
                if written == 0 {
                    break;
                }
                let start = info.BaseAddress as usize;
                let next = start.saturating_add(info.RegionSize);
                if next <= address {
                    break;
                }
                address = next;
                if info.State == MEM_COMMIT
                    && info.Type == MEM_PRIVATE
                    && info.Protect & (PAGE_GUARD | PAGE_NOACCESS) == 0
                    && READABLE.contains(&(info.Protect & 0xFF))
                {
                    regions.push(Region::new(start as u64, info.RegionSize as u64));
                }
            }
            return regions;
        }

        fn working_set(&self) -> usize {
            // SAFETY: an all-zero PROCESS_MEMORY_COUNTERS is valid
            let mut counters: PROCESS_MEMORY_COUNTERS = unsafe { zeroed() };
            counters.cb = size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
            // SAFETY: `counters` is valid for the size passed
            let ok = unsafe { GetProcessMemoryInfo(self.handle, &raw mut counters, counters.cb) };
            return if ok != 0 { counters.WorkingSetSize } else { 0 };
        }
    }

    impl Drop for Process {
        fn drop(&mut self) {
            // SAFETY: the handle came from OpenProcess and is closed once
            unsafe { CloseHandle(self.handle) };
        }
    }

    impl Memory for Process {
        fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
            let mut read = 0;
            // SAFETY: `buffer` is valid for its length, and the kernel checks
            // the remote range
            let status = unsafe {
                NtReadVirtualMemory(
                    self.handle,
                    address as usize as *const c_void,
                    buffer.as_mut_ptr().cast(),
                    buffer.len(),
                    &raw mut read,
                )
            };
            return if status == 0 || status == STATUS_PARTIAL_COPY {
                read.min(buffer.len())
            } else {
                0
            };
        }

        fn resident(&self, window: Region) -> Option<Vec<Region>> {
            let first = window.start / PAGE_SIZE;
            let pages = usize::try_from(window.end().div_ceil(PAGE_SIZE) - first).ok()?;
            let mut entries: Vec<PSAPI_WORKING_SET_EX_INFORMATION> = (0..pages as u64)
                .map(|page| PSAPI_WORKING_SET_EX_INFORMATION {
                    VirtualAddress: ((first + page) * PAGE_SIZE) as usize as *mut c_void,
                    VirtualAttributes: PSAPI_WORKING_SET_EX_BLOCK::default(),
                })
                .collect();
            let size = u32::try_from(size_of::<PSAPI_WORKING_SET_EX_INFORMATION>() * pages).ok()?;
            // SAFETY: `entries` is valid for `size` bytes, and each entry
            // names the page to report on
            let ok = unsafe { QueryWorkingSetEx(self.handle, entries.as_mut_ptr().cast(), size) };
            if ok == 0 {
                return None;
            }
            let in_ram = entries.iter().map(|entry| {
                // SAFETY: every variant of the union is a plain usize
                let flags = unsafe { entry.VirtualAttributes.Flags };
                return super::page_in_ram(flags);
            });
            return Some(window.page_runs(PAGE_SIZE, in_ram));
        }

        fn has_quit(&self) -> bool {
            let mut code = 0;
            // SAFETY: `code` is valid for the exit code
            let known = unsafe { GetExitCodeProcess(self.handle, &raw mut code) } != 0;
            return known && code != STILL_ACTIVE as u32;
        }
    }

    /// Every running player's PID
    fn player_pids() -> Vec<u32> {
        let mut pids = Vec::new();
        // SAFETY: CreateToolhelp32Snapshot takes plain values
        let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
        if snapshot.is_null() || snapshot == INVALID_HANDLE_VALUE {
            return pids;
        }
        // SAFETY: an all-zero PROCESSENTRY32W is valid once dwSize is set
        let mut entry: PROCESSENTRY32W = unsafe { zeroed() };
        entry.dwSize = size_of::<PROCESSENTRY32W>() as u32;
        // SAFETY: `entry` is valid and sized, and the snapshot is open
        let mut more = unsafe { Process32FirstW(snapshot, &raw mut entry) } != 0;
        while more {
            let length = entry
                .szExeFile
                .iter()
                .position(|&unit| unit == 0)
                .unwrap_or(260);
            let name = String::from_utf16_lossy(&entry.szExeFile[..length]);
            if name.eq_ignore_ascii_case(PLAYER_EXECUTABLE) {
                pids.push(entry.th32ProcessID);
            }
            // SAFETY: as for Process32FirstW
            more = unsafe { Process32NextW(snapshot, &raw mut entry) } != 0;
        }
        // SAFETY: the snapshot handle is closed once
        unsafe { CloseHandle(snapshot) };
        return pids;
    }

    /// One row of a TCP table: its local port, remote address and owner
    trait TcpRow {
        const FAMILY: u16;
        fn endpoint(&self) -> (u16, IpAddr, u32);
    }

    impl TcpRow for MIB_TCPROW_OWNER_PID {
        const FAMILY: u16 = AF_INET;
        fn endpoint(&self) -> (u16, IpAddr, u32) {
            let remote = Ipv4Addr::from(self.dwRemoteAddr.to_ne_bytes());
            return (host_port(self.dwLocalPort), remote.into(), self.dwOwningPid);
        }
    }

    impl TcpRow for MIB_TCP6ROW_OWNER_PID {
        const FAMILY: u16 = AF_INET6;
        fn endpoint(&self) -> (u16, IpAddr, u32) {
            let remote = Ipv6Addr::from(self.ucRemoteAddr);
            return (host_port(self.dwLocalPort), remote.into(), self.dwOwningPid);
        }
    }

    /// A table's port, which is in network order in the low 16 bits
    const fn host_port(port: u32) -> u16 {
        return u16::from_be(port as u16);
    }

    /// Every TCP connection of one address family. Empty when it cannot be read
    fn tcp_rows<Row: TcpRow>() -> Vec<(u16, IpAddr, u32)> {
        // The table can grow between the call that sizes it and the one that
        // fills it, so a table that no longer fits is sized again
        let mut size = 0;
        for _ in 0..TCP_TABLE_ATTEMPTS {
            // u32 elements align the buffer for the table's fields
            let mut table = vec![0u32; (size as usize).div_ceil(size_of::<u32>())];
            // SAFETY: `table` is valid for `size` bytes
            let status = unsafe {
                GetExtendedTcpTable(
                    table.as_mut_ptr().cast(),
                    &raw mut size,
                    0,
                    u32::from(Row::FAMILY),
                    TCP_TABLE_OWNER_PID_CONNECTIONS,
                    0,
                )
            };
            if status == ERROR_INSUFFICIENT_BUFFER {
                continue;
            }
            let Some((&count, rows)) = table.split_first().filter(|_| status == NO_ERROR) else {
                break;
            };
            let count = (count as usize).min(size_of_val(rows) / size_of::<Row>());
            // SAFETY: the table holds `count` rows after its count, and both
            // row types are plain integers aligned to 4 bytes
            let rows = unsafe { std::slice::from_raw_parts(rows.as_ptr().cast::<Row>(), count) };
            return rows.iter().map(Row::endpoint).collect();
        }
        return Vec::new();
    }

    /// The player behind each connection to this computer, by local port
    pub fn find_player_ports() -> HashMap<u16, u32> {
        let players = player_pids();
        if players.is_empty() {
            return HashMap::new();
        }
        return tcp_rows::<MIB_TCPROW_OWNER_PID>()
            .into_iter()
            .chain(tcp_rows::<MIB_TCP6ROW_OWNER_PID>())
            .filter(|(_, remote, pid)| {
                return remote.to_canonical().is_loopback() && players.contains(pid);
            })
            .map(|(port, _, pid)| (port, pid))
            .collect();
    }

    pub fn find_player_pid() -> Option<u32> {
        let pids = player_pids();
        if pids.len() <= 1 {
            return pids.first().copied();
        }
        // The game client is the instance with the largest working set
        let mut best = (pids[0], 0);
        for pid in pids {
            let working_set = Process::open(pid).map_or(0, |process| process.working_set());
            if working_set > best.1 {
                best = (pid, working_set);
            }
        }
        return Some(best.0);
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::net::{TcpListener, TcpStream};

        #[test]
        fn tcp_rows_name_the_process_behind_a_local_port() -> std::io::Result<()> {
            for address in ["127.0.0.1:0", "[::1]:0"] {
                let listener = TcpListener::bind(address)?;
                let client = TcpStream::connect(listener.local_addr()?)?;
                let local = client.local_addr()?;
                let rows = if local.is_ipv4() {
                    tcp_rows::<MIB_TCPROW_OWNER_PID>()
                } else {
                    tcp_rows::<MIB_TCP6ROW_OWNER_PID>()
                };
                assert!(rows.contains(&(local.port(), local.ip(), std::process::id())));
            }
            return Ok(());
        }
    }
}
