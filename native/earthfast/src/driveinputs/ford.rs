//! Closest point on a road, in the same order as the ENU array operations.
use crate::dm::Dm;

pub(super) struct Hit {
    pub distance: f64,
    pub center: [f64; 2],
    pub axis: [f64; 2],
    pub half: f64,
}
pub(super) struct Line {
    pub points: Vec<[f64; 2]>,
    pub half: f64,
}

impl Line {
    pub fn closest(&self, x: f64, y: f64) -> Option<Hit> {
        let mut best: Option<Hit> = None;
        for pair in self.points.windows(2) {
            let [ax, ay] = pair[0];
            let dx = pair[1][0] - ax;
            let dy = pair[1][1] - ay;
            let mut norm = dx * dx + dy * dy;
            if norm < 1e-9 {
                norm = 1e-9;
            }
            let t = (((x - ax) * dx + (y - ay) * dy) / norm).clamp(0., 1.);
            let center = [ax + dx * t, ay + dy * t];
            let distance = (center[0] - x).dhypot(center[1] - y);
            // argmin returns the first equal minimum, and the first NaN.
            if distance.is_nan() || best.as_ref().is_none_or(|b| distance < b.distance) {
                let len = norm.sqrt();
                best = Some(Hit {
                    distance,
                    center,
                    axis: [dx / len, dy / len],
                    half: self.half,
                });
                if distance.is_nan() {
                    break;
                }
            }
        }
        best
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn vertex_uses_first_segment() {
        let road = Line {
            points: vec![[0., 0.], [3., 0.], [3., 4.]],
            half: 2.,
        };
        let hit = road.closest(3., 0.).unwrap();
        assert_eq!(hit.center, [3., 0.]);
        assert_eq!(hit.axis, [1., 0.]);
        assert_eq!(hit.half, 2.);
        assert_eq!(road.closest(-1., 0.).unwrap().distance, 1.);
    }
    #[test]
    fn zero_length_and_missing() {
        let mut road = Line {
            points: vec![[1., 2.], [1., 2.]],
            half: 2.,
        };
        assert_eq!(road.closest(2., 2.).unwrap().axis, [0., 0.]);
        road.points.pop();
        assert!(road.closest(2., 2.).is_none());
    }
}
