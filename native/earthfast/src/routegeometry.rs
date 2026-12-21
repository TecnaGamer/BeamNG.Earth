//! The server accepts both JSON lists and tuples of coordinates. Retain
//! point identity when thinning an OSRM response.
mod core;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyList};

fn coordinates(points: &Bound<'_, PyAny>) -> PyResult<Vec<core::Point>> {
    points
        .try_iter()?
        .map(|p| {
            let p = p?;
            Ok((p.get_item(0)?.extract()?, p.get_item(1)?.extract()?))
        })
        .collect()
}

#[pyfunction]
fn route_simplify<'py>(
    py: Python<'py>,
    points: &Bound<'py, PyAny>,
    tol: f64,
) -> PyResult<Bound<'py, PyList>> {
    let orig = points.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    if orig.len() < 3 {
        return PyList::new(py, orig);
    }
    let xy = orig
        .iter()
        .map(|p| Ok((p.get_item(0)?.extract()?, p.get_item(1)?.extract()?)))
        .collect::<PyResult<Vec<_>>>()?;
    let selected = py.detach(|| core::simplify(&xy, tol));
    PyList::new(py, selected.iter().map(|&i| &orig[i]))
}

#[pyfunction]
fn route_profile_samples(
    py: Python<'_>,
    points: &Bound<'_, PyAny>,
    max_points: i64,
    min_step_m: f64,
) -> PyResult<Vec<(f64, f64, f64)>> {
    let xy = coordinates(points)?;
    let compensated = py.version_info() >= (3, 12);
    Ok(py.detach(|| core::samples(&xy, max_points, min_step_m, compensated)))
}

#[pyfunction]
fn route_decode(py: Python<'_>, shape: &str, precision: i64) -> PyResult<Vec<core::Point>> {
    py.detach(|| core::decode(shape.as_bytes(), precision))
        .map_err(PyValueError::new_err)
}

#[pyfunction]
fn route_profile_smooth<'py>(
    py: Python<'py>,
    heights: PyReadonlyArray1<'py, f64>,
) -> Bound<'py, PyArray1<f64>> {
    let z = heights.as_array();
    super::release(py, z.len() * 5, || core::smooth(z.len(), |i| z[i])).into_pyarray(py)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROUTE_GEOMETRY_ABI", 1)?;
    m.add("ROUTE_SHAPE_MAX_CHARS", core::MAX_CHARS)?;
    m.add("ROUTE_SHAPE_MAX_SHIFT", core::MAX_SHIFT)?;
    m.add_function(wrap_pyfunction!(route_simplify, m)?)?;
    m.add_function(wrap_pyfunction!(route_profile_samples, m)?)?;
    m.add_function(wrap_pyfunction!(route_decode, m)?)?;
    m.add_function(wrap_pyfunction!(route_profile_smooth, m)?)?;
    Ok(())
}
