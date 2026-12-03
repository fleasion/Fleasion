//! The Python side of key scanning: conversions, GIL-free scan functions
//! and the `libfleasion.keyscan` module

use std::fmt::Write;
use std::path::PathBuf;
use std::time::Duration;

use pyo3::exceptions::{PyConnectionError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use super::channel::{self, ChannelError, KeyChannel};
use super::{KeyLog, SecretMap, SkippedMemory, StopToken, Target, discovery};

pub(crate) fn hex(bytes: &[u8]) -> String {
    let mut text = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        let _ = write!(text, "{byte:02x}");
    }
    return text;
}

impl<'py> IntoPyObject<'py> for SecretMap {
    type Target = PyDict;
    type Output = Bound<'py, PyDict>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let map = PyDict::new(py);
        for (client_random, secrets) in &self.0 {
            let labelled = PyDict::new(py);
            for (label, secret) in secrets.labelled() {
                labelled.set_item(label, PyBytes::new(py, secret))?;
            }
            map.set_item(hex(client_random), labelled)?;
        }
        return Ok(map);
    }
}

impl<'py> IntoPyObject<'py> for KeyLog {
    type Target = PyDict;
    type Output = Bound<'py, PyDict>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let map = PyDict::new(py);
        for (client_random, secrets) in self.0 {
            let labelled = PyDict::new(py);
            for (label, secret) in secrets {
                labelled.set_item(label, PyBytes::new(py, &secret))?;
            }
            map.set_item(client_random, labelled)?;
        }
        return Ok(map);
    }
}

impl From<ChannelError> for PyErr {
    fn from(error: ChannelError) -> Self {
        match error {
            ChannelError::Closed(_) => PyConnectionError::new_err(error.to_string()),
            ChannelError::Unavailable => PyOSError::new_err(error.to_string()),
            ChannelError::Io(error) => error.into(),
            ChannelError::Invalid(_) => PyValueError::new_err(error.to_string()),
        }
    }
}

#[pymethods]
impl StopToken {
    fn __repr__(&self) -> String {
        format!(
            "StopToken(set={})",
            if self.is_set() { "True" } else { "False" }
        )
    }
}

#[pymethods]
impl SkippedMemory {
    fn __repr__(&self) -> String {
        format!(
            "SkippedMemory(arenas={:?}, scanned_regions={}, scanned_bytes={})",
            self.arenas, self.scanned_regions, self.scanned_bytes
        )
    }
}

/// The target and stop token for a scan, or `None` when the client random
/// is malformed and memory must not be touched
fn prepare(client_random: Option<&str>, stop: Option<&StopToken>) -> Option<(Target, StopToken)> {
    let target = Target::from_hex(client_random)?;
    return Some((target, stop.cloned().unwrap_or_default()));
}

/// Scan the Windows player with this PID, without the GIL
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_windows(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&str>,
    stop: Option<&StopToken>,
) -> SecretMap {
    let Some((target, stop)) = prepare(client_random, stop) else {
        return SecretMap::default();
    };
    return py.detach(|| super::scan_windows(pid, &target, &stop));
}

/// Scan the macOS player under Rosemary with this PID, without the GIL.
/// Raises `PermissionError` when its memory may not be read
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_rosemary(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&str>,
    stop: Option<&StopToken>,
) -> PyResult<SecretMap> {
    let Some((target, stop)) = prepare(client_random, stop) else {
        return Ok(SecretMap::default());
    };
    return Ok(py.detach(|| super::scan_rosemary(pid, &target, &stop))?);
}

/// Scan a community Android player with this PID, without the GIL
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_android(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&str>,
    stop: Option<&StopToken>,
) -> SecretMap {
    let Some((target, stop)) = prepare(client_random, stop) else {
        return SecretMap::default();
    };
    return py.detach(|| super::scan_android(pid, &target, &stop));
}

/// Scan the Sober player with this PID, without the GIL, returning the
/// secrets and any skipped memory to report
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_sober(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&str>,
    stop: Option<&StopToken>,
) -> (SecretMap, Option<SkippedMemory>) {
    let Some((target, stop)) = prepare(client_random, stop) else {
        return (SecretMap::default(), None);
    };
    let scan = py.detach(|| super::scan_sober(pid, &target, &stop));
    return (scan.secrets, scan.skipped);
}

/// The PID of the macOS player under Rosemary, or `None`
#[pyfunction]
fn find_rosemary_pid(py: Python<'_>) -> Option<u32> {
    py.detach(super::find_rosemary_pid)
}

/// The PID of Sober's game process, or `None`
#[pyfunction]
fn find_sober_pid(py: Python<'_>) -> Option<u32> {
    py.detach(super::find_sober_pid)
}

/// This user's community Android player and the client it runs, or `None`
#[pyfunction]
#[pyo3(signature = (client = None))]
fn find_android_community_pid(py: Python<'_>, client: Option<&str>) -> Option<(u32, &'static str)> {
    py.detach(|| super::find_android_community_pid(client))
}

/// Whether a native Nightcap package is installed, from the desktop files
/// under `home` and the `XDG_DATA_DIRS` list `data_dirs`
#[pyfunction]
#[pyo3(signature = (home, data_dirs = discovery::DEFAULT_DATA_DIRS))]
fn native_nightcap_desktop(py: Python<'_>, home: PathBuf, data_dirs: &str) -> bool {
    py.detach(|| discovery::native_nightcap_desktop(&home, data_dirs))
}

/// The secrets in the NSS key log at `path`, without the GIL
#[pyfunction]
fn read_keylog(py: Python<'_>, path: PathBuf) -> KeyLog {
    py.detach(|| KeyLog::read(&path))
}

/// The private key channel to a Fleasion-launched macOS player under
/// Rosemary, over a connected Unix socket
#[pyclass(name = "RosemaryChannel", module = "libfleasion.keyscan", frozen)]
pub struct PyRosemaryChannel {
    channel: KeyChannel,
}

#[pymethods]
impl PyRosemaryChannel {
    /// Take ownership of the socket descriptor `fd`, as from
    /// `socket.detach()`
    #[new]
    #[pyo3(signature = (fd, *, timeout = 15.0))]
    fn new(fd: i32, timeout: f64) -> PyResult<Self> {
        let timeout = Duration::try_from_secs_f64(timeout)
            .map_err(|_| PyValueError::new_err("timeout must be a non-negative number"))?;
        return Ok(Self {
            channel: channel::from_fd(fd, timeout)?,
        });
    }

    /// Whether the channel has closed, by request or after a broken reply
    #[getter]
    fn closed(&self) -> bool {
        self.channel.is_closed()
    }

    fn close(&self) {
        self.channel.close();
    }

    /// Check that Rosemary's key service answers, without touching memory
    fn ping(&self, py: Python<'_>) -> PyResult<()> {
        return Ok(py.detach(|| self.channel.ping())?);
    }

    /// The validated secrets of the connection with this client random in
    /// hex, or none while Rosemary has not found it
    fn secrets_for(&self, py: Python<'_>, client_random: &str) -> PyResult<KeyLog> {
        return Ok(py.detach(|| self.channel.secrets_for(client_random))?);
    }

    fn __repr__(&self) -> String {
        format!(
            "RosemaryChannel(closed={})",
            if self.channel.is_closed() {
                "True"
            } else {
                "False"
            }
        )
    }
}

/// The PID of the running Windows player, or `None`
#[pyfunction]
fn find_windows_player_pid(py: Python<'_>) -> Option<u32> {
    py.detach(super::find_windows_player_pid)
}

/// Read-only recovery of TLS secrets from a running Roblox client, for the
/// splice proxy: finding each client's player process, scanning its memory,
/// reading key logs and asking a managed Rosemary player over its channel
#[pymodule(submodule, module = "libfleasion")]
pub mod keyscan {
    #[pymodule_export]
    use super::{
        PyRosemaryChannel, find_android_community_pid, find_rosemary_pid, find_sober_pid,
        find_windows_player_pid, native_nightcap_desktop, read_keylog, scan_android, scan_rosemary,
        scan_sober, scan_windows,
    };

    #[pymodule_export]
    use crate::keyscan::{SkippedMemory, StopToken};
}
