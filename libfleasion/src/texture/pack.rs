//! TexturePacks: the small XML documents that name a material's maps by
//! asset ID, which Roblox fetches as one texture each

#[cfg(feature = "python")]
use pyo3::prelude::*;
use quick_xml::Reader;
use quick_xml::events::Event;

use super::TextureError;
use crate::source::Source;

/// The largest a TexturePack may decompress to; real ones are a few hundred
/// bytes
const MAX_PACK_SIZE: usize = 1 << 20;

/// A map of a TexturePack, by Fleasion's fixed global index: the number
/// replacement IDs such as `123:3` use, whatever order the XML lists maps in
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum TextureMap {
    /// The color, or albedo, map: index 0, a texture of its own
    Color,
    /// The normal map: index 1, a texture of its own
    Normal,
    /// Metalness: index 2, the red channel of the packed ORM texture
    Metalness,
    /// Roughness: index 3, the green channel of the packed ORM texture
    Roughness,
    /// Emissive: index 4, the blue channel of the packed ORM texture
    Emissive,
    /// Height: index 5, the alpha channel of the packed ORM texture
    Height,
}

impl TextureMap {
    /// Every map, by index
    pub const ALL: [Self; 6] = [
        Self::Color,
        Self::Normal,
        Self::Metalness,
        Self::Roughness,
        Self::Emissive,
        Self::Height,
    ];

    /// The map's global index
    pub const fn index(self) -> u8 {
        self as u8
    }

    /// The map with a global index, or `None`
    pub fn from_index(index: u8) -> Option<Self> {
        return Self::ALL.get(usize::from(index)).copied();
    }

    /// The map's name, in lowercase as TexturePack XML spells it
    pub const fn name(self) -> &'static str {
        match self {
            Self::Color => "color",
            Self::Normal => "normal",
            Self::Metalness => "metalness",
            Self::Roughness => "roughness",
            Self::Emissive => "emissive",
            Self::Height => "height",
        }
    }

    /// The map a TexturePack element names, in any case and with any
    /// namespace, including the older names such as `albedo` or `bumpmap`,
    /// or `None`
    pub fn from_tag(tag: &str) -> Option<Self> {
        let tag = tag
            .rsplit([':', '}'])
            .next()
            .unwrap_or(tag)
            .to_ascii_lowercase();
        let map = match tag.as_str() {
            "color" | "albedo" | "diffuse" | "basecolor" => Self::Color,
            "normal" | "normalmap" | "bumpmap" => Self::Normal,
            "metalness" | "orm" => Self::Metalness,
            "roughness" => Self::Roughness,
            "emissive" | "emissivemap" => Self::Emissive,
            "height" | "heightmap" | "displacement" => Self::Height,
            _ => return None,
        };
        return Some(map);
    }

    /// The channel of the packed ORM texture the map is stored in: red,
    /// green, blue or alpha, or `None` for the color and normal maps, which
    /// are textures of their own
    pub const fn orm_channel(self) -> Option<usize> {
        match self {
            Self::Color | Self::Normal => None,
            Self::Metalness => Some(0),
            Self::Roughness => Some(1),
            Self::Emissive => Some(2),
            Self::Height => Some(3),
        }
    }
}

/// One map element of a TexturePack
#[derive(Clone, Debug, PartialEq, Eq)]
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.texture", frozen, eq, get_all)
)]
pub struct TexturePackEntry {
    /// The element's name, in lowercase without a namespace, such as
    /// `color` or `orm`
    pub tag: String,
    /// The map the element names
    pub map: TextureMap,
    /// The asset ID of the map's texture, or `None` if it has none
    pub asset_id: Option<u64>,
    /// The element's position among the pack's maps, which Roblox's texture
    /// requests number their slots by
    pub slot: u32,
    /// Whether the element is one channel of the packed ORM texture, rather
    /// than a texture of its own; an `orm` element is the whole texture
    pub is_channel: bool,
}

/// A TexturePack: its format version and its maps, in document order
#[derive(Clone, Debug, PartialEq, Eq)]
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.texture", frozen, eq, get_all)
)]
pub struct TexturePack {
    /// The `texturepack_version` the pack declares, if any
    pub version: Option<u32>,
    /// The map elements, in document order
    pub entries: Vec<TexturePackEntry>,
}

impl TexturePack {
    /// Read a TexturePack, as Roblox delivers it, from data or a file
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Self, TextureError> {
        let data = source.into().read()?;
        let data = crate::compression::unwrap(&data, MAX_PACK_SIZE)?;
        return Self::parse(&data);
    }

    /// Parse TexturePack XML: a root element whose children are the
    /// version, settings and maps
    pub fn parse(data: &[u8]) -> Result<Self, TextureError> {
        let invalid = |detail: &dyn std::fmt::Display| {
            TextureError::Invalid(format!("not a TexturePack: {detail}"))
        };
        let mut reader = Reader::from_reader(data);
        let mut depth = 0usize;
        let mut element = String::new();
        let mut text = String::new();
        let mut pack = Self {
            version: None,
            entries: Vec::new(),
        };
        let mut saw_root = false;
        loop {
            match reader.read_event().map_err(|error| invalid(&error))? {
                Event::Start(start) => {
                    depth += 1;
                    if depth == 1 {
                        saw_root = true;
                    } else if depth == 2 {
                        let name = start.local_name();
                        element = name.as_ref().to_ascii_lowercase();
                        text.clear();
                    }
                }
                Event::Text(content) if depth == 2 => {
                    text.push_str(&content.xml10_content());
                }
                Event::End(_) => {
                    if depth == 2 {
                        pack.add(&element, text.trim());
                    }
                    depth = depth.saturating_sub(1);
                }
                Event::Empty(start) if depth == 1 => {
                    let name = start.local_name();
                    pack.add(&name.as_ref().to_ascii_lowercase(), "");
                }
                Event::Eof => break,
                _ => {}
            }
        }
        if !saw_root {
            return Err(invalid(&"no root element"));
        }
        return Ok(pack);
    }

    /// Record one child of the root: the version, or a map
    fn add(&mut self, tag: &str, text: &str) {
        if tag == "texturepack_version" {
            self.version = text.parse().ok();
            return;
        }
        let Some(map) = TextureMap::from_tag(tag) else {
            return;
        };
        self.entries.push(TexturePackEntry {
            tag: tag.to_owned(),
            map,
            asset_id: text.parse().ok().filter(|&id| id != 0),
            slot: self.entries.len() as u32,
            is_channel: map.orm_channel().is_some() && tag != "orm",
        });
    }
}

#[cfg_attr(feature = "python", pymethods)]
impl TexturePack {
    /// The asset ID of the first element naming a map, or `None`
    pub fn asset_id(&self, map: TextureMap) -> Option<u64> {
        return self
            .entries
            .iter()
            .filter(|entry| entry.map == map)
            .find_map(|entry| entry.asset_id);
    }
}

/// Whether an element directly under a document's root marks it as a
/// TexturePack: its version or one of its maps
pub(crate) fn is_pack_element(tag: &str) -> bool {
    return tag.eq_ignore_ascii_case("texturepack_version") || TextureMap::from_tag(tag).is_some();
}
