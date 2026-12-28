use super::{Geometry, Mesh, Result, TriangleMesh as _, obj_to_mesh, to_obj};

const TRIANGLE: &str = "v 0 0 0 1 0 0\nv 1 0 0\nv 0 1 0\nvt 0.25 0.75\nf 1/1 2 3\n";

#[test]
fn v2_preserves_colors_and_flips_texture_v_once() -> Result<()> {
    let bytes = obj_to_mesh(TRIANGLE)?;
    assert_eq!(&bytes[..17], b"version 2.00\n\x0c\0\x28\x0c");
    assert_eq!(&bytes[53..57], &0.25f32.to_le_bytes());
    let mesh = Mesh::read(&bytes)?;
    assert_eq!(mesh.vertices[0].uv, [0.25, 0.75, 0.]);
    assert_eq!(mesh.vertices[0].color, [255, 0, 0, 255]);
    assert_eq!(mesh.vertices[1].color, [255; 4]);
    assert_eq!(mesh.faces, [[0, 1, 2]]);
    return Ok(());
}

#[test]
fn relative_indices_seams_and_fan_triangulation() -> Result<()> {
    let obj = "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nvt 0 0\nf -4 -3 -2 -1 # quad\nf 1/1 3 4";
    let mesh = Mesh::from_obj(obj)?;
    assert_eq!(mesh.faces, [[0, 1, 2], [0, 2, 3], [4, 2, 3]]);
    assert_eq!(mesh.vertices.len(), 5);
    assert!(Mesh::from_obj("v 0 0 0\nf -2 1 1").is_err());
    return Ok(());
}

#[test]
fn v3_reads_colorless_vertices_and_limits_faces_to_first_lod() -> Result<()> {
    let original = obj_to_mesh(TRIANGLE)?;
    let mut bytes = b"version 3.01\n\x10\0\x24\x0c\x04\0\x03\0".to_vec();
    bytes.extend(3u32.to_le_bytes());
    bytes.extend(2u32.to_le_bytes());
    for row in original[25..145].as_chunks::<40>().0 {
        bytes.extend(&row[..36]);
    }
    for i in [0u32, 1, 2, 1, 2, 0, 0, 1, 2] {
        bytes.extend(i.to_le_bytes());
    }
    let mesh = Mesh::read(&bytes)?;
    assert_eq!(mesh.faces, [[0, 1, 2]]);
    assert_eq!(mesh.vertices[0].color, [255; 4]);
    return Ok(());
}

#[test]
fn short_tables_and_bad_indices_fail_before_export() -> Result<()> {
    let mut bytes = obj_to_mesh(TRIANGLE)?;
    for end in 0..bytes.len() {
        assert!(to_obj(&bytes[..end]).is_err(), "prefix {end}");
    }
    let end = bytes.len();
    bytes[end - 4..].copy_from_slice(&3u32.to_le_bytes());
    assert!(Mesh::read(&bytes).is_err());
    bytes[17..21].fill(255);
    assert!(Mesh::read(&bytes).is_err());
    return Ok(());
}

#[test]
fn v1_preserves_the_third_uv_and_scales_only_100() -> Result<()> {
    let rows = "[2,0,0][0,1,0][0,0,3]".repeat(3);
    for (version, x) in [("1.00", 1.), ("1.01", 2.)] {
        let data = format!("version {version}\r\n1\r\n{rows}");
        let mesh = Mesh::read(data.as_bytes())?;
        assert_eq!(mesh.vertices[0].position, [x, 0., 0.]);
        assert_eq!(mesh.vertices[0].uv, [0., 1., 3.]);
    }
    return Ok(());
}

#[test]
fn readers_open_files_themselves() -> Result<()> {
    let directory = std::env::temp_dir().join(format!("libfleasion-mesh-{}", std::process::id()));
    let obj = directory.join("triangle.obj");
    let mesh = directory.join("nested").join("triangle.mesh");
    crate::source::write(&obj, TRIANGLE.as_bytes())?;
    crate::source::write(&mesh, &obj_to_mesh(&obj)?)?;

    assert_eq!(to_obj(&mesh)?, to_obj(&obj_to_mesh(TRIANGLE)?)?);
    assert_eq!(Mesh::read(&mesh)?.faces, [[0, 1, 2]]);
    assert!(super::is_mesh(&mesh));
    assert!(!super::is_mesh(&directory.join("missing.mesh")));
    assert!(matches!(
        Mesh::read(&directory.join("missing.mesh")),
        Err(super::MeshError::File(error)) if error.kind == std::io::ErrorKind::NotFound
    ));
    let _ = std::fs::remove_dir_all(&directory);
    return Ok(());
}

#[test]
fn geometry_lays_out_corners_with_their_normals_and_colors() -> Result<()> {
    // The first corner names a normal, the others take the triangle's
    let obj = "v 0 0 0 1 0 0\nv 2 0 0\nv 0 2 0\nvn 0 0 -1\nf 1//1 2 3\n";
    let geometry = Geometry::from_obj(obj)?;
    assert_eq!(geometry.triangle_count(), 1);
    assert_eq!(geometry.vertex_count(), 3);
    assert_eq!(geometry.positions(), [0., 0., 0., 2., 0., 0., 0., 2., 0.]);
    assert_eq!(geometry.normals(), [0., 0., -1., 0., 0., 1., 0., 0., 1.]);
    assert_eq!(&geometry.colors()[..6], [1., 0., 0., 1., 1., 1.]);

    // A FileMesh keeps every vertex's own normal, and frames to -1 to 1
    let mesh = Geometry::read(&obj_to_mesh(obj)?)?;
    assert_eq!(mesh.normals()[3..6], [0., 1., 0.]);
    assert_eq!(mesh, Mesh::read(&obj_to_mesh(obj)?)?.geometry());
    let framed = mesh.normalized();
    let extent = framed
        .positions()
        .iter()
        .fold(0f32, |extent, value| extent.max(value.abs()));
    assert!((extent - 1.).abs() < 1e-6);
    assert!((framed.positions()[0] + 0.5).abs() < 1e-6);
    return Ok(());
}

#[test]
fn geometry_skips_broken_triangles() {
    let mesh = Mesh {
        vertices: Mesh::from_obj("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
            .expect("a triangle")
            .vertices,
        faces: vec![[0, 1, 2], [0, 0, 1], [0, 1, 9]],
    };
    assert_eq!(mesh.geometry().triangle_count(), 1);
    assert_eq!(Geometry::default().normalized(), Geometry::default());
}

#[test]
fn cuboids_face_outward() {
    let cuboid = Geometry::cuboid([2., 4., 6.]);
    assert_eq!(cuboid.triangle_count(), 12);
    let positions = cuboid.positions().as_chunks::<9>().0;
    let normals = cuboid.normals().as_chunks::<9>().0;
    for (triangle, normal) in positions.iter().zip(normals) {
        let center: Vec<f32> = (0..3)
            .map(|axis| (triangle[axis] + triangle[axis + 3] + triangle[axis + 6]) / 3.)
            .collect();
        let outward: f32 = (0..3).map(|axis| center[axis] * normal[axis]).sum();
        assert!(outward > 0., "{triangle:?} faces inward");
    }
    let extent = cuboid
        .positions()
        .iter()
        .fold(0f32, |extent, value| extent.max(value.abs()));
    assert_eq!(extent, 3.);
}

#[test]
fn geometry_takes_one_color_for_every_corner() {
    let white = Geometry::cuboid([1., 2., 3.]);
    let teal = white.with_color(crate::rbx::Color3 {
        r: 0.,
        g: 0.5,
        b: 0.5,
    });
    assert_eq!(teal.positions(), white.positions());
    assert_eq!(teal.normals(), white.normals());
    assert_eq!(teal.colors().len(), white.colors().len());
    assert!(
        teal.colors()
            .chunks(3)
            .all(|corner| corner == [0., 0.5, 0.5])
    );
}

#[test]
fn vertex_colors_survive_repeated_conversion() -> Result<()> {
    let mut obj = String::new();
    for value in 0..=255 {
        let channel = f64::from(value) / 255.;
        obj.push_str(&format!("v {value} 0 0 {channel:.6} 0 1\n"));
    }
    obj.push_str("v 256 0 0 254.6 0 2\n");
    for first in 1..=255 {
        obj.push_str(&format!("f {first} {} {}\n", first + 1, first % 254 + 1));
    }
    let mut mesh = Mesh::from_obj(&*obj)?;
    for _ in 0..3 {
        mesh = Mesh::read(&obj_to_mesh(&mesh.to_obj()?)?)?;
    }
    for vertex in &mesh.vertices {
        let expected = match vertex.position[0] as usize {
            256 => 255,
            value => value as u8,
        };
        assert_eq!(vertex.color[0], expected);
    }
    return Ok(());
}
