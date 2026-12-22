//! Preferences shared by the launcher and world server. Keep the host's file,
//! path and JSON APIs for platform semantics, partial writes and exact errors.
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    prelude::*,
    types::{PyDict, PyString},
};

type Object<'py> = Bound<'py, PyAny>;
type FileApis<'py> = (Object<'py>, Object<'py>, Object<'py>);

// The writer also closes on a codec or probe failure. A failed close must
// take precedence over a failed write, just as it does in a with block.
pub(super) fn with_file<'py>(
    file: Object<'py>,
    body: impl FnOnce(&Object<'py>) -> PyResult<Object<'py>>,
) -> PyResult<Object<'py>> {
    let py = file.py();
    let stream = file.call_method0("__enter__")?;
    match body(&stream) {
        Ok(value) => {
            file.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
            Ok(value)
        }
        Err(err) => {
            let closed = file
                .call_method1(
                    "__exit__",
                    (err.get_type(py), err.value(py), err.traceback(py)),
                )
                .and_then(|value| value.is_truthy());
            match closed {
                Ok(true) => Ok(py.None().into_bound(py)),
                Ok(false) => Err(err),
                Err(close) => {
                    // The active write exception is the context of a failing close.
                    if !close.value(py).is(err.value(py)) {
                        close.set_context(py, Some(err));
                    }
                    Err(close)
                }
            }
        }
    }
}

pub(super) fn load_json<'py>(
    path: &Bound<'py, PyAny>,
    open: &Bound<'py, PyAny>,
    json: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let kw = PyDict::new(path.py());
    kw.set_item("encoding", "utf-8")?;
    with_file(open.call((path,), Some(&kw))?, |f| {
        json.call_method1("load", (f,))
    })
}

pub(super) fn dump_json<'py>(
    path: &Bound<'py, PyAny>,
    value: &Bound<'py, PyAny>,
    open: &Bound<'py, PyAny>,
    json: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let kw = PyDict::new(path.py());
    kw.set_item("encoding", "utf-8")?;
    with_file(open.call((path, "w"), Some(&kw))?, |f| {
        let options = PyDict::new(path.py());
        options.set_item("indent", 2)?;
        json.call_method("dump", (value, f), Some(&options))
    })?;
    Ok(())
}

fn directory<'py>(dd: &Object<'py>, default: &Object<'py>) -> PyResult<Object<'py>> {
    if dd.is_truthy()? {
        Ok(dd.clone())
    } else {
        default.call0()
    }
}

#[pyfunction]
fn profile_app_settings<'py>(
    dd: &Object<'py>,
    data_dir: &Object<'py>,
    filename: &Object<'py>,
    os: &Object<'py>,
    open: &Object<'py>,
    json: &Object<'py>,
) -> PyResult<Object<'py>> {
    let py = dd.py();
    let read = || {
        let dir = directory(dd, data_dir)?;
        let path = os.getattr("path")?.call_method1("join", (dir, filename))?;
        load_json(&path, open, json)
    };
    match read() {
        Ok(value) if value.is_instance_of::<PyDict>() => Ok(value),
        Err(e) if !e.is_instance_of::<PyOSError>(py) && !e.is_instance_of::<PyValueError>(py) => {
            Err(e)
        }
        _ => Ok(PyDict::new(py).into_any()),
    }
}

fn update_settings<'py>(
    settings: &Object<'py>,
    changes: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    settings.call_method1("update", (changes,))?;
    let result = PyDict::new(settings.py());
    for pair in settings.call_method0("items")?.try_iter()? {
        let (key, value): (Object<'py>, Object<'py>) = pair?.extract()?;
        if !value.is_none() {
            result.set_item(key, value)?;
        }
    }
    Ok(result)
}

#[pyfunction]
fn profile_save_app_settings<'py>(
    dd: &Object<'py>,
    changes: &Bound<'py, PyDict>,
    data_dir: &Object<'py>,
    read: &Object<'py>,
    filename: &Object<'py>,
    io: FileApis<'py>,
) -> PyResult<()> {
    let (os, open, json) = io;
    let dir = directory(dd, data_dir)?;
    let settings = update_settings(&read.call1((&dir,))?, changes)?;
    mkdir(&os, &dir)?;
    let path = os.getattr("path")?.call_method1("join", (dir, filename))?;
    dump_json(&path, settings.as_any(), &open, &json)
}

const USER: &str = "gameUserDir";
const CACHE: &str = "cacheDir";

fn saved_path<'py>(
    dd: &Object<'py>,
    read: &Object<'py>,
    key: &str,
) -> PyResult<Option<Object<'py>>> {
    let path = read.call1((dd,))?.call_method1("get", (key,))?;
    if path.is_instance_of::<PyString>() && path.is_truthy()? {
        Ok(Some(path))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn profile_saved_user_dir<'py>(
    dd: &Object<'py>,
    read: &Object<'py>,
    os: &Object<'py>,
) -> PyResult<Option<Object<'py>>> {
    let Some(path) = saved_path(dd, read, USER)? else {
        return Ok(None);
    };
    let exists = os
        .getattr("path")?
        .call_method1("isdir", (&path,))?
        .is_truthy()?;
    Ok(exists.then_some(path))
}

fn save_path<'py>(
    save: &Object<'py>,
    dd: &Object<'py>,
    key: &str,
    value: Option<&Object<'py>>,
) -> PyResult<()> {
    let kw = PyDict::new(dd.py());
    kw.set_item(key, value)?;
    save.call((dd,), Some(&kw))?;
    Ok(())
}

#[pyfunction]
fn profile_set_user_dir<'py>(
    path: &Object<'py>,
    dd: &Object<'py>,
    save: &Object<'py>,
    os: &Object<'py>,
) -> PyResult<()> {
    let value = if path.is_truthy()? {
        Some(os.getattr("path")?.call_method1("normpath", (path,))?)
    } else {
        None
    };
    save_path(save, dd, USER, value.as_ref())
}

#[pyfunction]
fn profile_saved_cache_dir<'py>(
    dd: &Object<'py>,
    read: &Object<'py>,
) -> PyResult<Option<Object<'py>>> {
    saved_path(dd, read, CACHE)
}

pub(super) fn mkdir<'py>(os: &Object<'py>, path: &Object<'py>) -> PyResult<()> {
    let kw = PyDict::new(path.py());
    kw.set_item("exist_ok", true)?;
    os.call_method("makedirs", (path,), Some(&kw))?;
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROFILE_PREFS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(profile_app_settings, m)?)?;
    m.add_function(wrap_pyfunction!(profile_save_app_settings, m)?)?;
    m.add_function(wrap_pyfunction!(profile_saved_user_dir, m)?)?;
    m.add_function(wrap_pyfunction!(profile_set_user_dir, m)?)?;
    m.add_function(wrap_pyfunction!(profile_saved_cache_dir, m)?)?;
    Ok(())
}
