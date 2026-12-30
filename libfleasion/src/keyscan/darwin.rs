//! Read-only access to a macOS process through Mach task and VM APIs

use std::io;
use std::mem::size_of;

use super::platform::mach_error;
use super::{Memory, PAGE_SIZE, Region};

const VM_REGION_BASIC_INFO_64: i32 = 9;
const VM_PROT_READ: i32 = 1;
const VM_PROT_WRITE: i32 = 2;
const MAX_REGIONS: usize = 65_536;

/// How much is copied at a time to get up to an unreadable page
const COPY_SIZE: usize = PAGE_SIZE as usize;

// Darwin packs vm_region_basic_info_data_64_t to four-byte alignment
#[repr(C, packed(4))]
#[derive(Clone, Copy, Default)]
struct BasicInfo64 {
    protection: i32,
    max_protection: i32,
    inheritance: u32,
    shared: i32,
    reserved: i32,
    offset: u64,
    behavior: i32,
    user_wired_count: u16,
}

const _: () = assert!(size_of::<BasicInfo64>() == 36);

unsafe extern "C" {
    static mach_task_self_: u32;
    fn task_for_pid(target_tport: u32, pid: i32, task: *mut u32) -> i32;
    fn mach_vm_region(
        task: u32,
        address: *mut u64,
        size: *mut u64,
        flavor: i32,
        info: *mut i32,
        info_count: *mut u32,
        object_name: *mut u32,
    ) -> i32;
    fn mach_vm_read_overwrite(
        task: u32,
        address: u64,
        size: u64,
        data: u64,
        outsize: *mut u64,
    ) -> i32;
    fn mach_port_deallocate(task: u32, name: u32) -> i32;
    fn getpgid(pid: i32) -> i32;
}

/// Whether a process has quit, including one its parent has yet to reap.
/// Unlike `kill`, `getpgid` does not find such a zombie
fn has_quit(pid: i32) -> bool {
    const ESRCH: i32 = 3;

    // SAFETY: getpgid takes a plain value
    let group = unsafe { getpgid(pid) };
    return group == -1 && io::Error::last_os_error().raw_os_error() == Some(ESRCH);
}

fn private_writable(info: &BasicInfo64) -> bool {
    info.protection & (VM_PROT_READ | VM_PROT_WRITE) == VM_PROT_READ | VM_PROT_WRITE
        && info.shared == 0
}

/// A live, separately launched process that has opted into debugging access
#[derive(Debug)]
pub struct DarwinProcess {
    pid: i32,
    task: u32,
}

impl DarwinProcess {
    pub fn open(pid: u32) -> io::Result<Self> {
        let pid = i32::try_from(pid).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        let mut task = 0;
        // SAFETY: The kernel validates the PID and writes an owned Mach port on success
        let result = unsafe { task_for_pid(mach_task_self_, pid, &raw mut task) };
        if result != 0 || task == 0 {
            let refused = io::Error::new(
                io::ErrorKind::PermissionDenied,
                format!(
                    "Cannot inspect managed Rosemary process {pid}: task_for_pid returned {result}; check its get-task-allow signature"
                ),
            );
            return Err(mach_error(pid, has_quit(pid), refused));
        }
        Ok(Self { pid, task })
    }

    /// All private read-write mappings, including the guest's heap allocations
    pub fn private_regions(&self) -> io::Result<Vec<Region>> {
        let mut address = 0u64;
        let mut regions = Vec::new();
        for _ in 0..MAX_REGIONS {
            let mut start = address;
            let mut size = 0u64;
            let mut info = BasicInfo64::default();
            let mut count = (size_of::<BasicInfo64>() / size_of::<i32>()) as u32;
            let mut name = 0u32;
            // SAFETY: Output parameters match the Darwin VM_REGION_BASIC_INFO_64 ABI
            let result = unsafe {
                mach_vm_region(
                    self.task,
                    &raw mut start,
                    &raw mut size,
                    VM_REGION_BASIC_INFO_64,
                    (&raw mut info).cast::<i32>(),
                    &raw mut count,
                    &raw mut name,
                )
            };
            if name != 0 {
                // SAFETY: Mach returns an owned send right for a named memory object
                unsafe { mach_port_deallocate(mach_task_self_, name) };
            }
            if result == 1 {
                // KERN_INVALID_ADDRESS means there are no further mappings
                return Ok(regions);
            }
            if result != 0 {
                let refused = io::Error::other(format!(
                    "mach_vm_region failed while inspecting Rosemary: kernel status {result}"
                ));
                return Err(mach_error(self.pid, has_quit(self.pid), refused));
            }
            if count != size_of::<BasicInfo64>() as u32 / 4 || size == 0 {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Invalid Mach virtual memory region metadata",
                ));
            }
            if private_writable(&info) {
                regions.push(Region::new(start, size));
            }
            address = start.checked_add(size).ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidData, "Mach region address overflow")
            })?;
        }
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Mach virtual memory map has too many regions",
        ))
    }
}

impl DarwinProcess {
    /// Copy all of `buffer` from `address`, or nothing when any of it cannot
    /// be read
    fn copy(&self, address: u64, buffer: &mut [u8]) -> usize {
        let mut copied = 0u64;
        // SAFETY: Destination points to an initialized writable buffer and the kernel
        // validates the requested remote address and bounds
        let result = unsafe {
            mach_vm_read_overwrite(
                self.task,
                address,
                buffer.len() as u64,
                buffer.as_mut_ptr() as u64,
                &raw mut copied,
            )
        };
        if result != 0 {
            return 0;
        }
        usize::try_from(copied).unwrap_or(0).min(buffer.len())
    }
}

impl Memory for DarwinProcess {
    fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
        if buffer.is_empty() {
            return 0;
        }
        let copied = self.copy(address, buffer);
        if copied > 0 || buffer.len() <= COPY_SIZE {
            return copied;
        }

        // Part of the range cannot be read, so get as far as that part
        let mut total = 0;
        for page in buffer.chunks_mut(COPY_SIZE) {
            let copied = self.copy(address + total as u64, page);
            total += copied;
            if copied < page.len() {
                break;
            }
        }
        return total;
    }

    fn has_quit(&self) -> bool {
        return has_quit(self.pid);
    }
}

impl Drop for DarwinProcess {
    fn drop(&mut self) {
        // SAFETY: `open` returned this owned Mach port right
        unsafe { mach_port_deallocate(mach_task_self_, self.task) };
    }
}

#[cfg(test)]
mod tests {
    use super::{BasicInfo64, private_writable};

    #[test]
    fn region_filter_excludes_shared_and_unreadable_mappings() {
        let mut info = BasicInfo64 {
            protection: 3,
            ..BasicInfo64::default()
        };
        assert!(private_writable(&info));
        info.shared = 1;
        assert!(!private_writable(&info));
        info.shared = 0;
        info.protection = 1;
        assert!(!private_writable(&info));
        info.protection = 2;
        assert!(!private_writable(&info));
    }
}
