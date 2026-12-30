//! Temporary Python boundary for the local weather grid.
use super::*;
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::PyDict,
};

fn invalid(e: CoordinateError) -> PyErr {
    match e {
        CoordinateError::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
        CoordinateError::Infinite => {
            PyOverflowError::new_err("cannot convert float infinity to integer")
        }
        CoordinateError::Range => PyOverflowError::new_err("snow grid index out of range"),
    }
}

#[pyfunction]
fn snow_cell(lat: f64, lon: f64, packed: bool) -> PyResult<Cell> {
    let key = cell(lat, lon).map_err(invalid)?;
    Ok(if packed { pack(key) } else { key })
}

#[pyfunction]
fn snow_bounds(i: i64, j: i64) -> (f64, f64, f64, f64) {
    bounds((i, j))
}

#[pyfunction]
fn snow_km(lat: f64, lon: f64, y: f64, x: f64) -> f64 {
    distance((lat, lon), (y, x))
}

fn cells(v: Vec<Ranked>) -> Vec<Cell> {
    v.into_iter().map(|p| p.1).collect()
}

#[pyfunction]
fn snow_rings(
    py: Python<'_>,
    lat: f64,
    lon: f64,
    near: f64,
    far: f64,
    whole: bool,
) -> PyResult<(Vec<Cell>, Bound<'_, PyDict>)> {
    let out = py
        .detach(|| rings((lat, lon), near, far, whole, None))
        .map_err(invalid)?;
    let blocks = PyDict::new(py);
    for (key, v) in out.blocks {
        blocks.set_item(key, cells(v))?;
    }
    Ok((cells(out.near), blocks))
}

#[pyfunction]
fn snow_road_cells(
    py: Python<'_>,
    lat: f64,
    lon: f64,
    radius: f64,
    limit: i64,
) -> PyResult<Vec<Cell>> {
    let out = py
        .detach(|| rings((lat, lon), radius, radius, true, Some(limit)))
        .map_err(invalid)?;
    Ok(cells(out.near))
}

#[pyfunction]
fn snow_shards<'py>(
    py: Python<'py>,
    at: Point,
    refs: &Bound<'py, PyAny>,
    near: f64,
    far: f64,
    limit: i64,
) -> PyResult<Bound<'py, PyDict>> {
    let keys = refs.try_iter()?.map(|v| v?.extract::<Cell>());
    let out = PyDict::new(py);
    for (key, close) in shards(at, keys, near, far, limit)? {
        out.set_item(key, if close { "near" } else { "far" })?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SNOW_GRID_ABI", 1)?;
    m.add_function(wrap_pyfunction!(snow_cell, m)?)?;
    m.add_function(wrap_pyfunction!(snow_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(snow_km, m)?)?;
    m.add_function(wrap_pyfunction!(snow_rings, m)?)?;
    m.add_function(wrap_pyfunction!(snow_road_cells, m)?)?;
    m.add_function(wrap_pyfunction!(snow_shards, m)?)?;
    Ok(())
}
