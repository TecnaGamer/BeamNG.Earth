//! No sessions, streams, paths, payloads, progress functions or error
//! constructors cross this boundary. Each answer precedes the next I/O.
mod core;
use pyo3::prelude::*;

#[pyfunction]
fn addon_approved(offer: &str, digest: &str) -> bool {
    core::approved(offer, digest)
}

#[pyfunction]
fn addon_secure(url: &str) -> bool {
    core::secure(url)
}

#[pyfunction]
fn addon_chunk_fits(done: u64, chunk: u64, limit: u64) -> bool {
    core::fits(done, chunk, limit)
}

#[pyfunction]
fn addon_size_matches(expected: i128, actual: i128) -> bool {
    core::size_matches(expected, actual)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_INSTALL_ABI", 2)?;
    m.add_function(wrap_pyfunction!(addon_approved, m)?)?;
    m.add_function(wrap_pyfunction!(addon_secure, m)?)?;
    m.add_function(wrap_pyfunction!(addon_chunk_fits, m)?)?;
    m.add_function(wrap_pyfunction!(addon_size_matches, m)?)?;
    Ok(())
}
