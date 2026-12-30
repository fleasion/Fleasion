//! Each format against data written by its reference implementation: liblz4
//! through cramjam, and Python's `compression.zstd` and `gzip`

use std::io::Read;

use super::{CompressionError, Format, gzip, lz4, payload_reader, unwrap, zstd};
use crate::source::Source;

const TEXT: &[u8] = b"Fleasion Fleasion Fleasion Fleasion caches Roblox assets.";

// liblz4, without and with a size prefix
const LZ4: &[u8] = b"\x9f\x46\x6c\x65\x61\x73\x69\x6f\x6e\x20\x09\x00\x08\xf0\x06\x63\x61\x63\x68\x65\x73\x20\x52\x6f\x62\x6c\x6f\x78\x20\x61\x73\x73\x65\x74\x73\x2e";
const LZ4_PREFIXED: &[u8] = b"\x39\x00\x00\x00\x9f\x46\x6c\x65\x61\x73\x69\x6f\x6e\x20\x09\x00\x08\xf0\x06\x63\x61\x63\x68\x65\x73\x20\x52\x6f\x62\x6c\x6f\x78\x20\x61\x73\x73\x65\x74\x73\x2e";

// A frame with a content size and a checksum, and one with neither
const ZSTD: &[u8] = b"\x28\xb5\x2f\xfd\x24\x39\x25\x01\x00\xf0\x46\x6c\x65\x61\x73\x69\x6f\x6e\x20\x63\x61\x63\x68\x65\x73\x20\x52\x6f\x62\x6c\x6f\x78\x20\x61\x73\x73\x65\x74\x73\x2e\x01\x00\x0c\xcb\x11\x4f\xa0\x85\x68";
const ZSTD_UNSIZED: &[u8] = b"\x28\xb5\x2f\xfd\x00\x00\x25\x01\x00\xf0\x46\x6c\x65\x61\x73\x69\x6f\x6e\x20\x63\x61\x63\x68\x65\x73\x20\x52\x6f\x62\x6c\x6f\x78\x20\x61\x73\x73\x65\x74\x73\x2e\x01\x00\x0c\xcb\x11";

const GZIP: &[u8] = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff\x73\xcb\x49\x4d\x2c\xce\xcc\xcf\x53\x70\xc3\xcd\x48\x4e\x4c\xce\x48\x2d\x56\x08\xca\x4f\xca\xc9\xaf\x50\x48\x2c\x2e\x4e\x2d\x29\xd6\x03\x00\x4a\xb0\x59\xd4\x39\x00\x00\x00";

fn is_malformed(result: Result<Vec<u8>, CompressionError>, expected: Format) -> bool {
    matches!(result, Err(CompressionError::Malformed { format, .. }) if format == expected)
}

// LZ4

#[test]
fn lz4_reads_liblz4_blocks() {
    assert_eq!(lz4::decompress_block(LZ4, TEXT.len()), Ok(TEXT.to_vec()));
    assert_eq!(
        lz4::decompress_size_prepended(LZ4_PREFIXED, 1024),
        Ok(TEXT.to_vec())
    );
}

#[test]
fn lz4_round_trips() {
    let repetitive = TEXT.repeat(500);
    let varied: Vec<u8> = (0..20_000u32).map(|i| (i * 7919 % 251) as u8).collect();
    for data in [&b""[..], b"x", TEXT, &repetitive, &varied] {
        let block = lz4::compress_block(data);
        assert_eq!(lz4::decompress_block(&block, data.len()), Ok(data.to_vec()));
    }
}

#[test]
fn lz4_requires_the_exact_size() {
    assert_eq!(
        lz4::decompress_block(LZ4, TEXT.len() + 1),
        Err(CompressionError::SizeMismatch {
            expected: TEXT.len() + 1,
            actual: TEXT.len(),
        })
    );
    assert!(is_malformed(
        lz4::decompress_block(LZ4, TEXT.len() - 1),
        Format::Lz4
    ));
}

#[test]
fn lz4_refuses_impossible_sizes_before_allocating() {
    assert!(is_malformed(
        lz4::decompress_block(LZ4, usize::MAX),
        Format::Lz4
    ));
    assert!(is_malformed(lz4::decompress_block(b"", 1), Format::Lz4));
}

#[test]
fn lz4_size_prefix_is_bounded() {
    assert_eq!(
        lz4::decompress_size_prepended(LZ4_PREFIXED, TEXT.len()),
        Ok(TEXT.to_vec())
    );
    assert_eq!(
        lz4::decompress_size_prepended(LZ4_PREFIXED, TEXT.len() - 1),
        Err(CompressionError::TooLarge {
            format: Format::Lz4,
            limit: TEXT.len() - 1,
        })
    );
    assert!(is_malformed(
        lz4::decompress_size_prepended(b"\x01", 1024),
        Format::Lz4
    ));
}

#[test]
fn lz4_rejects_corrupt_blocks() {
    // An offset pointing before the start of the output
    assert!(is_malformed(
        lz4::decompress_block(b"\x1f\x41\xff\xff", 40),
        Format::Lz4
    ));
}

// Zstandard

#[test]
fn zstd_reads_frames_with_and_without_a_content_size() {
    assert_eq!(zstd::decompress_frame(ZSTD, 1024), Ok(TEXT.to_vec()));
    assert_eq!(
        zstd::decompress_frame(ZSTD_UNSIZED, 1024),
        Ok(TEXT.to_vec())
    );
}

#[test]
fn zstd_ignores_bytes_after_the_first_frame() {
    let trailing = [ZSTD, b"trailing bytes"].concat();
    assert_eq!(zstd::decompress_frame(&trailing, 1024), Ok(TEXT.to_vec()));
}

#[test]
fn zstd_output_is_bounded() {
    assert_eq!(zstd::decompress_frame(ZSTD, TEXT.len()), Ok(TEXT.to_vec()));
    for frame in [ZSTD, ZSTD_UNSIZED] {
        assert_eq!(
            zstd::decompress_frame(frame, TEXT.len() - 1),
            Err(CompressionError::TooLarge {
                format: Format::Zstd,
                limit: TEXT.len() - 1,
            })
        );
    }
}

#[test]
fn zstd_rejects_truncated_and_corrupt_frames() {
    assert!(is_malformed(
        zstd::decompress_frame(&ZSTD[..ZSTD.len() - 8], 1024),
        Format::Zstd
    ));
    assert!(is_malformed(
        zstd::decompress_frame(b"", 1024),
        Format::Zstd
    ));
    assert!(is_malformed(
        zstd::decompress_frame(TEXT, 1024),
        Format::Zstd
    ));

    // A declared content size the data does not fill
    let mut resized = ZSTD.to_vec();
    resized[5] += 1;
    assert!(is_malformed(
        zstd::decompress_frame(&resized, 1024),
        Format::Zstd
    ));

    // A wrong checksum
    let mut corrupt = ZSTD.to_vec();
    if let Some(last) = corrupt.last_mut() {
        *last ^= 0xff;
    }
    assert!(is_malformed(
        zstd::decompress_frame(&corrupt, 1024),
        Format::Zstd
    ));
}

#[test]
fn payload_readers_report_a_damaged_zstandard_frame() {
    // Cut short in its header, an unknown window size, and a reserved block
    let mut oversized = ZSTD_UNSIZED.to_vec();
    oversized[5] = 0xff;
    let mut reserved = ZSTD.to_vec();
    reserved[6] |= 0b110;
    for frame in [&ZSTD[..5], &oversized, &reserved] {
        assert!(unwrap(frame, 1024).is_err());
        let mut reader = payload_reader(Source::Bytes(frame)).expect("in memory");
        let mut output = Vec::new();
        assert!(reader.read_to_end(&mut output).is_err(), "{frame:x?}");
        assert!(output.is_empty());
    }

    let mut reader = payload_reader(Source::Bytes(ZSTD)).expect("in memory");
    let mut output = Vec::new();
    assert!(reader.read_to_end(&mut output).is_ok());
    assert_eq!(output, TEXT);
}

// gzip

#[test]
fn gzip_reads_every_member() {
    assert_eq!(gzip::decompress(GZIP, 1024), Ok(TEXT.to_vec()));
    assert_eq!(
        gzip::decompress(&[GZIP, GZIP].concat(), 1024),
        Ok(TEXT.repeat(2))
    );
}

#[test]
fn gzip_output_is_bounded() {
    assert_eq!(gzip::decompress(GZIP, TEXT.len()), Ok(TEXT.to_vec()));
    assert_eq!(
        gzip::decompress(GZIP, TEXT.len() - 1),
        Err(CompressionError::TooLarge {
            format: Format::Gzip,
            limit: TEXT.len() - 1,
        })
    );
}

#[test]
fn gzip_rejects_truncated_data() {
    assert!(is_malformed(
        gzip::decompress(&GZIP[..GZIP.len() - 4], 1024),
        Format::Gzip
    ));
}

#[test]
fn gzip_passes_other_data_through() {
    assert_eq!(gzip::decompress_if_gzip(GZIP, 1024).as_deref(), Ok(TEXT));
    assert_eq!(gzip::decompress_if_gzip(TEXT, 1024).as_deref(), Ok(TEXT));
}

#[test]
fn unwrap_strips_cdn_metadata_and_decompresses() -> Result<(), CompressionError> {
    assert_eq!(unwrap(TEXT, 1 << 20)?, TEXT);
    assert_eq!(unwrap(GZIP, 1 << 20)?, TEXT);
    assert_eq!(unwrap(ZSTD, 1 << 20)?, TEXT);

    // A metadata header before a document, and before a compressed payload
    let document = b"RBXH\x10\0\0\0https://example\r\n<roblox!binary";
    assert_eq!(unwrap(document, 1 << 20)?, b"<roblox!binary".as_slice());
    let mut wrapped = b"RBXH metadata\r\n".to_vec();
    wrapped.extend_from_slice(ZSTD);
    assert_eq!(unwrap(&wrapped, 1 << 20)?, TEXT);

    // A header with no known payload after it is left alone
    assert_eq!(unwrap(b"RBXH only", 1 << 20)?, b"RBXH only".as_slice());
    assert!(unwrap(GZIP, 4).is_err());
    return Ok(());
}

#[test]
fn a_payload_is_not_cut_where_it_happens_to_look_like_gzip()
-> Result<(), Box<dyn std::error::Error>> {
    const HEADER: &[u8] = b"RBXH\x10\0\0\0https://example\r\n";

    // The same first bytes as gzip's, with the rest of a header or without
    let sound = [b"OggS\0sound".as_slice(), GZIP, b"\x1f\x8b\x08sound"].concat();
    let other = [b"other sound \x1f\x8b\x08".as_slice(), &[0xaa; 32]].concat();
    let whole = [HEADER, &other].concat();
    let cached = [HEADER, &sound].concat();
    assert_eq!(super::strip_metadata(&cached), sound);
    assert_eq!(super::strip_metadata(&whole), whole);

    // A real gzip payload is still found, in memory and in a file, past the
    // window a file is searched in
    let long = [HEADER, &vec![0; (64 << 10) - HEADER.len() - 5], GZIP].concat();
    assert_eq!(super::strip_metadata(&long), GZIP);
    let path = std::env::temp_dir().join(format!("libfleasion-strip-{}", std::process::id()));
    std::fs::write(&path, &long)?;
    let mut read = Vec::new();
    std::io::Read::read_to_end(&mut super::payload_reader((&path).into())?, &mut read)?;
    std::fs::remove_file(&path)?;
    assert_eq!(read, TEXT);
    return Ok(());
}

/// Data behind a metadata header whose fields give its place and size
fn cached(link: &str, http_headers: &str, payload: &[u8]) -> Vec<u8> {
    let mut file = b"RBXH".to_vec();
    file.extend_from_slice(&1_u32.to_le_bytes());
    file.extend_from_slice(&(link.len() as u32).to_le_bytes());
    file.extend_from_slice(link.as_bytes());
    file.push(1);
    let sizes = [200, http_headers.len(), 0, payload.len(), 0, 0];
    for field in sizes {
        file.extend_from_slice(&(field as u32).to_le_bytes());
    }
    file.extend_from_slice(http_headers.as_bytes());
    file.extend_from_slice(payload);
    return file;
}

#[test]
fn a_metadata_header_tells_where_its_payload_starts() -> Result<(), Box<dyn std::error::Error>> {
    // A song whose tag holds a cover picture, with a start no search looks for
    let song = [
        b"ID3\x04".as_slice(),
        b"\xff\xd8\xff\xe0 cover",
        b"\xff\xfbsound",
    ]
    .concat();
    let path = std::env::temp_dir().join(format!("libfleasion-cached-{}", std::process::id()));
    for (link, http_headers) in [
        ("", ""),
        ("https://example/asset", "content-type: audio/mpeg\r\n"),
        ("https://example/version 1", "server: <roblox\r\n"),
    ] {
        let file = cached(link, http_headers, &song);
        assert_eq!(super::strip_metadata(&file), song);
        assert_eq!(super::unwrap_prefix(&file, 1024), song.as_slice());

        // The start of a file is enough to find its payload
        let cut = &file[..file.len() - 4];
        assert_eq!(super::strip_metadata(cut), &song[..song.len() - 4]);

        std::fs::write(&path, &file)?;
        let mut read = Vec::new();
        payload_reader((&path).into())?.read_to_end(&mut read)?;
        std::fs::remove_file(&path)?;
        assert_eq!(read, song);
    }

    // A compressed payload is still unwrapped
    assert_eq!(unwrap(&cached("https://example", "", GZIP), 1 << 20)?, TEXT);

    // Without fields that add up, the payload is searched for
    let mut file = cached("https://example", "", b"<roblox!binary");
    file.extend_from_slice(b"more than the header says");
    assert!(super::strip_metadata(&file).starts_with(b"<roblox!binary"));
    return Ok(());
}
