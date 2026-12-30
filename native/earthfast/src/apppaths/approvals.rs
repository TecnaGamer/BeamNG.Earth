//! The caller takes a snapshot under its file lock, releases it and asks
//! for a decision. Never hold a native frame across a dialog or file I/O.
use earth_launcher::approvals::{timeout_limit, History};
use pyo3::prelude::*;

#[pyfunction]
fn approval_decision(
    allowed: bool,
    refused: bool,
    attempts: usize,
    total: usize,
) -> Option<&'static str> {
    History {
        allowed,
        refused,
        attempts,
        total,
    }
    .decision()
}

#[pyfunction]
fn approval_timeout_limit(previous: usize) -> bool {
    timeout_limit(previous)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_APPROVAL_DECISIONS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(approval_decision, m)?)?;
    m.add_function(wrap_pyfunction!(approval_timeout_limit, m)?)?;
    Ok(())
}
