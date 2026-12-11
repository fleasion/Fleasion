//! KTX and KTX2 containers: their magic, the short wrapper some Roblox
//! textures carry before it, and the header fields the decoders read

/// The identifier that opens every KTX 1 file
pub const KTX1_MAGIC: [u8; 12] = *b"\xabKTX 11\xbb\r\n\x1a\n";

/// The identifier that opens every KTX 2 file
pub const KTX2_MAGIC: [u8; 12] = *b"\xabKTX 20\xbb\r\n\x1a\n";

/// How far into the data a wrapped texture's magic may start
const PREFIX_SCAN_LIMIT: usize = 64;

/// The size of the fixed KTX2 header, where the level index starts
pub(crate) const KTX2_HEADER_SIZE: usize = 80;

/// The size of one KTX2 level index entry
pub(crate) const KTX2_LEVEL_ENTRY_SIZE: usize = 24;

/// The KTX or KTX2 data in `data`, without any short wrapper before it
///
/// Roblox's Linux and Sober texture assets can carry a few bytes before the
/// KTX header. A KTX 1 magic anywhere in the first 76 bytes wins over a KTX2
/// one.
pub fn strip_prefix(data: &[u8]) -> Option<&[u8]> {
    if data.len() < KTX1_MAGIC.len() {
        return None;
    }
    for magic in [KTX1_MAGIC, KTX2_MAGIC] {
        let window = &data[..data.len().min(PREFIX_SCAN_LIMIT + magic.len())];
        if let Some(offset) = memchr::memmem::find(window, &magic) {
            return Some(&data[offset..]);
        }
    }
    return None;
}

/// The little-endian `u32` at `offset`
pub(crate) fn u32_at(data: &[u8], offset: usize) -> Option<u32> {
    let bytes = data.get(offset..offset.checked_add(4)?)?;
    return Some(u32::from_le_bytes(bytes.try_into().ok()?));
}

/// The little-endian `u64` at `offset`
pub(crate) fn u64_at(data: &[u8], offset: usize) -> Option<u64> {
    let bytes = data.get(offset..offset.checked_add(8)?)?;
    return Some(u64::from_le_bytes(bytes.try_into().ok()?));
}

/// The bytes from `offset` for `length`, cut short at the end of `data`,
/// as a Python slice is
pub(crate) fn clamped_slice(data: &[u8], offset: u64, length: u64) -> &[u8] {
    let start = usize::try_from(offset)
        .unwrap_or(usize::MAX)
        .min(data.len());
    let end = usize::try_from(offset.saturating_add(length))
        .unwrap_or(usize::MAX)
        .min(data.len());
    return &data[start..end.max(start)];
}

/// The fields of a KTX2 header that the decoders read
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Ktx2Header {
    pub vk_format: u32,
    pub type_size: u32,
    pub width: u32,
    pub height: u32,
    pub depth: u32,
    pub layer_count: u32,
    pub face_count: u32,
    pub level_count: u32,
    pub supercompression: u32,
}

impl Ktx2Header {
    /// The header of KTX2 data, without checking its magic
    pub fn read(data: &[u8]) -> Option<Self> {
        let field = |index: usize| u32_at(data, 12 + 4 * index);
        return Some(Self {
            vk_format: field(0)?,
            type_size: field(1)?,
            width: field(2)?,
            height: field(3)?,
            depth: field(4)?,
            layer_count: field(5)?,
            face_count: field(6)?,
            level_count: field(7)?,
            supercompression: field(8)?,
        });
    }
}

/// One KTX2 level index entry
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Ktx2Level {
    pub offset: u64,
    pub byte_length: u64,
    pub uncompressed_length: u64,
}

impl Ktx2Level {
    /// Entry `index` of the level index
    pub fn read(data: &[u8], index: usize) -> Option<Self> {
        let start = KTX2_HEADER_SIZE.checked_add(KTX2_LEVEL_ENTRY_SIZE.checked_mul(index)?)?;
        return Some(Self {
            offset: u64_at(data, start)?,
            byte_length: u64_at(data, start + 8)?,
            uncompressed_length: u64_at(data, start + 16)?,
        });
    }
}

/// The value of the KTX2 key/value entry `key`, without trailing NULs
///
/// Stops at the first malformed entry, and skips entries without a key.
pub(crate) fn ktx2_value<'a>(data: &'a [u8], key: &[u8]) -> Option<&'a [u8]> {
    if data.len() < KTX2_HEADER_SIZE {
        return None;
    }
    let kvd_offset = usize::try_from(u32_at(data, 56)?).ok()?;
    let kvd_length = usize::try_from(u32_at(data, 60)?).ok()?;
    let kvd_end = kvd_offset.checked_add(kvd_length)?;
    if kvd_length == 0 || kvd_offset < KTX2_HEADER_SIZE || kvd_end > data.len() {
        return None;
    }

    let mut cursor = kvd_offset;
    while cursor + 4 <= kvd_end {
        let length = usize::try_from(u32_at(data, cursor)?).ok()?;
        cursor += 4;
        if length == 0 || cursor.checked_add(length)? > kvd_end {
            return None;
        }
        let entry = &data[cursor..cursor + length];
        cursor += length;
        cursor += cursor.wrapping_neg() % 4;

        // An entry without a key, or with an empty one, is skipped
        let Some(separator) = memchr::memchr(0, entry).filter(|&separator| separator > 0) else {
            continue;
        };
        if &entry[..separator] == key {
            let value = &entry[separator + 1..];
            let end = value
                .iter()
                .rposition(|&byte| byte != 0)
                .map_or(0, |last| last + 1);
            return Some(&value[..end]);
        }
    }
    return None;
}
