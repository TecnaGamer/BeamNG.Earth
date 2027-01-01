//! In-memory adapter for road weather. No calls to providers or clocks.
use super::*;
use numpy::PyReadonlyArray2;
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::PyBytes,
};

#[pyfunction]
fn road_reference(height: f64, complete: bool) -> (i64, bool) {
    reference(height, complete)
}

#[pyfunction]
fn road_retry_ready(now: f64, deadline: Option<f64>) -> bool {
    ready(now, deadline)
}

#[pyfunction]
fn road_retry_at(failed_at: f64) -> f64 {
    failed_at + RETRY_S
}

fn hundredths(lat: f64) -> PyResult<i64> {
    if lat.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    if !(lat * 100.).is_finite() {
        return Err(PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(latitude(lat))
}

#[pyfunction]
fn road_synthetic_revision(
    name: String,
    count: usize,
    z: i64,
    lat: f64,
) -> PyResult<(i64, i64, (String, i64))> {
    Ok((
        i64::try_from(count).map_err(|_| PyOverflowError::new_err("too many road records"))? - 1,
        hundredths(lat)?,
        (name, z),
    ))
}

type Revision<'py> = (i64, usize, Bound<'py, PyBytes>, i64, i64, i64);

#[pyfunction]
fn road_live_revision<'py>(
    py: Python<'py>,
    records: PyReadonlyArray2<'py, i32>,
    hour: i64,
    upto: usize,
    z: i64,
    lat: f64,
    regime: i64,
) -> PyResult<Revision<'py>> {
    let rows = records.as_array();
    let values = rows
        .as_slice()
        .ok_or_else(|| PyValueError::new_err("expected row-major road records"))?;
    let digest = fingerprint(values);
    Ok((
        hour,
        upto,
        PyBytes::new(py, &digest),
        z,
        hundredths(lat)?,
        regime,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_REVISION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_reference, m)?)?;
    m.add_function(wrap_pyfunction!(road_retry_ready, m)?)?;
    m.add_function(wrap_pyfunction!(road_retry_at, m)?)?;
    m.add_function(wrap_pyfunction!(road_synthetic_revision, m)?)?;
    m.add_function(wrap_pyfunction!(road_live_revision, m)?)
}
