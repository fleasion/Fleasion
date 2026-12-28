//! Reading another process's memory

use super::Region;

/// Read-only access to a process's address space
pub trait Memory {
    /// Copy memory from `address` into `buffer`, returning how many bytes
    /// were read. A read stops early at an unreadable page, and returns 0
    /// when nothing at `address` is readable
    fn read(&self, address: u64, buffer: &mut [u8]) -> usize;

    /// Fill `buffer` completely, or report that it could not
    fn read_exact(&self, address: u64, buffer: &mut [u8]) -> bool {
        self.read(address, buffer) == buffer.len()
    }

    /// Read up to `length` bytes into a new vector
    fn read_vec(&self, address: u64, length: usize) -> Vec<u8> {
        let mut buffer = vec![0; length];
        let read = self.read(address, &mut buffer);
        buffer.truncate(read);
        return buffer;
    }

    /// The parts of `window` the process holds in RAM, in address order, or
    /// `None` when this reader cannot tell. Reading the rest would page it
    /// in: from disk when it was paged out, or as fresh zeroed pages when the
    /// process never touched it
    fn resident(&self, window: Region) -> Option<Vec<Region>> {
        let _ = window;
        return None;
    }

    /// Whether the process has quit, as far as a read that gave nothing can
    /// tell, so that nothing more of it can be read
    fn has_quit(&self) -> bool {
        return false;
    }
}

#[cfg(target_os = "linux")]
pub use linux::ProcMemory;

#[cfg(target_os = "linux")]
mod linux {
    use std::fs::File;
    use std::io;
    use std::os::unix::fs::FileExt;
    use std::sync::atomic::{AtomicBool, Ordering};

    use super::Memory;
    use crate::keyscan::Region;

    /// A page map entry's present bit
    const PAGE_PRESENT: u64 = 1 << 63;

    /// A Linux process's memory, read through `/proc/<pid>/mem`, and
    /// optionally through `process_vm_readv` where that read fails. Its page
    /// map tells which pages are resident
    #[derive(Debug)]
    pub struct ProcMemory {
        pid: libc::pid_t,
        file: Option<File>,
        pagemap: Option<File>,
        vm_readv: bool,
        /// Set once a read finds the process gone
        quit: AtomicBool,
    }

    impl ProcMemory {
        /// Open `/proc/<pid>/mem`. With `vm_readv`, a process whose file
        /// cannot be opened is still read through `process_vm_readv`
        pub fn open(pid: u32, vm_readv: bool) -> io::Result<Self> {
            let pid = libc::pid_t::try_from(pid)
                .map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
            let file = match File::open(format!("/proc/{pid}/mem")) {
                Ok(file) => Some(file),
                Err(_) if vm_readv => None,
                Err(error) => return Err(error),
            };
            return Ok(Self {
                pid,
                file,
                pagemap: File::open(format!("/proc/{pid}/pagemap")).ok(),
                vm_readv,
                quit: AtomicBool::new(false),
            });
        }

        /// Read only through `process_vm_readv`, as when `/proc/<pid>/mem`
        /// cannot be opened
        #[cfg(test)]
        pub(crate) fn vm_readv_only(pid: u32) -> Self {
            Self {
                pid: libc::pid_t::try_from(pid).unwrap_or(0),
                file: None,
                pagemap: None,
                vm_readv: true,
                quit: AtomicBool::new(false),
            }
        }

        /// Read until `buffer` is full, the file ends or a read fails
        fn read_file(file: &File, address: u64, buffer: &mut [u8]) -> io::Result<usize> {
            let mut total = 0;
            while total < buffer.len() {
                match file.read_at(&mut buffer[total..], address + total as u64) {
                    Ok(0) => break,
                    Ok(read) => total += read,
                    Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                    Err(_) if total > 0 => break,
                    Err(error) => return Err(error),
                }
            }
            return Ok(total);
        }

        fn read_vm(&self, address: u64, buffer: &mut [u8]) -> usize {
            let local = libc::iovec {
                iov_base: buffer.as_mut_ptr().cast(),
                iov_len: buffer.len(),
            };
            let remote = libc::iovec {
                iov_base: address as usize as *mut libc::c_void,
                iov_len: buffer.len(),
            };
            // SAFETY: `local` describes `buffer`, which outlives the call, and
            // the kernel validates the remote range against the target process
            let read = unsafe {
                libc::process_vm_readv(self.pid, &raw const local, 1, &raw const remote, 1, 0)
            };
            if read < 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH) {
                self.quit.store(true, Ordering::Relaxed);
            }
            return usize::try_from(read).unwrap_or(0).min(buffer.len());
        }
    }

    impl Memory for ProcMemory {
        fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
            if buffer.is_empty() {
                return 0;
            }
            if let Some(file) = &self.file {
                match Self::read_file(file, address, buffer) {
                    // The file ends only when the process has: a page that
                    // can't be read is an error
                    Ok(0) => {
                        self.quit.store(true, Ordering::Relaxed);
                        return 0;
                    }
                    Ok(read) => return read,
                    Err(_) => {}
                }
            }
            if self.vm_readv {
                return self.read_vm(address, buffer);
            }
            return 0;
        }

        fn resident(&self, window: Region) -> Option<Vec<Region>> {
            let pagemap = self.pagemap.as_ref()?;
            // SAFETY: sysconf takes a plain value
            let page_size = u64::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).ok()?;
            let first = window.start / page_size;
            let pages = usize::try_from(window.end().div_ceil(page_size) - first).ok()?;
            let mut entries = vec![0; pages * 8];
            if Self::read_file(pagemap, first * 8, &mut entries).ok()? != entries.len() {
                return None;
            }
            let present = entries
                .as_chunks::<8>()
                .0
                .iter()
                .map(|&entry| u64::from_ne_bytes(entry) & PAGE_PRESENT != 0);
            return Some(window.page_runs(page_size, present));
        }

        fn has_quit(&self) -> bool {
            return self.quit.load(Ordering::Relaxed);
        }
    }
}
