//! Line of sight over the anchor's row-major elevation maxima. The DEM
//! grid is built separately. No projection, fetching or host handles here.

/// Sea-level horizon in metres. As in max(0., height), NaN loses to zero.
#[inline]
pub fn distance(height: f64, radius: f64) -> f64 {
    (2. * radius * if height > 0. { height } else { 0. }).sqrt()
}

/// Round the capped horizon plus anchor drift up to whole root tiles.
pub fn extent(eye: f64, margin: f64, radius: f64, top: f64, cap: f64, root: f64) -> f64 {
    let range = distance(eye, radius) + distance(top, radius);
    let units = ((if range < cap { range } else { cap } + margin) / root).ceil();
    if units.is_finite() {
        units.max(1.) * root
    } else {
        units
    }
}

pub struct View {
    pub eye: (f64, f64),
    pub reach: f64,
    pub radius: f64,
    pub limits: (f64, f64),
}

fn greater(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

impl View {
    /// (Clamped radius, highest visible cell). A cell's distance is
    /// measured to the nearest point of its closed footprint.
    pub fn scan(&self, z: &[f64], edges: &[f64], cell: f64) -> Option<(f64, f64)> {
        let n = edges.len();
        if n.checked_mul(n)? != z.len() {
            return None;
        }
        let gap = |e: f64, p: f64| greater(greater(e - p, 0.), p - (e + cell));
        let dx: Vec<_> = edges.iter().map(|&e| gap(e, self.eye.0)).collect();
        let mut peak = None;
        for (row, &edge) in z.chunks_exact(n.max(1)).zip(edges) {
            let dy = gap(edge, self.eye.1);
            for (&height, &x) in row.iter().zip(&dx) {
                // NaN failed the original visibility comparison. Once a
                // cell is visible, a tie keeps its sign even at zero.
                if height.is_nan() || peak.is_some_and(|best| height <= best) {
                    continue;
                }
                let limit = self.reach + distance(height, self.radius);
                // The inner square lies well inside the visibility disc,
                // and either gap above twice the limit is well outside.
                // Keep deterministic hypot near the boundary, for tiny
                // distances and for non-finite limits.
                if limit >= 1. && limit.is_finite() {
                    if x > 2. * limit || dy > 2. * limit {
                        continue;
                    }
                    if x <= 0.5 * limit && dy <= 0.5 * limit {
                        peak = Some(height);
                        continue;
                    }
                }
                if libm::hypot(x, dy) <= limit {
                    peak = Some(height);
                }
            }
        }
        let peak = peak.unwrap_or(0.);
        let d = greater(self.reach + distance(peak, self.radius), self.limits.0);
        Some((if self.limits.1 < d { self.limits.1 } else { d }, peak))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn view() -> View {
        View {
            eye: (0., 0.),
            reach: 0.,
            radius: 0.5,
            limits: (0., 100.),
        }
    }

    #[test]
    fn cap_precedes_drift_and_rounding() {
        assert_eq!(extent(100., 1., 0.5, 4., 8., 4.), 12.);
        assert_eq!(extent(-1., -12., 0.5, 4., 8., 4.), 4.);
        assert_eq!(extent(4., 0., 0.5, 4., 8., 4.), 4.);
        assert_eq!(distance(f64::NAN, 1.), 0.);
        assert!(distance(1., -1.).is_nan());
    }

    #[test]
    fn closed_edge_and_invisible_taller_peak() {
        let z = [1., 9., f64::NAN, 16.];
        assert_eq!(view().scan(&z, &[0., 3.], 1.), Some((3., 9.)));
        assert_eq!(
            view().scan(&z, &[0., 3.0000000000000004], 1.),
            Some((1., 1.))
        );
    }

    #[test]
    fn first_visible_zero_wins_and_negative_maxima_survive() {
        let z = [-0., 0., 0., -0.];
        let (_, peak) = view().scan(&z, &[-1., 0.], 1.).unwrap();
        assert!(peak.is_sign_negative());
        assert_eq!(
            view().scan(&[-3., -9., -5., -6.], &[-1., 0.], 1.),
            Some((0., -3.))
        );
    }

    #[test]
    fn inner_square_and_outer_rejection_preserve_the_diagonal() {
        let v = View {
            reach: 10.,
            ..view()
        };
        assert_eq!(v.scan(&[1.], &[5.], 1.), Some((11., 1.)));
        assert_eq!(v.scan(&[1.], &[8.], 1.), Some((10., 0.)));
        assert_eq!(v.scan(&[1.], &[24.], 1.), Some((10., 0.)));
    }

    #[test]
    fn empty_malformed_and_bounded() {
        let v = View {
            limits: (2., 5.),
            ..view()
        };
        assert_eq!(v.scan(&[], &[], 1.), Some((2., 0.)));
        assert_eq!(v.scan(&[1.], &[], 1.), None);
        assert_eq!(v.scan(&[f64::NAN], &[0.], 1.), Some((2., 0.)));
        assert_eq!(v.scan(&[64.], &[0.], 1.), Some((5., 64.)));
    }
}
