//! The same destination is used to choose the DEM session and to preload on
//! level start. Release the GIL for all file reads and JSON parsing.
mod core;
use pyo3::prelude::*;
use std::path::PathBuf;

#[pyfunction]
fn start_place(py: Python<'_>, user_dir: PathBuf, limit: u64) -> Option<(f64, f64, &'static str)> {
    py.detach(|| core::start_point(&user_dir, limit))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("START_PLACE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(start_place, m)?)?;
    Ok(())
}
