//! Property values as text: written for people, and read back from text a
//! person typed
//!
//! [`Variant::to_text`] writes a value as a properties panel shows it, and
//! [`Variant::edited`] reads edited text back into a value of the same
//! format. Reading is lenient, as typed text is: numbers are found wherever
//! they are, missing ones count as zero, and text that can't describe a
//! value keeps the one being edited.

use base64::Engine;
use base64::engine::general_purpose::STANDARD as BASE64;

use super::Referent;
use super::variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint, Content,
    CustomPhysicalProperties, EnumValue, Faces, Font, Format, NumberRange, NumberSequence,
    NumberSequenceKeypoint, PhysicalProperties, Ray, Rect, SecurityCapabilities, UDim, UDim2,
    UniqueId, Variant, Vector2, Vector2int16, Vector3, Vector3int16,
};

/// The names of a [`Faces`] set's bits, from the lowest
const FACE_NAMES: [&str; 6] = ["Right", "Top", "Back", "Left", "Bottom", "Front"];

/// The names of an [`Axes`] set's bits, from the lowest
const AXIS_NAMES: [&str; 3] = ["X", "Y", "Z"];

/// Words that mean no value, for a Ref, an OptionalCFrame or a Content
const EMPTY_WORDS: [&str; 4] = ["", "none", "null", "-1"];

/// Words that mean true; anything else is false
const TRUE_WORDS: [&str; 4] = ["1", "true", "yes", "on"];

/// What separates the keypoints of a sequence's text
const KEYPOINT_SEPARATOR: char = ';';

/// What a Content's text starts with when it points outside the document
const EXTERNAL: &str = "external ";

impl Variant {
    /// The value as text, as a properties panel shows it
    ///
    /// Numbers are written shortly, with up to six significant digits, and
    /// a value of several numbers lists them separated by commas. Bytes are
    /// written as the text they hold, or in base64 when they hold none. An
    /// empty Ref, OptionalCFrame or Content is empty text.
    pub fn to_text(&self) -> String {
        match self {
            Self::String(text) => text.clone(),
            Self::BinaryString(bytes) | Self::Bytecode(bytes) => bytes_text(bytes),
            Self::SharedString(bytes) => bytes_text(bytes),
            Self::Bool(value) => value.to_string(),
            Self::Int32(value) => value.to_string(),
            Self::Int64(value) => value.to_string(),
            Self::Float32(value) => number(f64::from(*value)),
            Self::Float64(value) => number(*value),
            Self::Enum(value) => value.value.to_string(),
            Self::BrickColor(value) => value.number.to_string(),
            Self::SecurityCapabilities(value) => value.bits.to_string(),
            Self::Ref(referent) => referent
                .map(|referent| referent.to_string())
                .unwrap_or_default(),

            // Values of several numbers
            Self::Vector2(value) => numbers(&[value.x, value.y]),
            Self::Vector3(value) => numbers(&[value.x, value.y, value.z]),
            Self::Vector2int16(value) => numbers(&[value.x, value.y]),
            Self::Vector3int16(value) => numbers(&[value.x, value.y, value.z]),
            Self::Color3(value) => numbers(&[value.r, value.g, value.b]),
            Self::Color3uint8(value) => numbers(&[value.r, value.g, value.b]),
            Self::UDim(value) => format!("{}, {}", number(f64::from(value.scale)), value.offset),
            Self::UDim2(value) => format!(
                "{}, {}, {}, {}",
                number(f64::from(value.x.scale)),
                value.x.offset,
                number(f64::from(value.y.scale)),
                value.y.offset
            ),
            Self::Ray(value) => numbers(&[
                value.origin.x,
                value.origin.y,
                value.origin.z,
                value.direction.x,
                value.direction.y,
                value.direction.z,
            ]),
            Self::Rect(value) => numbers(&[value.min.x, value.min.y, value.max.x, value.max.y]),
            Self::NumberRange(value) => numbers(&[value.min, value.max]),
            Self::CFrame(frame) => numbers(&frame.components()),
            Self::OptionalCFrame(frame) => frame
                .map(|frame| numbers(&frame.components()))
                .unwrap_or_default(),

            // Flags, sequences and structured values
            Self::Faces(faces) => flag_names(faces.bits, &FACE_NAMES),
            Self::Axes(axes) => flag_names(axes.bits, &AXIS_NAMES),
            Self::NumberSequence(sequence) => number_sequence_text(sequence),
            Self::ColorSequence(sequence) => color_sequence_text(sequence),
            Self::PhysicalProperties(properties) => physical_properties_text(properties),
            Self::UniqueId(id) => id.to_hex(),
            Self::Font(font) => format!(
                "{}, {}, {}, {}",
                font.family, font.weight, font.style, font.cached_face_id
            ),
            Self::Content(content) => content_text(content),
        }
    }

    /// The value edited to some text, in the same format
    ///
    /// The text is read as [`Variant::to_text`] writes it, and leniently:
    ///
    /// - Numbers are found anywhere in it, in order, `inf` and `nan`
    ///   included, and the ones it lacks count as zero. Whole numbers are
    ///   rounded and kept in their format's range, and integers may also be
    ///   written in hexadecimal, octal or binary.
    /// - Faces and Axes are their names, or their bits as one number.
    /// - A Bool is true for `1`, `true`, `yes` or `on`, in any case.
    /// - A Ref, OptionalCFrame or Content is empty for `none`, `null`, `-1`
    ///   or no text.
    /// - Three numbers move a CFrame and keep its rotation.
    /// - A Content that points at an instance keeps doing so while the text
    ///   is a referent, with `external` before it for an instance outside
    ///   the document.
    /// - Bytes become the text's UTF-8.
    ///
    /// A value the text can't describe, such as a sequence of fewer than two
    /// keypoints or a malformed UniqueId, stays as it is.
    pub fn edited(&self, text: &str) -> Self {
        match self {
            Self::String(_) => Self::String(text.to_owned()),
            Self::BinaryString(_) => Self::BinaryString(text.as_bytes().to_vec()),
            Self::SharedString(_) => Self::SharedString(text.as_bytes().into()),
            Self::Bytecode(_) => Self::Bytecode(text.as_bytes().to_vec()),
            Self::Bool(_) => Self::Bool(TRUE_WORDS.contains(&text.trim().to_lowercase().as_str())),
            Self::Int32(_) => Self::Int32(clamped(integer(text))),
            Self::Int64(_) => Self::Int64(clamped(integer(text))),
            Self::Float32(_) => Self::Float32(floats::<1>(text)[0] as f32),
            Self::Float64(_) => Self::Float64(floats::<1>(text)[0]),
            Self::Enum(_) => Self::Enum(EnumValue {
                value: clamped(integer(text)),
            }),
            Self::BrickColor(_) => Self::BrickColor(BrickColor {
                number: clamped(integer(text)),
            }),
            Self::SecurityCapabilities(_) => {
                // The bits are kept as written, as two's complement for a negative number
                let bits = integer(text) as u64;
                Self::SecurityCapabilities(SecurityCapabilities { bits })
            }
            Self::Ref(_) => Self::Ref(referent(text)),

            // Values of several numbers
            Self::Vector2(_) => {
                let [x, y] = singles(text);
                Self::Vector2(Vector2 { x, y })
            }
            Self::Vector3(_) => Self::Vector3(vector3(singles(text))),
            Self::Vector2int16(_) => {
                let [x, y] = floats(text).map(rounded);
                Self::Vector2int16(Vector2int16 { x, y })
            }
            Self::Vector3int16(_) => {
                let [x, y, z] = floats(text).map(rounded);
                Self::Vector3int16(Vector3int16 { x, y, z })
            }
            Self::Color3(_) => {
                let [r, g, b] = singles(text);
                Self::Color3(Color3 { r, g, b })
            }
            Self::Color3uint8(_) => {
                let [r, g, b] = floats(text).map(rounded);
                Self::Color3uint8(Color3uint8 { r, g, b })
            }
            Self::UDim(_) => {
                let [scale, offset] = floats(text);
                Self::UDim(udim(scale, offset))
            }
            Self::UDim2(_) => {
                let [x_scale, x_offset, y_scale, y_offset] = floats(text);
                Self::UDim2(UDim2 {
                    x: udim(x_scale, x_offset),
                    y: udim(y_scale, y_offset),
                })
            }
            Self::Ray(_) => {
                let [x, y, z, dx, dy, dz] = singles(text);
                Self::Ray(Ray {
                    origin: Vector3 { x, y, z },
                    direction: Vector3 {
                        x: dx,
                        y: dy,
                        z: dz,
                    },
                })
            }
            Self::Rect(_) => {
                let [min_x, min_y, max_x, max_y] = singles(text);
                Self::Rect(Rect {
                    min: Vector2 { x: min_x, y: min_y },
                    max: Vector2 { x: max_x, y: max_y },
                })
            }
            Self::NumberRange(_) => {
                // One number is a range of just that number
                let found = found(text);
                let min = found.first().copied().unwrap_or(0.0) as f32;
                let max = found.get(1).map_or(min, |&max| max as f32);
                Self::NumberRange(NumberRange { min, max })
            }
            Self::CFrame(frame) => Self::CFrame(edited_frame(*frame, text)),
            Self::OptionalCFrame(frame) => {
                if is_empty_word(text) {
                    return Self::OptionalCFrame(None);
                }
                Self::OptionalCFrame(Some(edited_frame(frame.unwrap_or_default(), text)))
            }

            // Flags, sequences and structured values
            Self::Faces(_) => Self::Faces(Faces {
                bits: flag_bits(text, &FACE_NAMES),
            }),
            Self::Axes(_) => Self::Axes(Axes {
                bits: flag_bits(text, &AXIS_NAMES),
            }),
            Self::NumberSequence(sequence) => Self::NumberSequence(
                edited_number_sequence(text).unwrap_or_else(|| sequence.clone()),
            ),
            Self::ColorSequence(sequence) => {
                Self::ColorSequence(edited_color_sequence(text).unwrap_or_else(|| sequence.clone()))
            }
            Self::PhysicalProperties(_) => {
                Self::PhysicalProperties(edited_physical_properties(text))
            }
            Self::UniqueId(id) => Self::UniqueId(UniqueId::from_hex(text).unwrap_or(*id)),
            Self::Font(_) => Self::Font(edited_font(text)),
            Self::Content(content) => Self::Content(edited_content(content, text)),
        }
    }

    /// The value carried over to another format
    ///
    /// Text and bytes convert to each other as UTF-8, with invalid
    /// sequences replaced, and any other value becomes bytes as its text.
    /// Otherwise the value's text is read as the other format's default
    /// value edited to it, so a Vector3 becomes a Color3 of the same
    /// numbers.
    pub fn convert(&self, format: Format) -> Self {
        if self.format() == format {
            return self.clone();
        }
        let bytes = match self {
            Self::BinaryString(bytes) | Self::Bytecode(bytes) => Some(bytes.as_slice()),
            Self::SharedString(bytes) => Some(&**bytes),
            _ => None,
        };
        match (format, bytes) {
            (Format::String, Some(bytes)) => {
                Self::String(String::from_utf8_lossy(bytes).into_owned())
            }
            (Format::BinaryString | Format::SharedString | Format::Bytecode, _) => {
                let bytes = bytes.map_or_else(|| self.to_text().into_bytes(), <[u8]>::to_vec);
                match format {
                    Format::BinaryString => Self::BinaryString(bytes),
                    Format::SharedString => Self::SharedString(bytes.into()),
                    _ => Self::Bytecode(bytes),
                }
            }
            _ => Self::default_for(format).edited(&self.to_text()),
        }
    }
}

// Writing numbers

/// A number written shortly: whole numbers without a point, others with up
/// to six significant digits, and in scientific notation when very large or
/// small
fn number(value: f64) -> String {
    if !value.is_finite() {
        return value.to_string();
    }
    let value = if value.abs() < 1e-8 { 0.0 } else { value };
    if value.fract() == 0.0 {
        return format!("{value:.0}");
    }

    // Six significant digits, in the notation that suits the exponent
    let exponent = value.abs().log10().floor() as i32;
    if !(-4..6).contains(&exponent) {
        let text = format!("{value:.5e}");
        let (mantissa, exponent) = text.split_once('e').unwrap_or((&text, "0"));
        return format!("{}e{exponent}", trimmed(mantissa));
    }
    let decimals = usize::try_from(5 - exponent).unwrap_or(0);
    return trimmed(&format!("{value:.decimals$}")).to_owned();
}

/// A decimal number without the zeros after its last digit, nor a bare point
fn trimmed(text: &str) -> &str {
    if !text.contains('.') {
        return text;
    }
    return text.trim_end_matches('0').trim_end_matches('.');
}

/// Numbers separated by commas
fn numbers<T: Copy + Into<f64>>(values: &[T]) -> String {
    let texts: Vec<String> = values.iter().map(|&value| number(value.into())).collect();
    return texts.join(", ");
}

/// Bytes as the text they hold, or in base64 when they are not printable text
fn bytes_text(bytes: &[u8]) -> String {
    match std::str::from_utf8(bytes) {
        Ok(text) if text.chars().all(|c| !c.is_control() || c.is_whitespace()) => text.to_owned(),
        _ => BASE64.encode(bytes),
    }
}

fn flag_names(bits: u8, names: &[&str]) -> String {
    let set: Vec<&str> = names
        .iter()
        .enumerate()
        .filter(|&(index, _)| bits & (1 << index) != 0)
        .map(|(_, &name)| name)
        .collect();
    return set.join(", ");
}

fn number_sequence_text(sequence: &NumberSequence) -> String {
    let keypoints: Vec<String> = sequence
        .keypoints
        .iter()
        .map(|keypoint| {
            let mut text = format!(
                "{}: {}",
                number(f64::from(keypoint.time)),
                number(f64::from(keypoint.value))
            );
            if keypoint.envelope != 0.0 {
                text.push_str(&format!(", {}", number(f64::from(keypoint.envelope))));
            }
            return text;
        })
        .collect();
    return keypoints.join(&format!("{KEYPOINT_SEPARATOR} "));
}

fn color_sequence_text(sequence: &ColorSequence) -> String {
    let keypoints: Vec<String> = sequence
        .keypoints
        .iter()
        .map(|keypoint| {
            let Color3 { r, g, b } = keypoint.color;
            format!(
                "{}: {}",
                number(f64::from(keypoint.time)),
                numbers(&[r, g, b])
            )
        })
        .collect();
    return keypoints.join(&format!("{KEYPOINT_SEPARATOR} "));
}

fn physical_properties_text(properties: &PhysicalProperties) -> String {
    let PhysicalProperties::Custom(custom) = properties else {
        return "Default".to_owned();
    };
    let mut values = vec![
        custom.density,
        custom.friction,
        custom.elasticity,
        custom.friction_weight,
        custom.elasticity_weight,
    ];
    values.extend(custom.acoustic_absorption);
    return numbers(&values);
}

fn content_text(content: &Content) -> String {
    let object = |prefix: &str, referent: &Option<Referent>| {
        let target = referent.map_or_else(|| "None".to_owned(), |referent| referent.to_string());
        format!("{prefix}{target}")
    };
    match content {
        Content::None | Content::Other(_) => String::new(),
        Content::Uri(uri) => uri.clone(),
        Content::Object(referent) => object("", referent),
        Content::ExternalObject(referent) => object(EXTERNAL, referent),
    }
}

// Reading numbers

/// Every number in some text, in order, such as `-1.5`, `.5`, `2e3` or `inf`
fn found(text: &str) -> Vec<f64> {
    let bytes = text.as_bytes();
    let mut numbers = Vec::new();
    let mut index = 0;
    while index < bytes.len() {
        match number_at(bytes, index) {
            Some((value, end)) => {
                numbers.push(value);
                index = end;
            }
            None => index += 1,
        }
    }
    return numbers;
}

/// The number starting at an index, and where it ends, if one does
fn number_at(bytes: &[u8], start: usize) -> Option<(f64, usize)> {
    let digits_from = |mut index: usize| {
        while bytes.get(index).is_some_and(u8::is_ascii_digit) {
            index += 1;
        }
        return index;
    };
    let mut index = start;
    if matches!(bytes.get(index), Some(b'-' | b'+')) {
        index += 1;
    }

    // Digits with an optional fraction, or a fraction alone
    let whole_end = digits_from(index);
    let mut end = whole_end;
    if bytes.get(end) == Some(&b'.') {
        let fraction_end = digits_from(end + 1);
        if whole_end > index || fraction_end > end + 1 {
            end = fraction_end;
        }
    }
    if end == index {
        return number_word_at(bytes, start);
    }

    // An exponent counts only with digits after it
    if matches!(bytes.get(end), Some(b'e' | b'E')) {
        let mut exponent = end + 1;
        if matches!(bytes.get(exponent), Some(b'-' | b'+')) {
            exponent += 1;
        }
        let exponent_end = digits_from(exponent);
        if exponent_end > exponent {
            end = exponent_end;
        }
    }
    let text = std::str::from_utf8(&bytes[start..end]).ok()?;
    return text.parse().ok().map(|value| (value, end));
}

/// The infinity or NaN written as a word at an index, and where it ends. It
/// must be the whole word, so that `info` holds no number
fn number_word_at(bytes: &[u8], start: usize) -> Option<(f64, usize)> {
    let signed = matches!(bytes.get(start), Some(b'-' | b'+'));
    let word_start = start + usize::from(signed);
    let in_word = |byte: &u8| byte.is_ascii_alphanumeric() || *byte == b'_' || !byte.is_ascii();
    if start > 0 && in_word(&bytes[start - 1]) {
        return None;
    }

    let length = bytes[word_start..]
        .iter()
        .take_while(|byte| in_word(byte))
        .count();
    let end = word_start + length;
    let value = match bytes[word_start..end].to_ascii_lowercase().as_slice() {
        b"inf" | b"infinity" => f64::INFINITY,
        b"nan" => f64::NAN,
        _ => return None,
    };
    let is_negative = signed && bytes[start] == b'-';
    return Some((if is_negative { -value } else { value }, end));
}

/// The first `N` numbers in some text, with zeros for the missing ones
fn floats<const N: usize>(text: &str) -> [f64; N] {
    let mut values = [0.0; N];
    for (slot, value) in values.iter_mut().zip(found(text)) {
        *slot = value;
    }
    return values;
}

/// The first `N` numbers in some text as single precision
fn singles<const N: usize>(text: &str) -> [f32; N] {
    floats::<N>(text).map(|value| value as f32)
}

/// Text as an integer, in decimal, hexadecimal (`0x`), octal (`0o`) or
/// binary (`0b`), or else its first number rounded
fn integer(text: &str) -> i128 {
    let trimmed = text.trim();
    let (negative, digits) = match trimmed.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, trimmed.strip_prefix('+').unwrap_or(trimmed)),
    };
    let lowered = digits.to_ascii_lowercase();
    let (radix, body) = [("0x", 16), ("0o", 8), ("0b", 2)]
        .iter()
        .find_map(|&(prefix, radix)| Some((radix, lowered.strip_prefix(prefix)?)))
        .unwrap_or((10, &lowered));
    let parsed = digit_groups(body, radix).and_then(|value| {
        if negative {
            value.checked_neg()
        } else {
            Some(value)
        }
    });
    return parsed.unwrap_or_else(|| floats::<1>(text)[0].round() as i128);
}

/// Digits in a radix, with single underscores allowed between them, as in `1_000`
fn digit_groups(body: &str, radix: u32) -> Option<i128> {
    let groups: Vec<&str> = body.split('_').collect();
    let well_formed = groups
        .iter()
        .all(|group| !group.is_empty() && group.chars().all(|c| c.is_digit(radix)));
    if !well_formed {
        return None;
    }
    return i128::from_str_radix(&groups.concat(), radix).ok();
}

/// A number kept in a whole number type's range
fn clamped<T: TryFrom<i128> + Bounded>(value: i128) -> T {
    T::try_from(value).unwrap_or(if value < 0 { T::MIN } else { T::MAX })
}

/// A number rounded and kept in a whole number type's range
fn rounded<T: TryFrom<i128> + Bounded>(value: f64) -> T {
    clamped(value.round() as i128)
}

/// The least and greatest values of a whole number type
trait Bounded: Sized {
    const MIN: Self;
    const MAX: Self;
}

macro_rules! bounded {
    ($($kind:ty),*) => {
        $(impl Bounded for $kind {
            const MIN: Self = <$kind>::MIN;
            const MAX: Self = <$kind>::MAX;
        })*
    };
}

bounded!(u8, i16, u16, i32, u32, i64);

fn udim(scale: f64, offset: f64) -> UDim {
    UDim {
        scale: scale as f32,
        offset: rounded(offset),
    }
}

const fn vector3([x, y, z]: [f32; 3]) -> Vector3 {
    Vector3 { x, y, z }
}

// Reading other values

fn is_empty_word(text: &str) -> bool {
    EMPTY_WORDS.contains(&text.trim().to_lowercase().as_str())
}

/// A referent from text, before any `->` that labels what it points at
fn referent(text: &str) -> Option<Referent> {
    let text = text.split("->").next().unwrap_or_default();
    if is_empty_word(text) {
        return None;
    }
    return Some(clamped(integer(text)));
}

/// A frame of twelve numbers, or moved by three, keeping its rotation
fn edited_frame(frame: CFrame, text: &str) -> CFrame {
    let found = found(text);
    if found.len() >= 12 {
        return CFrame::from_components(floats_of(&found));
    }
    if let [x, y, z, ..] = *found.as_slice() {
        return CFrame {
            position: vector3([x as f32, y as f32, z as f32]),
            orientation: frame.orientation,
        };
    }
    return frame;
}

/// Flags from their names, or their bits as one number
fn flag_bits(text: &str, names: &[&str]) -> u8 {
    let words: Vec<String> = text
        .split(|c: char| c == ',' || c == ';' || c == '|' || c.is_whitespace())
        .filter(|word| !word.is_empty())
        .map(str::to_lowercase)
        .collect();
    let mask = (1u16 << names.len()) - 1;
    if let [word] = words.as_slice()
        && let Ok(bits) = word.parse::<u16>()
    {
        return (bits & mask) as u8;
    }
    let bits = names
        .iter()
        .enumerate()
        .filter(|(_, name)| words.contains(&name.to_lowercase()))
        .fold(0u16, |bits, (index, _)| bits | (1 << index));
    return (bits & mask) as u8;
}

/// The numbers of each keypoint in a sequence's text, sorted by time, if
/// there are at least two
fn keypoint_numbers(text: &str) -> Option<Vec<Vec<f64>>> {
    let mut keypoints: Vec<Vec<f64>> = text
        .split(KEYPOINT_SEPARATOR)
        .map(found)
        .filter(|numbers| !numbers.is_empty())
        .collect();
    if keypoints.len() < 2 {
        return None;
    }
    keypoints.sort_by(|a, b| a[0].total_cmp(&b[0]));
    return Some(keypoints);
}

fn edited_number_sequence(text: &str) -> Option<NumberSequence> {
    let keypoints = keypoint_numbers(text)?
        .into_iter()
        .map(|numbers| {
            let [time, value, envelope] = floats_of(&numbers);
            NumberSequenceKeypoint {
                time,
                value,
                envelope,
            }
        })
        .collect();
    return Some(NumberSequence { keypoints });
}

fn edited_color_sequence(text: &str) -> Option<ColorSequence> {
    let keypoints = keypoint_numbers(text)?
        .into_iter()
        .map(|numbers| {
            let [time, r, g, b] = floats_of(&numbers);
            ColorSequenceKeypoint {
                time,
                color: Color3 { r, g, b },
            }
        })
        .collect();
    return Some(ColorSequence { keypoints });
}

/// The first `N` of some numbers as single precision, with zeros for the missing ones
fn floats_of<const N: usize>(numbers: &[f64]) -> [f32; N] {
    let mut values = [0.0; N];
    for (slot, &value) in values.iter_mut().zip(numbers) {
        *slot = value as f32;
    }
    return values;
}

/// Five custom numbers and an optional acoustic absorption, or the
/// material's own properties for anything less
fn edited_physical_properties(text: &str) -> PhysicalProperties {
    let found = found(text);
    if found.len() < 5 {
        return PhysicalProperties::Default {
            acoustic_absorption: false,
        };
    }
    let [
        density,
        friction,
        elasticity,
        friction_weight,
        elasticity_weight,
    ] = floats_of(&found);
    return PhysicalProperties::Custom(CustomPhysicalProperties {
        density,
        friction,
        elasticity,
        friction_weight,
        elasticity_weight,
        acoustic_absorption: found.get(5).map(|&value| value as f32),
    });
}

/// A font from its family, weight, style and cached face, separated by commas
fn edited_font(text: &str) -> Font {
    let mut parts = text.split(',').map(str::trim);
    let mut next = || parts.next().unwrap_or_default();
    let (family, weight, style, cached_face_id) = (next(), next(), next(), next());
    let defaults = Font::default();
    return Font {
        family: family.to_owned(),
        weight: if weight.is_empty() {
            defaults.weight
        } else {
            clamped(integer(weight))
        },
        style: if style.is_empty() {
            defaults.style
        } else {
            clamped(integer(style))
        },
        cached_face_id: cached_face_id.to_owned(),
    };
}

/// A content from a URI, or from a referent when it already pointed at an instance
fn edited_content(content: &Content, text: &str) -> Content {
    let text = text.trim();
    if text.is_empty() {
        return Content::None;
    }
    let pointed_at_instance = matches!(content, Content::Object(_) | Content::ExternalObject(_));
    let (external, target) = match text.get(..EXTERNAL.len()) {
        Some(prefix) if prefix.eq_ignore_ascii_case(EXTERNAL) => {
            (true, text[EXTERNAL.len()..].trim())
        }
        _ => (false, text),
    };
    let digits = target.strip_prefix('-').unwrap_or(target);
    let is_referent =
        is_empty_word(target) || (!digits.is_empty() && digits.chars().all(|c| c.is_ascii_digit()));
    if pointed_at_instance && is_referent {
        let referent = referent(target);
        return if external {
            Content::ExternalObject(referent)
        } else {
            Content::Object(referent)
        };
    }
    return Content::Uri(text.to_owned());
}
