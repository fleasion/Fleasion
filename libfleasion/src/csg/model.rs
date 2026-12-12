//! SolidModel documents: finding the CSG meshes in a union's properties,
//! the operations embedded in its `ChildData`, and replacing its geometry

use crate::rbx::{self, Document, Instance, Variant};

use super::{CsgMesh, Invalid, Part, Result, Transform, from_obj, multi_obj, version};

/// The embedded document in a SolidModel's `ChildData`, holding the
/// operations the union was built from, or `None` if it has none. With
/// `fill_missing`, operations without geometry of their own get a copy of
/// the union's
pub fn child_document(document: &Document, fill_missing: bool) -> Result<Option<Document>> {
    let data = document
        .roots()
        .chain(document.instances())
        .filter_map(|instance| binary(instance, "ChildData"))
        .find(|data| data.starts_with(b"<roblox!"));
    let Some(data) = data else {
        return Ok(None);
    };
    let mut child = rbx::decode(data).map_err(|_| Invalid("invalid SolidModel ChildData"))?;

    // Operations with geometry of their own keep it
    if fill_missing && let Some(surface) = surface(document) {
        let missing: Vec<_> = child
            .roots()
            .filter(|instance| needs_surface(instance))
            .map(Instance::referent)
            .collect();
        for referent in missing {
            if let Some(instance) = child.get_mut(referent) {
                let mesh_data = Variant::BinaryString(surface.to_vec());
                instance.properties.insert("MeshData".into(), mesh_data);
            }
        }
    }
    return Ok(Some(child));
}

/// The visible surface of a SolidModel and the name of its first named
/// root, or `CSGMesh` if no root has a name
pub fn visual_mesh(document: &Document) -> Result<(&str, CsgMesh)> {
    let data = surface(document).ok_or(Invalid("no MeshData found in the document"))?;
    let mut mesh = CsgMesh::read(data)?;
    mesh.retain_visual();
    let name = document.roots().find_map(name).unwrap_or("CSGMesh");
    return Ok((name, mesh));
}

/// The CSG mesh of the first operation or union in the document, as OBJ
/// text from [`CsgMesh::intermediary`]. With `roots_only`, only root
/// instances are looked at
pub fn intermediary(document: &Document, roots_only: bool) -> Result<String> {
    let data = document
        .instances()
        .filter(|instance| injectable(instance) && (!roots_only || instance.parent().is_none()))
        .find_map(|instance| binary(instance, "MeshData"))
        .ok_or(Invalid("no injectable MeshData found in the document"))?;
    return CsgMesh::read(data)?.intermediary();
}

/// The operations in a SolidModel's `ChildData` as OBJ text from
/// [`multi_obj`], each in place in the model, or `None` if there are no
/// operations with geometry
pub fn decompose(document: &Document, mtl: &str) -> Result<Option<String>> {
    let Some(child) = child_document(document, false)? else {
        return Ok(None);
    };

    // Decode every operation first, as the parts borrow their meshes
    let mut operations = Vec::new();
    for instance in child.roots().filter(|instance| is_operation(instance)) {
        let Some(data) = binary(instance, "MeshData") else {
            continue;
        };
        let mut mesh = CsgMesh::read(data)?;
        mesh.retain_visual();
        operations.push((instance, mesh));
    }
    if operations.is_empty() {
        return Ok(None);
    }

    // A part is named after its operation, or after its class if unnamed
    let parts: Vec<_> = operations
        .iter()
        .map(|(instance, mesh)| Part {
            name: name(instance)
                .filter(|name| !name.is_empty())
                .unwrap_or(&instance.class_name)
                .to_owned(),
            negative: instance.class_name == "NegateOperation",
            mesh,
            transform: transform(instance),
        })
        .collect();
    return multi_obj(&parts, mtl).map(Some);
}

/// Whether any root operation or union has a CSG mesh of a version this
/// module reads. Every root is checked, as the first may have no mesh
pub fn has_mesh(document: &Document) -> bool {
    return document
        .roots()
        .filter(|instance| injectable(instance))
        .filter_map(|instance| binary(instance, "MeshData"))
        .any(|data| version(data).is_some());
}

/// Replaces the geometry of every root operation and union with OBJ text,
/// and resets their color to white so the OBJ's vertex colors show. The
/// CSGMDL version is `requested`, or else the first root's, or else 3.
/// Returns how many roots changed and the version written. On failure the
/// document is left unchanged
pub fn replace_mesh(
    document: &mut Document,
    text: &str,
    requested: Option<u32>,
) -> Result<(usize, u32)> {
    let roots: Vec<_> = document
        .roots()
        .filter(|instance| injectable(instance))
        .map(Instance::referent)
        .collect();
    let first = roots
        .first()
        .ok_or(Invalid("no injectable root in SolidModel"))?;
    let first_version = document
        .get(*first)
        .and_then(|instance| binary(instance, "MeshData"))
        .and_then(version);

    // Convert before touching the document, so a bad OBJ changes nothing
    let format = requested.or(first_version).unwrap_or(3);
    let data = from_obj(text, format)?;

    for &referent in &roots {
        if let Some(instance) = document.get_mut(referent) {
            let properties = &mut instance.properties;
            properties.insert("MeshData".into(), Variant::BinaryString(data.clone()));
            properties.insert("Color".into(), Variant::Color3uint8([255; 3]));
        }
    }
    return Ok((roots.len(), format));
}

/// Whether the instance is one of the operations a union is built from
fn is_operation(instance: &Instance) -> bool {
    return matches!(
        instance.class_name.as_str(),
        "UnionOperation" | "NegateOperation" | "PartOperation"
    );
}

/// Whether the instance holds a CSG mesh that can be replaced: a union's
/// asset, or an operation
fn injectable(instance: &Instance) -> bool {
    return instance.class_name == "PartOperationAsset" || is_operation(instance);
}

/// The bytes of a property, whichever binary type stores them, or `None`
/// if it is missing, empty or not binary
fn binary<'a>(instance: &'a Instance, property: &str) -> Option<&'a [u8]> {
    let data = match instance.properties.get(property)? {
        Variant::BinaryString(data) | Variant::SharedString(data) | Variant::Bytecode(data) => data,
        _ => return None,
    };
    return (!data.is_empty()).then_some(data);
}

/// The instance's `Name`, if it is a string
fn name(instance: &Instance) -> Option<&str> {
    return match instance.properties.get("Name")? {
        Variant::String(text) => Some(text),
        _ => None,
    };
}

/// The union's own CSG mesh: the first `MeshData` on a root, or else on
/// any instance
fn surface(document: &Document) -> Option<&[u8]> {
    return document
        .roots()
        .chain(document.instances())
        .find_map(|instance| binary(instance, "MeshData"));
}

/// Whether an operation has no geometry of its own, binary or a nonempty
/// string placeholder
fn needs_surface(instance: &Instance) -> bool {
    if !is_operation(instance) || binary(instance, "MeshData").is_some() {
        return false;
    }
    let has_placeholder = matches!(
        instance.properties.get("MeshData"),
        Some(Variant::String(text)) if !text.is_empty()
    );
    return !has_placeholder;
}

/// The instance's `CFrame` as a [`Transform`], if it has one
fn transform(instance: &Instance) -> Option<Transform> {
    let Variant::CFrame(frame) = instance.properties.get("CFrame")? else {
        return None;
    };
    let position = frame.position;
    let [row_x, row_y, row_z] = frame.orientation;
    let rows = [[position.x, position.y, position.z], row_x, row_y, row_z];
    return Some(rows.map(|row| row.map(f64::from)));
}
