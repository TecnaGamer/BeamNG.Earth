//! Where a ground road's own surface mesh ends at a roundabout (GitHub #1562: the ramp's asphalt lay over the ring's lanes
//! up to its middle): at the ring's edge, not at the node on its centre line. The ring's own pavement goes on below.

use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::dm::Dm;

type P2 = [f64; 2];

/// m between the stations tried along a road.
const STEP_M: f64 = 0.25;
/// A road is shortened by this much at most an end: one that stays on the ring for longer runs along it.
const MAX_M: f64 = 40.0;

/// A ring's line and its half width.
pub struct Ring {
    pub line: Vec<P2>,
    pub half: f64,
}

fn dist(p: P2, line: &[P2]) -> f64 {
    line.windows(2).map(|w| {
        let (dx, dy) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
        let t = (((p[0] - w[0][0]) * dx + (p[1] - w[0][1]) * dy) / (dx * dx + dy * dy).max(1e-12)).clamp(0.0, 1.0);
        (p[0] - w[0][0] - dx * t).dhypot(p[1] - w[0][1] - dy * t)
    }).fold(f64::INFINITY, f64::min)
}

/// line without its first metres on a ring's carriageway: from the first station where its middle and both its edges
/// (half m aside) are off every ring its first point is on. As it was where there is none.
fn start(line: &[P2], half: f64, rings: &[Ring]) -> Option<Vec<P2>> {
    let on: Vec<&Ring> = rings.iter().filter(|r| dist(line[0], &r.line) < r.half).collect();
    if on.is_empty() {
        return None;
    }
    let (mut k, mut before) = (0usize, 0.0f64);     // (the segment, m of the line before it)
    let mut at = STEP_M;
    while at <= MAX_M {
        let (a, b, l) = loop {
            if k + 1 >= line.len() {
                return None;
            }
            let (a, b) = (line[k], line[k + 1]);
            let l = (b[0] - a[0]).dhypot(b[1] - a[1]);
            if at <= before + l && l > 0.0 {
                break (a, b, l);
            }
            before += l;
            k += 1;
        };
        let f = (at - before) / l;
        let (ux, uy) = ((b[0] - a[0]) / l, (b[1] - a[1]) / l);
        let p = [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
        let clear = [0.0, half, -half].iter().all(|s| {
            let q = [p[0] - uy * s, p[1] + ux * s];
            on.iter().all(|r| dist(q, &r.line) >= r.half)
        });
        if clear {
            let mut out = vec![p];
            // (no shorter first segment than a station: the kernel's row there would have no direction)
            out.extend(line[k + 1..].iter().copied().skip_while(|q| (q[0] - p[0]).dhypot(q[1] - p[1]) < STEP_M / 2.0));
            return (out.len() >= 2).then_some(out);
        }
        at += STEP_M;
    }
    None
}

/// A road's line cut back to the rings' edges at both its ends.
pub fn trimmed(line: &[P2], half: f64, rings: &[Ring]) -> Vec<P2> {
    let mut out = line.to_vec();
    for _ in 0..2 {
        if out.len() >= 2 {
            if let Some(v) = start(&out, half, rings) {
                out = v;
            }
        }
        out.reverse();
    }
    out
}

/// ring_ends(line (k, 2), half, ring points (m, 2), offsets (r + 1,), ring half widths (r,)): trimmed's line.
#[pyfunction]
pub fn ring_ends<'py>(py: Python<'py>, line: PyReadonlyArray2<'py, f64>, half: f64, rxy: PyReadonlyArray2<'py, f64>,
                      roff: Vec<usize>, rhalf: PyReadonlyArray1<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (l, r, h) = (line.as_array(), rxy.as_array(), rhalf.as_array());
    let sorted = roff.windows(2).all(|w| w[0] <= w[1]) && roff.last().is_none_or(|&e| e == r.nrows());
    if l.ncols() != 2 || r.ncols() != 2 || roff.len() != h.len() + 1 || !sorted {
        return Err(PyValueError::new_err("ring_ends: lines (k, 2), an offset more than half widths"));
    }
    let pts = |a: numpy::ndarray::ArrayView2<f64>| a.rows().into_iter().map(|p| [p[0], p[1]]).collect::<Vec<P2>>();
    let all = pts(r);
    let rings: Vec<Ring> = roff.windows(2).zip(h.iter()).map(|(w, &half)| Ring { line: all[w[0]..w[1]].to_vec(), half })
        .filter(|r| r.line.len() >= 2).collect();
    let out = trimmed(&pts(l), half, &rings);
    let n = out.len();
    Ok(numpy::ndarray::Array2::from_shape_vec((n, 2), out.into_iter().flatten().collect()).unwrap().into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ring() -> Vec<Ring> {
        let line = (0..=48).map(|k| {
            let t = k as f64 / 48.0 * std::f64::consts::TAU;
            [15.0 * t.dcos(), 15.0 * t.dsin()]
        }).collect();
        vec![Ring { line, half: 4.0 }]
    }

    #[test]
    fn a_road_ends_at_the_rings_edge() {
        let l = [[15.0, 0.0], [17.0, 0.0], [60.0, 0.0]];
        let got = trimmed(&l, 3.0, &ring());
        // (19 m out in the middle; its edges a little further round the ring)
        assert!(got[0][0] >= 19.0 && got[0][0] < 19.6, "{got:?}");
        assert_eq!(got[1..], [[60.0, 0.0]]);
        let mut back = l.to_vec();
        back.reverse();
        let mut b = trimmed(&back, 3.0, &ring());
        b.reverse();
        assert_eq!(b, got);
    }

    #[test]
    fn a_road_joining_along_the_ring_ends_further_out() {
        let l = [[15.0, 0.0], [17.0, 12.0], [40.0, 60.0]];
        let got = trimmed(&l, 3.0, &ring());
        // (its middle is off the ring at 19 m; it goes on until its inner edge is too)
        assert!((got[0][0].dhypot(got[0][1])) > 20.5, "{got:?}");
        assert_eq!(*got.last().unwrap(), [40.0, 60.0]);
    }

    #[test]
    fn others_stay() {
        // past the ring, across it with both ends out, all of it on the ring, no ring at all
        for l in [vec![[30.0, 0.0], [60.0, 0.0]], vec![[-40.0, 0.0], [40.0, 0.0]], vec![[15.0, 0.0], [15.0, 2.0]],
                  vec![[15.0, 0.0], [15.0, 0.0]], vec![[15.0, 0.0]], vec![]] {
            assert_eq!(trimmed(&l, 3.0, &ring()), l);
        }
        let l = vec![[15.0, 0.0], [60.0, 0.0]];
        assert_eq!(trimmed(&l, 3.0, &[]), l);
    }
}
