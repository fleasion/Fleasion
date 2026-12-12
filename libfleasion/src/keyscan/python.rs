//! The Python side of key scanning: conversions, GIL-free scan functions
//! and the `libfleasion.keyscan` module

use std::collections::BTreeMap;
use std::path::PathBuf;

use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict};

use super::{
    AndroidProcess, CLIENT_RANDOM_SIZE, Client, KeyLog, SecretMap, SkippedArena, SkippedMemory,
    SoberScan, StopToken, Target, discovery,
};
use crate::python::enums::{EnumClass, PyEnum, py_enum};

/// The secrets of one connection, by NSS key log label, such as
/// `CLIENT_TRAFFIC_SECRET_0`. A scan finds all five TLS 1.3 secrets or a
/// TLS 1.2 master secret under `CLIENT_RANDOM`; a key log may hold fewer
#[pyclass(name = "Secrets", module = "libfleasion.keyscan", frozen, eq)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PySecrets(BTreeMap<String, Vec<u8>>);

#[pymethods]
impl PySecrets {
    /// Secrets by label
    #[new]
    fn py_new(secrets: BTreeMap<String, Vec<u8>>) -> Self {
        Self(secrets)
    }

    /// The secret under a label, or `None`
    fn get(&self, label: &str) -> Option<&[u8]> {
        self.0.get(label).map(Vec::as_slice)
    }

    /// The labels of the secrets held, in order
    #[getter]
    fn labels(&self) -> Vec<&str> {
        self.0.keys().map(String::as_str).collect()
    }

    fn __getitem__(&self, label: &str) -> PyResult<&[u8]> {
        self.get(label)
            .ok_or_else(|| PyKeyError::new_err(label.to_owned()))
    }

    fn __contains__(&self, label: &str) -> bool {
        self.0.contains_key(label)
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }

    /// The labels only: the secrets themselves never appear in a repr
    fn __repr__(&self) -> String {
        let labels: Vec<String> = self.0.keys().map(|label| format!("'{label}'")).collect();
        format!("Secrets(labels=[{}])", labels.join(", "))
    }
}

/// A dict from each client random to its secrets
fn secrets_dict<'py>(
    py: Python<'py>,
    entries: impl IntoIterator<Item = ([u8; CLIENT_RANDOM_SIZE], PySecrets)>,
) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (client_random, secrets) in entries {
        dict.set_item(PyBytes::new(py, &client_random), secrets)?;
    }
    return Ok(dict);
}

impl<'py> IntoPyObject<'py> for SecretMap {
    type Target = PyDict;
    type Output = Bound<'py, PyDict>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let entries = self.0.into_iter().map(|(client_random, secrets)| {
            let labelled = secrets
                .labelled()
                .into_iter()
                .map(|(label, secret)| (label.to_owned(), secret.to_vec()))
                .collect();
            return (client_random, PySecrets(labelled));
        });
        return secrets_dict(py, entries);
    }
}

impl<'py> IntoPyObject<'py> for KeyLog {
    type Target = PyDict;
    type Output = Bound<'py, PyDict>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let entries = self
            .0
            .into_iter()
            .map(|(client_random, secrets)| (client_random, PySecrets(secrets)));
        return secrets_dict(py, entries);
    }
}

impl PyEnum for Client {
    const NAME: &'static str = "Client";
    const MODULE: &'static str = "libfleasion.keyscan";
    const DOC: &'static str = "A community Android player for Linux.";
    const VARIANTS: &'static [Self] = &Self::ALL;

    /// The client's name, as Fleasion's client keys spell it
    fn value(self) -> &'static str {
        self.name()
    }

    fn class_cell() -> &'static PyOnceLock<EnumClass> {
        static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
        &CLASS
    }
}

py_enum!(Client);

#[pymethods]
impl StopToken {
    #[new]
    fn py_new() -> Self {
        Self::new()
    }

    fn __repr__(&self) -> String {
        format!(
            "StopToken(set={})",
            if self.is_set() { "True" } else { "False" }
        )
    }
}

#[pymethods]
impl SkippedArena {
    #[new]
    fn py_new(name: String, size: u64) -> Self {
        Self { name, size }
    }

    fn __getnewargs__(&self) -> (String, u64) {
        (self.name.clone(), self.size)
    }

    fn __repr__(&self) -> String {
        format!("SkippedArena(name={:?}, size={})", self.name, self.size)
    }
}

#[pymethods]
impl SkippedMemory {
    fn __repr__(&self) -> String {
        let arenas: Vec<String> = self.arenas.iter().map(SkippedArena::__repr__).collect();
        format!(
            "SkippedMemory(arenas=[{}], scanned_regions={}, scanned_bytes={})",
            arenas.join(", "),
            self.scanned_regions,
            self.scanned_bytes
        )
    }
}

#[pymethods]
impl SoberScan {
    /// The secrets found, by client random
    #[getter]
    fn get_secrets(&self) -> SecretMap {
        self.secrets.clone()
    }

    /// Set on the first targeted miss in a process that skipped large arenas
    #[getter]
    fn get_skipped(&self) -> Option<SkippedMemory> {
        self.skipped.clone()
    }

    fn __repr__(&self) -> String {
        format!(
            "<SoberScan with {} connections{}>",
            self.secrets.0.len(),
            if self.skipped.is_some() {
                ", skipped memory"
            } else {
                ""
            }
        )
    }
}

#[pymethods]
impl AndroidProcess {
    #[new]
    fn py_new(pid: u32, client: Client) -> Self {
        Self { pid, client }
    }

    fn __getnewargs__(&self) -> (u32, Client) {
        (self.pid, self.client)
    }

    /// The process ID
    #[getter]
    fn get_pid(&self) -> u32 {
        self.pid
    }

    /// The client running the player
    #[getter]
    fn get_client(&self) -> Client {
        self.client
    }

    fn __repr__(&self) -> String {
        format!(
            "AndroidProcess(pid={}, client=Client.{})",
            self.pid,
            Client::member_name(self.client)
        )
    }
}

/// The stop token a scan watches: the one given, or one never set
fn token(stop: Option<&StopToken>) -> StopToken {
    stop.cloned().unwrap_or_default()
}

/// What a scan looks for: the connection with a client random, which must
/// be 32 bytes, or every TLS 1.3 connection without one
fn target(client_random: Option<&[u8]>) -> PyResult<Target> {
    let Some(client_random) = client_random else {
        return Ok(Target::AnyTls13);
    };
    let random: [u8; CLIENT_RANDOM_SIZE] = client_random.try_into().map_err(|_| {
        PyValueError::new_err(format!(
            "a client random is {CLIENT_RANDOM_SIZE} bytes, not {}",
            client_random.len()
        ))
    })?;
    return Ok(Target::ClientRandom(random));
}

/// Scan the Windows player with this PID, without the GIL
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_windows(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&[u8]>,
    stop: Option<&StopToken>,
) -> PyResult<SecretMap> {
    let (target, stop) = (target(client_random)?, token(stop));
    return Ok(py.detach(|| super::scan_windows(pid, &target, &stop)));
}

/// Scan the macOS player under Rosemary with this PID, without the GIL.
/// Raises `PermissionError` when its memory may not be read
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_rosemary(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&[u8]>,
    stop: Option<&StopToken>,
) -> PyResult<SecretMap> {
    let (target, stop) = (target(client_random)?, token(stop));
    return Ok(py.detach(|| super::scan_rosemary(pid, &target, &stop))?);
}

/// Check that the managed macOS Rosemary process allows external memory inspection
#[pyfunction]
fn rosemary_memory_ready(py: Python<'_>, pid: u32) -> PyResult<bool> {
    return Ok(py.detach(|| super::rosemary_memory_ready(pid))?);
}

/// Scan a community Android player with this PID, without the GIL
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_android(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&[u8]>,
    stop: Option<&StopToken>,
) -> PyResult<SecretMap> {
    let (target, stop) = (target(client_random)?, token(stop));
    return Ok(py.detach(|| super::scan_android(pid, &target, &stop)));
}

/// Scan the Sober player with this PID, without the GIL, giving the
/// secrets and any skipped memory to report
#[pyfunction]
#[pyo3(signature = (pid, *, client_random = None, stop = None))]
fn scan_sober(
    py: Python<'_>,
    pid: u32,
    client_random: Option<&[u8]>,
    stop: Option<&StopToken>,
) -> PyResult<SoberScan> {
    let (target, stop) = (target(client_random)?, token(stop));
    return Ok(py.detach(|| super::scan_sober(pid, &target, &stop)));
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

/// This user's community Android player, of `client` or of any community
/// client, with the client it runs, or `None`
#[pyfunction]
#[pyo3(signature = (client = None))]
fn find_android_community_process(
    py: Python<'_>,
    client: Option<Client>,
) -> Option<AndroidProcess> {
    py.detach(|| super::find_android_community_process(client))
}

/// Whether a native Nightcap package is installed, from the desktop files
/// under `home` and the `data_dirs`, by default those `XDG_DATA_DIRS`
/// falls back to
#[pyfunction]
#[pyo3(signature = (home, data_dirs = None))]
fn native_nightcap_desktop(py: Python<'_>, home: PathBuf, data_dirs: Option<Vec<PathBuf>>) -> bool {
    let data_dirs = data_dirs.unwrap_or_else(|| discovery::data_dirs(None));
    py.detach(|| discovery::native_nightcap_desktop(&home, &data_dirs))
}

/// The secrets in the NSS key log at `path`, without the GIL
#[pyfunction]
fn read_keylog(py: Python<'_>, path: PathBuf) -> KeyLog {
    py.detach(|| KeyLog::read(&path))
}

/// The PID of the running Windows player, or `None`
#[pyfunction]
fn find_windows_player_pid(py: Python<'_>) -> Option<u32> {
    py.detach(super::find_windows_player_pid)
}

/// Read-only recovery of TLS secrets from a running Roblox client, for the
/// splice proxy: finding each client's player process, scanning its memory,
/// reading key logs and inspecting a managed Rosemary guest through Mach
#[pymodule(submodule, module = "libfleasion")]
pub mod keyscan {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{
        find_android_community_process, find_rosemary_pid, find_sober_pid, find_windows_player_pid,
        native_nightcap_desktop, read_keylog, rosemary_memory_ready, scan_android, scan_rosemary,
        scan_sober, scan_windows,
    };

    #[pymodule_export]
    use super::PySecrets;

    #[pymodule_export]
    use crate::keyscan::{AndroidProcess, SkippedArena, SkippedMemory, SoberScan, StopToken};

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        crate::python::enums::add::<crate::keyscan::Client>(module)
    }
}
