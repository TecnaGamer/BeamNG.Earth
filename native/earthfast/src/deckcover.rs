//! The ground that stands over a deck's road surface (roadmesh._over_decks). With standard roads nothing keeps the
//! ground under a deck below it: the shoulder and slope of a road on the ground beside a deck lie across the deck's
//! edge, and a deck a few cm over an embankment has the land's own bumps in it. The tyres are on that ground (the
//! higher of the two), and it showed unpaved inside a lane.
//!
//! The deck's surface is laid on the ground there: each of its triangles is cut along the terrain's own triangles
//! (samples on multiples of `cell`, each square cut from its south-west corner to its north-east one), so both it and
//! the ground are planes over a piece, and the piece is cut where the ground stands 0 and `max_m` over the deck's top.
//! What is seen is the higher of the two, meeting where they cross. A marking (or another overlay) is laid the same
//! way, in the terrain triangles that got a surface: a line on a tunnel's floor has none.
//!
//! Only + - * /, in input order, then the squares row by row: the same bits everywhere.
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use numpy::ndarray::{Array2, ArrayView2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::collections::BTreeSet;

/// x, y, the ground's height, the ground over the deck's top, u, v.
type V = [f64; 6];

/// The part of the convex polygon where f >= 0 (f linear over it).
fn cut(poly: &[V], f: impl Fn(&V) -> f64) -> Vec<V> {
    let mut out = Vec::with_capacity(poly.len() + 1);
    for k in 0..poly.len() {
        let (a, b) = (&poly[k], &poly[(k + 1) % poly.len()]);
        let (fa, fb) = (f(a), f(b));
        if fa >= 0.0 {
            out.push(*a);
        }
        if (fa > 0.0 && fb < 0.0) || (fa < 0.0 && fb > 0.0) {
            let t = fa / (fa - fb);
            out.push(std::array::from_fn(|i| a[i] + (b[i] - a[i]) * t));
        }
    }
    out
}

fn area2(p: &[V]) -> f64 {
    let mut s = 0.0;
    for k in 2..p.len() {
        s += (p[k - 1][0] - p[0][0]) * (p[k][1] - p[0][1]) - (p[k][0] - p[0][0]) * (p[k - 1][1] - p[0][1]);
    }
    s
}

pub struct Ground<'a> {
    pub grid: ArrayView2<'a, f64>,
    pub i0: i64,
    pub j0: i64,
    pub cell: f64,
}

const MIN_AREA2: f64 = 2e-6;        // m2 x 2: a smaller piece is left out
const MIN_UP_M: f64 = 0.005;         // m: ground at most this over the deck all over a piece stays under the drawn asphalt (1 cm)

/// The pieces of one triangle (x, y, its deck's top, u, v at each corner) the ground stands 0 .. max_m over:
/// (the terrain triangle, the polygon).
fn pieces(tri: &[[f64; 5]; 3], g: &Ground, max_m: f64, out: &mut Vec<((i64, i64, bool), Vec<V>)>) {
    let (ny, nx) = (g.grid.shape()[0] as i64, g.grid.shape()[1] as i64);
    let lo = |k: usize| tri[0][k].min(tri[1][k]).min(tri[2][k]) / g.cell;
    let hi = |k: usize| tri[0][k].max(tri[1][k]).max(tri[2][k]) / g.cell;
    let (ia, ib) = ((lo(0).floor() as i64).max(g.i0), (hi(0).floor() as i64).min(g.i0 + nx - 2));
    let (ja, jb) = ((lo(1).floor() as i64).max(g.j0), (hi(1).floor() as i64).min(g.j0 + ny - 2));
    for j in ja..=jb {
        for i in ia..=ib {
            let at = |di: i64, dj: i64| g.grid[[(j - g.j0 + dj) as usize, (i - g.i0 + di) as usize]];
            let (sw, se, nw, ne) = (at(0, 0), at(1, 0), at(0, 1), at(1, 1));
            let (x0, y0) = (i as f64 * g.cell, j as f64 * g.cell);
            let (x1, y1) = ((i + 1) as f64 * g.cell, (j + 1) as f64 * g.cell);
            for upper in [false, true] {
                // the ground's plane over this half of the square: its rise east and north
                let (ge, gn) = if upper { (ne - nw, nw - sw) } else { (se - sw, ne - se) };
                if !(sw.is_finite() && ge.is_finite() && gn.is_finite()) {
                    continue;
                }
                let mut poly: Vec<V> = tri.iter().map(|q| {
                    let z = sw + ge * ((q[0] - x0) / g.cell) + gn * ((q[1] - y0) / g.cell);
                    [q[0], q[1], z, z - q[2], q[3], q[4]]
                }).collect();
                let side = if upper { 1.0 } else { -1.0 };
                poly = cut(&poly, |q| q[0] - x0);
                poly = cut(&poly, |q| x1 - q[0]);
                poly = cut(&poly, |q| q[1] - y0);
                poly = cut(&poly, |q| y1 - q[1]);
                poly = cut(&poly, |q| side * ((q[1] - y0) - (q[0] - x0)));
                poly = cut(&poly, |q| q[3]);
                poly = cut(&poly, |q| max_m - q[3]);
                if poly.len() >= 3 && area2(&poly) > MIN_AREA2 && poly.iter().any(|q| q[3] > MIN_UP_M) {
                    out.push(((j, i, upper), poly));
                }
            }
        }
    }
}

/// The deck triangles tri (their points as pieces', counter-clockwise; off: m each lies over its deck's top, NaN: not
/// a deck's; mark: an overlay) laid on the ground where it stands over them: (points x y z, uvs, triangles, sources).
#[allow(clippy::type_complexity)]
pub fn cover(tris: &[[[f64; 5]; 3]], off: &[f64], mark: &[bool], g: &Ground, max_m: f64)
             -> (Vec<[f64; 3]>, Vec<[f64; 2]>, Vec<[i64; 3]>, Vec<i64>) {
    let (mut p, mut uv, mut t, mut src) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    let mut paved = BTreeSet::new();
    let mut got = Vec::new();
    for overlay in [false, true] {
        if overlay && paved.is_empty() {
            break;
        }
        for (n, tri) in tris.iter().enumerate() {
            if mark[n] != overlay || !off[n].is_finite() {
                continue;
            }
            got.clear();
            pieces(tri, g, max_m, &mut got);
            for (at, poly) in &got {
                if !overlay {
                    paved.insert(*at);
                } else if !paved.contains(at) {
                    continue;
                }
                let base = p.len() as i64;
                for q in poly {
                    p.push([q[0], q[1], q[2] + off[n]]);
                    uv.push([q[4], q[5]]);
                }
                for k in 2..poly.len() as i64 {
                    t.push([base, base + k - 1, base + k]);
                    src.push(n as i64);
                }
            }
        }
    }
    (p, uv, t, src)
}

/// roadmesh._over_decks: pts (n, 3), uv (n, 2), tris (m, 3) facing up, off (m,), mark (m,), the terrain's samples grid
/// [j, i] from (i0, j0): cover's points (k, 3), uvs, triangles and each one's source triangle.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn deck_ground_cover<'py>(
    py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, uv: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>, off: PyReadonlyArray1<'py, f64>, mark: PyReadonlyArray1<'py, bool>,
    grid: PyReadonlyArray2<'py, f64>, i0: i64, j0: i64, cell: f64, max_m: f64,
) -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<i64>>,
               Bound<'py, PyArray1<i64>>)> {
    let (pv, uvv, tv, gv) = (pts.as_array(), uv.as_array(), tris.as_array(), grid.as_array());
    let (off, mark) = (off.as_array().to_vec(), mark.as_array().to_vec());
    let n = pv.shape()[0];
    if pv.ncols() != 3 || uvv.ncols() != 2 || uvv.nrows() != n || tv.ncols() != 3 || off.len() != tv.nrows()
        || mark.len() != tv.nrows() || !(cell > 0.0) || tv.iter().any(|&k| k < 0 || k as usize >= n)
    {
        return Err(PyValueError::new_err("deck_ground_cover: inconsistent mesh"));
    }
    let corners: Vec<[[f64; 5]; 3]> = tv.rows().into_iter().zip(&off).map(|(r, o)| std::array::from_fn(|c| {
        let k = r[c] as usize;
        [pv[[k, 0]], pv[[k, 1]], pv[[k, 2]] - o, uvv[[k, 0]], uvv[[k, 1]]]
    })).collect();
    let g = Ground { grid: gv, i0, j0, cell };
    let (p, u, t, src) = cover(&corners, &off, &mark, &g, max_m);
    let arr = |v: Vec<[f64; 3]>| Array2::from_shape_vec((v.len(), 3), v.into_iter().flatten().collect()).unwrap();
    Ok((arr(p).into_pyarray(py),
        Array2::from_shape_vec((u.len(), 2), u.into_iter().flatten().collect()).unwrap().into_pyarray(py),
        Array2::from_shape_vec((t.len(), 3), t.into_iter().flatten().collect()).unwrap().into_pyarray(py),
        src.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn quad(x0: f64, y0: f64, x1: f64, y1: f64, z: f64) -> [[[f64; 5]; 3]; 2] {
        let q = |x: f64, y: f64| [x, y, z, x, y];
        [[q(x0, y0), q(x1, y0), q(x1, y1)], [q(x0, y0), q(x1, y1), q(x0, y1)]]
    }

    fn area(p: &[[f64; 3]], t: &[[i64; 3]]) -> f64 {
        t.iter().map(|t| {
            let [a, b, c] = t.map(|k| p[k as usize]);
            ((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])) / 2.0
        }).sum()
    }

    /// Ground rising 0.1 m per m to the north under a level deck at 0.35: it stands 0 .. 0.3 over it from y 3.5 to 6.5.
    #[test]
    fn the_strip_between_the_two_heights() {
        let grid = Array2::from_shape_fn((12, 12), |(j, _)| j as f64 * 0.1);
        let g = Ground { grid: grid.view(), i0: 0, j0: 0, cell: 1.0 };
        let tris = quad(1.25, 0.5, 8.75, 9.5, 0.35);
        let (p, uv, t, src) = cover(&tris, &[0.01; 2], &[false; 2], &g, 0.3);
        assert!((area(&p, &t) - 7.5 * 3.0).abs() < 1e-9);
        assert_eq!(t.len(), src.len());
        for (q, u) in p.iter().zip(&uv) {
            assert!(q[1] > 3.5 - 1e-9 && q[1] < 6.5 + 1e-9);
            assert!((q[2] - (q[1] * 0.1 + 0.01)).abs() < 1e-12);
            assert!((u[0] - q[0]).abs() < 1e-12 && (u[1] - q[1]).abs() < 1e-12);
        }
    }

    /// Ground at the deck's very top, under it, and without samples: nothing. A marking only where a surface is.
    #[test]
    fn nothing_without_a_surface() {
        let level = |z: f64| Array2::from_elem((12, 12), z);
        let tris = quad(1.0, 1.0, 9.0, 9.0, 2.0);
        for (z, want) in [(2.0, 0.0), (1.999, 0.0), (2.004, 0.0), (2.01, 64.0), (2.2, 64.0), (2.4, 0.0), (f64::NAN, 0.0)] {
            let grid = level(z);
            let g = Ground { grid: grid.view(), i0: 0, j0: 0, cell: 1.0 };
            let (p, _, t, _) = cover(&tris, &[0.01; 2], &[false; 2], &g, 0.3);
            assert!((area(&p, &t) - want).abs() < 1e-9, "{z}");
            let (_, _, t, _) = cover(&tris, &[0.01; 2], &[true; 2], &g, 0.3);
            assert!(t.is_empty(), "a marking alone, {z}");
        }
        let grid = level(2.1);
        let g = Ground { grid: grid.view(), i0: 0, j0: 0, cell: 1.0 };
        let mut both = quad(1.0, 1.0, 5.0, 9.0, 2.0).to_vec();
        both.extend(quad(0.0, 4.0, 10.0, 4.5, 2.0));
        let (p, _, t, src) = cover(&both, &[0.01, 0.01, 0.02, 0.02], &[false, false, true, true], &g, 0.3);
        let line: Vec<_> = t.iter().zip(&src).filter(|(_, &s)| s >= 2).map(|(t, _)| *t).collect();
        assert!((area(&p, &line) - 4.0 * 0.5).abs() < 1e-9);
    }
}
