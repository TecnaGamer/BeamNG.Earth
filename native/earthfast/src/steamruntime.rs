//! Platform adapters for Linux Steam and Game Mode observations.
mod core;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyInt;
use std::ffi::OsString;
use std::path::PathBuf;

#[pyfunction]
fn steam_client_running(
    homes: Vec<PathBuf>,
    read: &Bound<'_, PyAny>,
    listdir: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let py = read.py();
    core::running(
        &homes,
        |path, source| match read.call1((path.as_os_str(),)) {
            Ok(data) => data.extract().map(Some),
            Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(None),
            // A corrupt pidfile must not prevent checking the next client.
            Err(e)
                if matches!(source, core::Source::PidFile)
                    && e.is_instance_of::<PyValueError>(py) =>
            {
                Ok(None)
            }
            Err(e) => Err(e),
        },
        || listdir.call1(("/proc",))?.extract(),
        |s| match py.get_type::<PyInt>().call1((s,)) {
            Ok(n) => n.str()?.extract().map(Some),
            Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
            Err(e) => Err(e),
        },
    )
}

#[pyfunction]
fn steam_sniper_runtime(
    exe: PathBuf,
    access: &Bound<'_, PyAny>,
    mode: i32,
) -> PyResult<Option<OsString>> {
    core::runtime(&exe, |entry| {
        access.call1((entry.as_os_str(), mode))?.is_truthy()
    })
    .map(|p| p.map(PathBuf::into_os_string))
}

#[pyfunction]
fn steam_gamescope(environ: &Bound<'_, PyAny>) -> PyResult<bool> {
    core::gamescope(|key| environ.call_method1("get", (key,))?.extract())
}

#[pyfunction]
fn steam_overlay_path(py: Python<'_>, roots: Vec<PathBuf>) -> Option<OsString> {
    py.detach(|| core::overlay(&roots))
        .map(PathBuf::into_os_string)
}

#[pyfunction]
fn steam_sandboxed(exe: PathBuf, home: PathBuf, realpath: &Bound<'_, PyAny>) -> PyResult<bool> {
    core::sandboxed(&exe, &home, |path| {
        realpath.call1((path.as_os_str(),))?.extract()
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("STEAM_RUNTIME_ABI", 1)?;
    m.add_function(wrap_pyfunction!(steam_client_running, m)?)?;
    m.add_function(wrap_pyfunction!(steam_sniper_runtime, m)?)?;
    m.add_function(wrap_pyfunction!(steam_gamescope, m)?)?;
    m.add_function(wrap_pyfunction!(steam_overlay_path, m)?)?;
    m.add_function(wrap_pyfunction!(steam_sandboxed, m)?)?;
    Ok(())
}
