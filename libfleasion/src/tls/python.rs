//! The Python side of TLS records: the exceptions, the session wrapper and
//! the `libfleasion.tls` module

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::tls13::SessionState;
use super::{
    ClientHello, DecryptedRecord, HashAlgorithm, ServerHello, Tls13RecordCipher, TlsError,
};

create_exception!(
    libfleasion.tls,
    TLSRecordError,
    PyValueError,
    "A record cannot be framed, authenticated or decoded safely."
);

create_exception!(
    libfleasion.tls,
    AuthenticationError,
    TLSRecordError,
    "A record failed AEAD authentication with these keys."
);

impl From<TlsError> for PyErr {
    fn from(error: TlsError) -> Self {
        match error {
            TlsError::Record(_) => TLSRecordError::new_err(error.to_string()),
            TlsError::Authentication => AuthenticationError::new_err(error.to_string()),
            TlsError::Invalid(message) => PyValueError::new_err(message),
        }
    }
}

/// RFC 8446 HKDF-Expand-Label, with `label` given without its `tls13 ` prefix
#[pyfunction]
#[pyo3(name = "expand_label", signature = (secret, label, length, hash_name, context = b"".as_slice()))]
fn py_expand_label(
    secret: &[u8],
    label: &[u8],
    length: usize,
    hash_name: &str,
    context: &[u8],
) -> Result<Vec<u8>, TlsError> {
    super::expand_label(
        secret,
        label,
        length,
        HashAlgorithm::from_name(hash_name),
        context,
    )
}

#[pymethods]
impl DecryptedRecord {
    fn __repr__(&self) -> String {
        format!(
            "DecryptedRecord(content_type={}, content=<{} bytes>, key_update_requested={})",
            self.content_type,
            self.content.len(),
            if self.key_update_requested {
                "True"
            } else {
                "False"
            }
        )
    }
}

#[pymethods]
impl ClientHello {
    fn __repr__(&self) -> String {
        let name = self
            .server_name
            .as_deref()
            .map_or_else(|| "None".to_owned(), |name| format!("'{name}'"));
        format!("ClientHello(server_name={name})")
    }
}

#[pymethods]
impl ServerHello {
    fn __repr__(&self) -> String {
        format!("ServerHello(cipher=0x{:04x})", self.cipher)
    }
}

/// A duplex TLS 1.3 application epoch whose two directions are shared
/// `TLS13RecordCipher` objects
#[pyclass(name = "TLS13RecordSession", module = "libfleasion.tls")]
pub struct PyTls13RecordSession {
    /// The receiving direction
    #[pyo3(get)]
    inbound: Py<Tls13RecordCipher>,
    /// The sending direction
    #[pyo3(get)]
    outbound: Py<Tls13RecordCipher>,
    state: SessionState,
}

#[pymethods]
impl PyTls13RecordSession {
    #[new]
    #[pyo3(signature = (*, inbound_secret, outbound_secret, suite))]
    fn new(
        py: Python<'_>,
        inbound_secret: &[u8],
        outbound_secret: &[u8],
        suite: u16,
    ) -> PyResult<Self> {
        return Ok(Self {
            inbound: Py::new(py, Tls13RecordCipher::new(inbound_secret, suite)?)?,
            outbound: Py::new(py, Tls13RecordCipher::new(outbound_secret, suite)?)?,
            state: SessionState::default(),
        });
    }

    /// Whether the peer asked for a KeyUpdate that has not been sent yet
    #[getter]
    fn key_update_response_pending(&self) -> bool {
        self.state.key_update_response_pending
    }

    /// Whether the peer has sent close_notify
    #[getter]
    fn inbound_closed(&self) -> bool {
        self.state.inbound_closed
    }

    /// Whether close_notify has been sent
    #[getter]
    fn outbound_closed(&self) -> bool {
        self.state.outbound_closed
    }

    /// Whether an error has ended the session
    #[getter]
    fn failed(&self) -> bool {
        self.state.failed
    }

    fn receive(&mut self, py: Python<'_>, chunk: &[u8]) -> PyResult<Vec<DecryptedRecord>> {
        let mut inbound = self.inbound.borrow_mut(py);
        let outbound = self.outbound.borrow(py);
        return Ok(self.state.receive(&mut inbound, &outbound, chunk)?);
    }

    fn send_application(&mut self, py: Python<'_>, data: &[u8]) -> PyResult<Vec<u8>> {
        let inbound = self.inbound.borrow(py);
        let mut outbound = self.outbound.borrow_mut(py);
        return Ok(self.state.send_application(&inbound, &mut outbound, data)?);
    }

    #[pyo3(signature = (*, request_peer_update = false))]
    fn send_key_update(&mut self, py: Python<'_>, request_peer_update: bool) -> PyResult<Vec<u8>> {
        let inbound = self.inbound.borrow(py);
        let mut outbound = self.outbound.borrow_mut(py);
        return Ok(self
            .state
            .send_key_update(&inbound, &mut outbound, request_peer_update)?);
    }

    fn send_close_notify(&mut self, py: Python<'_>) -> PyResult<Vec<u8>> {
        let inbound = self.inbound.borrow(py);
        let mut outbound = self.outbound.borrow_mut(py);
        return Ok(self.state.send_close_notify(&inbound, &mut outbound)?);
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<()> {
        let mut inbound = self.inbound.borrow_mut(py);
        let outbound = self.outbound.borrow(py);
        return Ok(self.state.finish(&mut inbound, &outbound)?);
    }
}

/// TLS record protection for the splice proxy, given traffic secrets that
/// were recovered from the client
#[pymodule(submodule, module = "libfleasion")]
pub mod tls {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{PyTls13RecordSession, py_expand_label};

    #[pymodule_export]
    use crate::tls::{
        ClientHello, DecryptedRecord, EncryptedRecordFramer, HandshakeMessages, ServerHello,
        Tls12RecordCipher, Tls13RecordCipher, TrafficKeys, derive_tls12_keys,
    };

    #[pymodule_export]
    const MAX_PLAINTEXT: usize = crate::tls::MAX_PLAINTEXT;

    #[pymodule_export]
    const MAX_CIPHERTEXT: usize = crate::tls::MAX_CIPHERTEXT;

    #[pymodule_export]
    const TLS13_SUITES: (u16, u16, u16) = crate::tls::TLS13_SUITES;

    #[pymodule_export]
    const TLS12_SUITES: (u16, u16, u16, u16, u16, u16, u16, u16) = crate::tls::TLS12_SUITES;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("TLSRecordError", py.get_type::<super::TLSRecordError>())?;
        module.add(
            "AuthenticationError",
            py.get_type::<super::AuthenticationError>(),
        )?;
        return Ok(());
    }
}
