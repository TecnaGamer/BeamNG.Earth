mod core;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::path::PathBuf;

#[pyfunction]
fn app_cache_probe(py: Python<'_>, path: PathBuf) -> PyResult<()> {
    if path.as_os_str().as_encoded_bytes().contains(&0) {
        return Err(PyValueError::new_err(
            "mkdir: embedded null character in path",
        ));
    }
    let Err(error) = py.detach(|| core::prepare(&path)) else {
        return Ok(());
    };
    // Preserve the platform's localized OSError.strerror used on the settings page.
    let Some(code) = error.raw_os_error() else {
        return Err(error.into());
    };
    #[cfg(windows)]
    {
        Err(PyErr::from_value(
            py.import("ctypes")?.call_method1("WinError", (code,))?,
        ))
    }
    #[cfg(not(windows))]
    {
        let message: String = py
            .import("os")?
            .call_method1("strerror", (code,))?
            .extract()?;
        Err(pyo3::exceptions::PyOSError::new_err((code, message)))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CACHE_PROBE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_cache_probe, m)?)?;
    Ok(())
}
