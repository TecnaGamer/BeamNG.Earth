//! Avoid three broadcast arrays and three output arrays for single points.
pub(super) mod core;
use super::{frame_of, Three};
use core::Point;
use numpy::ndarray::ArrayViewD;
use numpy::{IntoPyArray, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArrayDyn};
use pyo3::{exceptions::PyValueError, prelude::*};

type View<'a> = ArrayViewD<'a, f64>;

// Only traverse the outer dimensions dynamically. A row often represents
// a whole east or north scan with the other two inputs held constant.
fn transform_rows(
    a: View<'_>,
    b: View<'_>,
    c: View<'_>,
    one: impl Fn(f64, f64, f64) -> Point,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let n = a.len();
    let (mut x, mut y, mut z) = (vec![0.; n], vec![0.; n], vec![0.; n]);
    if n == 0 {
        return (x, y, z);
    }
    let mut offset = 0;
    for ((a, b), c) in a.rows().into_iter().zip(b.rows()).zip(c.rows()) {
        let w = a.len();
        let (x, y, z) = (
            &mut x[offset..offset + w],
            &mut y[offset..offset + w],
            &mut z[offset..offset + w],
        );
        offset += w;
        assert_eq!(w, b.len());
        assert_eq!(w, c.len());

        if let (Some(a), [0], [0]) = (a.as_slice(), b.strides(), c.strides()) {
            assert_eq!(a.len(), w);
            let (b, c) = (b[0], c[0]);
            for i in 0..w {
                (x[i], y[i], z[i]) = one(a[i], b, c);
            }
        } else if let (Some(b), [0], [0]) = (b.as_slice(), a.strides(), c.strides()) {
            assert_eq!(b.len(), w);
            let (a, c) = (a[0], c[0]);
            for i in 0..w {
                (x[i], y[i], z[i]) = one(a, b[i], c);
            }
        } else {
            for i in 0..w {
                (x[i], y[i], z[i]) = one(a[i], b[i], c[i]);
            }
        }
    }
    (x, y, z)
}

#[pyfunction]
fn geo_point(
    kernel: &str,
    a: f64,
    b: f64,
    c: f64,
    origin: PyReadonlyArray1<'_, f64>,
    rot: PyReadonlyArray2<'_, f64>,
) -> PyResult<Point> {
    let (o, r) = frame_of(&origin, &rot)?;
    Ok(match kernel {
        "geodetic_to_enu" => super::g2e_one(a, b, c, &o, &r),
        "enu_to_geodetic" => super::e2g_one(a, b, c, &o, &r),
        "enu_to_ecef" => core::to_ecef(a, b, c, &o, &r),
        "ecef_to_enu" => core::to_enu(a, b, c, &o, &r),
        _ => return Err(PyValueError::new_err("unknown geodesy transform")),
    })
}

/// Iterate strided broadcast views in logical order. Allocate only the three
/// results, including when one input is a constant or a reversed slice.
#[pyfunction]
fn geo_linear<'py>(
    py: Python<'py>,
    to_ecef: bool,
    a: PyReadonlyArrayDyn<'py, f64>,
    b: PyReadonlyArrayDyn<'py, f64>,
    c: PyReadonlyArrayDyn<'py, f64>,
    origin: PyReadonlyArray1<'py, f64>,
    rot: PyReadonlyArray2<'py, f64>,
) -> PyResult<Three<'py>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let (a, b, c) = (a.as_array(), b.as_array(), c.as_array());
    if a.shape() != b.shape() || a.shape() != c.shape() {
        return Err(PyValueError::new_err("frame arrays of different shapes"));
    }
    let (x, y, z) = super::release(py, a.len() * 9, || {
        if to_ecef {
            transform_rows(a, b, c, |e, n, u| core::to_ecef(e, n, u, &o, &r))
        } else {
            transform_rows(a, b, c, |x, y, z| core::to_enu(x, y, z, &o, &r))
        }
    });
    Ok((x.into_pyarray(py), y.into_pyarray(py), z.into_pyarray(py)))
}

#[pyfunction]
fn geo_distance(lat1: f64, lat2: f64, delta_lon: f64) -> f64 {
    core::distance(lat1, lat2, delta_lon)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GEO_POINT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(geo_point, m)?)?;
    m.add_function(wrap_pyfunction!(geo_linear, m)?)?;
    m.add_function(wrap_pyfunction!(geo_distance, m)?)?;
    Ok(())
}
