//! BC1 (DXT1) and BC3 (DXT5) block decoding, matching Pillow's `BcnDecode.c`,
//! which Fleasion's Python version decoded these through, except that BC1
//! without alpha is always opaque

use super::TextureError;

/// Expand an RGB565 color, as Pillow does
const fn rgb565(value: u16) -> [u8; 4] {
    let red = ((value & 0xf800) >> 8) as u8;
    let green = ((value & 0x07e0) >> 3) as u8;
    let blue = ((value & 0x001f) << 3) as u8;
    return [
        red | (red >> 5),
        green | (green >> 6),
        blue | (blue >> 5),
        0xff,
    ];
}

/// How a texture's blocks hold its pixels
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum BcLayout {
    /// BC1 without alpha, whose fourth color can be black
    Bc1Rgb,
    /// BC1 with one bit of alpha, whose fourth color can be transparent
    Bc1Rgba,
    /// BC3, with a block of alpha before each color block
    Bc3,
}

impl BcLayout {
    const fn block_size(self) -> usize {
        match self {
            Self::Bc1Rgb | Self::Bc1Rgba => 8,
            Self::Bc3 => 16,
        }
    }

    /// The size of the blocks that cover `width` by `height` pixels
    pub(super) fn data_size(self, width: usize, height: usize) -> usize {
        return width.div_ceil(4) * height.div_ceil(4) * self.block_size();
    }
}

/// Decode a BC1 color block into 16 pixels, row by row. BC3 always uses the
/// four-color palette
fn color_block(block: &[u8], layout: BcLayout) -> [[u8; 4]; 16] {
    let c0 = u16::from_le_bytes([block[0], block[1]]);
    let c1 = u16::from_le_bytes([block[2], block[3]]);
    let first = rgb565(c0);
    let second = rgb565(c1);
    let mix = |weight0: u16, weight1: u16, divisor: u16| {
        let channel = |index: usize| {
            ((weight0 * u16::from(first[index]) + weight1 * u16::from(second[index])) / divisor)
                as u8
        };
        [channel(0), channel(1), channel(2), 0xff]
    };

    let palette = if c0 > c1 || layout == BcLayout::Bc3 {
        [first, second, mix(2, 1, 3), mix(1, 2, 3)]
    } else {
        let alpha = if layout == BcLayout::Bc1Rgb { 0xff } else { 0 };
        [first, second, mix(1, 1, 2), [0, 0, 0, alpha]]
    };

    let mut pixels = [[0; 4]; 16];
    for (row, &lookup) in block[4..8].iter().enumerate() {
        for column in 0..4 {
            pixels[row * 4 + column] = palette[usize::from((lookup >> (2 * column)) & 3)];
        }
    }
    return pixels;
}

/// Decode a BC3 alpha block into the alpha of 16 pixels, row by row
fn alpha_block(block: &[u8], pixels: &mut [[u8; 4]; 16]) {
    let a0 = u16::from(block[0]);
    let a1 = u16::from(block[1]);
    let mut alphas = [block[0], block[1], 0, 0, 0, 0, 0, 0];
    if a0 > a1 {
        for step in 1..7 {
            alphas[step as usize + 1] = (((7 - step) * a0 + step * a1) / 7) as u8;
        }
    } else {
        for step in 1..5 {
            alphas[step as usize + 1] = (((5 - step) * a0 + step * a1) / 5) as u8;
        }
        alphas[7] = 0xff;
    }

    let lookups = [
        u32::from_le_bytes([block[2], block[3], block[4], 0]),
        u32::from_le_bytes([block[5], block[6], block[7], 0]),
    ];
    for (half, lookup) in lookups.into_iter().enumerate() {
        for n in 0..8 {
            pixels[half * 8 + n][3] = alphas[((lookup >> (3 * n)) & 7) as usize];
        }
    }
}

/// Decode `width` by `height` pixels of BC1 or BC3 blocks into RGBA. Blocks
/// past the image's edges are cropped, and extra data is ignored; too little
/// data is an error, as Pillow treats it
pub(super) fn decode(
    data: &[u8],
    width: usize,
    height: usize,
    layout: BcLayout,
) -> Result<Vec<u8>, TextureError> {
    let blocks_wide = width.div_ceil(4);
    let needed = layout.data_size(width, height);
    if data.len() < needed {
        return Err(TextureError::Invalid(format!(
            "BC data is truncated: {} of {needed} bytes",
            data.len()
        )));
    }

    let mut rgba = vec![0; width * height * 4];
    for (index, block) in data[..needed].chunks_exact(layout.block_size()).enumerate() {
        let pixels = if layout == BcLayout::Bc3 {
            let mut pixels = color_block(&block[8..], layout);
            alpha_block(&block[..8], &mut pixels);
            pixels
        } else {
            color_block(block, layout)
        };

        let left = (index % blocks_wide) * 4;
        let top = (index / blocks_wide) * 4;
        for (n, pixel) in pixels.iter().enumerate() {
            let (x, y) = (left + n % 4, top + n / 4);
            if x < width && y < height {
                let offset = (y * width + x) * 4;
                rgba[offset..offset + 4].copy_from_slice(pixel);
            }
        }
    }
    return Ok(rgba);
}
