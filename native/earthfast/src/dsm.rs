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

/// fill_holes' rounds on an n x m tile. Only the cells beside the last round's can change, so each round visits those
/// alone (2026-12-27: whole-tile passes, up to 2k of them, were most of a coastal tile's decoding).
fn fill(src: &[f32], n: usize, m: usize, k: usize) -> Vec<f32> {
    let hole: Vec<bool> = src.iter().map(|&v| v == 0.0).collect();
    let mut out = src.to_vec();
    if !hole.iter().any(|&h| h) || hole.iter().all(|&h| h) {
        return out;
    }
    let mut todo = hole.clone();
    let idx = |i: isize, j: isize| -> usize {
        (i.clamp(0, n as isize - 1) as usize) * m + j.clamp(0, m as isize - 1) as usize
    };
    let around = |c: usize| -> [usize; 4] {
        let (i, j) = ((c / m) as isize, (c % m) as isize);
        [idx(i - 1, j), idx(i + 1, j), idx(i, j - 1), idx(i, j + 1)]
    };
    let mut edge: Vec<usize> = Vec::new();
    for c in 0..n * m {
        if todo[c] && around(c).iter().any(|&q| !todo[q]) {
            edge.push(c);
        }
    }
    let mut queued = vec![false; n * m];
    for &c in &edge {
        queued[c] = true;
    }
    let mut vals: Vec<f32> = Vec::new();
    for _ in 0..k {
        if edge.is_empty() {
            break;
        }
        vals.clear();
        for &c in &edge {
            let [u, d, l, r] = around(c);
            let v = |q: usize| -> f32 { if todo[q] { 0.0 } else { 1.0 } };
            let s = out[u] * v(u) + out[d] * v(d) + out[l] * v(l) + out[r] * v(r);
            vals.push(s / (v(u) + v(d) + v(l) + v(r)));
        }
        for (&c, &val) in edge.iter().zip(&vals) {
            out[c] = val;
            todo[c] = false;
        }
        let mut next: Vec<usize> = Vec::new();
        for &c in &edge {
            for q in around(c) {
                if todo[q] && !queued[q] {
                    queued[q] = true;
                    next.push(q);
                }
            }
        }
        edge = next;
    }
    // Zero areas wider than the rounds keep 0, with the band filled into them: the cells left, widened k times.
    if todo.iter().any(|&t| t) {
        let mut wide = todo;
        let mut front: Vec<usize> = (0..n * m).filter(|&c| wide[c]).collect();
        for _ in 0..k {
            let mut next: Vec<usize> = Vec::new();
            for &c in &front {
                for q in around(c) {
                    if hole[q] && !wide[q] {
                        wide[q] = true;
                        next.push(q);
                    }
                }
            }
            if next.is_empty() {
                break;
            }
            front = next;
        }
        for (c, w) in wide.iter().enumerate() {
            if *w {
                out[c] = 0.0;
            }
        }
    }
    out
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
    let out = py.detach(|| fill(&src, n, m, k));
    numpy::ndarray::Array2::from_shape_vec((n, m), out).unwrap().into_pyarray(py)
}

#[cfg(test)]
mod fill_tests {
    use super::fill;

    /// The rounds as whole-tile passes (fill before 2026-12-27): the reference.
    fn passes(src: &[f32], n: usize, m: usize, k: usize) -> Vec<f32> {
        let hole: Vec<bool> = src.iter().map(|&v| v == 0.0).collect();
        let mut out = src.to_vec();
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
    }

    fn next(s: &mut u64) -> u64 {
        *s ^= *s << 13;
        *s ^= *s >> 7;
        *s ^= *s << 17;
        *s
    }

    #[test]
    fn same_as_whole_tile_passes() {
        let odd = [f32::NAN, f32::INFINITY, f32::NEG_INFINITY, -0.0, 1e-40, 3e38];
        let (mut s, mut filled, mut wide, mut zero) = (88172645463325252u64, 0, 0, 0);
        for t in 0..4000 {
            let (n, m) = (1 + (next(&mut s) % 24) as usize, 1 + (next(&mut s) % 24) as usize);
            let (k, zeros) = ((next(&mut s) % 12) as usize, next(&mut s) % 101);
            let mut a: Vec<f32> = (0..n * m)
                .map(|_| match next(&mut s) % 100 {
                    q if t % 3 != 0 && q < zeros => 0.0,
                    q if t % 5 == 0 && q >= 95 => odd[(next(&mut s) % 6) as usize],
                    // (few values either side of 0: means that are 0, filled cells and not holes)
                    _ if t % 7 == 0 => [-2.0, -1.0, 1.0, 2.0][(next(&mut s) % 4) as usize],
                    _ => (next(&mut s) % 200000) as f32 / 256.0 - 390.0,
                })
                .collect();
            if t % 3 == 0 {
                // a round lake: wider than the rounds or not
                let (ci, cj, r) = (next(&mut s) % n as u64, next(&mut s) % m as u64, next(&mut s) % 14);
                for (c, v) in a.iter_mut().enumerate() {
                    if ((c / m) as u64).abs_diff(ci).pow(2) + ((c % m) as u64).abs_diff(cj).pow(2) <= r * r {
                        *v = 0.0;
                    }
                }
            }
            let (got, want) = (fill(&a, n, m, k), passes(&a, n, m, k));
            assert!(got.iter().zip(&want).all(|(x, y)| x.to_bits() == y.to_bits()), "case {t}: {n} x {m}, {k} rounds");
            filled += (got.iter().zip(&a).any(|(x, y)| x.to_bits() != y.to_bits())) as u32;
            wide += (k > 0 && got.contains(&0.0) && got.iter().any(|v| *v != 0.0)) as u32;
            // (one hole between -x and x is filled with 0)
            zero += (t % 7 == 0 && k > 0 && (0..n * m).any(|c| {
                let (i, j) = (c / m, c % m);
                a[c] == 0.0 && i > 0 && j > 0 && i + 1 < n && j + 1 < m && {
                    let q = [a[c - m], a[c + m], a[c - 1], a[c + 1]];
                    q.iter().all(|v| *v != 0.0) && q.iter().sum::<f32>() == 0.0
                }
            })) as u32;
        }
        // a tile's own size and most rounds: gaps of every width beside a sea along one side
        let (n, m, k) = (512, 512, 24);
        let a: Vec<f32> = (0..n * m)
            .map(|c| {
                let (i, j) = (c / m, c % m);
                let gap = (i / 64 * 8 + j / 64) + 2;
                if j > 440 + i / 16 || (i % 64 < gap && j % 64 < gap) { 0.0 } else { (i * 7 + j * 3) as f32 / 256.0 - 5.0 }
            })
            .collect();
        let (got, want) = (fill(&a, n, m, k), passes(&a, n, m, k));
        assert!(got.iter().zip(&want).all(|(x, y)| x.to_bits() == y.to_bits()), "a whole tile");
        assert!(got != a && got.contains(&0.0));
        assert!(filled > 1000 && wide > 800 && zero > 50, "{filled} filled, {wide} wide, {zero} with a mean of 0");
    }
}
