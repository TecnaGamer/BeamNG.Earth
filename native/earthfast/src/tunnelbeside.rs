//! roads.arch_raise: the ground over a low tube's roof, kept out of the road beside it. The ground is raised over a low
//! arch and a metre past its walls. Where the map draws two tubes closer than their walls, that strip lay in the other
//! one's lanes: up to 4 m of ground in the right lane of both ways into the Harbor Tunnel (Baltimore), whose tubes are
//! mapped 9.7 m apart. The other road's entrance, open cut or approach keeps the ground it had, but over the roofed
//! road itself. IEEE products, sums and comparisons only: the same on every machine.
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1};
use pyo3::prelude::*;

/// m past its edge an open road's ground is kept clear
const EDGE_M: f64 = 0.5;
/// m the ground was raised by at least
const RAISED_M: f64 = 0.3;
/// m over the roofed road's floor the open road's ground lies at most: another road at its level, not one over it
const LEVEL_M: f64 = 3.0;

/// Low tubes: points [x, y, floor], tube i's from starts[i] to starts[i + 1], its road's half width, the half width its
/// ground is raised over, and whether its two ends are mouths.
pub struct Low<'a> {
    pub pts: &'a [[f64; 3]],
    pub starts: &'a [usize],
    pub half: &'a [f64],
    pub reach: &'a [f64],
    pub mouth: &'a [[bool; 2]],
}

struct At {
    d2: f64,
    floor: f64,
    in_mouth: bool,
}

impl Low<'_> {
    /// The point of tube i nearest to p, None past its ends.
    fn at(&self, i: usize, p: [f64; 2], mouth_m: f64) -> Option<At> {
        let line = &self.pts[self.starts[i]..self.starts[i + 1]];
        let len = |w: &[[f64; 3]]| ((w[1][0] - w[0][0]) * (w[1][0] - w[0][0]) + (w[1][1] - w[0][1]) * (w[1][1] - w[0][1])).sqrt();
        let total: f64 = line.windows(2).map(len).sum();
        let (mut s, mut best, mut place) = (0.0, f64::INFINITY, None);
        for (k, w) in line.windows(2).enumerate() {
            let (dx, dy, n) = (w[1][0] - w[0][0], w[1][1] - w[0][1], len(w));
            let t = ((p[0] - w[0][0]) * dx + (p[1] - w[0][1]) * dy) / (n * n).max(1e-12);
            let c = t.clamp(0.0, 1.0);
            let (ox, oy) = (p[0] - w[0][0] - c * dx, p[1] - w[0][1] - c * dy);
            let d2 = ox * ox + oy * oy;
            if d2 < best {
                best = d2;
                let past = (k == 0 && t < 0.0) || (k + 2 == line.len() && t > 1.0);
                let a = s + c * n;
                place = (!past).then(|| At {
                    d2,
                    floor: w[0][2] + c * (w[1][2] - w[0][2]),
                    in_mouth: (self.mouth[i][0] && a <= mouth_m) || (self.mouth[i][1] && a >= total - mouth_m),
                });
            }
            s += n;
        }
        place
    }
}

/// Is p on one of the open roads (points [x, y] from starts[i] to starts[i + 1], half their width) or
/// within `edge` m of one? With `caps` within
/// half a width past a road's ends too.
pub fn on_open(p: [f64; 2], pts: &[[f64; 2]], starts: &[usize], half: &[f64], edge: f64, caps: bool) -> bool {
    (0..half.len()).any(|i| {
        let r = half[i] + edge;
        let line = &pts[starts[i]..starts[i + 1]];
        line.windows(2).enumerate().any(|(k, w)| {
            let (dx, dy) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
            let at = ((p[0] - w[0][0]) * dx + (p[1] - w[0][1]) * dy) / (dx * dx + dy * dy).max(1e-12);
            if !caps && ((k == 0 && at < 0.0) || (k + 2 == line.len() && at > 1.0)) {
                return false;
            }
            let t = at.clamp(0.0, 1.0);
            let (ox, oy) = (p[0] - w[0][0] - t * dx, p[1] - w[0][1] - t * dy);
            ox * ox + oy * oy <= r * r
        })
    })
}

/// The ground at p, raised from base to z over the low tubes: z, or where p is on another road beside them that one's.
pub fn beside(p: [f64; 2], z: f64, base: f64, low: &Low, mouth_m: f64, gap: f64, open: (&[[f64; 2]], &[usize], &[f64])) -> f64 {
    let (mut own, mut under) = (None::<f64>, f64::INFINITY);
    for i in 0..low.half.len() {
        let Some(a) = low.at(i, p, mouth_m) else { continue };
        let edge = low.half[i] + if a.in_mouth { EDGE_M } else { 0.0 };
        if a.d2 <= edge * edge {
            if !a.in_mouth {
                return z;           // (over the roofed road itself)
            }
            own = Some(own.map_or(a.floor, |v| v.min(a.floor)));
        } else if a.d2 <= low.reach[i] * low.reach[i] {
            under = under.min(a.floor);
        }
    }
    if let Some(f) = own {
        return z.min(f - gap);
    }
    if z > base + RAISED_M && under.is_finite() && base <= under + LEVEL_M && on_open(p, open.0, open.1, open.2, EDGE_M, true) {
        return base;
    }
    z
}

fn offsets(starts: &PyReadonlyArray1<'_, i64>, parts: usize, n: usize) -> PyResult<Vec<usize>> {
    let s: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    if s.len() != parts + 1 || s.windows(2).any(|w| w[0] > w[1]) || s.last().is_some_and(|&v| v > n) {
        return Err(pyo3::exceptions::PyValueError::new_err("arch_beside: the arrays do not fit"));
    }
    Ok(s)
}

/// beside for the points (px, py): z in place, base the ground before it was raised.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn arch_beside(mut z: PyReadwriteArray1<'_, f64>, base: PyReadonlyArray1<'_, f64>, px: PyReadonlyArray1<'_, f64>,
                   py: PyReadonlyArray1<'_, f64>, pts: PyReadonlyArray2<'_, f64>, starts: PyReadonlyArray1<'_, i64>,
                   half: PyReadonlyArray1<'_, f64>, reach: PyReadonlyArray1<'_, f64>, mouth: PyReadonlyArray2<'_, bool>,
                   mouth_m: f64, gap: f64, open: PyReadonlyArray2<'_, f64>, open_starts: PyReadonlyArray1<'_, i64>,
                   open_half: PyReadonlyArray1<'_, f64>) -> PyResult<()> {
    let n = z.len()?;
    let (half, reach, open_half) = (half.as_array().to_vec(), reach.as_array().to_vec(), open_half.as_array().to_vec());
    let m = mouth.as_array();
    if pts.as_array().ncols() != 3 || open.as_array().ncols() != 2 || m.ncols() != 2 || m.nrows() != half.len()
        || reach.len() != half.len() || base.len()? != n || px.len()? != n || py.len()? != n {
        return Err(pyo3::exceptions::PyValueError::new_err("arch_beside: the arrays do not fit"));
    }
    let p3: Vec<[f64; 3]> = pts.as_array().outer_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let p2: Vec<[f64; 2]> = open.as_array().outer_iter().map(|r| [r[0], r[1]]).collect();
    let mouth: Vec<[bool; 2]> = m.outer_iter().map(|r| [r[0], r[1]]).collect();
    let starts = offsets(&starts, half.len(), p3.len())?;
    let open_starts = offsets(&open_starts, open_half.len(), p2.len())?;
    let low = Low { pts: &p3, starts: &starts, half: &half, reach: &reach, mouth: &mouth };
    let r = reach.iter().cloned().fold(0.0, f64::max);
    let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
    for p in &p3 {
        for a in 0..2 {
            lo[a] = lo[a].min(p[a] - r);
            hi[a] = hi[a].max(p[a] + r);
        }
    }
    let (b, x, y) = (base.as_array(), px.as_array(), py.as_array());
    for (i, z) in z.as_array_mut().iter_mut().enumerate() {
        // (only where ground was raised)
        if *z > b[i] && x[i] >= lo[0] && x[i] <= hi[0] && y[i] >= lo[1] && y[i] <= hi[1] {
            *z = beside([x[i], y[i]], *z, b[i], &low, mouth_m, gap, (&p2, &open_starts, &open_half));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// (two tubes along x, 9.7 m apart, the second from x = 20 on; their roads 10 m wide)
    const PTS: [[f64; 3]; 4] = [[0.0, 0.0, 0.0], [90.0, 0.0, 0.0], [20.0, 9.7, 1.0], [90.0, 9.7, 1.0]];

    fn at(p: [f64; 2], z: f64, base: f64, open: (&[[f64; 2]], &[usize], &[f64])) -> f64 {
        let low = Low { pts: &PTS, starts: &[0, 2, 4], half: &[5.0, 5.0], reach: &[7.2, 7.2], mouth: &[[true, false]; 2] };
        beside(p, z, base, &low, 3.0, 0.02, open)
    }

    const NONE: (&[[f64; 2]], &[usize], &[f64]) = (&[], &[0], &[]);

    #[test]
    fn a_mouth_beside_a_roof_keeps_its_lanes() {
        assert_eq!(at([21.0, 7.0], 5.6, 4.0, NONE), 0.98);
        assert_eq!(at([21.0, 4.8], 5.6, 4.0, NONE), 5.6);       // over the roofed road
        assert_eq!(at([30.0, 7.0], 5.6, 4.0, NONE), 5.6);       // behind the mouth
    }

    #[test]
    fn an_open_road_beside_a_roof_keeps_its_ground() {
        let line = [[-50.0, 9.7], [20.0, 9.7]];
        let open: (&[[f64; 2]], &[usize], &[f64]) = (&line, &[0, 2], &[5.0]);
        assert_eq!(at([10.0, 6.0], 5.6, 1.0, open), 1.0);
        assert_eq!(at([10.0, 6.0], 5.6, 4.0, open), 5.6);       // a road over the tunnel
        assert_eq!(at([10.0, 6.0], 5.6, 1.0, NONE), 5.6);
        assert_eq!(at([10.0, 4.0], 5.6, 1.0, open), 5.6);       // over the roofed road
    }
}
