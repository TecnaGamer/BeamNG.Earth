//! Temporary value-only interface to the world host's admission policy.
#[path = "../../world-server/src/host/first_ground.rs"]
mod core;
use core::Phase;
use pyo3::prelude::*;

#[pyfunction]
fn first_enabled(value: &str) -> bool {
    core::enabled(value)
}
#[pyfunction]
fn first_wanted(on: bool, provisional: bool, purpose: Option<&str>) -> bool {
    core::wanted(on, provisional, purpose)
}
#[pyfunction]
fn first_idle(now: f64, last: f64, total: f64, previous: f64) -> Option<f64> {
    core::idle_threads(now, last, total, previous)
}
#[pyfunction]
fn first_due(now: f64, last: Option<f64>) -> bool {
    core::sample_due(now, last)
}
#[pyfunction]
fn first_adjust(idle: f64, bonus: usize) -> PyResult<(usize, bool)> {
    if idle == f64::INFINITY {
        return Err(pyo3::exceptions::PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(core::adjustment(idle, bonus))
}
#[pyfunction]
fn first_cap(bonus: usize, threads: i64) -> usize {
    bonus.min(core::capacity(threads))
}
fn phase(state: u8) -> Phase {
    match state {
        1 => Phase::Waiting,
        2 => Phase::Tail,
        _ => Phase::Free,
    }
}
#[pyfunction]
fn first_phase(state: u8, start: f64, ground: Option<f64>, now: f64, near: bool) -> Option<u8> {
    phase(state)
        .including(start, ground, now, near)
        .map(|p| p as u8)
}
#[pyfunction]
fn first_admit(
    state: u8,
    kind: &str,
    threads: i64,
    bonus: usize,
    running: (usize, usize, usize),
    waiting_near: usize,
) -> bool {
    let (near, far, coarse) = running;
    core::Slots {
        near,
        far,
        coarse,
        waiting_near,
        bonus,
    }
    .admits(phase(state), kind, threads)
}
#[pyfunction]
fn first_warm(cells: Vec<Vec<i64>>, keys: Vec<Vec<i64>>) -> Vec<usize> {
    core::warm_indices(&cells, &keys)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FIRST_GROUND_ABI", 1)?;
    m.add(
        "FIRST_GROUND_POLICY",
        (
            core::GROUND_MAX_S,
            core::FAR_AFTER_S,
            core::RESERVE,
            core::COARSE_SLOTS,
            core::SAMPLE_S,
            core::POLL_S,
            core::IDLE_GROW,
            core::IDLE_SHRINK,
        ),
    )?;
    m.add_function(wrap_pyfunction!(first_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(first_wanted, m)?)?;
    m.add_function(wrap_pyfunction!(first_idle, m)?)?;
    m.add_function(wrap_pyfunction!(first_due, m)?)?;
    m.add_function(wrap_pyfunction!(first_adjust, m)?)?;
    m.add_function(wrap_pyfunction!(first_cap, m)?)?;
    m.add_function(wrap_pyfunction!(first_phase, m)?)?;
    m.add_function(wrap_pyfunction!(first_admit, m)?)?;
    m.add_function(wrap_pyfunction!(first_warm, m)?)?;
    Ok(())
}
