//! Python binding of the decoded elevation mirror's prune (dem.py's
//! _mirror_prune, in its background thread).
mod core;
use pyo3::prelude::*;
use std::path::PathBuf;

/// Nothing of Python is touched while the folders are walked.
#[pyfunction]
fn dem_mirror_prune(py: Python<'_>, cache: PathBuf, mb: f64) {
    py.detach(|| core::prune(&cache, mb));
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DEM_MIRROR_ABI", 1)?;
    m.add_function(wrap_pyfunction!(dem_mirror_prune, m)?)?;
    Ok(())
}
