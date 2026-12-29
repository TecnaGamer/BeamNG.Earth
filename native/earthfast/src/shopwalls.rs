//! buildings.py's shop walls (New Zealand's verandahs and shopfronts, PR #1883): how far each wall stands from the
//! kerb of the street before it, and whether that street is in front of it.
use crate::dm::Dm;

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// walls (n, 4): x0, y0, x1, y1 of each wall, its outside to the right; streets a, d (S, 2): their segments' starts and
/// steps, half (S): their half widths. Each wall is asked every spacing m (its two ends' points 0.3 m in), or at its
/// middle alone with spacing 0. Returns (gap (n): the least distance from those points to the kerb of the street
/// nearest to each, faces (n): is the nearest street in front of the wall at every point). The first of two streets
/// as near is taken: the answer depends on the arguments' order only, one wall never on another.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn wall_kerb_gaps<'py>(
    py: Python<'py>,
    walls: PyReadonlyArray2<'py, f64>,
    a: PyReadonlyArray2<'py, f64>,
    d: PyReadonlyArray2<'py, f64>,
    half: PyReadonlyArray1<'py, f64>,
    spacing: f64,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<bool>>)> {
    let (w, a, d, half) = (walls.as_array(), a.as_array(), d.as_array(), half.as_array());
    let s = half.len();
    if w.ncols() != 4 || a.ncols() != 2 || d.ncols() != 2 || a.nrows() != s || d.nrows() != s || s == 0 {
        return Err(PyValueError::new_err("wall_kerb_gaps: walls (n, 4), a, d (S >= 1, 2), half (S)"));
    }
    if !spacing.is_finite() || spacing < 0.0 || w.iter().any(|v| !v.is_finite()) {
        return Err(PyValueError::new_err("wall_kerb_gaps: walls and spacing must be finite, spacing not negative"));
    }
    let mut gaps = Vec::with_capacity(w.nrows());
    let mut faces = Vec::with_capacity(w.nrows());
    for wall in w.rows() {
        let (x0, y0) = (wall[0], wall[1]);
        let (ex, ey) = (wall[2] - x0, wall[3] - y0);
        let length = ex.dhypot(ey);
        if length <= 0.0 {
            gaps.push(f64::INFINITY);
            faces.push(false);
            continue;
        }
        let (ux, uy) = (ex / length, ey / length);
        let n = if spacing > 0.0 { ((length / spacing) as usize + 1).max(2) } else { 1 };
        let (mut gap, mut front) = (f64::INFINITY, true);
        for i in 0..n {
            let t = if n == 1 { length / 2.0 } else { 0.3 + (length - 0.6) * (i as f64) / ((n - 1) as f64) };
            let (x, y) = (x0 + ux * t, y0 + uy * t);
            let (mut best, mut at) = (f64::INFINITY, None);
            for j in 0..s {
                let (dx, dy) = (d[[j, 0]], d[[j, 1]]);
                let l2 = (dx * dx + dy * dy).max(1e-12);
                let k = (((x - a[[j, 0]]) * dx + (y - a[[j, 1]]) * dy) / l2).clamp(0.0, 1.0);
                let (qx, qy) = (a[[j, 0]] + k * dx - x, a[[j, 1]] + k * dy - y);
                let dist = qx.dhypot(qy);
                if dist < best {
                    best = dist;
                    at = Some((j, qx * uy - qy * ux));
                }
            }
            match at {
                Some((j, ahead)) => {
                    gap = gap.min(best - half[j]);
                    front &= ahead > 0.0;
                }
                None => front = false, // (no street with finite numbers)
            }
        }
        gaps.push(gap);
        faces.push(front);
    }
    Ok((gaps.into_pyarray(py), faces.into_pyarray(py)))
}
