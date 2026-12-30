//! Sample road cuts used to protect tunnel approaches from sea tiles.
//! The frame and DEM providers live in the host. The planner works only
//! with flat ENU samples, without joining all the cached cells.

pub type Point = [f64; 2];
type Hypot = fn(f64, f64) -> f64;
type Interp = fn(&[f64], &[f64], &[f64], Option<f64>, Option<f64>) -> Vec<f64>;

/// Lay roads out on one interpolation axis, with a two-step gap per line.
/// Keep the running arc across lines. Restarting the cumulative sum at
/// each boundary changes the last bits of the original lattice.
pub fn sample(
    x: &[f64],
    y: &[f64],
    lengths: &[usize],
    step: f64,
    hypot: Hypot,
    interp: Interp,
) -> Option<Vec<Point>> {
    if !step.is_finite() || step <= 0. || x.len() != y.len() {
        return None;
    }
    let mut axis = Vec::with_capacity(x.len());
    let mut query = Vec::new();
    let (mut arc, mut base, mut start) = (0., 0., 0usize);
    for &n in lengths {
        let end = start.checked_add(n)?;
        if n < 2 || end > x.len() {
            return None;
        }
        let first = arc;
        let shift = first - base;
        axis.push(first - shift);
        for j in start + 1..end {
            arc += hypot(x[j] - x[j - 1], y[j] - y[j - 1]);
            axis.push(arc - shift);
        }
        let length = arc - first;
        if !length.is_finite() {
            return None;
        }
        let count = ((length / step).floor() as usize).checked_add(1)?;
        query.try_reserve(count).ok()?;
        query.extend((0..count).map(|i| i as f64 * step + base));
        base += length + 2. * step;
        start = end;
    }
    if start != x.len() {
        return None;
    }
    if axis.is_empty() {
        return Some(Vec::new());
    }
    let east = interp(&query, &axis, x, None, None);
    let north = interp(&query, &axis, y, None, None);
    Some(east.into_iter().zip(north).map(|(x, y)| [x, y]).collect())
}

pub struct Filter {
    pub player: Point,
    pub radius: f64,
    pub max_raw: f64,
    pub max_tunnel: f64,
}

impl Filter {
    /// Reject high samples and points outside the bounding square before
    /// computing exact distances. A scalar raw height broadcasts.
    pub fn append(
        &self,
        out: &mut Vec<Point>,
        under: &mut Vec<bool>,
        xy: &[f64],
        raw: Option<&[f64]>,
        tunnel: Option<&[bool]>,
        hypot: Hypot,
    ) -> Option<()> {
        if raw.is_some() && tunnel.is_some_and(|v| v.len() != 1 && v.len() != xy.len() / 2) {
            return None;
        }
        if xy.len() % 2 != 0 || raw.is_some_and(|v| v.len() != 1 && v.len() != xy.len() / 2) {
            return None;
        }
        for (i, p) in xy.chunks_exact(2).enumerate() {
            let mut bore = false;
            if let Some(r) = raw {
                let z = if r.len() == 1 { r[0] } else { r[i] };
                bore = z < self.max_tunnel
                    && tunnel.is_some_and(|v| v[if v.len() == 1 { 0 } else { i }]);
                if !(z < self.max_raw || bore) {
                    continue;
                }
            }
            let dx = p[0] - self.player[0];
            let dy = p[1] - self.player[1];
            if dx.abs() <= self.radius && dy.abs() <= self.radius && hypot(dx, dy) <= self.radius {
                out.push([p[0], p[1]]);
                under.push(bore);
            }
        }
        Some(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn norm(x: f64, y: f64) -> f64 {
        (x * x + y * y).sqrt()
    }
    fn filter() -> Filter {
        Filter {
            player: [0., 0.],
            radius: 5.,
            max_raw: 5.,
            max_tunnel: 8.,
        }
    }

    #[test]
    fn each_line_starts_fresh() {
        let check: Interp = |at, axis, _, _, _| {
            assert_eq!(axis, [0., 5., 9., 10.]);
            assert_eq!(at, [0., 2., 4., 9.]);
            at.to_vec()
        };
        let got = sample(
            &[0., 3., 100., 101.],
            &[0., 4., 7., 7.],
            &[2, 2],
            2.,
            norm,
            check,
        )
        .unwrap();
        assert_eq!(got.len(), 4);
        assert!(sample(&[0.; 2], &[0.; 2], &[2], 0., norm, check).is_none());
    }

    #[test]
    fn boundaries_and_chunk_order() {
        let (mut v, mut under) = (Vec::new(), Vec::new());
        let mut add = |xy: &[f64], raw: Option<&[f64]>, tunnel: Option<&[bool]>| {
            filter().append(&mut v, &mut under, xy, raw, tunnel, norm)
        };
        let xy = [3., 4., 0., 1., 1., 2.];
        add(&xy, Some(&[0., 5., f64::NAN]), None).unwrap();
        add(&[-5., 0., 4., 4.], Some(&[4.]), None).unwrap();
        add(&xy, Some(&[8., 7., 7.]), Some(&[true, true, false])).unwrap();
        assert!(add(&[1., 0.], Some(&[]), None).is_none());
        assert_eq!(v, [[3., 4.], [-5., 0.], [0., 1.]]);
        assert_eq!(under, [false, false, true]);
    }
}
