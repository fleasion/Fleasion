use super::{AssetKind, classify, sniff};
use crate::compression::lz4;

/// Data gzip-compressed with flate2, as the CDN wraps assets
fn gzipped(data: &[u8]) -> Vec<u8> {
    use std::io::Write;

    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    encoder.write_all(data).expect("compress");
    return encoder.finish().expect("finish");
}

#[test]
fn magic_numbers_tell_binary_kinds() {
    let cases: [(&[u8], AssetKind); 12] = [
        (b"\x89PNG\r\n\x1a\n....", AssetKind::Png),
        (b"\xff\xd8\xff\xe0", AssetKind::Jpeg),
        (b"GIF89a", AssetKind::Gif),
        (b"RIFF\0\0\0\0WEBPVP8 ", AssetKind::Webp),
        (b"RIFF\0\0\0\0WAVEfmt ", AssetKind::Wav),
        (b"\xabKTX 20\xbb\r\n\x1a\n", AssetKind::Ktx2),
        (b"OggS\0", AssetKind::Ogg),
        (b"ID3\x04", AssetKind::Mp3),
        (b"OTTO", AssetKind::Otf),
        (b"version 4.00\n", AssetKind::Mesh),
        (b"<roblox!\x89\xff\x0d\x0a\x1a\x0a", AssetKind::Rbxm),
        (b"unrecognised", AssetKind::Unknown),
    ];
    for (data, kind) in cases {
        assert_eq!(classify(data), kind, "{data:?}");
    }
}

#[test]
fn xml_documents_are_models_or_texture_packs() {
    let model = b"<?xml version=\"1.0\"?>\n<roblox version=\"4\"><Item class=\"Part\"/></roblox>";
    let pack = b"<roblox>\n  <texturepack_version>2</texturepack_version>\n</roblox>";
    let old_pack = b"<roblox><Color>123</Color></roblox>";
    assert_eq!(classify(model), AssetKind::Rbxmx);
    assert_eq!(classify(pack), AssetKind::TexturePack);
    assert_eq!(classify(old_pack), AssetKind::TexturePack);
    assert_eq!(classify(b"<html><body/></html>"), AssetKind::Unknown);
    assert_eq!(classify(b"<roblox></roblox>"), AssetKind::Unknown);
}

#[test]
fn text_kinds_need_their_whole_shape() {
    assert_eq!(classify(b" {\"a\": [1, 2]}"), AssetKind::Json);
    assert_eq!(classify(b"{\"a\": "), AssetKind::Unknown);
    assert_eq!(classify(b"\xff\xfe{\0}\0"), AssetKind::Json);
    assert_eq!(classify(b"# comment\nv 0 0 0\nf 1 1 1\n"), AssetKind::Obj);
    assert_eq!(classify(b"# only a comment\n"), AssetKind::Unknown);
}

#[test]
fn wrappers_are_removed_from_the_payload_but_not_when_sniffing() {
    let mesh = b"version 4.00\nrest of the mesh";
    let wrapped = gzipped(mesh);
    assert_eq!(classify(&wrapped), AssetKind::Mesh);
    assert_eq!(sniff(&wrapped), AssetKind::Gzip);

    // A cut-off file still shows its payload's start
    assert_eq!(classify(&wrapped[..wrapped.len() / 2]), AssetKind::Mesh);

    let mut metadata = b"RBXH\x10\0\0\0https://c0.rbxcdn.com/abc".to_vec();
    metadata.extend_from_slice(mesh);
    assert_eq!(classify(&metadata), AssetKind::Mesh);

    // A song's cover picture isn't what the header says its payload is
    let song = b"ID3\x04 \xff\xd8\xff\xe0 cover, then sound";
    let mut cached = b"RBXH\x01\0\0\0".to_vec();
    cached.extend_from_slice(&[0; 17]);
    cached.extend_from_slice(&(song.len() as u32).to_le_bytes());
    cached.extend_from_slice(&[0; 8]);
    cached.extend_from_slice(song);
    assert_eq!(classify(&cached), AssetKind::Mp3);

    // LZ4 is never a wrapper
    assert_eq!(classify(&lz4::compress_block(mesh)), AssetKind::Unknown);
}

#[test]
fn files_are_read_only_at_their_start() {
    let dir = std::env::temp_dir().join(format!("libfleasion-asset-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("directory");
    let path = dir.join("large.json");
    let mut large = b"[".to_vec();
    large.extend(std::iter::repeat_n(b"1,".as_slice(), 400_000).flatten());
    large.extend_from_slice(b"1]");
    std::fs::write(&path, &large).expect("file");
    assert_eq!(classify(&path), AssetKind::Json);
    assert_eq!(classify(&dir.join("missing")), AssetKind::Unknown);
    std::fs::remove_dir_all(&dir).expect("cleanup");
}

#[test]
fn documents_are_models_or_places() {
    use crate::rbx::{Document, Variant, binary, xml};

    let mut model = Document::new();
    model.insert("Part", None).expect("part");
    assert_eq!(classify(&binary::encode(&model)), AssetKind::Rbxm);
    assert_eq!(classify(&xml::encode(&model)), AssetKind::Rbxmx);

    let mut place = Document::new();
    let workspace = place.insert("Workspace", None).expect("workspace");
    assert_eq!(classify(&binary::encode(&place)), AssetKind::Rbxl);
    assert_eq!(classify(&xml::encode(&place)), AssetKind::Rbxlx);
    assert_eq!(sniff(&binary::encode(&place)), AssetKind::Rbxl);
    assert!(AssetKind::Rbxlx.is_document() && AssetKind::Rbxlx.is_place());

    // Shared strings come before the instance lists, so a large one pushes
    // them past the start that is read. Pseudo-random bytes keep gzip from
    // shrinking it back under
    let mut state = 0x2545_f491_u32;
    let noise: Vec<u8> = (0..1_000_000)
        .map(|_| {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state as u8
        })
        .collect();
    place
        .get_mut(workspace)
        .expect("workspace")
        .properties
        .insert("Data".to_owned(), Variant::SharedString(noise.into()));
    let file = gzipped(&binary::encode(&place));
    assert!(file.len() > 512 * 1024);
    assert_eq!(classify(&file), AssetKind::Rbxl);

    let path = std::env::temp_dir().join(format!("libfleasion-place-{}.rbxl", std::process::id()));
    std::fs::write(&path, &file).expect("write");
    let kind = classify(path.as_path());
    std::fs::remove_file(&path).expect("remove");
    assert_eq!(kind, AssetKind::Rbxl);
}

#[test]
fn sniffing_reads_as_far_as_the_kind_needs() {
    use crate::rbx::{Document, Variant, binary};

    // Longer than the start that is read, and cut mid-document there
    let mut json = b"[".to_vec();
    json.extend(b"1,".repeat(60_000));
    json.extend_from_slice(b"1]");

    // The shared string pushes the instance lists past that start
    let mut place = Document::new();
    let workspace = place.insert("Workspace", None).expect("workspace");
    let noise: Vec<u8> = (0..200_000_u32)
        .map(|index| (index.wrapping_mul(0x9e37_79b1) >> 24) as u8)
        .collect();
    place
        .get_mut(workspace)
        .expect("workspace")
        .properties
        .insert("Data", Variant::SharedString(noise.into()));
    let place = binary::encode(&place);

    let path = std::env::temp_dir().join(format!("libfleasion-sniff-{}", std::process::id()));
    for (data, kind) in [(json, AssetKind::Json), (place, AssetKind::Rbxl)] {
        assert_eq!(sniff(&data), kind);
        std::fs::write(&path, &data).expect("write");
        let of_file = sniff(&path);
        std::fs::remove_file(&path).expect("remove");
        assert_eq!(of_file, kind);
    }
    assert_eq!(sniff(&path), AssetKind::Unknown);
}
