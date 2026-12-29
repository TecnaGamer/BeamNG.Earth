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
    access: &Bound<'py, PyAny>,
    pick: bool,
    user_dir: &Bound<'py, PyAny>,
    in_user_folder: &Bound<'py, PyAny>,
    same_dir: &Bound<'py, PyAny>,
    refused: Vec<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyList>> {
    let py = env.py();
    let explicit = env.call_method1("get", ("BEAMMP_LAUNCHER",))?;
    let executable = |p: &Path| -> PyResult<bool> {
        let path = p.as_os_str();
        if !(windows || access.call1((path,))?.is_truthy()?)
            || in_user_folder.call1((path, user_dir))?.is_truthy()?
        {
            return Ok(false);
        }
        // Only an explicit environment override can bypass a refusal.
        // Even that executable must be outside the game's user folder.
        if !explicit.eq(path)? {
            for forbidden in &refused {
                if same_dir.call1((path, forbidden))?.is_truthy()? {
                    return Ok(false);
                }
            }
        }
        Ok(true)
    };
    let result = PyList::empty(py);
    // Explicit preferences have priority regardless of time. A successful
    // preference avoids all home/parent walks, PATH lookup and mtime checks.
    let prefer = |value: Bound<'py, PyAny>| -> PyResult<bool> {
        if !value.is_truthy()? {
            return Ok(false);
        }
        if pick {
            let path = match value.extract::<PathBuf>() {
                Ok(p) => p,
                // Bad JSON strings can be displayed but cannot be filenames.
                Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(py) => return Ok(false),
                Err(e) => return Err(e),
            };
            if !path.is_file() || !executable(&path)? {
                return Ok(false);
            }
        }
        if !result.contains(&value)? {
            result.append(value)?;
        }
        Ok(pick)
    };
    if prefer(explicit.clone())? {
        return Ok(result);
    }
    if let (Some(saved), true) = beammp_saved(py, settings)? {
        if prefer(saved)? {
            return Ok(result);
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
    if pick {
        if let Some(path) = core::newest(paths, executable)? {
            result.append(path.into_os_string())?;
        }
    } else {
        let preferred = result.to_tuple();
        for path in paths {
            if !preferred.contains(path.as_os_str())? {
                result.append(path.into_os_string())?;
            }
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
    m.add("BEAMMP_SETTINGS_ABI", 2)?;
    m.add_function(wrap_pyfunction!(beammp_file, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_mod_path, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_saved, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_local, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_search, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_log, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_version, m)?)?;
    m.add_function(wrap_pyfunction!(beammp_incompatible, m)?)?;
    Ok(())
}
