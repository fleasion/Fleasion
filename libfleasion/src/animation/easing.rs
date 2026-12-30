//! How a pose moves to the next pose of its part: the easing styles of a
//! KeyframeSequence

use std::f64::consts::TAU;

use super::choice;
use crate::rbx::Instance;
use crate::transform::Transform;

/// The shape of the movement between two poses, by its `PoseEasingStyle`
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Style {
    Linear,
    Constant,
    Elastic,
    Cubic,
    Bounce,
}

/// Which end of the movement the shape applies to
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Direction {
    In,
    Out,
    InOut,
}

/// How a pose moves to the next one its part has
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Easing {
    style: Style,
    direction: Direction,
}

impl Easing {
    pub(super) const LINEAR: Self = Self {
        style: Style::Linear,
        direction: Direction::In,
    };

    /// The easing of a Pose or NumberPose. Without one it is linear
    pub(super) fn read(pose: &Instance) -> Self {
        let direction = match choice(pose, "EasingDirection") {
            1 => Direction::Out,
            2 => Direction::InOut,
            _ => Direction::In,
        };

        // Roblox plays its first Cubic style, 3, with its direction reversed,
        // and kept it that way when it added CubicV2, 5
        let (style, direction) = match (choice(pose, "EasingStyle"), direction) {
            (1, direction) => (Style::Constant, direction),
            (2, direction) => (Style::Elastic, direction),
            (3, Direction::In) => (Style::Cubic, Direction::Out),
            (3, Direction::Out) => (Style::Cubic, Direction::In),
            (3 | 5, direction) => (Style::Cubic, direction),
            (4, direction) => (Style::Bounce, direction),
            _ => (Style::Linear, direction),
        };
        return Self { style, direction };
    }

    /// Whether the movement is in a line, so that any piece of it is too
    pub(super) fn is_linear(self) -> bool {
        self.style == Style::Linear
    }

    /// For a constant pose, when the next replaces it, from 0 to 1 of the
    /// time between them. `None` for a pose that moves
    ///
    /// The pose is held to the end with `Out`, replaced at once with `In`,
    /// and replaced halfway with `InOut`.
    pub(super) fn step(self) -> Option<f64> {
        if self.style != Style::Constant {
            return None;
        }
        return Some(match self.direction {
            Direction::In => 0.,
            Direction::Out => 1.,
            Direction::InOut => 0.5,
        });
    }

    /// How far the movement is at `alpha` of its time, both from 0 to 1.
    /// Elastic goes past either end
    pub(super) fn progress(self, alpha: f64) -> f64 {
        if alpha <= 0. || alpha.is_nan() {
            return 0.;
        }
        if alpha >= 1. {
            return 1.;
        }
        if let Some(step) = self.step() {
            return if alpha >= step { 1. } else { 0. };
        }
        return match self.direction {
            Direction::In => self.style.shape(alpha),
            Direction::Out => 1. - self.style.shape(1. - alpha),
            Direction::InOut => self.style.in_out(alpha),
        };
    }
}

impl Style {
    /// The style's `In` movement at `alpha`, which the other directions
    /// mirror
    fn shape(self, alpha: f64) -> f64 {
        return match self {
            Self::Linear | Self::Constant => alpha,
            Self::Cubic => alpha.powi(3),
            Self::Elastic => swing(alpha, 0.3),
            Self::Bounce => 1. - fall(1. - alpha),
        };
    }

    /// The style's `InOut` movement at `alpha`, which goes in up to the
    /// middle and mirrors that from there
    fn in_out(self, alpha: f64) -> f64 {
        if alpha > 0.5 {
            return match self {
                // Roblox bounces in a second time instead
                Self::Bounce => 0.5 + self.shape(alpha * 2. - 1.) / 2.,
                _ => 1. - self.in_out(1. - alpha),
            };
        }
        return match self {
            // Its waves are longer than those of `In` and `Out`
            Self::Elastic => swing(alpha * 2., 0.45) / 2.,
            _ => self.shape(alpha * 2.) / 2.,
        };
    }
}

/// How far something on a spring has come at `alpha` of its time, when it
/// swings ever wider before it goes, a wave taking `period`
fn swing(alpha: f64, period: f64) -> f64 {
    let back = alpha - 1.;
    return -(10. * back).exp2() * ((back - period / 4.) * TAU / period).sin();
}

/// How far something dropped has come at `alpha` of its time, when it
/// bounces three times before it rests
fn fall(alpha: f64) -> f64 {
    let bounce = |middle: f64, top: f64| 7.5625 * (alpha - middle / 2.75).powi(2) + top;
    return match alpha * 2.75 {
        ..1. => bounce(0., 0.),
        ..2. => bounce(1.5, 0.75),
        ..2.5 => bounce(2.25, 0.9375),
        _ => bounce(2.625, 0.984375),
    };
}

/// A part's movement from one of its poses to the next
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Motion {
    /// When it starts and ends, in seconds
    pub(super) times: [f64; 2],
    /// The poses it starts and ends at
    pub(super) poses: [Transform; 2],
    pub(super) easing: Easing,
}

impl Motion {
    /// The part's pose at `time`
    pub(super) fn at(&self, time: f64) -> Transform {
        let [start, end] = self.times;
        let alpha = if end > start {
            (time - start) / (end - start)
        } else {
            0.
        };
        let [from, to] = &self.poses;
        return from.lerp(to, self.easing.progress(alpha));
    }
}
