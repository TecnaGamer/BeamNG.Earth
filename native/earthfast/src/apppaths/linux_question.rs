//! No Python callbacks or executable discovery while composing a dialog.
use earth_launcher::app_paths::linux_question::{self, Arg};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};

// Keep surrogate code points intact without constructing a Python integer per character.
fn points(text: &[u8]) -> PyResult<Vec<u32>> {
    let mut units = text.chunks_exact(4);
    let points: Vec<_> = units
        .by_ref()
        .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
        .collect();
    if !units.remainder().is_empty() {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "incomplete UTF-32 code point",
        ));
    }
    Ok(points)
}

fn encoded(py: Python<'_>, chars: Vec<u32>) -> Bound<'_, PyBytes> {
    let raw: Vec<u8> = chars.into_iter().flat_map(u32::to_le_bytes).collect();
    PyBytes::new(py, &raw)
}

#[pyfunction]
fn app_question_text<'py>(
    py: Python<'py>,
    text: &[u8],
) -> PyResult<(Bound<'py, PyBytes>, (&'static str, &'static str))> {
    let [first, second] = linux_question::ORDER;
    let body = linux_question::message(&points(text)?);
    Ok((encoded(py, body), (first, second)))
}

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
    let mut commands = Vec::new();
    for name in names {
        let parts = linux_question::command(&name, timeout, limit, &body)
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(name.clone()))?;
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
    m.add("APP_LINUX_PROMPT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_question_text, m)?)?;
    m.add_function(wrap_pyfunction!(app_linux_question, m)?)?;
    Ok(())
}
