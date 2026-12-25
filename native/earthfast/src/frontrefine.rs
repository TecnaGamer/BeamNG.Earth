//! roadmesh._refine_frontage's triangles in Rust: each pavement triangle that crosses the exposed edge gets an inner row
//! of points (roadmesh._frontage_mesh) and its heights from the triangle's own plane. The Python made about 30 small
//! numpy calls a triangle, thousands of triangles a road tile in a dense town. The same IEEE operations in the same
//! order: tests/test_dense_places.py compares the two bit for bit.

use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::dm::Dm;

/// np.maximum: a NaN operand is the result.
fn npmax(a: f64, b: f64) -> f64 {
    if a >= b || a.is_nan() { a } else { b }
}

fn npmin(a: f64, b: f64) -> f64 {
    if a <= b || a.is_nan() { a } else { b }
}

type Refined<'py> = (Vec<bool>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<i64>>);

/// tris (m, 3, 3): the triangles' points; weight: _frontage_weight at the points of each one's edges, triangle k's in
/// off[k]..off[k + 1] (empty: the triangle stays as it is); step_m: FRONTAGE_STEP_M; repeat: the uvs' metres; base: the
/// first new point's index. (which triangles were replaced, the new points (n, 3), their uvs, the new triangles).
#[pyfunction]
pub fn frontage_refine<'py>(py: Python<'py>, tris: PyReadonlyArray3<'py, f64>, weight: PyReadonlyArray1<'py, f64>,
                            off: PyReadonlyArray1<'py, i64>, step_m: f64, repeat: f64, base: i64)
                            -> PyResult<Refined<'py>> {
    let (tris, weight, off) = (tris.as_array(), weight.as_array(), off.as_array());
    let m = tris.shape()[0];
    if tris.shape()[1] != 3 || tris.shape()[2] != 3 || off.len() != m + 1 {
        return Err(PyValueError::new_err("frontage_refine: (m, 3, 3) triangles and m + 1 offsets"));
    }
    let mut done = vec![false; m];
    let (mut xyz, mut uv, mut out): (Vec<f64>, Vec<f64>, Vec<i64>) = Default::default();
    let mut w: Vec<f64> = Vec::new();
    let (mut outer, mut inset): (Vec<[f64; 2]>, Vec<[f64; 2]>) = Default::default();
    let mut n = base;
    for k in 0..m {
        let (a, b) = (off[k], off[k + 1]);
        if a < 0 || b < a || b as usize > weight.len() {
            return Err(PyValueError::new_err("frontage_refine: offsets out of the weights"));
        }
        if a == b {
            continue;
        }
        let p = |i: usize, c: usize| tris[[k, i, c]];
        let (e0, e1) = ([p(1, 0) - p(0, 0), p(1, 1) - p(0, 1), p(1, 2) - p(0, 2)],
                        [p(2, 0) - p(0, 0), p(2, 1) - p(0, 1), p(2, 2) - p(0, 2)]);
        if (e0[0] * e1[1] - e0[1] * e1[0]).abs() < 1e-7 {
            continue;
        }
        w.clear();
        w.extend((a..b).map(|i| weight[i as usize]));
        let q = [[p(0, 0), p(0, 1)], [p(1, 0), p(1, 1)], [p(2, 0), p(2, 1)]];
        let step: [[f64; 2]; 3] = std::array::from_fn(|i| {
            let j = (i + 1) % 3;
            [q[j][0] - q[i][0], q[j][1] - q[i][1]]
        });
        let dist: [f64; 3] = std::array::from_fn(|i| step[i][0].dhypot(step[i][1]));
        let cnt: [usize; 3] = std::array::from_fn(|i| ((dist[i] / step_m).ceil() as i64).max(1) as usize);
        if cnt[0] + cnt[1] + cnt[2] != w.len() {
            return Err(PyValueError::new_err("frontage_refine: weights of other points"));
        }
        let ends = [0, cnt[0], cnt[0] + cnt[1], w.len()];
        let centre: [f64; 2] = std::array::from_fn(|c| (q[0][c] + q[1][c] + q[2][c]) / 3.0);
        // buildings._area2 of three points
        let area = (q[0][0] * q[1][1] + q[1][0] * q[2][1] + q[2][0] * q[0][1])
            - (q[1][0] * q[0][1] + q[2][0] * q[1][1] + q[0][0] * q[2][1]);
        let sign = if area > 0.0 { 1.0 } else { -1.0 };
        let share: [f64; 3] = std::array::from_fn(|i| {
            let normal = [-step[i][1] * sign / dist[i], step[i][0] * sign / dist[i]];
            let clear = (centre[0] - q[i][0]) * normal[0] + (centre[1] - q[i][1]) * normal[1];
            npmin(0.8, 0.45 / npmax(clear, 0.02))
        });
        let inner: [[f64; 2]; 3] = std::array::from_fn(|i| {
            let s = npmax(share[i], share[(i + 2) % 3]);
            [q[i][0] + (centre[0] - q[i][0]) * s, q[i][1] + (centre[1] - q[i][1]) * s]
        });
        outer.clear();
        inset.clear();
        for i in 0..3 {
            let j = (i + 1) % 3;
            let solid = w[ends[i]..ends[i + 1]].iter().all(|&v| v >= 0.99) && w[ends[j]] >= 0.99;
            for s in 0..if solid { 1 } else { cnt[i] } {
                let t = s as f64 / cnt[i] as f64;
                outer.push([q[i][0] + t * step[i][0], q[i][1] + t * step[i][1]]);
                inset.push([inner[i][0] + t * (inner[j][0] - inner[i][0]),
                            inner[i][1] + t * (inner[j][1] - inner[i][1])]);
            }
        }
        let g = crate::dm::solve(vec![e0[0], e0[1], e1[0], e1[1]], 2, vec![e0[2], e1[2]], 1)
            .ok_or_else(|| PyValueError::new_err("Singular matrix"))?;
        let c = outer.len() as i64;
        for v in outer.iter().chain(&inset).chain(std::iter::once(&centre)) {
            let rise = (v[0] - q[0][0]) * g[0] + (v[1] - q[0][1]) * g[1];
            xyz.extend([v[0], v[1], p(0, 2) + rise]);
            uv.extend([v[0] / repeat, v[1] / repeat]);
        }
        for i in 0..c {
            let j = (i + 1) % c;
            out.extend([n + i, n + j, n + j + c]);
        }
        for i in 0..c {
            let j = (i + 1) % c;
            out.extend([n + i, n + j + c, n + i + c]);
        }
        for i in 0..c {
            out.extend([n + i + c, n + (i + 1) % c + c, n + 2 * c]);
        }
        n += 2 * c + 1;
        done[k] = true;
    }
    let shape = |v: usize, c: usize| (v / c, c);
    let (np, nu, nt) = (xyz.len(), uv.len(), out.len());
    let err = |e: numpy::ndarray::ShapeError| PyValueError::new_err(e.to_string());
    Ok((done, Array2::from_shape_vec(shape(np, 3), xyz).map_err(err)?.into_pyarray(py),
        Array2::from_shape_vec(shape(nu, 2), uv).map_err(err)?.into_pyarray(py),
        Array2::from_shape_vec(shape(nt, 3), out).map_err(err)?.into_pyarray(py)))
}
