//! Rust checks of the texture area. Matching the Python tools it replaced
//! is checked from Python, in `tests/test_libfleasion_texture.py`

use super::ktx::{KTX1_MAGIC, KTX2_MAGIC, strip_prefix};
use super::mips::{MipmapMode, full_level_count, numpy_sum, rgba8_chain};
use super::resample::{Filter, resize_f32, resize_gray8};
use super::{RgbaImage, TextureError, decode_ktx, ktx2};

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
    let levels = rgba8_chain(&image, MipmapMode::Color);
    let file = ktx2::encode_rgba8(&levels, 3, 2).expect("encode");
    assert_eq!(ktx2::read_rgba8(&file), Ok(Some((levels, 3, 2))));
    assert_eq!(decode_ktx(&file), Ok(image));
}

#[test]
fn ktx2_levels_are_checked() {
    assert!(matches!(
        ktx2::encode_rgba8(&[vec![0; 3]], 1, 1),
        Err(TextureError::Invalid(_))
    ));
    assert!(matches!(
        ktx2::encode_rgba8(&[vec![0; 4], vec![0; 4]], 1, 1),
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
