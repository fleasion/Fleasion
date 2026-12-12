//! Exporting a skinned mesh as binary glTF 2.0: one primitive, one skin, and
//! a node per joint

use glam::DMat4;
use serde_json::{Value, json};

use super::{Bone, Invalid, Result, RiggedMesh, Vertex};
use crate::source::Source;

/// glTF component type of `u8` values
const UNSIGNED_BYTE: u32 = 5121;

/// glTF component type of `u16` values
const UNSIGNED_SHORT: u32 = 5123;

/// glTF component type of `u32` values
const UNSIGNED_INT: u32 = 5125;

/// glTF component type of `f32` values
const FLOAT: u32 = 5126;

/// glTF buffer view target of vertex attributes
const ARRAY_BUFFER: u32 = 34962;

/// glTF buffer view target of triangle indices
const ELEMENT_ARRAY_BUFFER: u32 = 34963;

/// A skinned mesh as a binary glTF 2.0 file. Fails if the mesh has no
/// skeleton or no faces
pub fn export_glb<'a>(source: impl Into<Source<'a>>) -> Result<Vec<u8>> {
    let rig = RiggedMesh::read(source)?.ok_or(Invalid("mesh does not contain an embedded rig"))?;
    if rig.mesh.vertices.is_empty() || rig.mesh.faces.is_empty() {
        return Err(Invalid("empty rig geometry"));
    }

    // Fill the buffer first, so the document can name its accessors
    let mut buffer = Buffer::default();
    let attributes = buffer.add_attributes(&rig)?;
    let indices = buffer.add_indices(&rig);
    let (nodes, skin) = buffer.add_skeleton(&rig)?;

    // The mesh node comes after the joint nodes and roots the scene
    let mesh_node = rig.bones.len();
    let document = json!({
        "asset": {"version": "2.0", "generator": "Fleasion"},
        "scene": 0,
        "scenes": [{"nodes": [mesh_node]}],
        "nodes": nodes,
        "meshes": [{
            "name": "RobloxMesh",
            "primitives": [{
                "attributes": attributes,
                "indices": indices,
                "mode": 4
            }]
        }],
        "skins": [skin],
        "buffers": [{"byteLength": buffer.bytes.len()}],
        "bufferViews": buffer.views,
        "accessors": buffer.accessors,
        "extras": {"robloxFileMeshVersion": rig.version, "hasFacsData": rig.has_facs}
    });
    return pack(&document, buffer.bytes);
}

/// The single binary buffer of a glTF file, with a buffer view and an
/// accessor for each stream in it
#[derive(Default)]
struct Buffer {
    /// The streams, back to back with each aligned to four bytes
    bytes: Vec<u8>,
    /// The buffer view of each stream
    views: Vec<Value>,
    /// The accessor of each stream, at the same index as its view
    accessors: Vec<Value>,
}

impl Buffer {
    /// Appends a stream of `count` elements of glTF type `kind`, such as
    /// `VEC3`, and returns the index of its accessor
    fn add(
        &mut self,
        component_type: u32,
        kind: &str,
        count: usize,
        bytes: impl Iterator<Item = u8>,
    ) -> usize {
        let index = self.views.len();
        let offset = self.bytes.len().next_multiple_of(4);
        self.bytes.resize(offset, 0);
        self.bytes.extend(bytes);

        // Matrices are read by the skin, not bound to a GPU buffer target
        let mut view = json!({
            "buffer": 0,
            "byteOffset": offset,
            "byteLength": self.bytes.len() - offset
        });
        let target = match kind {
            "MAT4" => None,
            "SCALAR" => Some(ELEMENT_ARRAY_BUFFER),
            _ => Some(ARRAY_BUFFER),
        };
        if let Some(target) = target {
            view["target"] = json!(target);
        }

        self.views.push(view);
        self.accessors.push(json!({
            "bufferView": index,
            "componentType": component_type,
            "count": count,
            "type": kind
        }));
        return index;
    }

    /// Appends the positions, with the bounds glTF requires on them. Fails
    /// on a position that isn't finite
    fn add_positions(&mut self, vertices: &[Vertex]) -> Result<usize> {
        let mut min = [f64::INFINITY; 3];
        let mut max = [f64::NEG_INFINITY; 3];
        for vertex in vertices {
            for (axis, value) in vertex.position.into_iter().enumerate() {
                if !value.is_finite() {
                    return Err(Invalid("non-finite rig position"));
                }
                min[axis] = min[axis].min(value);
                max[axis] = max[axis].max(value);
            }
        }

        let bytes = vertices
            .iter()
            .flat_map(|vertex| vertex.position)
            .flat_map(float);
        let positions = self.add(FLOAT, "VEC3", vertices.len(), bytes);
        self.accessors[positions]["min"] = json!(min);
        self.accessors[positions]["max"] = json!(max);
        return Ok(positions);
    }

    /// Appends every vertex attribute and returns the primitive's
    /// `attributes` object
    fn add_attributes(&mut self, rig: &RiggedMesh) -> Result<Value> {
        let vertices = &rig.mesh.vertices;
        let count = vertices.len();

        // Geometry as floats
        let positions = self.add_positions(vertices)?;
        let normal_bytes = vertices
            .iter()
            .flat_map(|vertex| vertex.normal)
            .flat_map(float);
        let normals = self.add(FLOAT, "VEC3", count, normal_bytes);
        let uv_bytes = vertices
            .iter()
            .flat_map(|vertex| [vertex.uv[0], vertex.uv[1]])
            .flat_map(float);
        let uvs = self.add(FLOAT, "VEC2", count, uv_bytes);

        // Colors stay bytes, which the renderer scales to 0 to 1
        let color_bytes = vertices.iter().flat_map(|vertex| vertex.color);
        let colors = self.add(UNSIGNED_BYTE, "VEC4", count, color_bytes);
        self.accessors[colors]["normalized"] = json!(true);

        // Joints and weights, slot for slot
        let joint_bytes = rig
            .influences
            .iter()
            .flat_map(|influence| influence.joints)
            .flat_map(u16::to_le_bytes);
        let joints = self.add(UNSIGNED_SHORT, "VEC4", count, joint_bytes);
        let weight_bytes = rig
            .influences
            .iter()
            .flat_map(|influence| influence.weights)
            .flat_map(float);
        let weights = self.add(FLOAT, "VEC4", count, weight_bytes);

        return Ok(json!({
            "POSITION": positions,
            "NORMAL": normals,
            "TEXCOORD_0": uvs,
            "COLOR_0": colors,
            "JOINTS_0": joints,
            "WEIGHTS_0": weights
        }));
    }

    /// Appends the triangle indices, as `u16` when every vertex fits
    fn add_indices(&mut self, rig: &RiggedMesh) -> usize {
        let indices = rig.mesh.faces.as_flattened();
        if rig.mesh.vertices.len() <= u16::MAX as usize {
            let bytes = indices
                .iter()
                .flat_map(|&index| (index as u16).to_le_bytes());
            return self.add(UNSIGNED_SHORT, "SCALAR", indices.len(), bytes);
        }
        let bytes = indices.iter().copied().flat_map(u32::to_le_bytes);
        return self.add(UNSIGNED_INT, "SCALAR", indices.len(), bytes);
    }

    /// Appends the inverse bind matrices and returns the joint nodes and the
    /// skin. Fails on a bind matrix with no inverse
    fn add_skeleton(&mut self, rig: &RiggedMesh) -> Result<(Vec<Value>, Value)> {
        // glam matrices are column-major, so the row-major poses transpose
        let world: Vec<_> = rig
            .bones
            .iter()
            .map(|bone| DMat4::from_cols_array(&bone.world_matrix).transpose())
            .collect();
        let mut inverse = Vec::with_capacity(world.len());
        for matrix in &world {
            if !matrix.is_finite() || matrix.determinant() == 0. {
                return Err(Invalid("singular bind matrix"));
            }
            inverse.push(matrix.inverse());
        }

        let bytes = inverse
            .iter()
            .flat_map(DMat4::to_cols_array)
            .flat_map(float);
        let inverse_binds = self.add(FLOAT, "MAT4", inverse.len(), bytes);

        // The skin's joints are the joint nodes, which come first
        let (nodes, roots) = joint_nodes(&rig.bones, &world, &inverse);
        let mut skin = json!({
            "name": "RobloxRig",
            "joints": (0..rig.bones.len()).collect::<Vec<_>>(),
            "inverseBindMatrices": inverse_binds
        });

        // glTF only allows a skeleton root that is an ancestor of every joint
        if let [root] = roots[..] {
            skin["skeleton"] = json!(root);
        }
        return Ok((nodes, skin));
    }
}

/// A node for each joint, with its bind pose relative to its parent, then
/// the mesh node with the root joints as its children. Also returns the
/// root joints
fn joint_nodes(bones: &[Bone], world: &[DMat4], inverse: &[DMat4]) -> (Vec<Value>, Vec<usize>) {
    let mut children = vec![Vec::new(); bones.len()];
    let mut roots = Vec::new();
    for (index, bone) in bones.iter().enumerate() {
        match bone.parent {
            Some(parent) => children[parent].push(index),
            None => roots.push(index),
        }
    }

    // Undoing the parent's world transform leaves the local one
    let mut nodes = Vec::with_capacity(bones.len() + 1);
    for (index, bone) in bones.iter().enumerate() {
        let local = bone
            .parent
            .map_or(world[index], |parent| inverse[parent] * world[index]);
        let mut node = json!({"name": bone.name, "matrix": local.to_cols_array()});
        if !children[index].is_empty() {
            node["children"] = json!(children[index]);
        }
        nodes.push(node);
    }

    nodes.push(json!({
        "name": "RiggedMesh",
        "mesh": 0,
        "skin": 0,
        "children": roots
    }));
    return (nodes, roots);
}

/// A value as the little-endian `f32` glTF stores
fn float(value: f64) -> [u8; 4] {
    return (value as f32).to_le_bytes();
}

/// The GLB file for a document and its binary buffer: a 12-byte header,
/// then a JSON chunk and a BIN chunk, each padded to four bytes
fn pack(document: &Value, binary: Vec<u8>) -> Result<Vec<u8>> {
    let mut json = document.to_string().into_bytes();
    json.resize(json.len().next_multiple_of(4), b' ');

    // The size counts the file header and both 8-byte chunk headers
    let size =
        u32::try_from(28 + json.len() + binary.len()).map_err(|_| Invalid("GLB too large"))?;
    let mut out = Vec::with_capacity(size as usize);
    out.extend(b"glTF\x02\0\0\0");
    out.extend(size.to_le_bytes());
    for (tag, payload) in [(b"JSON", json), (b"BIN\0", binary)] {
        out.extend((payload.len() as u32).to_le_bytes());
        out.extend(tag);
        out.extend(payload);
    }
    return Ok(out);
}
