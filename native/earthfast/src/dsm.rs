//! dsmground.ground in Rust (2026-10-23: the Deck's server spent ~38 CPU-s of a teleport outside the lidar areas in
//! its numpy passes, on the main interpreter's lock): the ground under a surface model, buildings and tree stands
//! taken out by a morphological opening. The same maths as the numpy code, step by step in float32 (the box mean's
//! summed-area table in float64, as numpy's cumsum), so the result is the same to the bit.
#[path = "dsm_kernel.rs"]
mod kernel;

use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::prelude::*;

/// dsmground.ground(a, px_m, ...): a [rows, cols] float32 elevation with the surface objects narrower than window_m
/// taken down to the ground around them. Window widths are rounded to odd sample counts before casting metres to float32.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn dem_ground<'py>(py: Python<'py>, a: PyReadonlyArray2<'py, f32>, px_m: f64, window_m: f64, threshold_m: f32,
                       slope_k: f32, max_cut_m: f32, relief_m: f64, open_m: f64,
                       hills_m: f32, flat_m: f32, cut_lo: f32, cut_hi: f32) -> Bound<'py, PyArray2<f32>> {
    let px = px_m.max(1e-3);
    let odd = |m: f64| ((m / px).round_ties_even() as usize | 1).max(3);
    let (w, wr, w_small) = (odd(window_m), odd(relief_m), odd(open_m));
    let w_half = ((w / 2) | 1).max(3);
    dsm_ground(py, a, px_m as f32, window_m as f32, threshold_m, slope_k, max_cut_m, w, w_half, wr,
               w_small, hills_m, flat_m, cut_lo, cut_hi)
}

/// dsmground.ground(a, px_m, ...): a [rows, cols] float32 elevation with the surface objects narrower than window_m
/// taken down to the ground around them. w, w_half, wr, w_small: the odd window sizes in samples (computed in Python,
/// as before); the thresholds as dsmground's constants.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn dsm_ground<'py>(py: Python<'py>, a: PyReadonlyArray2<'py, f32>, px_m: f32, window_m: f32, threshold_m: f32,
                       slope_k: f32, max_cut_m: f32, w: usize, w_half: usize, wr: usize, w_small: usize,
                       hills_m: f32, flat_m: f32, cut_lo: f32, cut_hi: f32) -> Bound<'py, PyArray2<f32>> {
    let arr = a.as_array();
    let (rows, cols) = (arr.shape()[0], arr.shape()[1]);
    let src: Vec<f32> = arr.iter().copied().collect();
    let out = py.detach(|| kernel::apply(&src, rows, cols, |_| px_m, window_m, threshold_m, slope_k,
                                         max_cut_m, w, w_half, wr, w_small, hills_m, flat_m, cut_lo, cut_hi));
    numpy::ndarray::Array2::from_shape_vec((rows, cols), out).unwrap().into_pyarray(py)
}

/// dem.fill_holes in Rust (2026-10-23: its numpy rounds, a pad and a full-tile pass each, were seconds of a road
/// plan's DEM reads in lidar areas): a lidar tile's exact-0 holes filled from their surroundings. Each round (k at
/// most), every still-empty cell with a filled 4-neighbour takes the mean of those (edge cells' outside neighbours:
/// the edge, numpy's pad "edge"), all from the round's start (float32, numpy's order of additions). What is left
/// is a wide zero area: it and the band of holes within k cells of it (zero padding outside) are set to 0.
#[pyfunction]
pub fn fill_holes<'py>(py: Python<'py>, a: PyReadonlyArray2<'py, f32>, k: usize) -> Bound<'py, PyArray2<f32>> {
    let arr = a.as_array();
    let (n, m) = (arr.shape()[0], arr.shape()[1]);
    let src: Vec<f32> = arr.iter().copied().collect();
    let out = py.detach(|| {
        let hole: Vec<bool> = src.iter().map(|&v| v == 0.0).collect();
        let mut out = src.clone();
        if !hole.iter().any(|&h| h) || hole.iter().all(|&h| h) {
            return out;
        }
        let mut todo = hole.clone();
        let idx = |i: isize, j: isize| -> usize {
            (i.clamp(0, n as isize - 1) as usize) * m + j.clamp(0, m as isize - 1) as usize
        };
        for _ in 0..k {
            if !todo.iter().any(|&t| t) {
                break;
            }
            let snap = out.clone();
            let mut got: Vec<usize> = Vec::new();
            let mut vals: Vec<f32> = Vec::new();
            for i in 0..n as isize {
                for j in 0..m as isize {
                    let c = i as usize * m + j as usize;
                    if !todo[c] {
                        continue;
                    }
                    let (u, d, l, r) = (idx(i - 1, j), idx(i + 1, j), idx(i, j - 1), idx(i, j + 1));
                    let v = |q: usize| -> f32 { if todo[q] { 0.0 } else { 1.0 } };
                    let s = snap[u] * v(u) + snap[d] * v(d) + snap[l] * v(l) + snap[r] * v(r);
                    let w = v(u) + v(d) + v(l) + v(r);
                    if w > 0.0 {
                        got.push(c);
                        vals.push(s / w);
                    }
                }
            }
            for (c, val) in got.iter().zip(vals) {
                out[*c] = val;
                todo[*c] = false;
            }
        }
        if todo.iter().any(|&t| t) {
            let mut wide = todo.clone();
            for _ in 0..k {
                let prev = wide.clone();
                let at = |i: isize, j: isize| -> bool {
                    i >= 0 && j >= 0 && i < n as isize && j < m as isize && prev[i as usize * m + j as usize]
                };
                for i in 0..n as isize {
                    for j in 0..m as isize {
                        let c = i as usize * m + j as usize;
                        if !wide[c] && hole[c] && (at(i - 1, j) || at(i + 1, j) || at(i, j - 1) || at(i, j + 1)) {
                            wide[c] = true;
                        }
                    }
                }
            }
            for (c, w) in wide.iter().enumerate() {
                if *w {
                    out[c] = 0.0;
                }
            }
        }
        out
    });
    numpy::ndarray::Array2::from_shape_vec((n, m), out).unwrap().into_pyarray(py)
}
