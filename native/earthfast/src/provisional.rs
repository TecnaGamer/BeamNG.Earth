//! Provisional block scheduling. Never take a lock or call back into the
//! terrain, imagery or connection host here, even to inspect a future.
mod core;
use pyo3::prelude::*;

#[pyfunction]
fn provisional_eligible(delay: f64, first: bool, grading: bool, active: bool, stale: bool) -> bool {
    delay > 0. && first && grading && active && !stale
}

#[pyfunction]
fn provisional_wait(grace: bool, delay: f64, elapsed: f64) -> f64 {
    core::remaining(grace, delay, elapsed)
}

#[pyfunction]
fn provisional_stages(sent: f64, started: f64, finished: f64, received: f64) -> (f64, f64, f64) {
    core::stages(sent, started, finished, received)
}

#[pyfunction]
fn provisional_photo(detail: bool, imagery: bool, speed_limit: Option<(f64, f64)>) -> bool {
    core::early_photo(detail, imagery, speed_limit)
}

#[pyfunction]
fn provisional_cache(nonempty: bool, size: usize, keep: usize) -> (bool, bool) {
    core::cache_photo(nonempty, size, keep)
}

#[pyfunction]
fn provisional_sent(roads_missing: bool, surface_missing: bool) -> bool {
    core::needs_refresh(roads_missing, surface_missing)
}

#[pyfunction]
fn provisional_retire(other_anchor: bool, age: f64, max_age: f64) -> bool {
    core::retire(other_anchor, age, max_age)
}

#[pyfunction]
fn provisional_candidate(refreshed: bool, current: bool, last: bool) -> bool {
    core::candidate(refreshed, current, last)
}

#[pyfunction]
fn provisional_obsolete(files: Vec<String>, cached: Vec<String>) -> Vec<String> {
    core::obsolete(files, &cached)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROVISIONAL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(provisional_eligible, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_wait, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_stages, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_photo, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_cache, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_sent, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_retire, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_candidate, m)?)?;
    m.add_function(wrap_pyfunction!(provisional_obsolete, m)?)?;
    Ok(())
}
