//! Rigid transforms in double precision: the one type every area does its
//! placement math with
//!
//! ```
//! use glam::DVec3;
//! use libfleasion::transform::Transform;
//!
//! let moved = Transform::from_components([1., 2., 3., 1., 0., 0., 0., 1., 0., 0., 0., 1.]);
//! assert_eq!(moved.point(DVec3::ZERO), DVec3::new(1., 2., 3.));
//! assert_eq!(moved * moved.inverse(), Transform::IDENTITY);
//! ```
//!
//! Documents store a CFrame in single precision, as [`rbx::CFrame`], which
//! converts to and from this type. With the `python` feature, Python sees
//! a transform as an `rbx.CFrame`.

use std::ops::Mul;

use glam::{DMat3, DQuat, DVec3};

use crate::rbx::{self, Variant};

/// A position and rotation, as Roblox's CFrame describes them
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Transform {
    /// The translation
    pub position: DVec3,
    /// The rotation matrix
    pub rotation: DMat3,
}

impl Transform {
    /// No translation and no rotation
    pub const IDENTITY: Self = Self {
        position: DVec3::ZERO,
        rotation: DMat3::IDENTITY,
    };

    /// A transform that only moves to `position`
    pub const fn from_position(position: DVec3) -> Self {
        return Self {
            position,
            rotation: DMat3::IDENTITY,
        };
    }

    /// A transform from its twelve components as Roblox lists them: X, Y,
    /// Z, then the rotation matrix row by row
    pub const fn from_components(values: [f64; 12]) -> Self {
        let [x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22] = values;
        return Self {
            position: DVec3::new(x, y, z),
            rotation: DMat3::from_cols(
                DVec3::new(r00, r10, r20),
                DVec3::new(r01, r11, r21),
                DVec3::new(r02, r12, r22),
            ),
        };
    }

    /// The twelve components as Roblox lists them: X, Y, Z, then the
    /// rotation matrix row by row
    pub fn components(&self) -> [f64; 12] {
        let [x, y, z] = self.position.to_array();
        let rows = self.rotation.transpose().to_cols_array();
        let mut values = [x, y, z, 0., 0., 0., 0., 0., 0., 0., 0., 0.];
        values[3..].copy_from_slice(&rows);
        return values;
    }

    /// The transform as a 4×4 matrix in column-major order, as OpenGL and
    /// glTF take it
    pub fn to_cols_array(&self) -> [f64; 16] {
        let [r00, r10, r20, r01, r11, r21, r02, r12, r22] = self.rotation.to_cols_array();
        let [x, y, z] = self.position.to_array();
        return [
            r00, r10, r20, 0., r01, r11, r21, 0., r02, r12, r22, 0., x, y, z, 1.,
        ];
    }

    /// A transform rotated by Euler angles in radians, applied in Roblox's
    /// XYZ order: the matrix is `Rx * Ry * Rz`
    pub fn from_euler_xyz(position: DVec3, [x, y, z]: [f64; 3]) -> Self {
        let rotation =
            DMat3::from_rotation_x(x) * DMat3::from_rotation_y(y) * DMat3::from_rotation_z(z);
        return Self { position, rotation };
    }

    /// The XYZ Euler angles of the rotation, in radians. Where the Y angle
    /// is a right angle, X absorbs the whole rotation and Z is 0
    pub fn euler_xyz(&self) -> [f64; 3] {
        let [r00, r01, r02, _, r11, r12, _, r21, r22] = self.rotation.transpose().to_cols_array();
        let y = r02.clamp(-1., 1.).asin();
        if y.cos().abs() > 1e-6 {
            return [(-r12).atan2(r22), y, (-r01).atan2(r00)];
        }
        return [r21.atan2(r11), y, 0.];
    }

    /// A point moved by the transform: rotated, then translated
    pub fn point(&self, point: DVec3) -> DVec3 {
        self.position + self.rotation * point
    }

    /// A direction turned by the transform's rotation alone
    pub fn direction(&self, direction: DVec3) -> DVec3 {
        self.rotation * direction
    }

    /// The transform with its rotation transposed, which inverts a rigid
    /// transform
    pub fn inverse(&self) -> Self {
        let rotation = self.rotation.transpose();
        return Self {
            position: -(rotation * self.position),
            rotation,
        };
    }

    /// The transform `alpha` of the way to `other`: positions interpolate
    /// in a line and rotations along the shorter arc
    pub fn lerp(&self, other: &Self, alpha: f64) -> Self {
        let start = DQuat::from_mat3(&self.rotation);
        let end = DQuat::from_mat3(&other.rotation);
        return Self {
            position: self.position.lerp(other.position, alpha),
            rotation: DMat3::from_quat(start.slerp(end, alpha)),
        };
    }
}

impl Default for Transform {
    fn default() -> Self {
        Self::IDENTITY
    }
}

impl Mul for Transform {
    type Output = Self;

    /// The transform that applies `other`, then `self`
    fn mul(self, other: Self) -> Self {
        return Self {
            position: self.point(other.position),
            rotation: self.rotation * other.rotation,
        };
    }
}

impl From<&rbx::CFrame> for Transform {
    fn from(frame: &rbx::CFrame) -> Self {
        Self::from_components(frame.components().map(f64::from))
    }
}

impl From<rbx::CFrame> for Transform {
    fn from(frame: rbx::CFrame) -> Self {
        Self::from(&frame)
    }
}

impl From<Transform> for rbx::CFrame {
    /// The transform as a document stores it, in single precision
    fn from(transform: Transform) -> Self {
        Self::from_components(transform.components().map(|value| value as f32))
    }
}

impl From<Transform> for Variant {
    fn from(transform: Transform) -> Self {
        Variant::CFrame(transform.into())
    }
}
