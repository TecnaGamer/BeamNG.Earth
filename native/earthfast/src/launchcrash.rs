//! Bridge to the launcher's localization and OS signal adapters.
mod core;
use pyo3::exceptions::{PyAttributeError, PyBaseException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString, PyType};
use std::path::PathBuf;

// Freeze the interpreter's own exception names once, before any log is read.
// A later change to builtins must never make a private name into a label.
static BUILTINS: std::sync::OnceLock<std::collections::BTreeSet<String>> =
    std::sync::OnceLock::new();

fn record_builtins(py: Python<'_>) -> PyResult<()> {
    let mut known = std::collections::BTreeSet::new();
    for (key, value) in py.import("builtins")?.dict().iter() {
        if let Ok(ty) = value.cast::<PyType>() {
            if ty.is_subclass_of::<PyBaseException>()? {
                if let Ok(name) = key.extract::<String>() {
                    known.insert(name);
                }
            }
        }
    }
    let _ = BUILTINS.set(known);
    Ok(())
}

#[pyfunction]
fn launch_crash_sign(path: &Bound<'_, PyAny>) -> (bool, Option<String>) {
    let py = path.py();
    let Ok(path) = path.extract::<PathBuf>() else {
        return (false, None);
    };
    let Ok(tail) = py.detach(|| core::tail(&path)) else {
        return (false, None);
    };
    let decimal = |s: &str| {
        if s.is_ascii() {
            return !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
        }
        PyString::new(py, s)
            .call_method0("isdecimal")
            .and_then(|v| v.extract())
            .unwrap_or(false)
    };
    let label = core::classify(
        &tail,
        |name| BUILTINS.get().is_some_and(|names| names.contains(name)),
        decimal,
    );
    (true, label)
}

#[pyfunction]
fn launch_exit_label(
    code: &Bound<'_, PyAny>,
    signals: &Bound<'_, PyAny>,
) -> PyResult<Option<String>> {
    if !code.is_instance_of::<PyInt>() {
        return Ok(None);
    }
    if !code.lt(0)? {
        return Ok(code
            .extract::<u32>()
            .ok()
            .and_then(core::ntstatus)
            .map(str::to_owned));
    }
    let number = code.neg()?;
    let mut label = format!("killed by signal {}", number.str()?.to_str()?);
    match signals.call1((&number,)) {
        Ok(signal) => label.push_str(&format!(
            " ({})",
            signal.getattr("name")?.extract::<String>()?
        )),
        Err(e) if e.is_instance_of::<PyValueError>(code.py()) => (),
        Err(e) => return Err(e),
    }
    Ok(Some(label))
}

fn prompt(
    localize: &Bound<'_, PyAny>,
    key: &str,
    field: Option<(&str, &str)>,
) -> PyResult<Option<String>> {
    let result = if let Some((name, value)) = field {
        let args = PyDict::new(localize.py());
        args.set_item(name, value)?;
        localize.call((key, (name,)), Some(&args))?
    } else {
        localize.call1((key,))?
    };
    if result.is_truthy()? {
        Ok(Some(result.extract()?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn launch_stopped_text(
    server: &Bound<'_, PyAny>,
    code: &Bound<'_, PyAny>,
    signals: &Bound<'_, PyAny>,
    localize: &Bound<'_, PyAny>,
    translate: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let py = server.py();
    let mut status = String::new();
    if !code.is_none() {
        let why = launch_exit_label(code, signals)?;
        let number = code.str()?;
        let number = number.to_str()?;
        let msg = prompt(localize, "launcher.server.exitCode", Some(("code", number)))?
            .unwrap_or_else(|| format!("exit code {number}"));
        status = match why {
            Some(label) => format!(" ({msg}: {label})"),
            None => format!(" ({msg})"),
        };
    }
    let (readable, label) = match server.getattr("log_path") {
        Ok(path) => launch_crash_sign(&path),
        Err(e) if e.is_instance_of::<PyAttributeError>(py) => (false, None),
        Err(e) => return Err(e),
    };
    let detail = if !readable {
        prompt(localize, "launcher.server.logUnreadable", None)?
            .unwrap_or_else(|| "Its log could not be read.".into())
    } else if let Some(label) = label {
        prompt(
            localize,
            "launcher.server.crashSign",
            Some(("sign", &label)),
        )?
        .unwrap_or_else(|| format!("Its log's last crash sign: {label}."))
    } else {
        prompt(localize, "launcher.server.noCrashSign", None)?
            .unwrap_or_else(|| "No crash sign recognised in its log.".into())
    };
    let kwargs = PyDict::new(py);
    kwargs.set_item("status", &status)?;
    kwargs.set_item("detail", &detail)?;
    let text: String = translate
        .call(("launcher.server.stopped",), Some(&kwargs))?
        .extract()?;
    Ok(if text == "—" {
        format!("The world server stopped{status}. {detail} See its log for details; restart BeamNG.Earth to reconnect.")
    } else {
        text
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    record_builtins(m.py())?;
    m.add("LAUNCH_CRASH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_crash_sign, m)?)?;
    m.add_function(wrap_pyfunction!(launch_exit_label, m)?)?;
    m.add_function(wrap_pyfunction!(launch_stopped_text, m)?)?;
    Ok(())
}
