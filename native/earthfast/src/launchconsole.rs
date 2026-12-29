//! Native console policy with host process creation, streams and Windows APIs.
mod core;
use pyo3::class::gc::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyAttributeError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;
use std::ffi::OsString;
use std::path::PathBuf;

#[cfg(windows)]
mod desktop;

#[pyfunction]
fn desktop_console_count() -> Option<i32> {
    #[cfg(windows)]
    return Some(desktop::console_count());
    #[cfg(not(windows))]
    None
}

#[pyfunction]
fn desktop_wine() -> bool {
    #[cfg(windows)]
    return desktop::wine();
    #[cfg(not(windows))]
    false
}

#[pyfunction]
fn desktop_visible(py: Python<'_>, pids: &Bound<'_, PyAny>) -> PyResult<Option<bool>> {
    #[cfg(windows)]
    {
        let int = py.get_type::<pyo3::types::PyInt>();
        let mut candidates = Vec::new();
        for pid in pids.try_iter()? {
            // As in the launcher, apply int() first. Negative or oversized
            // integers are valid input but can never match a DWORD.
            let value = int.call1((pid?,))?;
            if let Ok(n) = value.extract::<u32>() {
                candidates.push(n);
            }
        }
        Ok(Some(py.detach(|| desktop::visible(&candidates))))
    }
    #[cfg(not(windows))]
    {
        let _ = (py, pids);
        Ok(None)
    }
}

#[pyfunction]
fn desktop_update(py: Python<'_>, text: &str, title: &str) -> Option<bool> {
    #[cfg(windows)]
    return Some(py.detach(|| desktop::update_question(text, title)));
    #[cfg(not(windows))]
    {
        let _ = (py, text, title);
        None
    }
}

#[pyfunction]
fn launch_console_open(
    env: &Bound<'_, PyAny>,
    executable: OsString,
    script: Option<OsString>,
    args: Vec<OsString>,
    terminals: Vec<core::Terminal>,
    which: &Bound<'_, PyAny>,
    clean: &Bound<'_, PyAny>,
    spawn: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let get = |key: &str| env.call_method1("get", (key,));
    if !core::can_open(|key| get(key)?.is_truthy())? {
        return Ok(false);
    }
    let command = core::launcher(get("APPIMAGE")?.extract()?, executable, script, args);
    let desk = env
        .call_method1("get", ("XDG_CURRENT_DESKTOP", ""))?
        .call_method0("upper")?;
    let desktop = desk.cast::<PyString>()?.to_string_lossy();
    core::open(
        &desktop,
        get("TERMINAL")?.extract()?,
        &terminals,
        &command,
        |name| which.call1((name,))?.extract(),
        || {
            let child = clean.call0()?;
            child.set_item(core::MARKER, "1")?;
            Ok(child)
        },
        |argv, child| match spawn.call1((argv, child)) {
            Ok(_) => Ok(true),
            Err(e) if e.is_instance_of::<PyOSError>(spawn.py()) => Ok(false),
            Err(e) => Err(e),
        },
    )
}

#[pyfunction]
fn launch_console_owned(marked: bool, windows: bool, count: &Bound<'_, PyAny>) -> PyResult<bool> {
    let py = count.py();
    core::own(marked, windows, || match count.call0() {
        Ok(n) => n.extract(),
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyAttributeError>(py) => {
            Ok(None)
        }
        Err(e) => Err(e),
    })
}

#[pyfunction]
fn launch_console_trim(py: Python<'_>, path: PathBuf, limit: usize) {
    // A missing or locked log is fine. The launcher still tries to append.
    let _ = py.detach(|| core::trim(&path, limit));
}

#[pyclass(module = "earthfast")]
struct LauncherTee {
    #[pyo3(get, set)]
    _stream: Py<PyAny>,
    #[pyo3(get)]
    _log: Py<PyAny>,
}

#[pymethods]
impl LauncherTee {
    #[new]
    fn new(stream: Py<PyAny>, log: Py<PyAny>) -> Self {
        Self {
            _stream: stream,
            _log: log,
        }
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self._stream)?;
        visit.call(&self._log)
    }
    fn write<'py>(&self, py: Python<'py>, text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let log = self._log.bind(py);
        if let Err(e) = log
            .call_method1(pyo3::intern!(py, "write"), (text,))
            .and_then(|_| log.call_method0(pyo3::intern!(py, "flush")))
        {
            if !e.is_instance_of::<PyOSError>(py) && !e.is_instance_of::<PyValueError>(py) {
                return Err(e);
            }
        }
        let stream = self._stream.bind(py);
        if stream.is_none() {
            Ok(text.len()?.into_pyobject(py)?.into_any())
        } else {
            stream.call_method1(pyo3::intern!(py, "write"), (text,))
        }
    }
    fn flush(&self, py: Python<'_>) -> PyResult<()> {
        let stream = self._stream.bind(py);
        if !stream.is_none() {
            stream.call_method0(pyo3::intern!(py, "flush"))?;
        }
        Ok(())
    }
    fn __getattr__<'py>(
        &self,
        py: Python<'py>,
        name: &Bound<'py, PyString>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self._stream.bind(py).getattr(name)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_CONSOLE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_console_open, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_owned, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_trim, m)?)?;
    m.add("LAUNCH_DESKTOP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(desktop_console_count, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_wine, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_visible, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_update, m)?)?;
    m.add_class::<LauncherTee>()?;
    Ok(())
}
