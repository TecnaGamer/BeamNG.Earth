//! BeamMP local configuration and discovery. Keep the host JSON format,
//! filesystem access checks and system PATH lookup at the boundary.
mod core;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBool, PyDict, PyList, PyString},
};
use std::{
    ffi::OsString,
    fs,
    path::{Path, PathBuf},
};

fn read<'py>(py: Python<'py>, path: &Path) -> PyResult<Bound<'py, PyDict>> {
    let Ok(raw) = py.detach(|| fs::read_to_string(path)) else {
        return Ok(PyDict::new(py));
    };
    match py.import("json")?.call_method1("loads", (raw,)) {
        Ok(value) => Ok(value
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(py))),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(PyDict::new(py)),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn beammp_file<'py>(
    py: Python<'py>,
    path: PathBuf,
    updates: Option<&Bound<'py, PyDict>>,
) -> PyResult<Bound<'py, PyDict>> {
    let values = read(py, &path)?;
    if let Some(updates) = updates {
        values.call_method1("update", (updates,))?;
    }
    Ok(values)
}

#[pyfunction]
fn beammp_mod_path(py: Python<'_>, user: PathBuf, relative: PathBuf) -> OsString {
    py.detach(|| core::mod_path(&user, &relative).into_os_string())
}

#[pyfunction]
fn beammp_enabled(value: &Bound<PyAny>, legacy: Option<PathBuf>) -> PyResult<bool> {
    if value.is_instance_of::<PyBool>() {
        return value.is_truthy();
    }
    // Numbers and strings do not override the app's older "never ask again".
    let Some(path) = legacy else { return Ok(true) };
    Ok(!read(value.py(), &path)?
        .call_method1("get", ("declined",))?
        .is_truthy()?)
}

#[pyfunction]
fn beammp_local(
    path: PathBuf,
    exe: OsString,
    windows: bool,
    access: &Bound<PyAny>,
) -> PyResult<Option<OsString>> {
    let Some(file) = core::local(path, &exe) else {
        return Ok(None);
    };
    let ok = windows || access.call1((file.as_os_str(),))?.is_truthy()?;
    Ok(ok.then(|| file.into_os_string()))
}

/// Where a launcher may be, in order. saved: the player's confirmed launcher, or None. Whether one of them may be used
/// (refused, in the game's user folder, not executable) is decided by bmplaunch.find.
#[pyfunction]
fn beammp_candidates<'py>(
    data: PathBuf,
    saved: Option<Bound<'py, PyString>>,
    env: &Bound<'py, PyAny>,
    home: PathBuf,
    exe: OsString,
    windows: bool,
    which: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = env.py();
    let result = PyList::empty(py);
    let named = env.call_method1("get", ("BEAMMP_LAUNCHER",))?;
    if named.is_truthy()? {
        result.append(named)?;
    }
    if let Some(saved) = saved {
        if saved.is_truthy()? && !result.contains(&saved)? {
            result.append(saved)?;
        }
    }
    let appdata = if windows {
        let path = env.call_method1("get", ("APPDATA",))?;
        if path.is_truthy()? {
            Some(path.extract()?)
        } else {
            None
        }
    } else {
        None
    };
    let mut paths = py.detach(|| core::automatic(&data, &home, appdata, &exe, windows));
    let path = which.call1((exe,))?;
    if path.is_truthy()? {
        paths.push(path.extract()?);
    }
    core::unique(&mut paths);
    let preferred = result.to_tuple();
    for path in paths {
        if !preferred.contains(path.as_os_str())? {
            result.append(path.into_os_string())?;
        }
    }
    Ok(result)
}

#[pyfunction]
fn beammp_log(path: &Bound<PyAny>, exe: Option<PathBuf>) -> PyResult<String> {
    let py = path.py();
    // dict.fromkeys previously removed only identical string paths. A
    // pathlib.Path and a str are different keys even at the same location.
    let string = path.is_instance_of::<PyString>();
    let path = path.extract::<PathBuf>()?;
    Ok(py.detach(|| core::read_log(&path, exe.as_deref(), string)))
}

#[pyfunction]
fn beammp_version(text: &str) -> Option<&str> {
    core::version(text)
}

#[pyfunction]
fn beammp_incompatible(text: &str, error: &str, minimum: isize) -> bool {
    core::incompatible(text, error, minimum)
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("BEAMMP_SETTINGS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(beammp_file, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_mod_path, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_local, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_log, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_version, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_incompatible, m)?)?;
    Ok(())
}
