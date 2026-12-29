//! Persistent download cache bookkeeping. Each request retains its host
//! objects until the server owns the producer and filesystem lifetimes.
mod hooks;
mod persistence;
mod settings;

use pyo3::prelude::*;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CACHE_INDEX_ABI", 1)?;
    hooks::register(m)?;
    persistence::register(m)?;
    settings::register(m)
}
