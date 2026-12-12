//! Packed material (ORM) textures for TexturePack slots: metalness in red,
//! roughness in green, emissive in blue and height in alpha
//!
//! Roblox does not mip roughness as an independent scalar. It filters it in
//! squared (perceptual) space and broadens it by the variance of the matching
//! tangent-space normal map, which this reproduces from Roblox's captures.

use super::mips::{channel, downsample_linear, norm3, numpy_sum, round_u8};
use super::resample::{Filter, resize_f32};
use super::{RgbaImage, TextureError};

/// How strongly normal variance broadens roughness between adjacent mips.
/// Roblox's captures fit a value very close to 1
pub const DEFAULT_ROUGHNESS_VARIANCE_SCALE: f32 = 1.0;

/// Names the way [`mip_chain`] filters an ORM texture. It changes whenever
/// the bytes written for the same inputs would, so caches of composites can
/// be keyed on it
pub const ORM_MIPS_VERSION: &[u8] = b"orm-mips-v2-normal-variance";

/// A plane of unit vectors, one per pixel, as separate x, y and z planes
struct Normals {
    components: [Vec<f32>; 3],
}

impl Normals {
    /// Normalize each pixel's vector in place; one too short to normalize
    /// becomes straight up
    fn normalized(mut components: [Vec<f32>; 3]) -> Self {
        for position in 0..components[0].len() {
            let vector = [
                components[0][position],
                components[1][position],
                components[2][position],
            ];
            let length = norm3(vector);
            let unit = if length > f32::EPSILON {
                vector.map(|component| component / length)
            } else {
                [0.0, 0.0, 1.0]
            };
            for (plane, value) in components.iter_mut().zip(unit) {
                plane[position] = value;
            }
        }
        return Self { components };
    }

    /// Unit vectors from an RGB normal map, or from Roblox's DXT5nm packing
    /// used by native Windows BC3 normals: R near 255, B near 0, G for Y and
    /// A for X
    fn from_rgba(rgba: &[u8]) -> Self {
        let plane = |index| channel(rgba, index, f32::from);
        let (red, green, blue, alpha) = (plane(0), plane(1), plane(2), plane(3));
        let is_dxt5nm = mean(&red) > 245.0
            && mean(&blue) < 10.0
            && std(&red) < 12.0
            && std(&blue) < 12.0
            && std(&alpha) > 0.5;

        let signed = |values: &[f32]| -> Vec<f32> {
            values.iter().map(|value| value / 127.5 - 1.0).collect()
        };
        if is_dxt5nm {
            let x = signed(&alpha);
            let y = signed(&green);
            let z = x
                .iter()
                .zip(&y)
                .map(|(x, y)| (1.0 - x * x - y * y).clamp(0.0, 1.0).sqrt())
                .collect();
            return Self::normalized([x, y, z]);
        }
        return Self::normalized([signed(&red), signed(&green), signed(&blue)]);
    }

    /// Bilinearly resample to a new size and renormalize
    fn resampled(&self, size: (usize, usize), new_size: (usize, usize)) -> Self {
        let resize = |plane: &Vec<f32>| resize_f32(plane, size, new_size, Filter::Bilinear);
        return Self::normalized(self.components.each_ref().map(resize));
    }
}

/// NumPy's float32 mean
fn mean(values: &[f32]) -> f32 {
    return numpy_sum(values) / values.len() as f32;
}

/// NumPy's float32 population standard deviation
fn std(values: &[f32]) -> f32 {
    let average = mean(values);
    let squares: Vec<f32> = values
        .iter()
        .map(|value| {
            let difference = value - average;
            difference * difference
        })
        .collect();
    return (numpy_sum(&squares) / values.len() as f32).sqrt();
}

/// A full ORM mip chain, level 0 first
///
/// Metalness, emissive and height are box-filtered level by level. Roughness
/// is accumulated in squared space, plus `roughness_variance_scale` times the
/// variance of the current normal level when a normal map of the same size
/// is given. Normal levels are resampled from its base and renormalized.
pub fn mip_chain(
    image: &RgbaImage,
    normal: Option<&RgbaImage>,
    roughness_variance_scale: f32,
) -> Result<Vec<Vec<u8>>, TextureError> {
    if roughness_variance_scale.is_nan() || roughness_variance_scale < 0.0 {
        return Err(TextureError::Invalid(
            "roughness variance scale must be non-negative".to_owned(),
        ));
    }
    let size = (image.width() as usize, image.height() as usize);
    let base_normals = match normal {
        Some(normal) if (normal.width(), normal.height()) != (image.width(), image.height()) => {
            return Err(TextureError::Invalid(
                "Normal base must match ORM dimensions".to_owned(),
            ));
        }
        Some(normal) => Some(Normals::from_rgba(normal.pixels())),
        None => None,
    };

    let mut levels = vec![image.pixels().to_vec()];
    let mut current_normals: Option<Normals> = None;
    let (mut width, mut height) = size;
    while width > 1 || height > 1 {
        let next_size = ((width / 2).max(1), (height / 2).max(1));
        let current = &levels[levels.len() - 1];
        let mut next = downsample_linear(current, (width, height), next_size);

        let roughness_squared = channel(current, 1, |value| {
            let roughness = f32::from(value) / 255.0;
            roughness * roughness
        });
        let mean_roughness_squared =
            resize_f32(&roughness_squared, (width, height), next_size, Filter::Box);

        // The variance of the current normal level, base or resampled
        let normals = current_normals.as_ref().or(base_normals.as_ref());
        let variance: Option<Vec<f32>> = normals.map(|normals| {
            let means = normals
                .components
                .each_ref()
                .map(|plane| resize_f32(plane, (width, height), next_size, Filter::Box));
            (0..means[0].len())
                .map(|position| {
                    let length_squared = means[0][position] * means[0][position]
                        + means[1][position] * means[1][position]
                        + means[2][position] * means[2][position];
                    (1.0 - length_squared).clamp(0.0, 1.0)
                })
                .collect()
        });

        for (position, pixel) in next.as_chunks_mut::<4>().0.iter_mut().enumerate() {
            let broadening = variance.as_ref().map_or(0.0, |variance| {
                roughness_variance_scale * variance[position]
            });
            let squared = (mean_roughness_squared[position] + broadening).clamp(0.0, 1.0);
            pixel[1] = round_u8(squared.sqrt() * 255.0);
        }

        levels.push(next);
        if let Some(base) = &base_normals {
            current_normals = Some(base.resampled(size, next_size));
        }
        (width, height) = next_size;
    }
    return Ok(levels);
}
