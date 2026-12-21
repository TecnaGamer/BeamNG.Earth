//! Python boundary for the installer's managed file selection.
mod core;
use pyo3::{exceptions::PyOSError, prelude::*, types::PyDict};
use std::path::PathBuf;

#[pyfunction]
fn install_tree_hash(py: Python<'_>, path: PathBuf, skip: Vec<String>) -> PyResult<String> {
    let result = py.detach(|| core::tree_hash(&path, &skip.into_iter().collect()));
    match result {
        Ok(hash) => Ok(hash),
        Err(core::Error::Encoding(name)) => {
            // Ask the host codec for the same offending character and position.
            name.into_pyobject(py)?.call_method0("encode")?;
            Err(PyOSError::new_err("invalid mod filename"))
        }
        Err(core::Error::Read(path, error)) => {
            let Some(code) = error.raw_os_error() else {
                return Err(error.into());
            };
            #[cfg(windows)]
            {
                let exc = py.import("ctypes")?.call_method1("WinError", (code,))?;
                exc.setattr("filename", path.as_os_str())?;
                Err(PyErr::from_value(exc))
            }
            #[cfg(not(windows))]
            {
                let message: String = py
                    .import("os")?
                    .call_method1("strerror", (code,))?
                    .extract()?;
                Err(PyOSError::new_err((code, message, path.into_os_string())))
            }
        }
    }
}

#[pyfunction]
fn install_unchanged<'py>(
    py: Python<'py>,
    dest: PathBuf,
    src: PathBuf,
) -> PyResult<Bound<'py, PyDict>> {
    let files = py.detach(|| core::unchanged(&dest, &src));
    let out = PyDict::new(py);
    for (path, times) in files {
        out.set_item(path, times)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INSTALL_FILES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(install_tree_hash, m)?)?;
    m.add_function(wrap_pyfunction!(install_unchanged, m)?)?;
    Ok(())
}
