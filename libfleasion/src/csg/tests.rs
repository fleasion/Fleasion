use super::{CsgMesh, CsgVertex, Part, Result, multi_obj, obj_to_csgmdl, version, xor_buffer};
use crate::rbx::{Document, Variant};
use crate::transform::Transform;

const TRIANGLE: &str = "v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nf 1/1 2/2 3/3";

#[test]
fn all_versions_preserve_visual_geometry() -> Result<()> {
    for format in 2..=5 {
        let bytes = obj_to_csgmdl(TRIANGLE, format)?;
        assert_eq!(version(&bytes), Some(format));
        let decoded = CsgMesh::read(&bytes)?;
        assert_eq!(decoded.indices, [0, 1, 2]);
        assert_eq!(decoded.vertices[1].position, [1., 0., 0.]);
        assert_eq!(decoded.vertices[2].uv, [0., 0.]);
        assert_eq!(decoded.vertices[0].tangent, [1., 0., 0.]);

        let obj = decoded.intermediary()?;
        assert!(String::from_utf8_lossy(&obj).contains("vt 0.000000 1.000000"));
    }
    return Ok(());
}

#[test]
fn imported_vertices_name_the_side_they_face() -> Result<()> {
    let sides = [
        ("0.9 0.1 0", 1),
        ("0 1 0", 2),
        ("0 0 1", 3),
        ("-1 0 0", 4),
        ("0 -0.8 0.2", 5),
        ("0 0 -1", 6),
    ];
    for (normal, side) in sides {
        let text = format!("v 0 0 0\nv 1 0 0\nv 0 1 0\nvn {normal}\nf 1//1 2//1 3//1");
        for format in 2..=5 {
            let decoded = CsgMesh::read(&obj_to_csgmdl(&text, format)?)?;
            assert!(
                decoded
                    .vertices
                    .iter()
                    .all(|vertex| vertex.extra[0] == side)
            );
        }
    }
    return Ok(());
}

#[test]
fn faces5_large_deltas_wrap_and_compact_unused_positions() -> Result<()> {
    let vertices = (0..150)
        .map(|x| CsgVertex {
            position: [f64::from(x), 0., 0.],
            ..Default::default()
        })
        .collect();
    let mesh = CsgMesh {
        vertices,
        indices: vec![0, 149, 1, 1, 65, 2, 2, 2, 1],
        ..Default::default()
    };
    let decoded = CsgMesh::read(&mesh.encode(5)?)?;
    assert_eq!(decoded.indices, [0, 1, 2, 2, 3, 4]);
    assert_eq!(decoded.vertices[1].position[0], 149.);
    assert_eq!(decoded.vertices[3].position[0], 65.);
    return Ok(());
}

#[test]
fn faces5_rejects_truncations_and_invalid_markers() -> Result<()> {
    let mut bytes = obj_to_csgmdl(TRIANGLE, 5)?;
    for end in 0..bytes.len() {
        assert!(CsgMesh::read(&bytes[..end]).is_err(), "prefix {end}");
    }
    let last_marker = bytes.len() - 4;
    bytes[last_marker..].fill(255);
    assert!(CsgMesh::read(&bytes).is_err());
    return Ok(());
}

#[test]
fn visual_ranges_exclude_auxiliary_faces() -> Result<()> {
    let mut mesh = CsgMesh::from_obj(TRIANGLE)?;
    mesh.indices.extend([2, 1, 0]);
    mesh.boundaries = vec![0, 3, 6];
    for format in [3, 4] {
        let mut decoded = CsgMesh::read(&mesh.encode(format)?)?;
        assert_eq!(decoded.boundaries, [0, 3, 6]);
        decoded.retain_visual();
        assert_eq!(decoded.indices, [0, 1, 2]);
    }
    return Ok(());
}

#[test]
fn oversized_tables_do_not_allocate_from_unchecked_counts() -> Result<()> {
    let mut bytes = obj_to_csgmdl(TRIANGLE, 2)?;
    xor_buffer(&mut bytes);
    bytes[42..46].fill(255);
    xor_buffer(&mut bytes);
    assert!(CsgMesh::read(&bytes).is_err());
    return Ok(());
}

#[test]
fn multi_obj_places_parts_in_world_space() -> Result<()> {
    let mesh = CsgMesh::from_obj(TRIANGLE)?;
    let transform = Transform::from_components([2., 3., 4., 0., -1., 0., 1., 0., 0., 0., 0., 1.]);
    let parts = [
        Part {
            name: "A".to_owned(),
            negative: false,
            mesh: &mesh,
            transform: None,
        },
        Part {
            name: "B".to_owned(),
            negative: true,
            mesh: &mesh,
            transform: Some(transform),
        },
    ];
    let obj = multi_obj(&parts, "a.mtl")?;
    let obj = String::from_utf8_lossy(&obj);
    assert!(obj.contains("mtllib a.mtl"));
    assert!(obj.contains("o B\nusemtl NegativePartMaterial"));
    assert!(obj.contains("v 2 4 4 "));
    assert!(obj.contains("vn -1 0 0"));
    assert!(obj.contains("f 4/4/4 5/5/5 6/6/6"));
    return Ok(());
}

#[test]
fn invalid_obj_keeps_the_original_mesh() -> std::result::Result<(), Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let root = document.insert("PartOperationAsset", None)?;
    let data = obj_to_csgmdl(TRIANGLE, 5)?;
    let asset = document.get_mut(root).ok_or("missing asset")?;
    asset
        .properties
        .insert("MeshData", Variant::BinaryString(data));

    let original = document.clone();
    assert!(super::replace_mesh(&mut document, "f 1 2 3", None).is_err());
    assert_eq!(document, original);
    assert_eq!(
        super::replace_mesh(&mut document, TRIANGLE, None)?,
        super::MeshReplacement {
            roots: 1,
            version: 5
        }
    );
    let visual = super::visual_mesh(&document)?;
    assert_eq!(visual.mesh.indices, [0, 1, 2]);
    assert_eq!(visual.name, super::DEFAULT_NAME);
    return Ok(());
}

#[test]
fn faces5_keeps_auxiliary_faces_out_of_the_visible_range() -> Result<()> {
    let mut mesh = CsgMesh::from_obj(TRIANGLE)?;
    mesh.indices.extend([2, 1, 0]);
    mesh.boundaries = vec![0, 3, 6];
    let decoded = CsgMesh::read(&mesh.encode(5)?)?;
    assert_eq!(decoded.indices, [0, 1, 2]);

    // Boundaries that don't cover the indices are refused, as in v3 and v4
    mesh.boundaries = vec![0, 3];
    assert!(mesh.encode(5).is_err());
    return Ok(());
}

#[test]
fn colors_survive_repeated_conversion() -> Result<()> {
    let vertices = (0..=255)
        .map(|value| CsgVertex {
            position: [f64::from(value), 0., 0.],
            color: [value, 255 - value, 0, 255],
            ..Default::default()
        })
        .collect();
    let mesh = CsgMesh {
        vertices,
        indices: (0..255).collect(),
        ..Default::default()
    };
    let imported = CsgMesh::from_obj(&mesh.intermediary()?)?;
    for vertex in &imported.vertices {
        let value = vertex.position[0] as u8;
        assert_eq!(vertex.color, [value, 255 - value, 0, 255]);
    }
    return Ok(());
}

#[test]
fn replaced_geometry_is_stored_as_the_original_was()
-> std::result::Result<(), Box<dyn std::error::Error>> {
    let data = obj_to_csgmdl(TRIANGLE, 3)?;
    let mut document = Document::new();
    let shared = document.insert("UnionOperation", None)?;
    let plain = document.insert("UnionOperation", None)?;
    for (referent, value) in [
        (shared, Variant::SharedString(data.clone().into())),
        (plain, Variant::BinaryString(data.clone())),
    ] {
        document
            .get_mut(referent)
            .ok_or("missing union")?
            .properties
            .insert("MeshData", value);
    }
    let larger = format!("{TRIANGLE}\nf 3 2 1\n");
    super::replace_mesh(&mut document, larger.as_str(), None)?;

    let data = obj_to_csgmdl(larger.as_str(), 3)?;
    let stored = |referent| {
        document
            .get(referent)
            .and_then(|instance| instance.properties.get("MeshData"))
    };
    assert_eq!(
        stored(shared),
        Some(&Variant::SharedString(data.clone().into()))
    );
    assert_eq!(stored(plain), Some(&Variant::BinaryString(data)));
    return Ok(());
}
