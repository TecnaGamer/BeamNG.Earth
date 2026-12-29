//! BeamMP local configuration and discovery. Keep the host JSON format,
//! filesystem access checks and system PATH lookup at the boundary.
mod core;
use pyo3::{
    exceptions::{PyUnicodeEncodeError, PyValueError},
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
fn beammp_saved(py: Python<'_>, path: PathBuf) -> PyResult<(Option<Bound<'_, PyAny>>, bool)> {
    let data = read(py, &path)?;
    if let Some(value) = data.get_item("launcher")? {
        if value.is_instance_of::<PyString>() && value.is_truthy()? {
            let confirmed = data.call_method1("get", ("confirmed",))?.eq(&value)?;
            return Ok((Some(value), confirmed));
        }
    }
    Ok((None, false))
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

#[pyfunction]
fn beammp_search<'py>(
    data: PathBuf,
    settings: PathBuf,
    env: &Bound<'py, PyAny>,
    home: PathBuf,
    exe: OsString,
    windows: bool,
    which: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = env.py();
    let result = PyList::empty(py);
    let explicit = env.call_method1("get", ("BEAMMP_LAUNCHER",))?;
    if explicit.is_truthy()? {
        result.append(explicit)?;
    }
    if let (Some(saved), true) = beammp_saved(py, settings)? {
        if !result.contains(&saved)? {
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
fn beammp_find<'py>(
    candidates: &Bound<'py, PyAny>,
    explicit: &Bound<'py, PyAny>,
    saved: &Bound<'py, PyAny>,
    windows: bool,
    access: &Bound<'py, PyAny>,
    user_dir: &Bound<'py, PyAny>,
    in_user_folder: &Bound<'py, PyAny>,
    same_dir: &Bound<'py, PyAny>,
    refused: Vec<Bound<'py, PyAny>>,
) -> PyResult<Option<OsString>> {
    // Preferences rank eligible candidates only. An explicit environment
    // override can bypass a refusal, never the game user directory guard.
    let mut found = Vec::new();
    for candidate in candidates.try_iter()? {
        let candidate = candidate?;
        let path = match candidate.extract::<PathBuf>() {
            Ok(p) => p,
            Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(candidate.py()) => continue,
            Err(e) => return Err(e),
        };
        if !path.is_file()
            || !(windows || access.call1((&candidate,))?.is_truthy()?)
            || in_user_folder.call1((&candidate, user_dir))?.is_truthy()?
        {
            continue;
        }
        if !explicit.eq(&candidate)? {
            let mut blocked = false;
            for forbidden in &refused {
                if same_dir.call1((&candidate, forbidden))?.is_truthy()? {
                    blocked = true;
                    break;
                }
            }
            if blocked {
                continue;
            }
        }
        found.push(path);
    }
    for choice in [explicit, saved] {
        if choice.is_truthy()? {
            for path in &found {
                if choice.eq(path.as_os_str())? {
                    return Ok(Some(path.clone().into_os_string()));
                }
            }
        }
    }
    Ok(core::newest(found, |_| Ok::<bool, PyErr>(true))?.map(PathBuf::into_os_string))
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
    m.add("BEAMMP_SETTINGS_ABI", 2)?;
    m.add_function(wrap_pyfunction!(beammp_file, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_mod_path, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_saved, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_local, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_search, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_find, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_log, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_version, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_incompatible, m)?)?;
    Ok(())
}
