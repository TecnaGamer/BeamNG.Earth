//! The Douglas-Peucker thinning of sidewalks.simplify and roads.simplify in Rust: a few points a call, thousands of calls
//! a road tile, each split about 15 numpy calls; and roads._seg_dist. The same IEEE operations in the same order
//! (tests/test_native_loops.py compares them with the Python bit for bit). Which points stay does not depend on the
//! order the pieces are done in.

use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::dm::Dm;

/// np.argmax's choice while it scans: the first largest value, or the first NaN.
struct Best {
    at: usize,
    v: f64,
}

impl Best {
    fn see(&mut self, at: usize, v: f64) {
        if self.at == usize::MAX || (!self.v.is_nan() && (v > self.v || v.is_nan())) {
            *self = Best { at, v };
        }
    }
}

/// The kept points of a line of k points; far(a, b): the point between a and b furthest from their line, or None where
/// that is within the tolerance.
fn thin(k: usize, mut far: impl FnMut(usize, usize) -> Option<usize>) -> Vec<i64> {
    let mut keep = vec![false; k];
    keep[0] = true;
    keep[k - 1] = true;
    let mut stack = vec![(0, k - 1)];
    while let Some((a, b)) = stack.pop() {
        if b - a < 2 {
            continue;
        }
        if let Some(m) = far(a, b) {
            keep[m] = true;
            stack.push((a, m));
            stack.push((m, b));
        }
    }
    (0..k).filter(|&i| keep[i]).map(|i| i as i64).collect()
}

/// sidewalks.simplify: the indices kept of pts (k, 2..8), the distance over all the columns.
#[pyfunction]
pub fn line_thin<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, tol: f64) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let p = pts.as_array();
    let (k, n) = p.dim();
    if k < 2 || !(2..8).contains(&n) {
        return Err(PyValueError::new_err("line_thin: 2 or more points of 2 to 7 columns"));
    }
    // (np.sum under 8 columns and dnp.matmul: left to right; np.sum adds 8 and more pairwise)
    let sum = |f: &dyn Fn(usize) -> f64| (1..n).fold(f(0), |s, c| s + f(c));
    let t2 = tol * tol;
    let mut seg = [0.0; 8];
    let kept = thin(k, |a, b| {
        for c in 0..n {
            seg[c] = p[[b, c]] - p[[a, c]];
        }
        let l2 = sum(&|c| seg[c] * seg[c]);
        let mut best = Best { at: usize::MAX, v: 0.0 };
        for i in a + 1..b {
            let rel = |c: usize| p[[i, c]] - p[[a, c]];
            let d2 = if l2 > 0.0 {
                let t = (sum(&|c| rel(c) * seg[c]) / l2).clamp(0.0, 1.0);
                sum(&|c| {
                    let d = rel(c) - t * seg[c];
                    d * d
                })
            } else {
                sum(&|c| rel(c) * rel(c))
            };
            best.see(i, d2);
        }
        (best.v > t2).then_some(best.at)
    });
    Ok(kept.into_pyarray(py))
}

/// roads.simplify: the indices kept of pts (k, >= 2) by the xy distance to the kept line over tol, and with ztol
/// (3 or more columns) by the height off it over ztol.
#[pyfunction]
#[pyo3(signature = (pts, tol, ztol=None))]
pub fn line_thin_xy<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, tol: f64, ztol: Option<f64>)
                         -> PyResult<Bound<'py, PyArray1<i64>>> {
    let p = pts.as_array();
    let (k, n) = p.dim();
    if k < 2 || n < 2 {
        return Err(PyValueError::new_err("line_thin_xy: 2 or more points of 2 or more columns"));
    }
    let zs = ztol.filter(|_| n >= 3).map(|z| tol / z);
    let kept = thin(k, |i, j| {
        let (ax, ay) = (p[[i, 0]], p[[i, 1]]);
        let (dx, dy) = (p[[j, 0]] - ax, p[[j, 1]] - ay);
        let l = crate::py_hypot(dx, dy);
        let mut best = Best { at: usize::MAX, v: 0.0 };
        for m in i + 1..j {
            let (x, y) = (p[[m, 0]] - ax, p[[m, 1]] - ay);
            let mut d = if l < 1e-9 { x.dhypot(y) } else { (dx * y - dy * x).abs() / l };
            if let Some(zs) = zs {
                let t = if l >= 1e-9 { ((x * dx + y * dy) / (l * l)).clamp(0.0, 1.0) } else { 0.0 };
                let dz = (p[[m, 2]] - (p[[i, 2]] + t * (p[[j, 2]] - p[[i, 2]]))).abs() * zs;
                if !(d >= dz || d.is_nan()) {
                    d = dz;
                }
            }
            best.see(m, d);
        }
        (best.v > tol).then_some(best.at)
    });
    Ok(kept.into_pyarray(py))
}

/// roads._seg_dist: the xy distances (n, m) from points p (n, 2..8) to the segments a - b (m, as many columns); the place
/// along a segment is by all the columns, as the numpy had it.
#[pyfunction]
pub fn seg_dists<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>, a: PyReadonlyArray2<'py, f64>,
                      b: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (p, a, b) = (p.as_array(), a.as_array(), b.as_array());
    let n = a.ncols();
    if a.dim() != b.dim() || p.ncols() != n || !(2..8).contains(&n) {
        return Err(PyValueError::new_err("seg_dists: points and segment ends of the same 2 to 7 columns"));
    }
    let out = crate::release(py, p.nrows() * a.nrows() * 4, || {
        let seg: Vec<([f64; 7], [f64; 7], f64)> = (0..a.nrows()).map(|k| {
            let (mut at, mut ab) = ([0.0; 7], [0.0; 7]);
            for c in 0..n {
                at[c] = a[[k, c]];
                ab[c] = b[[k, c]] - a[[k, c]];
            }
            let l2 = (1..n).fold(ab[0] * ab[0], |s, c| s + ab[c] * ab[c]);
            (at, ab, if l2 >= 1e-12 || l2.is_nan() { l2 } else { 1e-12 })
        }).collect();
        Array2::from_shape_fn((p.nrows(), seg.len()), |(i, k)| {
            let (at, ab, l2) = &seg[k];
            let along = (1..n).fold((p[[i, 0]] - at[0]) * ab[0], |s, c| s + (p[[i, c]] - at[c]) * ab[c]);
            let t = (along / l2).clamp(0.0, 1.0);
            (p[[i, 0]] - (at[0] + t * ab[0])).dhypot(p[[i, 1]] - (at[1] + t * ab[1]))
        })
    });
    Ok(out.into_pyarray(py))
}
