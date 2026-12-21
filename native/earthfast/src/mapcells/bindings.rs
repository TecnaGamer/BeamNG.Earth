//! Bounded map query adapters. Keep CellKey construction and the public
//! budget exception at the caller.
use super::coverage;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
};

type Array<'py> = Bound<'py, PyArray1<i64>>;

fn width(z: u32) -> PyResult<i64> {
    if z > 30 {
        return Err(PyValueError::new_err("mapcells: zoom beyond 30"));
    }
    Ok(1i64 << z)
}

#[pyfunction]
fn mapcells_box(
    lat0: f64,
    lon0: f64,
    lat1: f64,
    lon1: f64,
    z: u32,
) -> PyResult<(i64, i64, i64, i64)> {
    let n = width(z)?;
    let s = coverage::bounds(lat0, lon0, lat1, lon1, n);
    let count = s.count();
    if count != 0 {
        for lon in [lon0, lon1] {
            if lon.is_nan() {
                return Err(PyValueError::new_err("cannot convert float NaN to integer"));
            }
            if lon.is_infinite() {
                return Err(PyOverflowError::new_err(
                    "cannot convert float infinity to integer",
                ));
            }
        }
    }
    Ok((s.west, s.east, s.north, s.south))
}

#[pyfunction]
fn mapcells_ranges<'py>(
    py: Python<'py>,
    lat0: PyReadonlyArray1<'py, f64>,
    lon0: PyReadonlyArray1<'py, f64>,
    lat1: PyReadonlyArray1<'py, f64>,
    lon1: PyReadonlyArray1<'py, f64>,
    z: u32,
) -> PyResult<(Array<'py>, Array<'py>, Array<'py>, Array<'py>)> {
    let n = width(z)?;
    let (a, b, c, d) = (
        lat0.as_slice()?,
        lon0.as_slice()?,
        lat1.as_slice()?,
        lon1.as_slice()?,
    );
    let len = a.len();
    if [b.len(), c.len(), d.len()] != [len; 3] {
        return Err(PyValueError::new_err(
            "mapcells_ranges: bounds differ in length",
        ));
    }
    let (west, east, north, south) = py.detach(|| {
        let mut result = [(); 4].map(|_| Vec::with_capacity(len));
        for i in 0..len {
            let s = coverage::bounds(a[i], b[i], c[i], d[i], n);
            if s.count() > 4096 {
                return Err(PyValueError::new_err("more than 4096 cells in a box"));
            }
            result[0].push(s.west);
            result[1].push(s.east);
            result[2].push(s.north);
            result[3].push(s.south);
        }
        let [w, e, n, s] = result;
        Ok::<_, PyErr>((w, e, n, s))
    })?;
    Ok((
        west.into_pyarray(py),
        east.into_pyarray(py),
        north.into_pyarray(py),
        south.into_pyarray(py),
    ))
}

#[pyfunction]
fn mapcells_near(
    py: Python<'_>,
    lat: PyReadonlyArray1<'_, f64>,
    lon: PyReadonlyArray1<'_, f64>,
    pad_lat: f64,
    pad_lon: f64,
    z: u32,
) -> PyResult<Vec<(i64, i64)>> {
    let n = width(z)?;
    let (la, lo) = (lat.as_slice()?, lon.as_slice()?);
    if la.len() != lo.len() {
        return Err(PyValueError::new_err(
            "mapcells_near: lat and lon differ in length",
        ));
    }
    Ok(py.detach(|| {
        coverage::nearby(la, lo, pad_lat, pad_lon, n)
            .into_iter()
            .collect()
    }))
}

#[pyfunction]
fn mapcells_owner<'py>(
    py: Python<'py>,
    lon: PyReadonlyArray1<'py, f64>,
    lat: PyReadonlyArray1<'py, f64>,
    z: u32,
) -> PyResult<(Array<'py>, Array<'py>)> {
    let n = width(z)?;
    let (la, lo) = (lat.as_slice()?, lon.as_slice()?);
    if la.len() != lo.len() {
        return Err(PyValueError::new_err(
            "mapcells_owner: lat and lon differ in length",
        ));
    }
    let (xs, ys): (Vec<_>, Vec<_>) = py.detach(|| {
        la.iter()
            .zip(lo)
            .map(|(&a, &b)| coverage::owner(a, b, n))
            .unzip()
    });
    Ok((xs.into_pyarray(py), ys.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MAP_COVERAGE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(mapcells_box, m)?)?;
    m.add_function(wrap_pyfunction!(mapcells_ranges, m)?)?;
    m.add_function(wrap_pyfunction!(mapcells_near, m)?)?;
    m.add_function(wrap_pyfunction!(mapcells_owner, m)?)?;
    Ok(())
}
