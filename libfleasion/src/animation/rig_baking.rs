//! Baking the built-in rigs into `rigs/baked_rigs.bin`, which `rigs.rs` loads
//!
//! The test `baked_rigs_match_their_sources` bakes them from each rig's
//! `model.rbxmx` and OBJ meshes in `rigs/` and checks the result against the
//! file, and writes it instead when `FLEASION_BAKE_RIGS` is set. Only tests
//! build this.

use std::collections::BTreeMap;
use std::error::Error;
use std::path::Path;
use std::sync::Arc;

use super::Rig;
use super::playback::Skeleton;
use super::rigs::MAGIC;
use crate::mesh::Geometry;
use crate::transform::Transform;

/// A rig's body part meshes by name and its skeleton, read from its sources
/// in `rigs/`
pub(super) type Sources = (BTreeMap<String, Arc<Geometry>>, Skeleton);

/// Read a rig's sources: its OBJ meshes and its `model.rbxmx`
pub(super) fn sources(rig: Rig) -> Result<Sources, Box<dyn Error>> {
    let folder = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("src/animation/rigs")
        .join(rig.name());
    let mut meshes = BTreeMap::new();
    for entry in std::fs::read_dir(&folder)? {
        let path = entry?.path();
        if path.extension().is_some_and(|extension| extension == "obj")
            && let Some(name) = path.file_stem()
        {
            let mesh = Arc::new(Geometry::from_obj(&path)?);
            meshes.insert(name.to_string_lossy().into_owned(), mesh);
        }
    }
    let model = crate::rbx::decode(&folder.join("model.rbxmx"))?;
    let skeleton = Skeleton::read(&model, |name| meshes.get(name).cloned())?;
    return Ok((meshes, skeleton));
}

/// The rigs baked from their sources, as `baked_rigs.bin` holds them
pub(super) fn bake() -> Result<Vec<u8>, Box<dyn Error>> {
    let mut baked = Writer(MAGIC.to_vec());
    let rigs = [Rig::R6, Rig::R15];
    baked.length(rigs.len());
    for rig in rigs {
        let (meshes, skeleton) = sources(rig)?;
        baked.text(rig.name());
        baked.length(meshes.len());
        for (name, mesh) in &meshes {
            // Parts carry the color, so meshes are baked white
            if mesh.colors().iter().any(|&channel| channel != 1.) {
                return Err(format!("the {} {name} mesh has colors", rig.name()).into());
            }
            baked.text(name);
            baked.length(mesh.vertex_count());
            baked.f64s(&mesh.centroid());
            baked.f32s(mesh.positions());
            baked.f32s(mesh.normals());
        }
        baked.length(skeleton.parts.len());
        for (part, rest) in skeleton.parts.iter().zip(&skeleton.rest) {
            baked.text(&part.name);
            let (size, color) = (part.size, part.color);
            baked.f32_array(&[size.x, size.y, size.z, part.transparency]);
            baked.f32_array(&[color.r, color.g, color.b]);
            baked.transform(rest);
        }
        baked.length(skeleton.joints.len());
        for joint in &skeleton.joints {
            baked.length(joint.part0);
            baked.length(joint.part1);
            baked.transform(&joint.c0);
            baked.transform(&joint.c1_inverse);
        }
        baked.length(skeleton.root);
    }
    return Ok(baked.0);
}

/// Little-endian values, written in the order `rigs.rs` reads them
struct Writer(Vec<u8>);

impl Writer {
    fn length(&mut self, length: usize) {
        let length = u32::try_from(length).expect("baked lengths fit in 32 bits");
        self.0.extend_from_slice(&length.to_le_bytes());
    }

    fn text(&mut self, text: &str) {
        self.length(text.len());
        self.0.extend_from_slice(text.as_bytes());
    }

    fn f32_array(&mut self, values: &[f32]) {
        for value in values {
            self.0.extend_from_slice(&value.to_le_bytes());
        }
    }

    fn f32s(&mut self, values: &[f32]) {
        self.length(values.len());
        self.f32_array(values);
    }

    fn f64s(&mut self, values: &[f64]) {
        for value in values {
            self.0.extend_from_slice(&value.to_le_bytes());
        }
    }

    fn transform(&mut self, transform: &Transform) {
        self.f64s(&transform.position.to_array());
        self.f64s(&transform.rotation.to_cols_array());
    }
}
