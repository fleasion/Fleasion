//! ETC1, ETC2 and EAC block decoding, a port of the decoder in BloxDump by
//! EmK530 (<https://github.com/EmK530/BloxDump>) by way of Fleasion's Python
//! version, whose output it matches exactly
//!
//! Images are decoded at their size padded to whole 4x4 blocks. Blocks past
//! the end of the data decode as if their missing bytes were leading zeros,
//! as the Python version read them.

/// Modifier tables for Individual and Differential mode
const REMAP_OPAQUE: [[i32; 4]; 8] = [
    [2, 8, -2, -8],
    [5, 17, -5, -17],
    [9, 29, -9, -29],
    [13, 42, -13, -42],
    [18, 60, -18, -60],
    [24, 80, -24, -80],
    [33, 106, -33, -106],
    [47, 183, -47, -183],
];
const REMAP_TRANSPARENT: [[i32; 4]; 8] = [
    [0, 8, 0, -8],
    [0, 17, 0, -17],
    [0, 29, 0, -29],
    [0, 42, 0, -42],
    [0, 60, 0, -60],
    [0, 80, 0, -80],
    [0, 106, 0, -106],
    [0, 183, 0, -183],
];

/// Distance table for T and H mode
const DISTANCES: [i32; 8] = [3, 6, 11, 16, 23, 31, 41, 64];

/// EAC modifier table
const EAC_MODIFIERS: [[i32; 8]; 16] = [
    [-3, -6, -9, -15, 2, 5, 8, 14],
    [-3, -7, -10, -13, 2, 6, 9, 12],
    [-2, -5, -8, -13, 1, 4, 7, 12],
    [-2, -4, -6, -13, 1, 3, 5, 12],
    [-3, -6, -8, -12, 2, 5, 7, 11],
    [-3, -7, -9, -11, 2, 6, 8, 10],
    [-4, -7, -8, -11, 3, 6, 7, 10],
    [-3, -5, -8, -11, 2, 4, 7, 10],
    [-2, -6, -8, -10, 1, 5, 7, 9],
    [-2, -5, -8, -10, 1, 4, 7, 9],
    [-2, -4, -8, -10, 1, 3, 7, 9],
    [-2, -5, -7, -10, 1, 4, 6, 9],
    [-3, -4, -7, -10, 2, 3, 6, 9],
    [-1, -2, -3, -10, 0, 1, 2, 9],
    [-4, -6, -8, -9, 3, 5, 7, 8],
    [-3, -5, -7, -9, 2, 4, 6, 8],
];

/// How an ETC color block's pixels are written
#[derive(Clone, Copy)]
struct Target {
    /// Byte offset of the block's top-left pixel
    offset: usize,
    /// Bytes per image row
    pitch: usize,
}

/// A block's bytes read big-endian, with fewer than 8 bytes read as if the
/// missing ones led
fn block_value(bytes: &[u8]) -> u64 {
    return bytes
        .iter()
        .take(8)
        .fold(0, |value, &byte| value << 8 | u64::from(byte));
}

/// The bits of `block` from `shift` under `mask`
const fn bits(block: u64, shift: u32, mask: u64) -> i32 {
    ((block >> shift) & mask) as i32
}

const fn extend_sign(value: i32, width: u32) -> i32 {
    let mask = (1 << width) - 1;
    let value = value & mask;
    if value & (1 << (width - 1)) != 0 {
        return value - (1 << width);
    }
    return value;
}

const fn clamp255(value: i32) -> u8 {
    if value < 0 {
        return 0;
    }
    if value > 255 {
        return 255;
    }
    return value as u8;
}

/// A pixel's 2-bit index: its MSB from bit `k + 16`, its LSB from bit `k`
const fn pixel_index(block: u64, k: u32) -> usize {
    ((((block >> (k + 16)) & 1) << 1) | ((block >> k) & 1)) as usize
}

fn put(dest: &mut [u8], offset: usize, pixel: [u8; 4]) {
    dest[offset..offset + 4].copy_from_slice(&pixel);
}

/// Individual or Differential mode: two 2x4 or 4x2 subblocks
fn legacy(block: u64, base: [[i32; 3]; 2], dest: &mut [u8], target: Target, opaque: bool) {
    let remap = if opaque {
        &REMAP_OPAQUE
    } else {
        &REMAP_TRANSPARENT
    };
    let flip = block & 0x1_0000_0000 != 0;
    let code_words = [bits(block, 37, 0x7) as usize, bits(block, 34, 0x7) as usize];

    for i in 0..2 {
        for j in 0..4 {
            // The first coordinate is the row in the image, the second the column
            let positions = if flip {
                [(i, j), (i + 2, j)]
            } else {
                [(j, i), (j, i + 2)]
            };
            for (half, (row, column)) in positions.into_iter().enumerate() {
                let index = pixel_index(block, (row + column * 4) as u32);
                let offset = target.offset + row * target.pitch + column * 4;
                if opaque || index != 2 {
                    let modifier = remap[code_words[half]][index];
                    let [red, green, blue] = base[half];
                    put(
                        dest,
                        offset,
                        [
                            clamp255(red + modifier),
                            clamp255(green + modifier),
                            clamp255(blue + modifier),
                            0xff,
                        ],
                    );
                } else {
                    put(dest, offset, [0; 4]);
                }
            }
        }
    }
}

/// T mode, when `t_mode`, or H mode: two colors and a distance
fn t_or_h(block: u64, t_mode: bool, dest: &mut [u8], target: Target, opaque: bool) {
    let (mut colors, distance_bits) = if t_mode {
        let red0 = (bits(block, 59, 0x3) << 2) | bits(block, 56, 0x3);
        let colors = [
            [red0, bits(block, 52, 0xf), bits(block, 48, 0xf)],
            [
                bits(block, 44, 0xf),
                bits(block, 40, 0xf),
                bits(block, 36, 0xf),
            ],
        ];
        (colors, [bits(block, 34, 0x3), bits(block, 32, 0x1)])
    } else {
        let green0 = (bits(block, 56, 0x7) << 1) | bits(block, 52, 0x1);
        let blue0 = (bits(block, 51, 0x1) << 3) | bits(block, 47, 0x7);
        let colors = [
            [bits(block, 59, 0xf), green0, blue0],
            [
                bits(block, 43, 0xf),
                bits(block, 39, 0xf),
                bits(block, 35, 0xf),
            ],
        ];
        (colors, [bits(block, 34, 0x1), bits(block, 32, 0x1)])
    };
    for channel in colors.iter_mut().flatten() {
        *channel = (*channel << 4) | *channel;
    }
    let [[red0, green0, blue0], [red1, green1, blue1]] = colors;
    let shifted = |color: [i32; 3], offset: i32| {
        [
            clamp255(color[0] + offset),
            clamp255(color[1] + offset),
            clamp255(color[2] + offset),
            0xff,
        ]
    };

    let [da, db] = distance_bits;
    let paint: [[u8; 4]; 4] = if t_mode {
        let distance = DISTANCES[((da << 1) | db) as usize];
        [
            [clamp255(red0), clamp255(green0), clamp255(blue0), 0xff],
            shifted(colors[1], distance),
            [clamp255(red1), clamp255(green1), clamp255(blue1), 0xff],
            shifted(colors[1], -distance),
        ]
    } else {
        let first = (red0 << 16) | (green0 << 8) | blue0;
        let second = (red1 << 16) | (green1 << 8) | blue1;
        let distance = DISTANCES[(i32::from(first >= second) | (da << 2) | (db << 1)) as usize];
        [
            shifted(colors[0], distance),
            shifted(colors[0], -distance),
            shifted(colors[1], distance),
            shifted(colors[1], -distance),
        ]
    };

    for row in 0..4 {
        for column in 0..4 {
            let index = pixel_index(block, (row + column * 4) as u32);
            let offset = target.offset + row * target.pitch + column * 4;
            if opaque || index != 2 {
                put(dest, offset, paint[index]);
            } else {
                put(dest, offset, [0; 4]);
            }
        }
    }
}

/// Planar mode: a gradient from three colors
fn planar(block: u64, dest: &mut [u8], target: Target) {
    let expand6 = |value: i32| (value << 2) | (value >> 4);
    let expand7 = |value: i32| (value << 1) | (value >> 6);

    let red_o = expand6(bits(block, 57, 0x3f));
    let green_o = expand7((bits(block, 56, 0x1) << 6) | bits(block, 49, 0x3f));
    let blue_o =
        expand6((bits(block, 48, 0x1) << 5) | (bits(block, 43, 0x3) << 3) | bits(block, 39, 0x7));
    let red_h = expand6((bits(block, 34, 0x1f) << 1) | bits(block, 32, 0x1));
    let green_h = expand7(bits(block, 25, 0x7f));
    let blue_h = expand6(bits(block, 19, 0x3f));
    let red_v = expand6(bits(block, 13, 0x3f));
    let green_v = expand7(bits(block, 6, 0x7f));
    let blue_v = expand6(bits(block, 0, 0x3f));

    let gradient = |x: i32, y: i32, origin: i32, horizontal: i32, vertical: i32| {
        clamp255((x * (horizontal - origin) + y * (vertical - origin) + (origin << 2) + 2) >> 2)
    };
    for y in 0..4 {
        for x in 0..4 {
            let offset = target.offset + y as usize * target.pitch + x as usize * 4;
            put(
                dest,
                offset,
                [
                    gradient(x, y, red_o, red_h, red_v),
                    gradient(x, y, green_o, green_h, green_v),
                    gradient(x, y, blue_o, blue_h, blue_v),
                    0xff,
                ],
            );
        }
    }
}

/// Decode one ETC1 or ETC2 color block, with punch-through alpha or without
fn color_block(bytes: &[u8], dest: &mut [u8], target: Target, punchthrough: bool) {
    let block = block_value(bytes);
    let diff_bit = block & 0x2_0000_0000 != 0;
    let opaque = !punchthrough || diff_bit;

    if !punchthrough && !diff_bit {
        // Individual mode
        let nibble = |shift| {
            let value = bits(block, shift, 0xf);
            (value << 4) | value
        };
        let base = [
            [nibble(60), nibble(52), nibble(44)],
            [nibble(56), nibble(48), nibble(40)],
        ];
        legacy(block, base, dest, target, opaque);
        return;
    }

    // Differential, T, H or Planar mode
    let red0 = bits(block, 59, 0x1f);
    let green0 = bits(block, 51, 0x1f);
    let blue0 = bits(block, 43, 0x1f);
    let red1 = red0 + extend_sign(bits(block, 56, 0x7), 3);
    let green1 = green0 + extend_sign(bits(block, 48, 0x7), 3);
    let blue1 = blue0 + extend_sign(bits(block, 40, 0x7), 3);

    if !(0..=31).contains(&red1) {
        t_or_h(block, true, dest, target, opaque);
    } else if !(0..=31).contains(&green1) {
        t_or_h(block, false, dest, target, opaque);
    } else if !(0..=31).contains(&blue1) {
        planar(block, dest, target);
    } else {
        let expand = |value: i32| (value << 3) | (value >> 2);
        let base = [
            [expand(red0), expand(green0), expand(blue0)],
            [expand(red1), expand(green1), expand(blue1)],
        ];
        legacy(block, base, dest, target, opaque);
    }
}

/// Decode one EAC block into the alpha byte of each pixel from `offset`
fn alpha_block(bytes: &[u8], dest: &mut [u8], offset: usize, pitch: usize) {
    let block = block_value(bytes);
    let base = bits(block, 56, 0xff);
    let multiplier = bits(block, 52, 0xf);
    let modifiers = &EAC_MODIFIERS[bits(block, 48, 0xf) as usize];
    for y in 0..4 {
        for x in 0..4 {
            let index = ((block >> ((15 - (x * 4 + y)) * 3)) & 0x7) as usize;
            let alpha = clamp255(base + modifiers[index] * multiplier);
            dest[offset + y as usize * pitch + x as usize * 4] = alpha;
        }
    }
}

/// The bytes from `offset` for `length`, cut short at the end of `data`
fn chunk(data: &[u8], offset: usize, length: usize) -> &[u8] {
    let start = offset.min(data.len());
    let end = offset.saturating_add(length).min(data.len());
    return &data[start..end];
}

/// Decode ETC1 or ETC2 RGB blocks, 8 bytes each, into a `width` by `height`
/// RGBA image. Both sides must be multiples of 4
pub(super) fn decode_rgb(data: &[u8], width: usize, height: usize, punchthrough: bool) -> Vec<u8> {
    let mut dest = vec![0; width * height * 4];
    let pitch = width * 4;
    let mut source = 0;
    for block_y in (0..height).step_by(4) {
        for block_x in (0..width).step_by(4) {
            let target = Target {
                offset: (block_y * width + block_x) * 4,
                pitch,
            };
            color_block(chunk(data, source, 8), &mut dest, target, punchthrough);
            source += 8;
        }
    }
    return dest;
}

/// Decode ETC2 RGBA8 blocks, 16 bytes each: EAC alpha, then ETC2 color
pub(super) fn decode_rgba(data: &[u8], width: usize, height: usize) -> Vec<u8> {
    let mut dest = vec![0; width * height * 4];
    let pitch = width * 4;
    let mut source = 0;
    for block_y in (0..height).step_by(4) {
        for block_x in (0..width).step_by(4) {
            let offset = (block_y * width + block_x) * 4;
            let block = chunk(data, source, 16);
            color_block(
                chunk(block, 8, 8),
                &mut dest,
                Target { offset, pitch },
                false,
            );
            alpha_block(chunk(block, 0, 8), &mut dest, offset + 3, pitch);
            source += 16;
        }
    }
    return dest;
}

/// Undo Roblox's Gamma2YCoCg layout, which stores Co + 128 in red, Y in
/// green and Cg + 128 in blue
pub(super) fn gamma2_ycocg_to_rgb(rgba: &mut [u8]) {
    for pixel in rgba.as_chunks_mut::<4>().0 {
        let co = i32::from(pixel[0]) - 128;
        let y = i32::from(pixel[1]);
        let cg = i32::from(pixel[2]) - 128;
        pixel[0] = clamp255(y + co - cg);
        pixel[1] = clamp255(y + cg);
        pixel[2] = clamp255(y - co - cg);
    }
}

#[cfg(test)]
mod tests {
    use super::extend_sign;

    #[test]
    fn extend_sign_reads_small_fields_as_signed() {
        let expected = [0, 1, 2, 3, -4, -3, -2, -1];
        for (value, expected) in (0..8).zip(expected) {
            assert_eq!(extend_sign(value, 3), expected);
        }
    }
}
