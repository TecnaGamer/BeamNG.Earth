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
    pub max_grade: f64,
    pub shore: f64,
}

impl Filter {
    /// Reject high samples and points outside the bounding square before
    /// computing exact distances. A scalar raw height broadcasts.
    #[cfg(test)]
    pub fn append(
        &self,
        out: &mut Vec<Point>,
        xy: &[f64],
        raw: Option<&[f64]>,
        hypot: Hypot,
    ) -> Option<()> {
        self.append_masked(out, &mut Vec::new(), xy, raw, None, 0., hypot)
    }

    pub fn append_masked(
        &self,
        out: &mut Vec<Point>,
        under: &mut Vec<bool>,
        xy: &[f64],
        raw: Option<&[f64]>,
        tunnel: Option<&[bool]>,
        max_tunnel: f64,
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
                bore =
                    z < max_tunnel && tunnel.is_some_and(|v| v[if v.len() == 1 { 0 } else { i }]);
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

    #[cfg(test)]
    pub fn probe<E>(
        &self,
        points: &mut Vec<Point>,
        mut grade: impl FnMut(&[Point]) -> Result<Vec<f64>, E>,
        mut sea: impl FnMut(&[Point], Point) -> Result<Vec<bool>, E>,
    ) -> Result<(), E> {
        let mut mask = vec![false; points.len()];
        self.probe_masked(points, &mut mask, 0., |p, _| grade(p), sea)
    }

    pub fn probe_masked<E>(
        &self,
        points: &mut Vec<Point>,
        under: &mut Vec<bool>,
        half: f64,
        mut grade: impl FnMut(&[Point], &[bool]) -> Result<Vec<f64>, E>,
        mut sea: impl FnMut(&[Point], Point) -> Result<Vec<bool>, E>,
    ) -> Result<(), E> {
        if points.is_empty() {
            return Ok(());
        }
        let mut levels = grade(points, under)?.into_iter();
        let mut keep = |points: &mut Vec<Point>, retain: &mut dyn FnMut(bool) -> bool| {
            let (mut src, mut dst) = (0, 0);
            points.retain(|_| {
                let bore = under[src];
                src += 1;
                if !retain(bore) {
                    return false;
                }
                under[dst] = bore;
                dst += 1;
                true
            });
            under.truncate(dst);
        };
        keep(points, &mut |bore| {
            bore || levels.next().is_some_and(|z| z < self.max_grade)
        });
        let d = self.shore;
        let a = 0.7 * d;
        // Probe the road, then the cardinal and diagonal offsets in order.
        // Compact at every step so a rejected point is never queried again.
        for offset in [
            [0., 0.],
            [d, 0.],
            [-d, 0.],
            [0., d],
            [0., -d],
            [a, a],
            [-a, a],
            [a, -a],
            [-a, -a],
        ] {
            if points.is_empty() {
                break;
            }
            let mut wet = sea(points, offset)?.into_iter();
            keep(points, &mut |_| wet.next() == Some(false));
        }
        if under.iter().any(|&b| b) {
            for [dx, dy] in [[half, 0.], [-half, 0.], [0., half], [0., -half]] {
                for (i, &bore) in under.iter().enumerate() {
                    if bore {
                        let [x, y] = points[i];
                        points.push([x + dx, y + dy]);
                    }
                }
            }
        }
        Ok(())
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
            max_grade: -0.5,
            shore: 32.,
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
        let mut v = Vec::new();
        filter()
            .append(
                &mut v,
                &[3., 4., 0., 1., 1., 2.],
                Some(&[0., 5., f64::NAN]),
                norm,
            )
            .unwrap();
        filter()
            .append(&mut v, &[-5., 0., 4., 4.], Some(&[4.]), norm)
            .unwrap();
        assert_eq!(v, [[3., 4.], [-5., 0.]]);
        assert!(filter()
            .append(&mut v, &[1., 0.], Some(&[]), norm)
            .is_none());
    }

    #[test]
    fn stops_when_every_cut_is_wet() {
        let mut p = vec![[0., 0.], [1., 1.], [2., 2.]];
        let mut calls = Vec::new();
        filter()
            .probe::<()>(
                &mut p,
                |_| Ok(vec![-0.5, -1., -1.]),
                |p, offset| {
                    calls.push((p.len(), offset));
                    Ok(vec![true, false])
                },
            )
            .unwrap();
        assert_eq!(calls, [(2, [0., 0.]), (1, [32., 0.])]);
        assert!(p.is_empty());
    }
}
