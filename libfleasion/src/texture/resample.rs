//! Image resizing that matches Pillow's `Image.resize` bit for bit, for the
//! filters and image modes Fleasion's texture tools used: float32 planes
//! (mode `F`) and 8-bit gray or RGBA images, with the box or bilinear filter
//!
//! Pillow resizes in two separable passes, weighting each output pixel's
//! source pixels in double precision. Float planes store each pass as
//! float32; 8-bit images use 22-bit fixed-point weights and round each pass
//! to bytes. RGBA images are resized with premultiplied alpha.

/// A resampling filter
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Filter {
    /// Averages the source pixels each output pixel covers
    Box,
    /// Weights source pixels by distance, widened when shrinking
    Bilinear,
}

impl Filter {
    fn support(self) -> f64 {
        match self {
            Self::Box => 0.5,
            Self::Bilinear => 1.0,
        }
    }

    fn weight(self, x: f64) -> f64 {
        match self {
            Self::Box => {
                if x > -0.5 && x <= 0.5 {
                    return 1.0;
                }
                return 0.0;
            }
            Self::Bilinear => {
                let x = x.abs();
                if x < 1.0 {
                    return 1.0 - x;
                }
                return 0.0;
            }
        }
    }
}

/// For each output position, the first source position it reads and its
/// weights, as Pillow's `precompute_coeffs` computes them
struct Coefficients {
    starts: Vec<usize>,
    weights: Vec<Vec<f64>>,
    /// The weights as Pillow's 8-bit passes use them: rounded 22-bit fixed point
    fixed: Vec<Vec<i32>>,
}

/// The fixed-point precision of Pillow's 8-bit passes
const FIXED_BITS: u32 = 22;

impl Coefficients {
    fn new(in_size: usize, out_size: usize, filter: Filter) -> Self {
        // Pillow takes the source span as a float32 box edge
        let scale = f64::from(in_size as f32) / out_size as f64;
        let filter_scale = if scale < 1.0 { 1.0 } else { scale };
        let support = filter.support() * filter_scale;
        let inverse_scale = 1.0 / filter_scale;

        let mut starts = Vec::with_capacity(out_size);
        let mut weights = Vec::with_capacity(out_size);
        for position in 0..out_size {
            let center = (position as f64 + 0.5) * scale;

            // C's int conversion truncates toward zero
            let start = ((center - support + 0.5) as i64).max(0);
            let end = ((center + support + 0.5) as i64).min(in_size as i64);

            let mut row: Vec<f64> = (0..(end - start).max(0))
                .map(|x| filter.weight(((x + start) as f64 - center + 0.5) * inverse_scale))
                .collect();
            let mut total = 0.0;
            for weight in &row {
                total += weight;
            }
            if total != 0.0 {
                for weight in &mut row {
                    *weight /= total;
                }
            }
            starts.push(start as usize);
            weights.push(row);
        }

        let unit = f64::from(1 << FIXED_BITS);
        let fixed = weights
            .iter()
            .map(|row| {
                row.iter()
                    .map(|&weight| {
                        if weight < 0.0 {
                            return (-0.5 + weight * unit) as i32;
                        }
                        return (0.5 + weight * unit) as i32;
                    })
                    .collect()
            })
            .collect();
        return Self {
            starts,
            weights,
            fixed,
        };
    }
}

/// Whether Pillow resizes horizontally before vertically. It goes vertical
/// first when the height shrinks by more than twice what the width does
fn horizontal_first(size: (usize, usize), new_size: (usize, usize)) -> bool {
    let shrink_x = size.0 as i64 - new_size.0 as i64;
    let shrink_y = size.1 as i64 - new_size.1 as i64;
    return !(shrink_y > 0 && shrink_y > shrink_x * 2);
}

/// A plane of `channels` interleaved values per pixel
struct Plane<T> {
    values: Vec<T>,
    width: usize,
    height: usize,
    channels: usize,
}

impl<T: Copy + Default> Plane<T> {
    /// One pass along rows when `horizontal`, else along columns, computing
    /// each output value from its source values with `weigh`
    fn pass(
        &self,
        coefficients: &Coefficients,
        horizontal: bool,
        mut weigh: impl FnMut(usize, &mut dyn FnMut(usize) -> T) -> T,
    ) -> Self {
        let size = coefficients.starts.len();
        let (width, height) = if horizontal {
            (size, self.height)
        } else {
            (self.width, size)
        };
        let channels = self.channels;
        let mut values = vec![T::default(); width * height * channels];
        for y in 0..height {
            for x in 0..width {
                let position = if horizontal { x } else { y };
                let start = coefficients.starts[position];
                for channel in 0..channels {
                    let mut source = |offset: usize| {
                        let (sx, sy) = if horizontal {
                            (start + offset, y)
                        } else {
                            (x, start + offset)
                        };
                        self.values[(sy * self.width + sx) * channels + channel]
                    };
                    values[(y * width + x) * channels + channel] = weigh(position, &mut source);
                }
            }
        }
        return Self {
            values,
            width,
            height,
            channels,
        };
    }

    /// Both passes, in Pillow's order, skipping one whose size is unchanged
    fn resize(
        self,
        new_size: (usize, usize),
        filter: Filter,
        mut weigh: impl FnMut(&Coefficients, usize, &mut dyn FnMut(usize) -> T) -> T,
    ) -> Vec<T> {
        let size = (self.width, self.height);
        let columns = Coefficients::new(size.0, new_size.0, filter);
        let rows = Coefficients::new(size.1, new_size.1, filter);
        let mut passes = [
            (new_size.0 != size.0, &columns, true),
            (new_size.1 != size.1, &rows, false),
        ];
        if !horizontal_first(size, new_size) {
            passes.reverse();
        }

        let mut plane = self;
        for (needed, coefficients, horizontal) in passes {
            if needed {
                plane = plane.pass(coefficients, horizontal, |position, source| {
                    weigh(coefficients, position, source)
                });
            }
        }
        return plane.values;
    }
}

/// Resize a plane of float32 values, as Pillow resizes a mode `F` image
pub fn resize_f32(
    values: &[f32],
    size: (usize, usize),
    new_size: (usize, usize),
    filter: Filter,
) -> Vec<f32> {
    if size == new_size {
        return values.to_vec();
    }
    let plane = Plane {
        values: values.to_vec(),
        width: size.0,
        height: size.1,
        channels: 1,
    };
    return plane.resize(new_size, filter, |coefficients, position, source| {
        let mut sum = 0.0;
        for (offset, weight) in coefficients.weights[position].iter().enumerate() {
            sum += f64::from(source(offset)) * weight;
        }
        sum as f32
    });
}

/// Resize interleaved 8-bit channels with Pillow's fixed-point passes
fn resize_u8(
    pixels: &[u8],
    size: (usize, usize),
    new_size: (usize, usize),
    channels: usize,
    filter: Filter,
) -> Vec<u8> {
    let plane = Plane {
        values: pixels.to_vec(),
        width: size.0,
        height: size.1,
        channels,
    };
    return plane.resize(new_size, filter, |coefficients, position, source| {
        let mut sum: i32 = 1 << (FIXED_BITS - 1);
        for (offset, weight) in coefficients.fixed[position].iter().enumerate() {
            sum += i32::from(source(offset)) * weight;
        }
        (sum >> FIXED_BITS).clamp(0, 255) as u8
    });
}

/// Resize an 8-bit gray image, as Pillow resizes a mode `L` image
pub fn resize_gray8(
    pixels: &[u8],
    size: (usize, usize),
    new_size: (usize, usize),
    filter: Filter,
) -> Vec<u8> {
    if size == new_size {
        return pixels.to_vec();
    }
    return resize_u8(pixels, size, new_size, 1, filter);
}

/// Resize an 8-bit RGBA image, as Pillow resizes a mode `RGBA` image:
/// premultiplied by alpha, then divided by it again
pub fn resize_rgba8(
    pixels: &[u8],
    size: (usize, usize),
    new_size: (usize, usize),
    filter: Filter,
) -> Vec<u8> {
    if size == new_size {
        return pixels.to_vec();
    }

    let mut premultiplied = pixels.to_vec();
    for pixel in premultiplied.as_chunks_mut::<4>().0 {
        let alpha = u32::from(pixel[3]);
        for channel in &mut pixel[..3] {
            let product = u32::from(*channel) * alpha + 128;
            *channel = (((product >> 8) + product) >> 8) as u8;
        }
    }

    let mut resized = resize_u8(&premultiplied, size, new_size, 4, filter);
    for pixel in resized.as_chunks_mut::<4>().0 {
        let alpha = u32::from(pixel[3]);
        if alpha != 0 && alpha != 255 {
            for channel in &mut pixel[..3] {
                *channel = (255 * u32::from(*channel) / alpha).min(255) as u8;
            }
        }
    }
    return resized;
}
