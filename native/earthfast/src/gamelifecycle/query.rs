//! Windows observation order is significant. A failed tasklist means unknown,
//! while a failed helper leaves every candidate in play (including duplicates).
use super::{game_main_pids, game_tasklist};
use pyo3::exceptions::{PyKeyError, PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::path::PathBuf;

fn unavailable(py: Python<'_>, err: &PyErr) -> PyResult<bool> {
    Ok(err.is_instance_of::<PyOSError>(py)
        || err.matches(py, py.import("subprocess")?.getattr("TimeoutExpired")?)?)
}

fn output<'py>(result: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyBytes>> {
    let stdout = result.getattr("stdout")?;
    if stdout.is_truthy()? {
        Ok(stdout.cast_into::<PyBytes>()?)
    } else {
        Ok(PyBytes::new(result.py(), b""))
    }
}

#[pyfunction]
fn game_windows_pids<'py>(
    py: Python<'py>,
    exe: &str,
    timeout: &Bound<'py, PyAny>,
    run: &Bound<'py, PyAny>,
    main: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let filter = format!("IMAGENAME eq {exe}");
    let args = vec!["tasklist", "/FI", &filter, "/FO", "CSV", "/NH"];
    let options = PyDict::new(py);
    options.set_item("capture_output", true)?;
    options.set_item("timeout", timeout)?;
    let result = match run.call((args,), Some(&options)) {
        Ok(r) if !r.getattr("returncode")?.is_truthy()? => r,
        Ok(_) => return Ok(py.None().into_bound(py)),
        Err(e) if unavailable(py, &e)? => return Ok(py.None().into_bound(py)),
        Err(e) => return Err(e),
    };
    // Localized tasklist diagnostics can contain invalid UTF-8.
    main.call1((game_tasklist(py, output(&result)?.as_bytes(), exe),))
}

#[pyfunction]
fn game_windows_main<'py>(
    pids: &Bound<'py, PyAny>,
    mut root: PathBuf,
    frozen: bool,
    run: &Bound<'py, PyAny>,
    timeout: &Bound<'py, PyAny>,
    flags: u32,
) -> PyResult<Bound<'py, PyAny>> {
    if !pids.is_truthy()? {
        return Ok(pids.clone());
    }
    let py = pids.py();
    if !frozen {
        root.push("build");
        root.push("gamequery");
    }
    root.push("earth-game-query.exe");
    let query = || -> PyResult<Bound<'py, PyAny>> {
        let options = PyDict::new(py);
        options.set_item("capture_output", true)?;
        options.set_item("timeout", timeout)?;
        options.set_item("creationflags", flags)?;
        let result = run.call((vec![root.into_os_string()],), Some(&options))?;
        if result.getattr("returncode")?.is_truthy()? {
            return Ok(pids.clone());
        }
        let bytes = output(&result)?;
        let rows = py.import("json")?.call_method1(
            "loads",
            (String::from_utf8_lossy(bytes.as_bytes()).as_ref(),),
        )?;
        let rows = if rows.is_instance_of::<PyList>() {
            rows
        } else {
            PyList::new(py, [rows])?.into_any()
        };
        Ok(PyList::new(py, game_main_pids(pids, &rows)?)?.into_any())
    };
    match query() {
        Err(e)
            if unavailable(py, &e)?
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyKeyError>(py) =>
        {
            Ok(pids.clone())
        }
        r => r,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GAME_QUERY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(game_windows_pids, m)?)?;
    m.add_function(wrap_pyfunction!(game_windows_main, m)?)?;
    Ok(())
}
