//! Linux launch selection and the platform user-folder policy.
mod core;
use pyo3::{exceptions::PyIndexError, prelude::*};
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
};

#[pyfunction]
fn steam_compatibility(py: Python<'_>, roots: Vec<PathBuf>, appid: &str) -> Option<String> {
    py.detach(|| core::compat(&roots, appid))
}

#[pyfunction]
fn steam_is_proton(tool: Option<&str>) -> bool {
    core::proton(tool)
}

// Keep the platform's glob syntax and timestamp conversion at this boundary.
fn log_time(written: &Bound<'_, PyAny>, p: &Path) -> PyResult<f64> {
    written.call1((p.as_os_str(),))?.extract()
}

#[pyfunction]
fn native_user_folder(
    dirs: Vec<PathBuf>,
    host_steam: PathBuf,
    flatpak: &Bound<'_, PyAny>,
    written: &Bound<'_, PyAny>,
) -> PyResult<OsString> {
    core::native(
        &dirs,
        &host_steam,
        || flatpak.call0()?.is_truthy(),
        |p| log_time(written, p),
    )?
    .map(PathBuf::into_os_string)
    .ok_or_else(|| PyIndexError::new_err("no native user folder candidate"))
}

#[pyfunction]
fn linux_build_choice(
    native: PathBuf,
    dirs: Vec<PathBuf>,
    candidates: Vec<PathBuf>,
    force: Option<&str>,
    tool: Option<&str>,
    written: &Bound<'_, PyAny>,
) -> PyResult<(&'static str, OsString, bool)> {
    let pick = core::linux(native, &dirs, &candidates, force, tool, |p| {
        log_time(written, p)
    })?;
    Ok((
        pick.build,
        pick.folder.into_os_string(),
        pick.missing_prefix,
    ))
}

#[pyfunction]
fn game_user_folder(
    windows: bool,
    home: PathBuf,
    local: Option<PathBuf>,
    saved: Option<PathBuf>,
    ini: &Bound<'_, PyAny>,
    find: &Bound<'_, PyAny>,
) -> PyResult<(OsString, bool)> {
    let (path, new) = core::user_folder(
        windows,
        &home,
        local,
        saved,
        || ini.call0()?.extract(),
        || find.call0()?.extract(),
    )?;
    Ok((path.into_os_string(), new))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("USER_FOLDER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(steam_compatibility, m)?)?;
    m.add_function(wrap_pyfunction!(steam_is_proton, m)?)?;
    m.add_function(wrap_pyfunction!(native_user_folder, m)?)?;
    m.add_function(wrap_pyfunction!(linux_build_choice, m)?)?;
    m.add_function(wrap_pyfunction!(game_user_folder, m)?)?;
    Ok(())
}
