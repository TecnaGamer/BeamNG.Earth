//! roads._streets_over: the ground under a street that runs over a tunnel. Near a portal the motorway's trench is graded
//! back under the street's edge, and what lies on that ground went down with it: Fort McHenry's west mouth had East
//! McComas Street's sidewalk folded from the street through the vault to the motorway, a wall in the lane that stopped a
//! truck. Here the ground over the tube is held up across the street, its sidewalks included, at the street's own height.
//! IEEE products, sums and comparisons only: the same on every machine.
use crate::tunnelbeside::on_open;
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1};
use pyo3::prelude::*;

/// m a street's middle stands over the tube's floor at least to be a street over it (not its own approach or a ramp)
const OVER_FLOOR_M: f64 = 4.0;
/// m the ground may lie under the street's middle as it is; from twice this on it is held at the middle's height
const SAG_M: f64 = 0.3;
/// m of street kept past a tube's side
const PAST_M: f64 = 3.0;
/// m past an open road's edge the ground is kept: a terrain square's diagonal, as one raised corner fills the square
const EDGE_M: f64 = 1.5;

/// The open roads at the tunnels' level: points [x, y], road i's from starts[i] to starts[i + 1], half its width.
pub type Open<'a> = (&'a [[f64; 2]], &'a [usize], &'a [f64]);

/// Tunnel parts: points [x, y, floor], part i's from starts[i] to starts[i + 1], the half width (m) of its ground,
/// its roof over the floor (m) and the lengths (m) of its two mouths, whose ground stays the road's.
pub struct Tubes<'a> {
    pub pts: &'a [[f64; 3]],
    pub starts: &'a [usize],
    pub half: &'a [f64],
    pub roof: &'a [f64],
    pub mouth: &'a [[f64; 2]],
}

/// The nearest point of the segment a-b to p: its place along it (not clamped) and the squared distance to the clamped.
fn foot(p: [f64; 2], a: &[f64; 3], b: &[f64; 3]) -> (f64, f64) {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy).max(1e-12);
    let c = t.clamp(0.0, 1.0);
    let (ox, oy) = (p[0] - a[0] - c * dx, p[1] - a[1] - c * dy);
    (t, ox * ox + oy * oy)
}

impl Tubes<'_> {
    /// The highest floor and the highest roof among the tubes under p, None where there is none or p is in a mouth.
    pub fn under(&self, p: [f64; 2]) -> Option<(f64, f64)> {
        let mut top: Option<(f64, f64)> = None;
        for i in 0..self.half.len() {
            let line = &self.pts[self.starts[i]..self.starts[i + 1]];
            let total: f64 = line.windows(2).map(|w| length(&w[0], &w[1])).sum();
            // (the nearest point of the whole line: nothing past the tube's own two ends)
            let (mut s, mut best, mut place) = (0.0, f64::INFINITY, None);
            for (k, w) in line.windows(2).enumerate() {
                let len = length(&w[0], &w[1]);
                let (t, d2) = foot(p, &w[0], &w[1]);
                if d2 < best {
                    best = d2;
                    let past = (k == 0 && t < 0.0) || (k + 2 == line.len() && t > 1.0);
                    let t = t.clamp(0.0, 1.0);
                    place = (!past).then(|| (s + t * len, w[0][2] + t * (w[1][2] - w[0][2])));
                }
                s += len;
            }
            let Some((at, f)) = place else { continue };
            if best > self.half[i] * self.half[i] {
                continue;
            }
            if at < self.mouth[i][0] || at > total - self.mouth[i][1] {
                return None;
            }
            let roof = f + self.roof[i];
            top = Some(top.map_or((f, roof), |v| (v.0.max(f), v.1.max(roof))));
        }
        top
    }

    /// Is p within `more` m of a tube's ground?
    fn near(&self, p: [f64; 2], more: f64) -> bool {
        (0..self.half.len()).any(|i| {
            let r = self.half[i] + more;
            self.pts[self.starts[i]..self.starts[i + 1]].windows(2).any(|w| foot(p, &w[0], &w[1]).1 <= r * r)
        })
    }
}

fn length(a: &[f64; 3], b: &[f64; 3]) -> f64 {
    ((b[0] - a[0]) * (b[0] - a[0]) + (b[1] - a[1]) * (b[1] - a[1])).sqrt()
}

/// The runs of a street's middle line (half its width with its sidewalks: half) over the tubes, a point every step m.
pub fn runs(line: &[[f64; 2]], half: f64, step: f64, tubes: &Tubes) -> Vec<Vec<[f64; 2]>> {
    let mut out: Vec<Vec<[f64; 2]>> = Vec::new();
    let mut run: Vec<[f64; 2]> = Vec::new();
    for (k, w) in line.windows(2).enumerate() {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let n = ((d[0] * d[0] + d[1] * d[1]).sqrt() / step).ceil().max(1.0) as usize;
        for j in (if k == 0 { 0 } else { 1 })..=n {
            let t = j as f64 / n as f64;
            let p = [w[0][0] + t * d[0], w[0][1] + t * d[1]];
            if tubes.near(p, half + PAST_M) {
                run.push(p);
            } else if !run.is_empty() {
                out.push(std::mem::take(&mut run));
            }
        }
    }
    out.push(run);
    out.retain(|r| r.len() >= 2);
    out
}

/// The ground z at p held up under the streets over the tubes: streets' runs [x, y, height of the middle] from
/// starts[i] to starts[i + 1], each with half its width. Not on an open road beside a tube: a street over it is a bridge.
#[allow(clippy::too_many_arguments)]
pub fn held(p: [f64; 2], z: f64, streets: &[[f64; 3]], starts: &[usize], half: &[f64], tubes: &Tubes, open: Open) -> f64 {
    let mut out = z;
    let mut under: Option<Option<(f64, f64)>> = None;
    for i in 0..half.len() {
        let mut best = (f64::INFINITY, 0.0);
        for w in streets[starts[i]..starts[i + 1]].windows(2) {
            let (t, d2) = foot(p, &w[0], &w[1]);
            if d2 < best.0 {
                best = (d2, w[0][2] + t.clamp(0.0, 1.0) * (w[1][2] - w[0][2]));
            }
        }
        let sag = best.1 - z;
        if best.0 > half[i] * half[i] || sag.is_nan() || sag <= SAG_M {
            continue;
        }
        let Some((floor, roof)) = *under.get_or_insert_with(|| tubes.under(p)) else { return z };
        // (ground over the roof is a hillside or a lower street beside this one, no trench)
        if z < roof && best.1 > floor + OVER_FLOOR_M {
            if on_open(p, open.0, open.1, open.2, EDGE_M, false) {
                return z;
            }
            out = out.max(best.1 - (2.0 * SAG_M - sag).max(0.0));
        }
    }
    out
}

struct Owned {
    pts: Vec<[f64; 3]>,
    starts: Vec<usize>,
    half: Vec<f64>,
    roof: Vec<f64>,
    mouth: Vec<[f64; 2]>,
}

impl Owned {
    fn tubes(&self) -> Tubes<'_> {
        Tubes { pts: &self.pts, starts: &self.starts, half: &self.half, roof: &self.roof, mouth: &self.mouth }
    }
}

fn points(a: &PyReadonlyArray2<'_, f64>) -> Vec<[f64; 3]> {
    a.as_array().outer_iter().map(|r| [r[0], r[1], r[2]]).collect()
}

fn offsets(starts: &PyReadonlyArray1<'_, i64>, parts: usize, n: usize) -> PyResult<Vec<usize>> {
    let s: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    if s.len() != parts + 1 || s.windows(2).any(|w| w[0] > w[1]) || s.last().is_some_and(|&v| v > n) {
        return Err(pyo3::exceptions::PyValueError::new_err("streets over tunnels: the arrays do not fit"));
    }
    Ok(s)
}

fn owned(pts: &PyReadonlyArray2<'_, f64>, starts: &PyReadonlyArray1<'_, i64>, half: &PyReadonlyArray1<'_, f64>,
         roof: &PyReadonlyArray1<'_, f64>, mouth: &PyReadonlyArray2<'_, f64>) -> PyResult<Owned> {
    let m = mouth.as_array();
    let (half, roof) = (half.as_array().to_vec(), roof.as_array().to_vec());
    if roof.len() != half.len() || pts.as_array().ncols() != 3 || m.ncols() != 2 || m.nrows() != half.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("streets over tunnels: tubes (n, 3), mouths (k, 2)"));
    }
    let starts = offsets(starts, half.len(), pts.as_array().nrows())?;
    Ok(Owned { pts: points(pts), starts, half, roof, mouth: m.outer_iter().map(|r| [r[0], r[1]]).collect() })
}

/// runs per street line (n, 2): a list of (k, 2) arrays.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn street_runs_over_tubes<'py>(py: Python<'py>, line: PyReadonlyArray2<'py, f64>, half: f64, step: f64,
                                   pts: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                                   tube_half: PyReadonlyArray1<'py, f64>, roof: PyReadonlyArray1<'py, f64>,
                                   mouth: PyReadonlyArray2<'py, f64>)
                                   -> PyResult<Vec<Bound<'py, PyArray2<f64>>>> {
    let t = owned(&pts, &starts, &tube_half, &roof, &mouth)?;
    let line: Vec<[f64; 2]> = line.as_array().outer_iter().map(|r| [r[0], r[1]]).collect();
    Ok(runs(&line, half, step.max(0.1), &t.tubes()).into_iter().map(|r| {
        let n = r.len();
        numpy::ndarray::Array2::from_shape_vec((n, 2), r.into_iter().flatten().collect()).expect("n x 2").into_pyarray(py)
    }).collect())
}

/// held for the points (px, py) with the ground z, in place.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn hold_streets_over_tubes(mut z: PyReadwriteArray1<'_, f64>, px: PyReadonlyArray1<'_, f64>, py: PyReadonlyArray1<'_, f64>,
                               streets: PyReadonlyArray2<'_, f64>, street_starts: PyReadonlyArray1<'_, i64>,
                               street_half: PyReadonlyArray1<'_, f64>, pts: PyReadonlyArray2<'_, f64>,
                               starts: PyReadonlyArray1<'_, i64>, tube_half: PyReadonlyArray1<'_, f64>,
                               roof: PyReadonlyArray1<'_, f64>, mouth: PyReadonlyArray2<'_, f64>,
                               open: PyReadonlyArray2<'_, f64>, open_starts: PyReadonlyArray1<'_, i64>,
                               open_half: PyReadonlyArray1<'_, f64>) -> PyResult<()> {
    let t = owned(&pts, &starts, &tube_half, &roof, &mouth)?;
    let half: Vec<f64> = street_half.as_array().to_vec();
    if streets.as_array().ncols() != 3 || open.as_array().ncols() != 2 || px.len()? != z.len()? || py.len()? != z.len()? {
        return Err(pyo3::exceptions::PyValueError::new_err("streets over tunnels: the arrays do not fit"));
    }
    let s0 = offsets(&street_starts, half.len(), streets.as_array().nrows())?;
    let s = points(&streets);
    let open: Vec<[f64; 2]> = open.as_array().outer_iter().map(|r| [r[0], r[1]]).collect();
    let open_half = open_half.as_array().to_vec();
    let open_starts = offsets(&open_starts, open_half.len(), open.len())?;
    let r = half.iter().cloned().fold(0.0, f64::max);
    let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
    for p in &s {
        for a in 0..2 {
            lo[a] = lo[a].min(p[a] - r);
            hi[a] = hi[a].max(p[a] + r);
        }
    }
    let tubes = t.tubes();
    for ((z, &x), &y) in z.as_array_mut().iter_mut().zip(px.as_array()).zip(py.as_array()) {
        if x >= lo[0] && x <= hi[0] && y >= lo[1] && y <= hi[1] {
            *z = held([x, y], *z, &s, &s0, &half, &tubes, (&open, &open_starts, &open_half));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const LINE: [[f64; 3]; 2] = [[0.0, 0.0, -4.0], [40.0, 0.0, -4.0]];

    const NONE: Open = (&[], &[0], &[]);

    fn tube<'a>(mouth: &'a [[f64; 2]]) -> Tubes<'a> {
        Tubes { pts: &LINE, starts: &[0, 2], half: &[9.0], roof: &[6.8], mouth }
    }

    /// (a street across the tube at x = 10, 3 m over the ground 0)
    const STREET: [[f64; 3]; 2] = [[10.0, -20.0, 3.0], [10.0, 20.0, 3.0]];

    fn at(p: [f64; 2], z: f64, t: &Tubes) -> f64 {
        held(p, z, &STREET, &[0, 2], &[7.0], t, NONE)
    }

    #[test]
    fn the_trench_does_not_reach_under_the_street() {
        let t = tube(&[[0.0, 0.0]]);
        assert_eq!(at([5.0, 2.0], -4.0, &t), 3.0);          // under its sidewalk
        assert_eq!(at([2.0, 2.0], -4.0, &t), -4.0);         // past it
        assert_eq!(at([5.0, 12.0], -4.0, &t), -4.0);        // beside the tube
        assert_eq!(at([5.0, 2.0], 5.0, &t), 5.0);           // a hill stays
        let high = [[10.0, -20.0, 9.0], [10.0, 20.0, 9.0]];
        assert_eq!(held([5.0, 2.0], 2.9, &high, &[0, 2], &[7.0], &t, NONE), 2.9);      // so does what lies on the roof
    }

    #[test]
    fn a_small_sag_stays_and_nothing_jumps() {
        let t = tube(&[[0.0, 0.0]]);
        assert_eq!(at([5.0, 2.0], 2.75, &t), 2.75);
        assert!((at([5.0, 2.0], 2.699, &t) - 2.7).abs() < 0.01);
        assert!((at([5.0, 2.0], 2.45, &t) - 2.95).abs() < 1e-9);
        assert_eq!(at([5.0, 2.0], 2.3, &t), 3.0);
    }

    #[test]
    fn nothing_before_the_mouth_is_filled() {
        // (Fort McHenry's west mouth again: held up past the last of a line's many points, a wall before the portal)
        let line: Vec<[f64; 3]> = (0..=10).map(|k| [4.0 * k as f64, 0.0, -4.0]).collect();
        let t = Tubes { pts: &line, starts: &[0, 11], half: &[9.0], roof: &[6.8], mouth: &[[0.0, 0.0]] };
        let street = [[41.0, -20.0, 3.0], [41.0, 20.0, 3.0]];
        for (x, z) in [(39.5, 3.0), (40.5, -4.0), (43.0, -4.0)] {
            assert_eq!(held([x, 2.0], -4.0, &street, &[0, 2], &[7.0], &t, NONE), z, "{x}");
        }
    }

    #[test]
    fn a_mouth_and_a_road_at_the_tunnels_level_stay() {
        assert_eq!(at([5.0, 2.0], -4.0, &tube(&[[6.0, 0.0]])), -4.0);
        let low = [[10.0, -20.0, -0.5], [10.0, 20.0, -0.5]];
        assert_eq!(held([5.0, 2.0], -4.0, &low, &[0, 2], &[7.0], &tube(&[[0.0, 0.0]]), NONE), -4.0);
    }

    #[test]
    fn an_open_road_beside_the_tube_is_not_filled() {
        // (Madrid: a street over an 8 m gap between two tunnels, beside a third)
        let t = tube(&[[0.0, 0.0]]);
        let over = |line: &[[f64; 2]]| held([5.0, 6.0], -4.0, &STREET, &[0, 2], &[7.0], &t, (line, &[0, 2], &[4.0]));
        assert_eq!(over(&[[0.0, 8.0], [40.0, 8.0]]), -4.0);
        // (its own approach ends at the mouth and does not reach in)
        assert_eq!(over(&[[-30.0, 5.0], [3.0, 5.0]]), 3.0);
    }

    #[test]
    fn a_street_is_read_only_over_the_tubes() {
        let t = tube(&[[0.0, 0.0]]);
        let got = runs(&[[10.0, -100.0], [10.0, 100.0]], 7.0, 2.0, &t);
        assert_eq!(got.len(), 1);
        assert!(got[0].iter().all(|p| p[1].abs() <= 9.0 + 7.0 + PAST_M));
        assert!(runs(&[[90.0, -100.0], [90.0, 100.0]], 7.0, 2.0, &t).is_empty());
    }
}
