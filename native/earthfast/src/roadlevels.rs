//! Plain coordinates, level keys and cache observations only.
#[path = "../../world-server/src/road_levels.rs"]
mod core;
use core::{Cell, Site};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn road_level_groups(sites: Vec<Site>) -> PyResult<Vec<Vec<usize>>> {
    core::groups(&sites).ok_or_else(|| PyValueError::new_err("invalid weather cell"))
}

#[pyfunction]
fn road_level_batch(cached: Vec<bool>) -> (Vec<usize>, Vec<usize>) {
    core::batch(&cached)
}

#[pyfunction]
fn road_level_finish(
    confirmed: Vec<bool>,
    has_levels: bool,
    missing_reference: bool,
) -> (usize, Vec<bool>) {
    core::finish(&confirmed, has_levels, missing_reference)
}

#[pyfunction]
fn road_level_retries(cells: Vec<Cell>, hour: i64, failed: Vec<(Cell, i64)>) -> Vec<usize> {
    core::retries(&cells, hour, &failed)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_LEVELS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_level_groups, m)?)?;
    m.add_function(wrap_pyfunction!(road_level_batch, m)?)?;
    m.add_function(wrap_pyfunction!(road_level_finish, m)?)?;
    m.add_function(wrap_pyfunction!(road_level_retries, m)?)
}
