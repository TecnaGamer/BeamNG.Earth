//! Text and commands of the Linux permission window. Python looks for the programs (PATH can wait for a network drive)
//! and passes the text as UTF-32 bytes: a Linux path in it can hold surrogate-escaped bytes, which no &str has.
use earth_launcher::app_paths::linux_question::{self, Arg};
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};

fn points(text: &[u8]) -> PyResult<Vec<u32>> {
    let units = text.chunks_exact(4);
    if !units.remainder().is_empty() {
        return Err(PyValueError::new_err("incomplete UTF-32 code point"));
    }
    Ok(units
        .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
        .collect())
}

fn encoded(py: Python<'_>, chars: Vec<u32>) -> Bound<'_, PyBytes> {
    let raw: Vec<u8> = chars.into_iter().flat_map(u32::to_le_bytes).collect();
    PyBytes::new(py, &raw)
}

/// The wrapped text (UTF-32) and the dialog programs to look for, in order.
#[pyfunction]
fn app_question_text<'py>(
    py: Python<'py>,
    text: &[u8],
) -> PyResult<(Bound<'py, PyBytes>, Vec<&'static str>)> {
    let body = linux_question::message(&points(text)?);
    Ok((encoded(py, body), linux_question::ORDER.to_vec()))
}

/// The command of each program found (names). A bytes argument in it is UTF-32 text for Python to decode.
#[pyfunction]
fn app_linux_question<'py>(
    py: Python<'py>,
    title: &Bound<'py, PyString>,
    body: &[u8],
    limit: &str,
    timeout: bool,
    names: Vec<String>,
) -> PyResult<Vec<(String, Vec<Bound<'py, PyAny>>, Bound<'py, PyDict>)>> {
    let body = points(body)?;
    let mut commands = Vec::with_capacity(names.len());
    for name in names {
        let parts = linux_question::command(&name, timeout, limit, &body)
            .ok_or_else(|| PyKeyError::new_err(name.clone()))?;
        let mut argv = Vec::with_capacity(parts.len());
        for arg in parts {
            argv.push(match arg {
                Arg::Title => title.clone().into_any(),
                Arg::Literal(s) => PyString::new(py, s).into_any(),
                Arg::Text(chars) => encoded(py, chars).into_any(),
            });
        }
        commands.push((name, argv, PyDict::new(py)));
    }
    Ok(commands)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_LINUX_QUESTION_ABI", 2)?;
    m.add_function(wrap_pyfunction!(app_question_text, m)?)?;
    m.add_function(wrap_pyfunction!(app_linux_question, m)?)?;
    Ok(())
}
