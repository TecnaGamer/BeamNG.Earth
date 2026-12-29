//! Launcher and server restart decisions. Keep Python's saved-value grammar,
//! environment mappings and precise input types at the boundary.
mod core;
use self::core::{Ground, Window};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
    types::{PyDict, PyFloat, PyList, PySet, PyString},
};

#[pyfunction]
fn restart_history<'py>(serialized: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let py = serialized.py();
    let out = PyList::empty(py);
    let float = py.get_type::<PyFloat>();
    for part in serialized.call_method1("split", (",",))?.try_iter()? {
        match float.call1((part?,)) {
            Ok(t) => {
                if !t.extract::<f64>()?.is_nan() {
                    out.append(t)?;
                }
            }
            Err(e) if e.is_instance_of::<PyValueError>(py) => (),
            Err(e) => return Err(e),
        }
    }
    Ok(out)
}

#[pyfunction]
fn restart_recent<'py>(
    times: &Bound<'py, PyList>,
    now: &Bound<'py, PyAny>,
    seconds: f64,
    most: isize,
    commit: bool,
) -> PyResult<(Bound<'py, PyList>, bool)> {
    let window = Window { seconds, most };
    let recent = PyList::empty(times.py());
    let at = now.extract()?;
    for t in times.iter() {
        if window.recent(at, t.extract()?) {
            recent.append(t)?;
        }
    }
    let allowed = window.allows(recent.len());
    if commit && allowed {
        recent.append(now)?;
    }
    Ok((recent, allowed))
}

/// None means the restart is allowed. Keep the caller's numeric types for the
/// final arithmetic, including all-integer test clocks.
#[pyfunction]
fn restart_wait<'py>(
    times: &Bound<'py, PyList>,
    now: &Bound<'py, PyAny>,
    seconds: &Bound<'py, PyAny>,
    most: isize,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let window = Window {
        seconds: seconds.extract()?,
        most,
    };
    if window.allows(times.len()) {
        return Ok(None);
    }
    let mut recent = Vec::with_capacity(times.len());
    let at = now.extract()?;
    for (i, t) in times.iter().enumerate() {
        let t = t.extract()?;
        if window.recent(at, t) {
            recent.push((t, i));
        }
    }
    let Some(i) = window
        .blocking(&mut recent)
        .map_err(|_| PyIndexError::new_err("list index out of range"))?
    else {
        return Ok(None);
    };
    let wait = times.get_item(i)?.add(seconds)?.sub(now)?;
    Ok(Some(if wait.gt(0.0)? {
        wait
    } else {
        PyFloat::new(times.py(), 0.0).into_any()
    }))
}

#[pyfunction]
#[pyo3(signature=(settings, experimental, presets, since, env=None, grid_key=None, source_key=None))]
fn restart_ground(
    settings: &Bound<'_, PyAny>,
    experimental: &Bound<'_, PyAny>,
    presets: &Bound<'_, PyAny>,
    since: f64,
    env: Option<&Bound<'_, PyAny>>,
    grid_key: Option<&str>,
    source_key: Option<&str>,
) -> PyResult<(&'static str, &'static str)> {
    let d = settings
        .cast::<PyDict>()
        .cloned()
        .unwrap_or_else(|_| PyDict::new(settings.py()));
    let value = |k| d.call_method1("get", (k,));
    let grid = value("groundGrid")?;
    let light = grid.is_none()
        && experimental
            .call_method1("saved_enum", (value("quality")?, presets))?
            .is_truthy()?;
    let grid = if grid.is_none() {
        None
    } else {
        Some(
            experimental
                .call_method1("saved_enum", (grid, ("2",)))?
                .is_truthy()?,
        )
    };
    let photos = experimental
        .call_method1("saved_enum", (value("groundSource")?, ("photos",)))?
        .is_truthy()?;
    let version = if photos {
        experimental.call_method1("file_version", (d,))?.extract()?
    } else {
        1.0
    };
    let ground = Ground::saved(grid, light, photos, version, since);
    if let Some(env) = env {
        for (key, value) in [
            (grid_key, ground.grid_override()),
            (source_key, ground.source_override()),
        ] {
            if let (Some(k), Some(v)) = (key, value) {
                if !env.call_method1("get", (k,))?.is_truthy()? {
                    env.set_item(k, v)?;
                }
            }
        }
    }
    Ok((ground.grid, ground.source))
}

/// Only the supervisor's switches and cliff choices can override the server's
/// startup snapshot. Reject bool/int coercion even though Python equates them.
#[pyfunction]
fn restart_merge<'py>(
    out: &Bound<'py, PyDict>,
    given: &Bound<'py, PyDict>,
    fixed: &Bound<'py, PySet>,
    switches: &Bound<'py, PyAny>,
    cliffs: &Bound<'py, PyAny>,
    supervisor_keys: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    if let Some(values) = given
        .get_item("values")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    {
        for (k, v) in values.iter() {
            if let Some(old) = out.get_item(&k)? {
                if (switches.contains(&k)? || cliffs.contains(&k)?)
                    && old.get_type().is(&v.get_type())
                {
                    out.set_item(k, v)?;
                }
            }
        }
    }
    if let Some(keys) = given
        .get_item("fixed")?
        .and_then(|v| v.cast_into::<PyList>().ok())
    {
        for k in keys.iter() {
            if k.is_instance_of::<PyString>()
                && (switches.contains(&k)? || supervisor_keys.contains(&k)?)
            {
                fixed.add(k)?;
            }
        }
    }
    let ordered = PyList::new(out.py(), fixed.iter())?;
    ordered.sort()?;
    Ok(ordered)
}

#[pyfunction]
fn restart_date<'py>(
    value: &Bound<'py, PyAny>,
    validate: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    if validate.call1((value,))?.is_truthy()? {
        Ok(value.clone())
    } else {
        Ok(PyString::new(value.py(), "real").into_any())
    }
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("RESTART_POLICY_ABI", 2)?;
    m.add_function(wrap_pyfunction!(restart_date, m)?)?;
    m.add_function(wrap_pyfunction!(restart_history, m)?)?;
    m.add_function(wrap_pyfunction!(restart_recent, m)?)?;
    m.add_function(wrap_pyfunction!(restart_wait, m)?)?;
    m.add_function(wrap_pyfunction!(restart_ground, m)?)?;
    m.add_function(wrap_pyfunction!(restart_merge, m)?)?;
    Ok(())
}
