//! Rust checks of the texture area. Matching the Python tools it replaced
//! is checked from Python, in `tests/test_libfleasion_texture.py`

use super::image::{DEFAULT_ORM_SIZE, DEFAULT_ORM_TEXEL};
use super::ktx::{KTX1_MAGIC, KTX2_MAGIC, strip_prefix};
use super::mips::{MipmapMode, full_level_count, numpy_sum, rgba8_chain};
use super::resample::{Filter, resize_f32, resize_gray8};
use super::{
    Ktx2Info, MipChain, RgbaImage, TextureError, TextureMap, TexturePack, composite_orm,
    decode_image, decode_ktx, decode_texture_slot, image_to_ktx2, ktx2,
};
use crate::source::Source;

#[test]
fn strip_prefix_finds_wrapped_magic() {
    let wrapped = [b"WRAP".as_slice(), &KTX2_MAGIC, b"rest"].concat();
    assert_eq!(strip_prefix(&wrapped), Some(&wrapped[4..]));
    assert_eq!(strip_prefix(b"not a texture"), None);

    // Past the scan window, the magic is not looked for
    let far = [vec![0; 65], KTX1_MAGIC.to_vec()].concat();
    assert_eq!(strip_prefix(&far), None);
}

#[test]
fn mipmap_modes_follow_texture_names() {
    assert_eq!(
        MipmapMode::for_texture_name("Wall_Normal.png"),
        MipmapMode::Normal
    );
    assert_eq!(
        MipmapMode::for_texture_name("a\\b_ORM.png"),
        MipmapMode::Linear
    );
    assert_eq!(
        MipmapMode::for_texture_name("diffuse.png"),
        MipmapMode::Color
    );
    assert_eq!("linear".parse(), Ok(MipmapMode::Linear));
    assert!("sharp".parse::<MipmapMode>().is_err());
}

#[test]
fn full_chains_reach_one_pixel() {
    assert_eq!(full_level_count(1, 1), 1);
    assert_eq!(full_level_count(512, 128), 10);
    let image = RgbaImage::new(4, 1, vec![200; 16]).expect("image");
    let levels = rgba8_chain(&image, MipmapMode::Linear);
    assert_eq!(levels.iter().map(Vec::len).collect::<Vec<_>>(), [16, 8, 4]);
    assert!(levels.iter().flatten().all(|&byte| byte == 200));
}

#[test]
fn rgba8_ktx2_round_trips() {
    let image = RgbaImage::new(3, 2, (0..24).collect()).expect("image");
    let chain = image.mip_chain(MipmapMode::Color);
    assert_eq!(chain.levels(), rgba8_chain(&image, MipmapMode::Color));
    let file = chain.to_ktx2();
    assert_eq!(file, image.to_ktx2(MipmapMode::Color));
    assert_eq!(MipChain::read(&file), Ok(Some(chain.clone())));
    assert_eq!(chain.base(), image);
    assert_eq!(decode_ktx(&file), Ok(image));
}

#[test]
fn ktx2_levels_are_checked() {
    assert!(matches!(
        MipChain::new(1, 1, vec![vec![0; 3]]),
        Err(TextureError::Invalid(_))
    ));
    assert!(matches!(
        MipChain::new(1, 1, vec![vec![0; 4], vec![0; 4]]),
        Err(TextureError::Invalid(_))
    ));
    assert!(matches!(
        MipChain::new(1, 1, Vec::new()),
        Err(TextureError::Invalid(_))
    ));
}

#[test]
fn resizing_keeps_flat_images_flat() {
    let gray = resize_gray8(&[90; 35], (7, 5), (3, 2), Filter::Bilinear);
    assert_eq!(gray, [90; 6]);
    let float = resize_f32(&[0.25; 12], (4, 3), (2, 1), Filter::Box);
    assert_eq!(float, [0.25; 2]);
}

#[test]
fn images_resize_and_refuse_empty_sizes() -> Result<(), TextureError> {
    let image = RgbaImage::new(4, 2, [10, 20, 30, 255].repeat(8))?;
    let resized = image.resize(2, 1)?;
    assert_eq!(resized, RgbaImage::new(2, 1, [10, 20, 30, 255].repeat(2))?);
    assert_eq!(image.resize(4, 2)?, image);
    assert!(matches!(image.resize(0, 1), Err(TextureError::Invalid(_))));
    return Ok(());
}

#[test]
fn numpy_sum_sums_in_numpy_order() {
    // Exact for small integers, whatever the order
    let values: Vec<f32> = (1..=1000).map(|value| value as f32).collect();
    assert_eq!(numpy_sum(&values), 500_500.0);
    assert_eq!(numpy_sum(&[]), 0.0);
}

#[test]
fn not_ktx_is_reported() {
    assert_eq!(decode_ktx(b"plain bytes"), Err(TextureError::NotKtx));
}

#[cfg(windows)]
#[test]
fn libktx_is_looked_for_beside_this_binary() {
    let exe_directory = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(std::path::Path::to_path_buf));
    assert_eq!(super::libktx::module_directory(), exe_directory);
}

#[test]
fn texture_packs_list_their_maps_by_global_index() -> Result<(), TextureError> {
    let xml = b"<roblox>\n  <texturepack_version>2</texturepack_version>\n  <usage>0</usage>\n  \
        <Color>137786382916395</Color>\n  <orm>0</orm>\n  <Roughness>42</Roughness>\n</roblox>";
    let pack = TexturePack::read(xml)?;
    assert_eq!(pack.version, Some(2));
    let maps: Vec<_> = pack
        .entries
        .iter()
        .map(|entry| (entry.map, entry.slot))
        .collect();
    assert_eq!(
        maps,
        [
            (TextureMap::Color, 0),
            (TextureMap::Metalness, 1),
            (TextureMap::Roughness, 2)
        ]
    );
    assert_eq!(pack.asset_id(TextureMap::Color), Some(137_786_382_916_395));
    assert_eq!(pack.entries[1].asset_id, None);
    assert!(!pack.entries[1].is_channel);
    assert!(pack.entries[2].is_channel);
    assert_eq!(
        TextureMap::from_tag("{ns}BumpMap"),
        Some(TextureMap::Normal)
    );
    assert_eq!(TextureMap::Height.index(), 5);
    assert!(TexturePack::read(b"not xml at all <").is_err());
    return Ok(());
}

#[test]
fn ktx2_info_reads_the_header_and_pack_index() -> Result<(), TextureError> {
    let image = RgbaImage::new(4, 2, vec![255; 32])?;
    let encoded = image.to_ktx2(MipmapMode::Color);
    let info = Ktx2Info::read(&encoded)?;
    assert_eq!((info.width, info.height), (4, 2));
    assert_eq!(info.level_count, 3);
    assert_eq!(info.vk_format, ktx2::VK_FORMAT_R8G8B8A8_UNORM);
    assert_eq!(info.pack_index, None);
    assert!(matches!(
        Ktx2Info::read(b"not ktx"),
        Err(TextureError::NotKtx)
    ));
    return Ok(());
}

#[test]
fn images_and_ktx2_decode_alike() -> Result<(), TextureError> {
    let image = RgbaImage::new(2, 1, vec![10, 20, 30, 255, 40, 50, 60, 128])?;
    let png = image.to_png()?;
    assert_eq!(decode_image(&png)?, image);

    // A KTX2 texture, gzipped as the CDN may deliver it, decodes too
    let ktx2_file = image_to_ktx2(&png, MipmapMode::Color)?;
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    std::io::Write::write_all(&mut encoder, &ktx2_file).expect("gzip into memory");
    let wrapped = encoder.finish().expect("gzip into memory");
    assert_eq!(decode_image(&wrapped)?, image);
    assert!(matches!(
        decode_image(b"not an image"),
        Err(TextureError::Unsupported(_))
    ));
    return Ok(());
}

#[test]
fn orm_composites_replace_and_clear_channels() -> Result<(), TextureError> {
    let gray = RgbaImage::new(1, 1, vec![200, 0, 0, 255])?;
    let png = gray.to_png()?;
    let maps = [
        (TextureMap::Metalness, Some(Source::from(&png))),
        (TextureMap::Height, None),
    ];
    let file = composite_orm(None, &maps, None)?;
    let chain = MipChain::read(&file)?.expect("an RGBA8 KTX2 file");
    assert_eq!(
        (chain.width(), chain.height()),
        (DEFAULT_ORM_SIZE, DEFAULT_ORM_SIZE)
    );
    let levels = chain.levels();

    // Metalness comes from the resized image, height is cleared to neutral
    let [_, roughness, emissive, _] = DEFAULT_ORM_TEXEL;
    assert_eq!(&levels[0][..4], &[200, roughness, emissive, 128]);

    // The color and normal maps are not channels of the ORM texture
    let color = [(TextureMap::Color, None)];
    assert!(composite_orm(None, &color, None).is_err());
    assert!(composite_orm(None, &[], None).is_err());
    return Ok(());
}

/// A KTX2 file of one level, with the format and supercompression given
fn ktx2_file(
    vk_format: u32,
    (width, height): (u32, u32),
    supercompression: u32,
    level: &[u8],
    uncompressed: usize,
) -> Vec<u8> {
    let mut file = KTX2_MAGIC.to_vec();
    for field in [vk_format, 1, width, height, 0, 0, 1, 1, supercompression] {
        file.extend_from_slice(&field.to_le_bytes());
    }
    file.resize(80, 0);
    for field in [104, level.len(), uncompressed] {
        file.extend_from_slice(&(field as u64).to_le_bytes());
    }
    file.extend_from_slice(level);
    return file;
}

/// A Zstandard frame of zeros, in blocks that repeat one byte
fn zstd_zeros(size: usize) -> Vec<u8> {
    const BLOCK_SIZE: usize = 128 << 10;
    // The magic, no optional fields, then a window of one block
    let mut frame = vec![0x28, 0xb5, 0x2f, 0xfd, 0, 7 << 3];
    for start in (0..size).step_by(BLOCK_SIZE) {
        let length = BLOCK_SIZE.min(size - start);
        let is_last = start + length == size;
        let header = (length << 3 | 1 << 1 | usize::from(is_last)) as u32;
        frame.extend_from_slice(&header.to_le_bytes()[..3]);
        frame.push(0);
    }
    return frame;
}

#[test]
fn large_textures_of_other_formats_reach_their_decoder() {
    // Past what a BC level may decompress to. Decoding a real one this large
    // is slow, so a level too long for its texture shows who refuses it
    let size = (64 << 20) + 1;
    let etc2_rgba = 151;
    let file = ktx2_file(etc2_rgba, (4, 4), 2, &zstd_zeros(size), size);
    assert!(matches!(
        decode_texture_slot(&file),
        Err(TextureError::Unsupported(_))
    ));
}

#[test]
fn bc1_is_transparent_only_in_the_formats_with_alpha() -> Result<(), TextureError> {
    // The first color is not above the second, so index 3 is the fourth
    // color: black, and transparent where the format has alpha
    let block = [0, 0, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff];
    for (vk_format, alpha) in [(131, 255), (132, 255), (133, 0), (134, 0)] {
        let file = ktx2_file(vk_format, (4, 4), 0, &block, block.len());
        let image = decode_texture_slot(&file)?.expect("a texture");
        assert_eq!(image.pixels()[..4], [0, 0, 0, alpha], "format {vk_format}");
    }

    // BC3 in sRGB decodes as BC3 does
    let block: Vec<u8> = (0..16).collect();
    let decoded =
        |vk_format| decode_texture_slot(&ktx2_file(vk_format, (4, 4), 0, &block, block.len()));
    assert_eq!(decoded(138)?, decoded(137)?);

    // Every way to decode a texture reads these
    let bc1 = ktx2_file(131, (4, 4), 0, &[0; 8], 8);
    assert_eq!(Some(decode_ktx(&bc1)?), decode_texture_slot(&bc1)?);
    return Ok(());
}

#[test]
fn small_ktx2_files_do_not_ask_for_huge_images() {
    // Each declares more pixels than any texture of Roblox's has
    let etc2_rgb = 147;
    let bc1_rgb = 131;
    let basis = 0;
    for vk_format in [etc2_rgb, bc1_rgb, basis] {
        for size in [(13_376, 13_376), (8_196, 8_192), (1 << 26, 1)] {
            let file = ktx2_file(vk_format, size, 2, &zstd_zeros(1024), 1024);
            let Err(TextureError::Invalid(detail)) = decode_ktx(&file) else {
                panic!("format {vk_format} at {size:?} is refused by its size");
            };
            assert!(detail.contains("pixels"), "{detail}");
        }
    }

    // The images of an array, a cube and a volume all count
    for field in [28, 32, 36] {
        let mut file = ktx2_file(basis, (8_192, 8_192), 0, &[0; 16], 16);
        file[field..field + 4].copy_from_slice(&6_u32.to_le_bytes());
        assert!(matches!(decode_ktx(&file), Err(TextureError::Invalid(_))));
    }

    // So does what a level says it unpacks to
    let file = ktx2_file(basis, (4, 4), 2, &zstd_zeros(1024), 1 << 40);
    assert!(matches!(decode_ktx(&file), Err(TextureError::Invalid(_))));
}

#[test]
fn ktx1_files_hold_the_pixels_they_declare() {
    let mut file = KTX1_MAGIC.to_vec();
    file.resize(64, 0);
    file[28..32].copy_from_slice(&0x8d64_u32.to_le_bytes());
    file[36..40].copy_from_slice(&13_376_u32.to_le_bytes());
    file[40..44].copy_from_slice(&13_376_u32.to_le_bytes());
    file.extend_from_slice(&8_u32.to_le_bytes());
    file.extend_from_slice(&[0; 8]);
    assert!(matches!(decode_ktx(&file), Err(TextureError::Invalid(_))));
}
