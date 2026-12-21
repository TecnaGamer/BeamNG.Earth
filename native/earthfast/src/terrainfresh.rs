mod core;
pub(crate) use self::core::expected_size;
use pyo3::{exceptions::PyValueError, prelude::*};
use std::path::PathBuf;

#[pyfunction]
fn terrain_expected_size(side: u32) -> PyResult<u64> {
    expected_size(side).ok_or_else(|| PyValueError::new_err("invalid terrain texture size"))
}
#[pyfunction]
fn terrain_fresh(py: Python<'_>, path: PathBuf, side: u32, newest: f64) -> bool {
    py.detach(|| core::fresh(&path, side, newest))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_FRESH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_expected_size, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_fresh, m)?)?;
    Ok(())
}
