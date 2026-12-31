//! Array bindings for the shared road tile grid.
#[path = "geotiles/grid.rs"]
mod grid;
pub use grid::*;

use crate::dm::Dm;
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

// --- Python ------------------------------------------------------------------------------------------------------

/// geotiles.tiles_of: the zoom-z tile (x, y) of every point (lat, lon arrays, degrees).
#[pyfunction]
pub fn geo_tile_of<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>, z: u32)
                        -> (Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>) {
    let (la, lo) = (lat.as_array(), lon.as_array());
    let m = la.len();
    // (each point's tile from its own coordinates, over par's threads for a block's million: the same on any number)
    let (xs, ys): (Vec<i64>, Vec<i64>) =
        crate::release(py, m * 40, || crate::par::map(m, |i| tile_of(la[i], lo[i], z)).into_iter().unzip());
    (xs.into_pyarray(py), ys.into_pyarray(py))
}

/// geotiles: (centre lat, lon, south, west, north, east) of tile (z, x, y).
#[pyfunction]
pub fn geo_tile_info(z: u32, x: i64, y: i64) -> (f64, f64, f64, f64, f64, f64) {
    let (cl, cn) = centre(z, x, y);
    let (s, w, n, e) = bounds(z, x, y);
    (cl, cn, s, w, n, e)
}

/// geotiles.quad: tile (z, x, y)'s corners (4, 2) in the world of the frame at (lat0, lon0).
#[pyfunction]
pub fn geo_tile_quad<'py>(py: Python<'py>, lat0: f64, lon0: f64, z: u32, x: i64, y: i64) -> Bound<'py, PyArray2<f64>> {
    let q = quad(&Frame::new(lat0, lon0), z, x, y);
    numpy::ndarray::Array2::from_shape_vec((4, 2), q.iter().flatten().copied().collect()).unwrap().into_pyarray(py)
}

/// geotiles.dists: (n, m) m from each point (px, py) to each zoom-z tile (xs, ys)'s quad in the world of the frame at
/// (lat0, lon0): quad + quad_dist for every pair in one call (the trackers' per-pose drop pass called them once per
/// tile and spot from Python, 2026-11-07).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn geo_tiles_dist<'py>(py: Python<'py>, lat0: f64, lon0: f64, z: u32, xs: PyReadonlyArray1<'py, i64>,
                           ys: PyReadonlyArray1<'py, i64>, px: PyReadonlyArray1<'py, f64>,
                           pyy: PyReadonlyArray1<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (xs, ys, px, pyy) = (xs.as_array(), ys.as_array(), px.as_array(), pyy.as_array());
    if xs.len() != ys.len() || px.len() != pyy.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("geo_tiles_dist: xs/ys or px/py lengths differ"));
    }
    let (n, m) = (xs.len(), px.len());
    let (xv, yv): (Vec<i64>, Vec<i64>) = (xs.iter().copied().collect(), ys.iter().copied().collect());
    let (pv, qv): (Vec<f64>, Vec<f64>) = (px.iter().copied().collect(), pyy.iter().copied().collect());
    let out = crate::release(py, n * (m + 4) * 60, || {
        let f = Frame::new(lat0, lon0);
        let mut out = Vec::with_capacity(n * m);
        for i in 0..n {
            let q = quad(&f, z, xv[i], yv[i]);
            for j in 0..m {
                out.push(quad_dist(&q, pv[j], qv[j]));
            }
        }
        out
    });
    Ok(numpy::ndarray::Array2::from_shape_vec((n, m), out).unwrap().into_pyarray(py))
}

/// geotiles.quad_dist: m from (x, y) to a quad (4, 2) (0 inside).
#[pyfunction]
pub fn geo_quad_dist(q: PyReadonlyArray2<'_, f64>, x: f64, y: f64) -> f64 {
    let a = q.as_array();
    let mut qq = [[0.0f64; 2]; 4];
    for k in 0..4 {
        qq[k] = [a[[k, 0]], a[[k, 1]]];
    }
    quad_dist(&qq, x, y)
}

/// geotiles.tiles_near: [(x, y, m)] of the zoom-z tiles within r of (x, y) in the world of the frame (lat0, lon0).
#[pyfunction]
pub fn geo_tiles_near(py: Python<'_>, lat0: f64, lon0: f64, z: u32, x: f64, y: f64, r: f64) -> Vec<(i64, i64, f64)> {
    let f = Frame::new(lat0, lon0);
    // (a few tiles round a point: released only for a big radius; the call itself cost 5-28 ms waiting for the GIL
    // back behind the server's busy threads, .claude/work/rust_port_plan.md 1b)
    let n_est = ((r / (40_075_016.0 / (1u64 << z) as f64)).sq() * 4.0 + 1.0) as usize;
    crate::release(py, n_est * 400, || near(&f, z, x, y, r))
}

/// geotiles.world_map: points (n, 3) of the world of the frame (slat, slon) in that of (dlat, dlon), exactly.
#[pyfunction]
pub fn geo_world_map<'py>(py: Python<'py>, slat: f64, slon: f64, dlat: f64, dlon: f64,
                          pts: PyReadonlyArray2<'py, f64>) -> Bound<'py, PyArray2<f64>> {
    let (s, d) = (Frame::new(slat, slon), Frame::new(dlat, dlon));
    let p = pts.as_array();
    let (m, k) = (p.nrows(), p.ncols());
    let out: Vec<f64> = crate::release(py, m * 300, || {
        let mut out = Vec::with_capacity(m * 3);
        for i in 0..m {
            let z = if k > 2 { p[[i, 2]] } else { 0.0 };
            let w = if slat == dlat && slon == dlon { [p[[i, 0]], p[[i, 1]], z] } else {
                world_map_pt(&s, &d, [p[[i, 0]], p[[i, 1]], z]) };
            out.extend_from_slice(&w);
        }
        out
    });
    numpy::ndarray::Array2::from_shape_vec((m, 3), out).unwrap().into_pyarray(py)
}

/// geotiles: the world of the frame (lat0, lon0) at points (n, 3) -> (lat, lon, h) (the exact inverse of
/// geodetic_to_world).
#[pyfunction]
pub fn geo_world_to_geodetic<'py>(py: Python<'py>, lat0: f64, lon0: f64, pts: PyReadonlyArray2<'py, f64>)
                                  -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>) {
    let f = Frame::new(lat0, lon0);
    let p = pts.as_array();
    let (m, k) = (p.nrows(), p.ncols());
    let (la, lo, h) = crate::release(py, m * 300, || {
        let (mut la, mut lo, mut h) = (Vec::with_capacity(m), Vec::with_capacity(m), Vec::with_capacity(m));
        for i in 0..m {
            let g = f.world_to_geodetic(p[[i, 0]], p[[i, 1]], if k > 2 { p[[i, 2]] } else { 0.0 });
            la.push(g.0);
            lo.push(g.1);
            h.push(g.2);
        }
        (la, lo, h)
    });
    (la.into_pyarray(py), lo.into_pyarray(py), h.into_pyarray(py))
}

/// geo_world_to_geodetic's lat / lon of points (m, 2+) of the frame's world at h = 0 (Frame::world_to_latlon: the
/// heights not made), as WorldFrame.enu_to_geodetic(e, n, 0) gives them (version 242).
#[pyfunction]
pub fn geo_world_to_latlon<'py>(py: Python<'py>, lat0: f64, lon0: f64, e: PyReadonlyArray1<'py, f64>,
                                n: PyReadonlyArray1<'py, f64>) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let f = Frame::new(lat0, lon0);
    let (e, n) = (e.as_array(), n.as_array());
    if e.len() != n.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("geo_world_to_latlon: as many e as n"));
    }
    let m = e.len();
    let (la, lo) = crate::release(py, m * 200, || {
        let (mut la, mut lo) = (Vec::with_capacity(m), Vec::with_capacity(m));
        for i in 0..m {
            let g = f.world_to_latlon(e[i], n[i]);
            la.push(g.0);
            lo.push(g.1);
        }
        (la, lo)
    });
    Ok((la.into_pyarray(py), lo.into_pyarray(py)))
}

/// geotiles.placement: (R as 9 numbers row-major, t (3), c (3)) placing the world of the frame (slat, slon) in that of
/// (dlat, dlon) at pivot (px, py, pz) of the source: p' = R p + t + c (p.z - pz).
#[pyfunction]
pub fn geo_placement(slat: f64, slon: f64, dlat: f64, dlon: f64, px: f64, py_: f64, pz: f64)
                     -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let (r, t, c) = placement_of(&Frame::new(slat, slon), &Frame::new(dlat, dlon), [px, py_, pz]);
    (r.iter().flatten().copied().collect(), t.to_vec(), c.to_vec())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn world_round_trip() {
        let f = Frame::new(39.2834, -76.5934);
        for &(la, lo, h) in &[(39.29, -76.40, 1650.0), (39.10, -76.80, -20.0), (39.2834, -76.5934, 0.0)] {
            let w = f.geodetic_to_world(la, lo, h);
            let (a, b, c) = f.world_to_geodetic(w[0], w[1], w[2]);
            let w2 = f.geodetic_to_world(a, b, c);
            for k in 0..3 {
                assert!((w2[k] - w[k]).abs() < 1e-7, "{k}: {} {}", w2[k], w[k]);
            }
        }
    }

    #[test]
    fn placement_exact_near_pivot() {
        let (s, d) = (Frame::new(39.30, -76.60), Frame::new(39.30, -76.43));
        let piv = [0.0, 0.0, 1650.0];
        let (r, t, c) = placement_of(&s, &d, piv);
        for &p in &[[100.0, -80.0, 1700.0], [-120.0, 110.0, 1550.0], [0.0, 0.0, 1650.0]] {
            let w = world_map_pt(&s, &d, p);
            let mut q = [0.0; 3];
            for k in 0..3 {
                q[k] = r[k][0] * p[0] + r[k][1] * p[1] + r[k][2] * p[2] + t[k] + c[k] * (p[2] - piv[2]);
            }
            for k in 0..3 {
                assert!((q[k] - w[k]).abs() < 2e-4, "{k}: {} {}", q[k], w[k]);
            }
        }
    }

    #[test]
    fn tiles_partition() {
        let (x, y) = tile_of(39.2834, -76.5934, 17);
        let (s, w, n, e) = bounds(17, x, y);
        assert!(s <= 39.2834 && 39.2834 < n && w <= -76.5934 && -76.5934 < e);
        let f = Frame::new(39.2834, -76.5934);
        let got = near(&f, 17, 0.0, 0.0, 0.0);
        assert_eq!(got.len(), 1);
        assert_eq!((got[0].0, got[0].1), (x, y));
    }
}
