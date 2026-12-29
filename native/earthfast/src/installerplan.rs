//! Python bindings for the installer's user folder discovery. The question which folder to use stays in install.py: it
//! waits for the player, which nothing under a native frame may do.
mod core;
use pyo3::prelude::*;
use std::{ffi::OsString, path::PathBuf};

fn strings(paths: Vec<PathBuf>) -> Vec<OsString> {
    paths.into_iter().map(PathBuf::into_os_string).collect()
}

#[pyfunction]
fn installer_homes(py: Python<'_>, home: PathBuf, absolute: PathBuf) -> Vec<OsString> {
    py.detach(|| strings(core::homes(home, &absolute)))
}

#[pyfunction]
fn installer_native_dirs(homes: Vec<PathBuf>) -> Vec<OsString> {
    strings(core::native_dirs(&homes))
}

#[pyfunction]
fn installer_flatpak(py: Python<'_>, homes: Vec<PathBuf>) -> bool {
    py.detach(|| core::flatpak(&homes))
}

#[pyfunction]
fn installer_candidates(
    py: Python<'_>,
    native: Vec<PathBuf>,
    libraries: Vec<PathBuf>,
    app_id: &str,
    local: Option<PathBuf>,
) -> Vec<OsString> {
    py.detach(|| {
        strings(core::candidates(
            local.as_deref(),
            native,
            &libraries,
            app_id,
        ))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INSTALLER_PLAN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(installer_homes, m)?)?;
    m.add_function(wrap_pyfunction!(installer_native_dirs, m)?)?;
    m.add_function(wrap_pyfunction!(installer_flatpak, m)?)?;
    m.add_function(wrap_pyfunction!(installer_candidates, m)?)?;
    Ok(())
}
