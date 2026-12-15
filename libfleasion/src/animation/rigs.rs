//! The R6 and R15 rigs playback poses animations on, baked into the crate
//!
//! `rigs/baked_rigs.bin` holds each rig as playback keeps it, so loading
//! only copies it out: its body part meshes as [`Geometry`] holds them, but
//! for their colors, which are white, then its [`Skeleton`], every part's
//! name, size, transparency, color and rest pose, the joints between them
//! and the root. `rig_baking.rs` bakes it from each
//! rig's `model.rbxmx` and OBJ meshes in `rigs/`.

use std::collections::HashMap;
use std::sync::{Arc, OnceLock};

use glam::{DMat3, DVec3};

use super::Rig;
use super::playback::{Joint, RigPart, Skeleton};
use crate::mesh::Geometry;
use crate::rbx::{Color3, Vector3};
use crate::transform::Transform;

/// The baked rigs
pub(super) const BAKED: &[u8] = include_bytes!("rigs/baked_rigs.bin");

/// The start of the baked rigs, whose last byte is the version of their layout
pub(super) const MAGIC: &[u8; 8] = b"FLRIGS\0\x02";

/// A built-in rig: its body part meshes by name, and its skeleton
struct BuiltIn {
    meshes: HashMap<String, Arc<Geometry>>,
    skeleton: Skeleton,
}

/// The built-in rig of a kind, read on first use, or `None` for
/// [`Rig::Unknown`]
fn built_in(rig: Rig) -> Option<&'static BuiltIn> {
    static RIGS: OnceLock<Vec<(Rig, BuiltIn)>> = OnceLock::new();
    return RIGS
        .get_or_init(|| read(BAKED))
        .iter()
        .find(|(known, _)| *known == rig)
        .map(|(_, built_in)| built_in);
}

/// The built-in skeleton of a rig, or `None` for [`Rig::Unknown`]
pub(super) fn skeleton(rig: Rig) -> Option<&'static Skeleton> {
    return built_in(rig).map(|built_in| &built_in.skeleton);
}

/// The built-in mesh of one of a rig's body parts, by the part's name, or
/// `None` for a part the rig has no mesh for
pub(super) fn part_mesh(rig: Rig, name: &str) -> Option<Arc<Geometry>> {
    return built_in(rig)?.meshes.get(name).cloned();
}

/// Every rig in baked data. The data is built into the crate and checked by
/// a test, so a fault in it is a bug
fn read(data: &[u8]) -> Vec<(Rig, BuiltIn)> {
    let mut data = Reader(
        data.strip_prefix(MAGIC)
            .expect("the baked rigs are of this layout"),
    );
    return (0..data.length())
        .map(|_| {
            let name = data.text();
            let rig = Rig::ALL
                .into_iter()
                .find(|rig| rig.name() == name)
                .expect("a baked rig is a known one");
            let meshes: HashMap<String, Arc<Geometry>> = (0..data.length())
                .map(|_| {
                    let name = data.text();
                    let vertex_count = data.length();
                    let centroid = data.f64s();
                    let (positions, normals) = (data.f32s(), data.f32s());
                    let colors = vec![1.; positions.len()];
                    let geometry =
                        Geometry::from_arrays(positions, normals, colors, vertex_count, centroid);
                    return (name, Arc::new(geometry));
                })
                .collect();

            let (parts, rest) = (0..data.length())
                .map(|_| {
                    let name = data.text();
                    let [x, y, z] = data.f32_array();
                    let [transparency, r, g, b] = data.f32_array();
                    let (size, color) = (Vector3 { x, y, z }, Color3 { r, g, b });
                    let mesh = meshes.get(&name).cloned();
                    let part = RigPart::new(name, size, transparency, color, mesh);
                    return (part, data.transform());
                })
                .unzip();
            let joints = (0..data.length())
                .map(|_| Joint {
                    part0: data.length(),
                    part1: data.length(),
                    c0: data.transform(),
                    c1_inverse: data.transform(),
                })
                .collect();
            let skeleton = Skeleton {
                parts,
                rest,
                joints,
                root: data.length(),
            };
            return (rig, BuiltIn { meshes, skeleton });
        })
        .collect();
}

/// Little-endian values, read in order
struct Reader<'a>(&'a [u8]);

impl<'a> Reader<'a> {
    fn bytes(&mut self, count: usize) -> &'a [u8] {
        let (bytes, rest) = self
            .0
            .split_at_checked(count)
            .expect("the baked rigs are complete");
        self.0 = rest;
        return bytes;
    }

    fn array<const N: usize>(&mut self) -> [u8; N] {
        return self.bytes(N).try_into().expect("N bytes make an array");
    }

    fn length(&mut self) -> usize {
        return u32::from_le_bytes(self.array()) as usize;
    }

    fn text(&mut self) -> String {
        let length = self.length();
        return String::from_utf8(self.bytes(length).to_vec()).expect("baked names are UTF-8");
    }

    fn f32_array<const N: usize>(&mut self) -> [f32; N] {
        return std::array::from_fn(|_| f32::from_le_bytes(self.array()));
    }

    fn f32s(&mut self) -> Vec<f32> {
        let length = self.length();
        return self
            .bytes(length * 4)
            .as_chunks::<4>()
            .0
            .iter()
            .map(|&bytes| f32::from_le_bytes(bytes))
            .collect();
    }

    fn f64s<const N: usize>(&mut self) -> [f64; N] {
        return std::array::from_fn(|_| f64::from_le_bytes(self.array()));
    }

    fn transform(&mut self) -> Transform {
        return Transform {
            position: DVec3::from_array(self.f64s()),
            rotation: DMat3::from_cols_array(&self.f64s()),
        };
    }
}
