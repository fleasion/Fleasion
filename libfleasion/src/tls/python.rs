//! The Python side of TLS records: constructors, properties, the exceptions,
//! the session wrapper and the `libfleasion.tls` module

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::tls13::SessionState;
use super::{
    CONTENT_APPLICATION, ClientHello, DecryptedRecord, EncryptedRecordFramer, HandshakeMessage,
    HandshakeMessages, HashAlgorithm, RecordCipher, ServerHello, Tls12Keys, Tls12RecordCipher,
    Tls13RecordCipher, TlsError, TrafficKeys,
};

create_exception!(
    libfleasion.tls,
    TlsRecordError,
    PyValueError,
    "A record cannot be framed, authenticated or decoded safely."
);

create_exception!(
    libfleasion.tls,
    AuthenticationError,
    TlsRecordError,
    "A record failed AEAD authentication with these keys."
);

impl From<TlsError> for PyErr {
    fn from(error: TlsError) -> Self {
        match error {
            TlsError::Record(_) => TlsRecordError::new_err(error.to_string()),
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

/// Both sides' write keys and fixed write IVs, from a 48-byte master secret
/// and the two 32-byte hello randoms
#[pyfunction]
#[pyo3(name = "derive_tls12_keys")]
fn py_derive_tls12_keys(
    master: &[u8],
    cipher: u16,
    client_random: &[u8],
    server_random: &[u8],
) -> Result<Tls12Keys, TlsError> {
    super::derive_tls12_keys(master, cipher, client_random, server_random)
}

#[pymethods]
impl HandshakeMessage {
    #[new]
    fn py_new(kind: u8, body: &[u8]) -> Self {
        Self {
            kind,
            body: body.to_vec(),
        }
    }

    fn __getnewargs__(&self) -> (u8, &[u8]) {
        (self.kind, &self.body)
    }

    fn __repr__(&self) -> String {
        format!(
            "HandshakeMessage(kind={}, body=<{} bytes>)",
            self.kind,
            self.body.len()
        )
    }
}

#[pymethods]
impl HandshakeMessages {
    #[new]
    fn py_new() -> Self {
        Self::new()
    }

    /// Bytes held back until the rest of their message arrives
    #[getter]
    fn get_buffered_bytes(&self) -> usize {
        self.buffered_bytes()
    }
}

/// The `RecordCipher` methods, the same for every cipher, so each one
/// satisfies the `tls.RecordCipher` protocol
macro_rules! record_cipher_methods {
    ($cipher:ty) => {
        #[pymethods]
        impl $cipher {
            /// The IANA number of the cipher suite
            #[getter]
            fn get_cipher(&self) -> u16 {
                RecordCipher::cipher(self)
            }

            /// The sequence number of the next record
            #[getter]
            fn get_sequence(&self) -> u64 {
                RecordCipher::sequence(self)
            }

            #[setter(sequence)]
            fn py_set_sequence(&mut self, sequence: u64) {
                RecordCipher::set_sequence(self, sequence);
            }

            /// Encrypt content of `content_type` into one framed record, with
            /// `padding` zero bytes where the version allows them
            #[pyo3(name = "encrypt", signature = (content, content_type = CONTENT_APPLICATION, padding = 0))]
            fn py_encrypt(
                &mut self,
                content: &[u8],
                content_type: u8,
                padding: usize,
            ) -> Result<Vec<u8>, TlsError> {
                RecordCipher::encrypt(self, content, content_type, padding)
            }

            /// Authenticate and decrypt one framed record, then advance the
            /// sequence number
            #[pyo3(name = "decrypt")]
            fn py_decrypt(&mut self, record: &[u8]) -> Result<DecryptedRecord, TlsError> {
                RecordCipher::decrypt(self, record)
            }
        }
    };
}

record_cipher_methods!(TrafficKeys);
record_cipher_methods!(Tls12RecordCipher);
record_cipher_methods!(Tls13RecordCipher);

#[pymethods]
impl Tls12Keys {
    fn __repr__(&self) -> String {
        format!(
            "Tls12Keys(client_key=<{} bytes>, server_key=<{} bytes>, client_iv=<{} bytes>, server_iv=<{} bytes>)",
            self.client_key.len(),
            self.server_key.len(),
            self.client_iv.len(),
            self.server_iv.len(),
        )
    }
}

#[pymethods]
impl TrafficKeys {
    /// Keys for a traffic secret of the cipher suite with this IANA number
    #[new]
    fn py_new(secret: &[u8], cipher: u16) -> Result<Self, TlsError> {
        Self::new(secret, cipher)
    }

    /// The current traffic secret, which changes on `update`
    #[getter]
    fn get_secret(&self) -> &[u8] {
        self.secret()
    }

    /// The static IV that each record's nonce is derived from
    #[getter]
    fn get_iv(&self) -> &[u8] {
        self.iv()
    }
}

#[pymethods]
impl Tls12RecordCipher {
    /// A direction from its write key and fixed IV, for the cipher suite with
    /// this IANA number, continuing from `sequence`
    #[new]
    #[pyo3(signature = (key, iv, cipher, *, sequence = 0))]
    fn py_new(key: &[u8], iv: &[u8], cipher: u16, sequence: u64) -> Result<Self, TlsError> {
        Self::new(key, iv, cipher, sequence)
    }
}

#[pymethods]
impl Tls13RecordCipher {
    /// A direction keyed by a traffic secret of the cipher suite with this
    /// IANA number. The secret must be as long as the suite's hash
    #[new]
    fn py_new(traffic_secret: &[u8], suite: u16) -> Result<Self, TlsError> {
        Self::new(traffic_secret, suite)
    }

    /// How many KeyUpdates this direction has gone through
    #[getter]
    fn get_generation(&self) -> u64 {
        self.generation
    }

    /// Whether an error has ended this direction
    #[getter]
    fn get_failed(&self) -> bool {
        self.failed
    }

    /// Send a KeyUpdate, then move to the next generation
    #[pyo3(name = "send_key_update", signature = (*, request_peer_update = false))]
    fn py_send_key_update(&mut self, request_peer_update: bool) -> Result<Vec<u8>, TlsError> {
        self.send_key_update(request_peer_update)
    }
}

#[pymethods]
impl EncryptedRecordFramer {
    #[new]
    fn py_new() -> Self {
        Self::new()
    }

    /// Bytes held back until the rest of their record arrives
    #[getter]
    fn get_buffered_bytes(&self) -> usize {
        self.buffered_bytes()
    }
}

#[pymethods]
impl DecryptedRecord {
    #[new]
    #[pyo3(signature = (content_type, content, key_update_requested = false))]
    fn py_new(content_type: u8, content: Vec<u8>, key_update_requested: bool) -> Self {
        Self::new(content_type, content, key_update_requested)
    }

    /// The inner content type
    #[getter]
    fn get_content_type(&self) -> u8 {
        self.content_type
    }

    /// The content without its content type and padding
    #[getter]
    fn get_content(&self) -> &[u8] {
        &self.content
    }

    /// Whether this record held a KeyUpdate asking the peer to update too
    #[getter]
    fn get_key_update_requested(&self) -> bool {
        self.key_update_requested
    }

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
    /// Read a ClientHello message body
    #[staticmethod]
    #[pyo3(name = "parse")]
    fn py_parse(body: &[u8]) -> Result<Self, TlsError> {
        Self::parse(body)
    }

    /// The 32-byte client random
    #[getter]
    fn get_random(&self) -> &[u8] {
        self.random()
    }

    /// The DNS host name from SNI, in lowercase without a trailing dot, or
    /// `None` without an ASCII one or when it is empty
    #[getter]
    fn get_server_name(&self) -> Option<&str> {
        self.server_name.as_deref()
    }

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
    /// Read a ServerHello message body
    #[staticmethod]
    #[pyo3(name = "parse")]
    fn py_parse(body: &[u8]) -> Result<Self, TlsError> {
        Self::parse(body)
    }

    /// The 32-byte server random
    #[getter]
    fn get_random(&self) -> &[u8] {
        self.random()
    }

    /// The IANA number of the chosen cipher suite
    #[getter]
    fn get_cipher(&self) -> u16 {
        self.cipher
    }

    fn __repr__(&self) -> String {
        format!("ServerHello(cipher=0x{:04x})", self.cipher)
    }
}

/// A duplex TLS 1.3 application epoch whose two directions are shared
/// `Tls13RecordCipher` objects
#[pyclass(name = "Tls13RecordSession", module = "libfleasion.tls")]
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
    use super::{PyTls13RecordSession, py_derive_tls12_keys, py_expand_label};

    #[pymodule_export]
    use crate::tls::{
        ClientHello, DecryptedRecord, EncryptedRecordFramer, HandshakeMessage, HandshakeMessages,
        ServerHello, Tls12Keys, Tls12RecordCipher, Tls13RecordCipher, TrafficKeys,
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
        module.add("TlsRecordError", py.get_type::<super::TlsRecordError>())?;
        module.add(
            "AuthenticationError",
            py.get_type::<super::AuthenticationError>(),
        )?;

        // The protocol is a typing construct, so it is declared in Python
        let protocols = py.import("libfleasion._tls_protocols")?;
        module.add("RecordCipher", protocols.getattr("RecordCipher")?)?;
        return Ok(());
    }
}
