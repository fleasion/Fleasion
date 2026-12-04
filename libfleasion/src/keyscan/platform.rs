//! Scans of live processes, each with one scanner shared by every call so
//! its hints carry over between lookups

use std::io;

use super::{
    AndroidScanner, RosemaryScanner, SecretMap, SoberScan, SoberScanner, StopToken, Target,
    WindowsScanner,
};

static WINDOWS: WindowsScanner = WindowsScanner::new(4 * 1024 * 1024, 256 * 1024);
static ROSEMARY: RosemaryScanner = RosemaryScanner::new(4 * 1024 * 1024, 256 * 1024);
static ANDROID: AndroidScanner = AndroidScanner::new(4 * 1024 * 1024);
static SOBER: SoberScanner = SoberScanner::new(1024 * 1024, 512 * 1024, 4096);

/// Scan the Windows player with this PID. Empty off Windows, or when the
/// process cannot be opened
pub fn scan_windows(pid: u32, target: &Target, stop: &StopToken) -> SecretMap {
    #[cfg(windows)]
    {
        let Some(process) = win32::Process::open(pid) else {
            return SecretMap::default();
        };
        let Some(module) = process.main_module() else {
            return SecretMap::default();
        };
        return WINDOWS.scan(
            &process,
            pid,
            &process.private_regions(),
            module,
            target,
            stop,
        );
    }
    #[cfg(not(windows))]
    {
        let _ = (&WINDOWS, pid, target, stop);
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
/// client, with the client it runs. Never off Linux, or for an unknown
/// client
pub fn find_android_community_pid(client: Option<&str>) -> Option<(u32, &'static str)> {
    use super::discovery::COMMUNITY_CLIENTS;

    let targets: Vec<&str> = match client.map(|client| client.trim().to_lowercase()) {
        Some(client) if !client.is_empty() => {
            let known = COMMUNITY_CLIENTS.iter().find(|known| **known == client)?;
            vec![*known]
        }
        _ => COMMUNITY_CLIENTS.to_vec(),
    };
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
                let data_dirs = std::env::var("XDG_DATA_DIRS");
                let data_dirs = data_dirs
                    .as_deref()
                    .unwrap_or(super::discovery::DEFAULT_DATA_DIRS);
                return super::discovery::native_nightcap_desktop(&home, data_dirs);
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
pub fn scan_rosemary(pid: u32, target: &Target, stop: &StopToken) -> io::Result<SecretMap> {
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
        return Ok(ROSEMARY.scan(&memory, pid, &regions, module, target, stop));
    }
    #[cfg(target_os = "macos")]
    {
        use super::darwin::DarwinProcess;

        let process = DarwinProcess::open(pid)?;
        let regions = process.private_regions()?;
        return Ok(ROSEMARY.scan(&process, pid, &regions, None, target, stop));
    }
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    {
        let _ = (&ROSEMARY, pid, target, stop);
        return Ok(SecretMap::default());
    }
}

/// Verify that a managed macOS Rosemary process permits reading its guest heap
pub fn rosemary_memory_ready(pid: u32) -> io::Result<bool> {
    #[cfg(target_os = "macos")]
    {
        let process = super::darwin::DarwinProcess::open(pid)?;
        return Ok(!process.private_regions()?.is_empty());
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = pid;
        return Ok(false);
    }
}

/// Scan a community Android player with this PID. Empty off Linux, or
/// when its memory cannot be read
pub fn scan_android(pid: u32, target: &Target, stop: &StopToken) -> SecretMap {
    #[cfg(target_os = "linux")]
    {
        use super::{ProcMemory, procfs};

        let maps = procfs::ProcDir::for_pid(pid).maps();
        let Ok(memory) = ProcMemory::open(pid, false) else {
            return SecretMap::default();
        };
        let regions = procfs::android_regions(&maps);
        return ANDROID.scan(
            &memory,
            &regions,
            procfs::android_module(&maps),
            target,
            stop,
        );
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (&ANDROID, pid, target, stop);
        return SecretMap::default();
    }
}

/// Scan the Sober player with this PID, falling back to
/// `process_vm_readv` where `/proc/<pid>/mem` cannot be read. Empty off
/// Linux
pub fn scan_sober(pid: u32, target: &Target, stop: &StopToken) -> SoberScan {
    #[cfg(target_os = "linux")]
    {
        use super::{ProcMemory, procfs};

        let Ok(memory) = ProcMemory::open(pid, true) else {
            return SoberScan::default();
        };
        return SOBER.scan(&memory, &procfs::ProcDir::for_pid(pid), pid, target, stop);
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (&SOBER, pid, target, stop);
        return SoberScan::default();
    }
}

#[cfg(windows)]
mod win32 {
    use std::ffi::c_void;
    use std::mem::{size_of, zeroed};
    use std::ptr::null_mut;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, HMODULE, INVALID_HANDLE_VALUE};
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
        MODULEINFO, PROCESS_MEMORY_COUNTERS,
    };
    use windows_sys::Win32::System::Threading::{
        OpenProcess, PROCESS_QUERY_INFORMATION, PROCESS_VM_READ,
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

    /// A process opened to query and read memory, closed on drop
    pub struct Process {
        handle: HANDLE,
    }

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
            return if status == 0 {
                read.min(buffer.len())
            } else {
                0
            };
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
}
