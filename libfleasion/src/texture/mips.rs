//! Mip chains for RGBA8 textures, filtered the way Roblox's own TexturePack
//! textures are: color maps tagged Gamma2RGB in gamma-2 linear space, normal
//! maps as renormalized vectors resampled from the base level, and packed
//! linear maps such as heightmaps channel by channel with a box filter
//!
//! The arithmetic is float32 throughout, as NumPy did it for the Python tools
//! this replaced.

use std::fmt;
use std::path::Path;
use std::str::FromStr;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::resample::{Filter, resize_f32};
use super::{RgbaImage, TextureError};

/// How a texture's mips are filtered
#[cfg_attr(
    feature = "python",
    pyclass(
        module = "libfleasion.texture",
        frozen,
        eq,
        hash,
        from_py_object,
        rename_all = "UPPERCASE"
    )
)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum MipmapMode {
    /// Color: RGB in gamma-2 linear space, bilinear; alpha linear
    #[default]
    Color,
    /// Packed linear data: every channel box-filtered
    Linear,
    /// A tangent-space normal map: vectors resampled from the base level and
    /// renormalized; alpha bilinear
    Normal,
}

impl MipmapMode {
    /// The mode a texture's path or name calls for: normal maps by
    /// `normal`, linear data by its material names, color otherwise
    pub fn for_texture_name(name: impl AsRef<Path>) -> Self {
        let lowered = name
            .as_ref()
            .to_string_lossy()
            .to_lowercase()
            .replace('\\', "/");
        if lowered.contains("normal") {
            return Self::Normal;
        }
        let linear_markers = [
            "roughness",
            "metalness",
            "specular",
            "/orm",
            "_orm",
            "heightmap",
        ];
        if linear_markers.iter().any(|marker| lowered.contains(marker)) {
            return Self::Linear;
        }
        return Self::Color;
    }

    /// The mode's name: `color`, `linear` or `normal`
    pub const fn name(self) -> &'static str {
        match self {
            Self::Color => "color",
            Self::Linear => "linear",
            Self::Normal => "normal",
        }
    }
}

impl fmt::Display for MipmapMode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

impl FromStr for MipmapMode {
    type Err = TextureError;

    fn from_str(name: &str) -> Result<Self, Self::Err> {
        match name {
            "color" => Ok(Self::Color),
            "linear" => Ok(Self::Linear),
            "normal" => Ok(Self::Normal),
            _ => Err(TextureError::Invalid(format!(
                "unsupported mipmap mode: {name}"
            ))),
        }
    }
}

/// How many levels a full mip chain of a `width` by `height` texture has
pub fn full_level_count(width: u32, height: u32) -> usize {
    return (u32::BITS - width.max(height).leading_zeros()) as usize;
}

/// The size of mip level `level` of a `width` by `height` texture
pub fn level_size(width: u32, height: u32, level: usize) -> (u32, u32) {
    let shift = u32::try_from(level).unwrap_or(u32::MAX);
    let half = |side: u32| side.checked_shr(shift).unwrap_or(0).max(1);
    return (half(width), half(height));
}

/// Round to the nearest integer, ties to even, and clamp to a byte, as
/// `np.rint` then `np.clip` then `astype(np.uint8)`
pub(crate) fn round_u8(value: f32) -> u8 {
    value.round_ties_even().clamp(0.0, 255.0) as u8
}

/// NumPy's float32 pairwise sum, in its exact order, for matching its
/// `sum`, `mean` and `std` bit for bit
pub(crate) fn numpy_sum(values: &[f32]) -> f32 {
    const BLOCK: usize = 128;
    let n = values.len();
    if n < 8 {
        let mut sum = 0.0;
        for &value in values {
            sum += value;
        }
        return sum;
    }
    if n <= BLOCK {
        let mut partial = [0.0_f32; 8];
        partial.copy_from_slice(&values[..8]);
        let unrolled = n - n % 8;
        for chunk in values[8..unrolled].as_chunks::<8>().0 {
            for (sum, &value) in partial.iter_mut().zip(chunk) {
                *sum += value;
            }
        }
        let mut sum = ((partial[0] + partial[1]) + (partial[2] + partial[3]))
            + ((partial[4] + partial[5]) + (partial[6] + partial[7]));
        for &value in &values[unrolled..] {
            sum += value;
        }
        return sum;
    }
    let half = n / 2;
    let half = half - half % 8;
    return numpy_sum(&values[..half]) + numpy_sum(&values[half..]);
}

/// The length of a vector of three float32 components, as
/// `np.linalg.norm(axis=...)` computes it
pub(crate) fn norm3(vector: [f32; 3]) -> f32 {
    let [x, y, z] = vector;
    return (x * x + y * y + z * z).sqrt();
}

/// One channel of an RGBA image as float32, through `convert`
pub(crate) fn channel(pixels: &[u8], index: usize, convert: impl Fn(u8) -> f32) -> Vec<f32> {
    return pixels
        .as_chunks::<4>()
        .0
        .iter()
        .map(|pixel| convert(pixel[index]))
        .collect();
}

/// The levels after the base, each made from the one before by `next`
fn chain(
    base: &RgbaImage,
    mut next: impl FnMut(&[u8], (usize, usize), (usize, usize)) -> Vec<u8>,
) -> Vec<Vec<u8>> {
    let mut levels = vec![base.pixels().to_vec()];
    let (mut width, mut height) = (base.width() as usize, base.height() as usize);
    while width > 1 || height > 1 {
        let next_size = ((width / 2).max(1), (height / 2).max(1));
        let level = next(&levels[levels.len() - 1], (width, height), next_size);
        levels.push(level);
        (width, height) = next_size;
    }
    return levels;
}

/// A full RGBA8 mip chain, from the image itself as level 0 down to 1x1
pub fn rgba8_chain(image: &RgbaImage, mode: MipmapMode) -> Vec<Vec<u8>> {
    let base = image.pixels();
    let base_size = (image.width() as usize, image.height() as usize);
    return chain(image, |current, size, next_size| match mode {
        MipmapMode::Color => downsample_gamma2_color(current, size, next_size),
        MipmapMode::Linear => downsample_linear(current, size, next_size),
        MipmapMode::Normal => downsample_normal(base, base_size, next_size),
    });
}

/// Write `values` into channel `index` of `pixels`, rounded to bytes
fn set_channel(pixels: &mut [u8], index: usize, values: &[f32]) {
    for (pixel, &value) in pixels.as_chunks_mut::<4>().0.iter_mut().zip(values) {
        pixel[index] = round_u8(value);
    }
}

fn bilinear_alpha(rgba: &[u8], size: (usize, usize), next_size: (usize, usize)) -> Vec<f32> {
    let alpha = channel(rgba, 3, f32::from);
    return resize_f32(&alpha, size, next_size, Filter::Bilinear);
}

fn downsample_gamma2_color(
    rgba: &[u8],
    size: (usize, usize),
    next_size: (usize, usize),
) -> Vec<u8> {
    let mut output = vec![0; next_size.0 * next_size.1 * 4];
    for index in 0..3 {
        let linear = channel(rgba, index, |value| {
            let encoded = f32::from(value) / 255.0;
            encoded * encoded
        });
        let mut resized = resize_f32(&linear, size, next_size, Filter::Bilinear);
        for value in &mut resized {
            *value = value.clamp(0.0, 1.0).sqrt() * 255.0;
        }
        set_channel(&mut output, index, &resized);
    }
    set_channel(&mut output, 3, &bilinear_alpha(rgba, size, next_size));
    return output;
}

fn downsample_normal(rgba: &[u8], size: (usize, usize), next_size: (usize, usize)) -> Vec<u8> {
    let components: Vec<Vec<f32>> = (0..3)
        .map(|index| {
            let signed = channel(rgba, index, |value| f32::from(value) / 127.5 - 1.0);
            resize_f32(&signed, size, next_size, Filter::Bilinear)
        })
        .collect();

    let mut output = vec![0; next_size.0 * next_size.1 * 4];
    for (position, pixel) in output.as_chunks_mut::<4>().0.iter_mut().enumerate() {
        let mut vector = [
            components[0][position],
            components[1][position],
            components[2][position],
        ];
        let length = norm3(vector);
        if length > f32::EPSILON {
            for component in &mut vector {
                *component /= length;
            }
        }
        for (byte, component) in pixel.iter_mut().zip(vector) {
            *byte = round_u8((component + 1.0) * 127.5);
        }
    }
    set_channel(&mut output, 3, &bilinear_alpha(rgba, size, next_size));
    return output;
}

pub(crate) fn downsample_linear(
    rgba: &[u8],
    size: (usize, usize),
    next_size: (usize, usize),
) -> Vec<u8> {
    let mut output = vec![0; next_size.0 * next_size.1 * 4];
    for index in 0..4 {
        let values = channel(rgba, index, f32::from);
        let resized = resize_f32(&values, size, next_size, Filter::Box);
        set_channel(&mut output, index, &resized);
    }
    return output;
}
