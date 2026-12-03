//! Reading another process's memory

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
}

#[cfg(target_os = "linux")]
pub use linux::ProcMemory;

#[cfg(target_os = "linux")]
mod linux {
    use std::fs::File;
    use std::io;
    use std::os::unix::fs::FileExt;

    use super::Memory;

    /// A Linux process's memory, read through `/proc/<pid>/mem`, and
    /// optionally through `process_vm_readv` where that read fails
    #[derive(Debug)]
    pub struct ProcMemory {
        pid: libc::pid_t,
        file: Option<File>,
        vm_readv: bool,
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
                vm_readv,
            });
        }

        /// Read only through `process_vm_readv`, as when `/proc/<pid>/mem`
        /// cannot be opened
        #[cfg(test)]
        pub(crate) fn vm_readv_only(pid: u32) -> Self {
            Self {
                pid: libc::pid_t::try_from(pid).unwrap_or(0),
                file: None,
                vm_readv: true,
            }
        }

        fn read_file(file: &File, address: u64, buffer: &mut [u8]) -> usize {
            let mut total = 0;
            while total < buffer.len() {
                match file.read_at(&mut buffer[total..], address + total as u64) {
                    Ok(0) => break,
                    Ok(read) => total += read,
                    Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                    Err(_) => break,
                }
            }
            return total;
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
            return usize::try_from(read).unwrap_or(0).min(buffer.len());
        }
    }

    impl Memory for ProcMemory {
        fn read(&self, address: u64, buffer: &mut [u8]) -> usize {
            if buffer.is_empty() {
                return 0;
            }
            if let Some(file) = &self.file {
                let read = Self::read_file(file, address, buffer);
                if read > 0 {
                    return read;
                }
            }
            if self.vm_readv {
                return self.read_vm(address, buffer);
            }
            return 0;
        }
    }
}
