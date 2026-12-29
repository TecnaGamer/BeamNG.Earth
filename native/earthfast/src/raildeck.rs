//! Bridges measured under an elevated railway (roadz.RoadZ._rail_topped).
//!
//! A survey from the air sees what is on top. Where an elevated railway runs along over a street (Chicago's Lake
//! Street under the "L"), the street's bridge is measured at the height of the tracks: over the Kennedy Expressway it
//! came out 188 m high between streets at 181 m, a 6 m drop at its end (GitHub #1785). Nothing in the heights alone
//! tells the track from a road, but a road goes on: past the free end of its bridge the street has to be reachable.
//! This finds the bridges that lie under a railway for most of their length, and the points past their free ends where
//! the ground is to be read.

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type P2 = [f64; 2];

/// m past a bridge's end where the ground is read.
const PAST_M: [f64; 5] = [10.0, 15.0, 20.0, 25.0, 30.0];

fn dist(a: P2, b: P2) -> f64 {
    let d = [a[0] - b[0], a[1] - b[1]];
    (d[0] * d[0] + d[1] * d[1]).sqrt()
}

fn seg_dist(p: P2, a: P2, b: P2) -> f64 {
    let ab = [b[0] - a[0], b[1] - a[1]];
    let l2 = ab[0] * ab[0] + ab[1] * ab[1];
    let t = if l2 > 0.0 { (((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / l2).clamp(0.0, 1.0) } else { 0.0 };
    dist(p, [a[0] + ab[0] * t, a[1] + ab[1] * t])
}

/// One free end to look past: the bridge, its measured height there, and the points past it.
#[derive(Debug, PartialEq)]
struct End {
    line: usize,
    z: f64,
    past: [P2; 5],
}

/// The free ends of the measured lines (points, heights; NaN: none) that have a railway within `reach` for at least
/// `share` of their measured points. An end is free where no other bridge (`tips`: every bridge's two ends, the line's
/// own too) begins or ends within `joint` of it. Only an end measured itself is told.
fn free_ends(lines: &[(&[P2], &[f64])], rails: &[Vec<P2>], tips: &[P2], reach: f64, share: f64, joint: f64) -> Vec<End> {
    let mut out = Vec::new();
    for (k, (p, z)) in lines.iter().enumerate() {
        let on: Vec<usize> = (0..p.len()).filter(|&i| z[i].is_finite()).collect();
        if p.len() < 2 || on.is_empty() {
            continue;
        }
        let under = on.iter().filter(|&&i| {
            rails.iter().any(|r| r.windows(2).any(|w| seg_dist(p[i], w[0], w[1]) <= reach))
        }).count();
        if (under as f64) < share * on.len() as f64 {
            continue;
        }
        let n = p.len();
        for (tip, inner, near) in [(p[0], p[1], on[0]), (p[n - 1], p[n - 2], on[on.len() - 1])] {
            // (its own end is one of the tips)
            if dist(p[near], tip) > 8.0 || tips.iter().filter(|&&t| dist(t, tip) <= joint).count() > 1 {
                continue;
            }
            let l = dist(tip, inner);
            if l <= 0.0 {
                continue;
            }
            let u = [(tip[0] - inner[0]) / l, (tip[1] - inner[1]) / l];
            out.push(End { line: k, z: z[near], past: PAST_M.map(|d| [tip[0] + u[0] * d, tip[1] + u[1] * d]) });
        }
    }
    out
}

fn points(a: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P2>> {
    let a = a.as_array();
    if a.ncols() != 2 {
        return Err(PyValueError::new_err("rail_deck_ends: points must be (n, 2)"));
    }
    Ok(a.rows().into_iter().map(|r| [r[0], r[1]]).collect())
}

/// (line (e,), z (e,), past (e * 5, 2)) of free_ends for the lines xy (n, 2), z (n,) cut at off (l + 1,), the railway
/// lines rails [(k, 2)] and every bridge's ends tips (t, 2).
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn rail_deck_ends<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                           off: PyReadonlyArray1<'py, i64>, rails: Vec<PyReadonlyArray2<'py, f64>>,
                           tips: PyReadonlyArray2<'py, f64>, reach: f64, share: f64, joint: f64)
    -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray2<f64>>)> {
    let p = points(&xy)?;
    let z = z.as_array().to_vec();
    let off = off.as_array().to_vec();
    if z.len() != p.len() || off.windows(2).any(|w| w[0] < 0 || w[1] < w[0] || w[1] as usize > p.len()) {
        return Err(PyValueError::new_err("rail_deck_ends: the lines do not fit their points"));
    }
    let lines: Vec<(&[P2], &[f64])> =
        off.windows(2).map(|w| (&p[w[0] as usize..w[1] as usize], &z[w[0] as usize..w[1] as usize])).collect();
    let rails = rails.iter().map(points).collect::<PyResult<Vec<_>>>()?;
    let ends = free_ends(&lines, &rails, &points(&tips)?, reach, share, joint);
    let past: Vec<f64> = ends.iter().flat_map(|e| e.past.iter().flat_map(|q| q.iter().copied())).collect();
    let past = numpy::ndarray::Array2::from_shape_vec((ends.len() * PAST_M.len(), 2), past)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((ends.iter().map(|e| e.line as i64).collect::<Vec<_>>().into_pyarray(py),
        ends.iter().map(|e| e.z).collect::<Vec<_>>().into_pyarray(py), past.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(rail_deck_ends, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn street(x0: f64, x1: f64) -> Vec<P2> {
        (0..=((x1 - x0) / 4.0) as usize).map(|i| [x0 + 4.0 * i as f64, 0.0]).collect()
    }

    #[test]
    fn a_bridge_under_the_tracks_is_looked_past_at_its_free_end_only() {
        let (a, b) = (street(-40.0, 0.0), street(0.0, 40.0));
        let (za, zb) = (vec![6.0; a.len()], vec![12.0; b.len()]);
        let tips = [a[0], a[a.len() - 1], b[0], b[b.len() - 1]];
        let rail = vec![vec![[-200.0, 2.0], [200.0, 2.0]]];
        let got = free_ends(&[(&a, &za), (&b, &zb)], &rail, &tips, 6.0, 0.5, 2.5);
        assert_eq!(got.len(), 2);
        assert_eq!((got[0].line, got[0].z, got[0].past[0]), (0, 6.0, [-50.0, 0.0]));
        assert_eq!((got[1].line, got[1].z, got[1].past[4]), (1, 12.0, [70.0, 0.0]));
    }

    #[test]
    fn a_railway_that_only_crosses_or_runs_beside_does_not_count() {
        let a = street(0.0, 80.0);
        let z = vec![12.0; a.len()];
        let tips = [a[0], a[a.len() - 1]];
        for rail in [vec![[40.0, -50.0], [40.0, 50.0]], vec![[-50.0, 15.0], [150.0, 15.0]]] {
            assert!(free_ends(&[(&a, &z)], &[rail], &tips, 6.0, 0.5, 2.5).is_empty());
        }
    }

    #[test]
    fn an_end_not_measured_says_nothing() {
        let a = street(0.0, 80.0);
        let z: Vec<f64> = (0..a.len()).map(|i| if (6..14).contains(&i) { 12.0 } else { f64::NAN }).collect();
        let rail = vec![vec![[-50.0, 0.0], [150.0, 0.0]]];
        assert!(free_ends(&[(&a, &z)], &rail, &[a[0], a[a.len() - 1]], 6.0, 0.5, 2.5).is_empty());
    }
}
