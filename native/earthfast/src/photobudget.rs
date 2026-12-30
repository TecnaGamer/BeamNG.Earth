//! Scalar adapters only. The caller owns source selection and fetching.
mod core;
use pyo3::{
    exceptions::{PyOverflowError, PyValueError, PyZeroDivisionError},
    prelude::*,
};

fn error(e: core::Error) -> PyErr {
    match e {
        core::Error::Zero => PyZeroDivisionError::new_err("float division by zero"),
        core::Error::Invalid => PyValueError::new_err("cannot convert float NaN to integer"),
        core::Error::Infinite => {
            PyOverflowError::new_err("cannot convert float infinity to integer")
        }
        core::Error::Exponent => PyOverflowError::new_err("int too large to convert to float"),
        core::Error::Pixels => PyValueError::new_err("expected a positive texture dimension"),
    }
}

#[pyfunction]
fn photo_ground_res(lat: f64, z: i32) -> PyResult<f64> {
    core::ground(core::scale(lat), z).map_err(error)
}
#[pyfunction]
fn photo_zoom_for(lat: f64, texel_m: f64, max_zoom: i32) -> PyResult<i32> {
    core::zoom(core::scale(lat), texel_m, max_zoom).map_err(error)
}
#[pyfunction]
fn photo_request(lat: f64, size: f64, ceiling: i64) -> PyResult<(i32, f64)> {
    core::request(lat, size, ceiling).map_err(error)
}
#[pyfunction]
fn photo_pixels(projected: f64, source: i32, size: f64, full: i64, ceiling: i64) -> PyResult<i64> {
    core::pixels(projected, source, size, full, ceiling).map_err(error)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PHOTO_BUDGET_ABI", 1)?;
    m.add_function(wrap_pyfunction!(photo_ground_res, m)?)?;
    m.add_function(wrap_pyfunction!(photo_zoom_for, m)?)?;
    m.add_function(wrap_pyfunction!(photo_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_pixels, m)?)
}
