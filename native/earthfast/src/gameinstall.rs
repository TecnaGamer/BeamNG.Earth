//! Temporary bindings for the launcher and BeamMP. Return filesystem strings
//! (including undecodable Unix bytes) and leave process startup to the caller.
mod core;
use pyo3::{prelude::*, types::PyString};
use std::{ffi::OsString, path::PathBuf};

type Record = (OsString, &'static str, &'static str);

#[pyfunction]
fn game_find(
    py: Python<'_>,
    windows: bool,
    saved: Option<PathBuf>,
    ini: Option<PathBuf>,
    registry: Vec<(String, PathBuf)>,
    steam: Option<PathBuf>,
    manifests: Option<PathBuf>,
    linux_libraries: Vec<PathBuf>,
) -> Vec<Record> {
    let search = core::Search {
        saved,
        ini,
        registry,
        steam,
        manifests,
        linux_libraries,
    };
    py.detach(|| search.find(windows))
        .into_iter()
        .map(|(root, store, source)| (root.into_os_string(), store, source))
        .collect()
}

#[pyfunction]
fn game_epic_installs(py: Python<'_>, dir: Option<PathBuf>) -> Vec<OsString> {
    py.detach(|| dir.as_deref().map(core::epic_installs).unwrap_or_default())
        .into_iter()
        .map(PathBuf::into_os_string)
        .collect()
}

#[pyfunction]
fn game_resolve(
    chosen: &str,
    store: Option<&str>,
    build: &str,
    gamescope: bool,
) -> (&'static str, &'static str) {
    core::resolve(chosen, store, build, gamescope)
}

#[pyfunction]
fn game_exe(root: Option<PathBuf>, mode: &str, windows: bool) -> Option<OsString> {
    root.filter(|_| mode != "steam")
        .map(|r| core::executable(&r, windows, mode == "direct").into_os_string())
}

#[pyfunction]
fn game_args(base: Option<OsString>, args: Vec<OsString>) -> Vec<OsString> {
    core::direct_args(base, args)
}

#[pyfunction]
fn game_user_base(py: Python<'_>, path: Option<PathBuf>) -> PyResult<Option<OsString>> {
    let Some(path) = path.filter(|p| !p.as_os_str().is_empty()) else {
        return Ok(None);
    };
    let mut error = None;
    let result = core::user_base(&path, |s| {
        if s.is_ascii() {
            return !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit());
        }
        match PyString::new(py, s)
            .call_method0("isdigit")
            .and_then(|d| d.is_truthy())
        {
            Ok(value) => value,
            Err(e) => {
                error = Some(e);
                false
            }
        }
    });
    if let Some(e) = error {
        return Err(e);
    }
    Ok(Some(result.into_os_string()))
}

#[pyfunction]
fn game_steam_roots(py: Python<'_>, homes: Vec<PathBuf>) -> Vec<OsString> {
    py.detach(|| core::steam_roots(&homes))
        .into_iter()
        .map(PathBuf::into_os_string)
        .collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GAME_INSTALL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(game_steam_roots, m)?)?;
    m.add_function(wrap_pyfunction!(game_find, m)?)?;
    m.add_function(wrap_pyfunction!(game_user_base, m)?)?;
    m.add_function(wrap_pyfunction!(game_epic_installs, m)?)?;
    m.add_function(wrap_pyfunction!(game_resolve, m)?)?;
    m.add_function(wrap_pyfunction!(game_exe, m)?)?;
    m.add_function(wrap_pyfunction!(game_args, m)?)?;
    Ok(())
}
