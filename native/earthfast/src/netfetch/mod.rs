//! Host admission state and cross-process request gates.
mod admission;
mod core;
mod gate;
mod reply;
mod reply_py;
#[cfg(test)]
mod tests;
use pyo3::prelude::*;

use self::core::TOKEN_EPS;
fn zero_rate(_: core::ZeroRate) -> PyErr {
    pyo3::exceptions::PyZeroDivisionError::new_err("float division by zero")
}
fn token_wait(missing: f64, rate: f64) -> PyResult<f64> {
    core::token_wait(missing, rate).map_err(zero_rate)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<admission::NetBucket>()?;
    m.add_class::<admission::NetBudget>()?;
    m.add_class::<admission::NetBreaker>()?;
    m.add_class::<gate::NetGate>()?;
    m.add_class::<admission::NetBackoff>()?;
    m.add("NET_ADMISSION_ABI", 1)?;
    m.add("NET_REPLY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(reply_py::net_classify, m)?)?;
    Ok(())
}
