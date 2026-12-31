//! Temporary bindings for background imagery scheduling. The worker owns
//! the request objects and assigns indices in queue insertion order.
use pyo3::prelude::*;

#[path = "warm/core.rs"]
mod policy;

#[pyfunction]
fn warm_order(priorities: Vec<f64>) -> Vec<usize> {
    policy::nearest_first(&priorities)
}

#[pyfunction]
fn warm_evict(priorities: Vec<f64>, keep: usize) -> Vec<usize> {
    policy::evict(&priorities, keep)
}

#[pyfunction]
fn warm_failure(
    now: f64,
    previous: usize,
    deferred: bool,
    unavailable: bool,
    delays: Vec<f64>,
    defer: f64,
    host_retry: f64,
) -> PyResult<(Option<f64>, Option<policy::Failure>)> {
    if delays.is_empty() && !deferred {
        return Err(pyo3::exceptions::PyIndexError::new_err(
            "tuple index out of range",
        ));
    }
    Ok(policy::failed(
        now,
        previous,
        deferred,
        unavailable,
        &delays,
        defer,
        host_retry,
    ))
}

#[pyfunction]
fn warm_not_before(
    now: f64,
    host: f64,
    limit: usize,
    failure: Option<policy::Failure>,
) -> Option<f64> {
    policy::not_before(now, host, failure, limit)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WARM_POLICY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(warm_order, m)?)?;
    m.add_function(wrap_pyfunction!(warm_evict, m)?)?;
    m.add_function(wrap_pyfunction!(warm_failure, m)?)?;
    m.add_function(wrap_pyfunction!(warm_not_before, m)?)
}
