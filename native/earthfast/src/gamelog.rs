//! The daemon threads sleep in the launcher. Each call processes just one
//! poll so there is no long-lived Rust frame when Python finalizes.
mod core;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyInt, PyString};
use std::collections::BTreeSet;
use std::path::PathBuf;

#[pyfunction]
fn game_log_poll(py: Python<'_>, root: PathBuf, since: f64, pos: u64) -> (u64, bool) {
    py.detach(|| core::poll(&root, since, pos))
        .unwrap_or((pos, false))
}

fn state<'a>(py: Python<'_>, text: &'a str, since: Option<f64>) -> Option<(&'static str, &'a str)> {
    core::status(text, since, |token| {
        // Match int() on non-ASCII decimal digits or separators in older files.
        let value = py.get_type::<PyInt>().call1((token,)).ok()?;
        value.extract::<f64>().ok().or_else(|| {
            value.lt(0).ok().map(|neg| {
                if neg {
                    f64::NEG_INFINITY
                } else {
                    f64::INFINITY
                }
            })
        })
    })
}

#[pyfunction]
fn game_patch_state(
    py: Python<'_>,
    text: Option<&str>,
    since: Option<f64>,
) -> (&'static str, Option<String>) {
    match state(py, text.unwrap_or_default(), since) {
        Some((kind, message)) => (kind, Some(message.to_owned())),
        None => ("none", None),
    }
}

#[pyfunction]
fn game_patch_row(
    name: &str,
    status: &str,
    message: Option<&str>,
    optional: &Bound<'_, PyAny>,
) -> PyResult<(&'static str, Option<String>)> {
    let enabled = if optional.is_truthy()? {
        let switch = optional.call_method1("get", (name,))?;
        switch.is_none() || switch.call0()?.is_truthy()?
    } else {
        true
    };
    Ok(core::row(name, status, message, enabled))
}

#[pyfunction]
fn game_patch_poll(
    names: Vec<String>,
    since: Option<f64>,
    read: &Bound<'_, PyAny>,
    optional: &Bound<'_, PyAny>,
    report: &Bound<'_, PyAny>,
) -> PyResult<Vec<String>> {
    let py = read.py();
    let mut pending = Vec::new();
    for name in names.into_iter().collect::<BTreeSet<_>>() {
        let line = match read.call1((&name,)) {
            Ok(s) => s,
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                pending.push(name);
                continue;
            }
            Err(e) => return Err(e),
        };
        let Some((kind, message)) = state(py, line.cast::<PyString>()?.to_str()?, since) else {
            pending.push(name);
            continue;
        };
        let (action, text) = game_patch_row(&name, kind, Some(message), optional)?;
        report.call1((name, action, text))?;
    }
    Ok(pending)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GAME_LOG_ABI", 1)?;
    m.add_function(wrap_pyfunction!(game_log_poll, m)?)?;
    m.add_function(wrap_pyfunction!(game_patch_state, m)?)?;
    m.add_function(wrap_pyfunction!(game_patch_row, m)?)?;
    m.add_function(wrap_pyfunction!(game_patch_poll, m)?)?;
    Ok(())
}
