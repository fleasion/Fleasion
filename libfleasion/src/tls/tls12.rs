//! TLS 1.2 AEAD records keyed from a known session master secret

use pyo3::prelude::*;

use super::{
    AeadKind, CONTENT_ALERT, CONTENT_APPLICATION, CONTENT_HANDSHAKE, HEADER_SIZE, HashAlgorithm,
    LEGACY_VERSION, MAX_PLAINTEXT, NONCE_SIZE, RecordAead, TAG_SIZE, TlsError, invalid,
    record_header,
};

/// Every TLS 1.2 cipher suite these records support, all AES-GCM
pub const TLS12_SUITES: (u16, u16, u16, u16, u16, u16, u16, u16) = (
    0x009C, 0x009D, 0x009E, 0x009F, 0xC02B, 0xC02C, 0xC02F, 0xC030,
);

const MASTER_SECRET_SIZE: usize = 48;
const RANDOM_SIZE: usize = 32;
const FIXED_IV_SIZE: usize = 4;
const EXPLICIT_NONCE_SIZE: usize = 8;

/// The PRF hash and AES-GCM variant of a TLS 1.2 suite
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Tls12Suite {
    id: u16,
    hash: HashAlgorithm,
    aead: AeadKind,
}

impl Tls12Suite {
    fn from_id(id: u16) -> Result<Self, TlsError> {
        let (hash, aead) = match id {
            0x009C | 0x009E | 0xC02B | 0xC02F => (HashAlgorithm::Sha256, AeadKind::Aes128Gcm),
            0x009D | 0x009F | 0xC02C | 0xC030 => (HashAlgorithm::Sha384, AeadKind::Aes256Gcm),
            _ => {
                return Err(TlsError::Invalid(format!(
                    "unsupported TLS 1.2 cipher suite 0x{id:04x}"
                )));
            }
        };
        return Ok(Self { id, hash, aead });
    }
}

/// The RFC 5246 P_hash PRF
fn prf(hash: HashAlgorithm, secret: &[u8], label: &[u8], seed: &[u8], length: usize) -> Vec<u8> {
    let data = [label, seed].concat();
    let mut a = data.clone();
    let mut output = Vec::with_capacity(length);
    while output.len() < length {
        a = hash.hmac(secret, &[&a]);
        output.extend(hash.hmac(secret, &[&a, &data]));
    }
    output.truncate(length);
    return output;
}

/// Client and server write keys, then client and server fixed write IVs
pub type Tls12Keys = (Vec<u8>, Vec<u8>, Vec<u8>, Vec<u8>);

/// The client and server write keys, then their 4-byte fixed write IVs, from
/// a 48-byte master secret and the two 32-byte hello randoms
#[pyfunction]
pub fn derive_tls12_keys(
    master: &[u8],
    cipher: u16,
    client_random: &[u8],
    server_random: &[u8],
) -> Result<Tls12Keys, TlsError> {
    let suite = Tls12Suite::from_id(cipher)?;
    if master.len() != MASTER_SECRET_SIZE
        || client_random.len() != RANDOM_SIZE
        || server_random.len() != RANDOM_SIZE
    {
        return Err(invalid(
            "TLS 1.2 master secret and hello randoms have invalid lengths",
        ));
    }
    let key_size = suite.aead.key_size();
    let seed = [server_random, client_random].concat();
    let block = prf(
        suite.hash,
        master,
        b"key expansion",
        &seed,
        2 * (key_size + FIXED_IV_SIZE),
    );
    let (client_key, rest) = block.split_at(key_size);
    let (server_key, rest) = rest.split_at(key_size);
    let (client_iv, server_iv) = rest.split_at(FIXED_IV_SIZE);
    return Ok((
        client_key.to_vec(),
        server_key.to_vec(),
        client_iv.to_vec(),
        server_iv.to_vec(),
    ));
}

const fn tls12_content_type(content_type: u8) -> bool {
    matches!(
        content_type,
        CONTENT_ALERT | CONTENT_HANDSHAKE | CONTENT_APPLICATION
    )
}

/// One direction of TLS 1.2 AES-GCM records, with its own sequence number
///
/// Outgoing records use explicit nonces from a random starting point, so
/// forwarding changed plaintext never reuses the original sender's nonces.
#[pyclass(name = "TLS12RecordCipher", module = "libfleasion.tls")]
pub struct Tls12RecordCipher {
    suite: Tls12Suite,
    aead: RecordAead,
    iv: [u8; FIXED_IV_SIZE],
    /// The sequence number of the next record
    #[pyo3(get, set)]
    pub sequence: u64,
    exhausted: bool,
    next_explicit_nonce: u64,
}

#[pymethods]
impl Tls12RecordCipher {
    /// A direction from its write key and fixed IV, for the cipher suite with
    /// this IANA number, continuing from `sequence`
    #[new]
    #[pyo3(signature = (key, iv, cipher, *, sequence = 0))]
    pub fn new(key: &[u8], iv: &[u8], cipher: u16, sequence: u64) -> Result<Self, TlsError> {
        let suite = Tls12Suite::from_id(cipher)?;
        let fixed: [u8; FIXED_IV_SIZE] = iv
            .try_into()
            .ok()
            .filter(|_| key.len() == suite.aead.key_size())
            .ok_or_else(|| {
                invalid("TLS 1.2 traffic key/IV lengths do not match the negotiated suite")
            })?;
        let start = getrandom::u64()
            .map_err(|_| invalid("No randomness is available for TLS 1.2 explicit nonces"))?;
        return Ok(Self {
            suite,
            aead: RecordAead::new(suite.aead, key)?,
            iv: fixed,
            sequence,
            exhausted: false,
            next_explicit_nonce: start,
        });
    }

    /// The IANA number of the cipher suite
    #[getter]
    pub fn cipher(&self) -> u16 {
        self.suite.id
    }

    /// Authenticate one record and advance the sequence number, returning
    /// its content type and plaintext
    pub fn decrypt(&mut self, record: &[u8]) -> Result<(u8, Vec<u8>), TlsError> {
        self.check_sequence()?;
        if record.len() < HEADER_SIZE
            || record[1..3] != LEGACY_VERSION
            || !tls12_content_type(record[0])
        {
            return Err(TlsError::Record("Invalid TLS 1.2 encrypted record header"));
        }
        if usize::from(u16::from_be_bytes([record[3], record[4]])) != record.len() - HEADER_SIZE {
            return Err(TlsError::Record(
                "TLS 1.2 encrypted record length is inconsistent",
            ));
        }
        let payload = &record[HEADER_SIZE..];
        if payload.len() < EXPLICIT_NONCE_SIZE + TAG_SIZE {
            return Err(TlsError::Record("Truncated TLS 1.2 AEAD ciphertext"));
        }
        let (explicit, encrypted) = payload.split_at(EXPLICIT_NONCE_SIZE);
        let content_type = record[0];
        let aad = self.aad(content_type, encrypted.len() - TAG_SIZE);
        let plaintext = self.aead.open(self.nonce(explicit), &aad, encrypted)?;
        self.advance();
        return Ok((content_type, plaintext));
    }

    /// Encrypt one record with a fresh explicit nonce. TLS 1.2 records carry
    /// no padding, so `padding` must be zero
    #[pyo3(signature = (content, content_type = CONTENT_APPLICATION, padding = 0))]
    pub fn encrypt(
        &mut self,
        content: &[u8],
        content_type: u8,
        padding: usize,
    ) -> Result<Vec<u8>, TlsError> {
        self.check_sequence()?;
        if padding != 0 || content.len() > MAX_PLAINTEXT || !tls12_content_type(content_type) {
            return Err(TlsError::Record(
                "Invalid TLS 1.2 record content, type or padding",
            ));
        }
        if self.next_explicit_nonce == u64::MAX {
            return Err(TlsError::Record("TLS 1.2 explicit nonce space exhausted"));
        }
        let explicit = self.next_explicit_nonce.to_be_bytes();
        self.next_explicit_nonce += 1;
        let aad = self.aad(content_type, content.len());
        let encrypted = self.aead.seal(self.nonce(&explicit), &aad, content)?;
        let header = record_header(content_type, EXPLICIT_NONCE_SIZE + encrypted.len())?;
        self.advance();
        return Ok([header.as_slice(), &explicit, &encrypted].concat());
    }
}

impl Tls12RecordCipher {
    fn check_sequence(&self) -> Result<(), TlsError> {
        if self.exhausted {
            return Err(TlsError::Record("TLS 1.2 record sequence number exhausted"));
        }
        return Ok(());
    }

    fn advance(&mut self) {
        match self.sequence.checked_add(1) {
            Some(next) => self.sequence = next,
            None => self.exhausted = true,
        }
    }

    /// The fixed IV followed by the record's explicit nonce
    fn nonce(&self, explicit: &[u8]) -> [u8; NONCE_SIZE] {
        let mut nonce = [0; NONCE_SIZE];
        nonce[..FIXED_IV_SIZE].copy_from_slice(&self.iv);
        nonce[FIXED_IV_SIZE..].copy_from_slice(explicit);
        return nonce;
    }

    /// Sequence number, content type, version and plaintext length
    fn aad(&self, content_type: u8, length: usize) -> Vec<u8> {
        let mut aad = self.sequence.to_be_bytes().to_vec();
        aad.push(content_type);
        aad.extend_from_slice(&LEGACY_VERSION);
        aad.extend_from_slice(&u16::try_from(length).unwrap_or(u16::MAX).to_be_bytes());
        return aad;
    }
}
