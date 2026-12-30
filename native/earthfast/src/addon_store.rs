//! Companion installation records and log access. The runner holds the save
//! or start lock. Keep the host JSON codec for ordered arbitrary Python values.
mod core;

use pyo3::{
    exceptions::{PyFileNotFoundError, PyOSError, PyRecursionError, PyValueError},
    prelude::*,
    types::{PyDict, PyInt, PyList, PySlice, PyString},
};
use std::path::PathBuf;

#[pyfunction]
fn store_safe_file(name: &Bound<'_, PyString>) -> bool {
    name.to_str().is_ok_and(core::safe_file)
}

#[pyfunction]
fn store_state<'py>(
    py: Python<'py>,
    path: PathBuf,
    json: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Ok(bytes) = py.detach(move || std::fs::read(path)) else {
        return Ok(None);
    };
    let Ok(text) = std::str::from_utf8(&bytes) else {
        return Ok(None);
    };
    let value = match json.call_method1("loads", (text,)) {
        Ok(value) => value,
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyRecursionError>(py)
                || e.is_instance_of::<PyOSError>(py) =>
        {
            return Ok(None)
        }
        Err(e) => return Err(e),
    };
    let Ok(state) = value.cast_into::<PyDict>() else {
        return Ok(None);
    };
    let Some(file) = state.get_item("file")? else {
        return Ok(None);
    };
    if !store_safe_file(&file.str()?) {
        return Ok(None);
    }
    Ok(Some(state))
}

#[pyfunction]
fn store_save(
    runner: &Bound<'_, PyAny>,
    aid: &Bound<'_, PyAny>,
    path: &Bound<'_, PyAny>,
    changes: &Bound<'_, PyDict>,
    os: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = runner.py();
    let current = runner.call_method1("state", (aid,))?;
    let record = if current.is_truthy()? {
        current.cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    record.call_method1("update", (changes,))?;
    let kw = PyDict::new(py);
    kw.set_item("exist_ok", true)?;
    os.call_method(
        "makedirs",
        (runner.call_method1("dir", (aid,))?,),
        Some(&kw),
    )?;
    let tmp = path.add(".tmp")?;
    runner.call_method1("_write_record", (&tmp, record))?;
    os.call_method1("replace", (tmp, path))?;
    Ok(())
}

#[pyfunction]
fn store_installed<'py>(
    runner: &Bound<'py, PyAny>,
    aid: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let state = runner.call_method1("state", (aid,))?;
    if !state.is_truthy()? {
        return Ok(None);
    }
    let dir = runner.call_method1("dir", (aid,))?.extract::<PathBuf>()?;
    let path = dir.join(state.get_item("file")?.extract::<PathBuf>()?);
    Ok(runner.py().detach(move || path.is_file()).then_some(state))
}

#[pyfunction]
fn store_removes<'py>(
    counts: &Bound<'py, PyDict>,
    aid: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    counts.call_method1("get", (aid, 0))
}

#[pyfunction]
fn store_end_installs(runner: &Bound<'_, PyAny>, aid: &Bound<'_, PyAny>) -> PyResult<()> {
    let generation = runner.call_method1("removes", (aid,))?.add(1)?;
    runner.getattr("_removes")?.set_item(aid, generation)
}

#[pyfunction]
fn store_remove(
    runner: &Bound<'_, PyAny>,
    aid: &Bound<'_, PyAny>,
    record_only: bool,
    filename: &str,
    os: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = runner.py();
    if !record_only {
        // Cancel outstanding installs before a file can disappear.
        runner.call_method1("end_installs", (aid,))?;
    }
    runner.call_method1("stop", (aid,))?;
    let dir = runner.call_method1("dir", (aid,))?;
    if !record_only {
        let kw = PyDict::new(py);
        kw.set_item("ignore_errors", true)?;
        py.import("shutil")?
            .call_method("rmtree", (dir,), Some(&kw))?;
        return Ok(());
    }
    // Forget only the record. Never recursively delete user data here.
    let path = os.getattr("path")?.call_method1("join", (dir, filename))?;
    if let Err(e) = os.call_method1("remove", (path,)) {
        if !e.is_instance_of::<PyFileNotFoundError>(py) {
            return Err(e);
        }
    }
    if let Err(e) = os.call_method1("rmdir", (runner.call_method1("dir", (aid,))?,)) {
        if !e.is_instance_of::<PyOSError>(py) {
            return Err(e);
        }
    }
    Ok(())
}

#[pyfunction]
fn store_log_tail<'py>(
    py: Python<'py>,
    path: PathBuf,
    n: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let Ok(bytes) = py.detach(move || core::log_window(&path)) else {
        return Ok(PyList::empty(py));
    };
    let text = String::from_utf8_lossy(&bytes);
    let start = n.neg()?;
    // The page normally requests 20 lines. Walk backwards only until we
    // have those lines and allocate Python strings only for the result.
    if start.is_exact_instance_of::<PyInt>() {
        if let Ok(index) = start.extract::<isize>() {
            if index < 0 {
                let last: Vec<_> = core::lines(&text)
                    .rev()
                    .take(index.unsigned_abs())
                    .collect();
                return PyList::new(py, last.into_iter().rev());
            }
        }
    }
    let lines = PyList::empty(py);
    for line in core::lines(&text) {
        lines.append(line)?;
    }
    // Preserve [-n:] for zero, negative and arbitrarily large Python indices.
    let slice = py.get_type::<PySlice>().call1((start, py.None()))?;
    Ok(lines.as_any().get_item(slice)?.cast_into::<PyList>()?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_STORE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(store_safe_file, m)?)?;
    m.add_function(wrap_pyfunction!(store_state, m)?)?;
    m.add_function(wrap_pyfunction!(store_save, m)?)?;
    m.add_function(wrap_pyfunction!(store_installed, m)?)?;
    m.add_function(wrap_pyfunction!(store_removes, m)?)?;
    m.add_function(wrap_pyfunction!(store_end_installs, m)?)?;
    m.add_function(wrap_pyfunction!(store_remove, m)?)?;
    m.add_function(wrap_pyfunction!(store_log_tail, m)?)
}
