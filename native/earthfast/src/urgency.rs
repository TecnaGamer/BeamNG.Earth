//! Temporary server binding. One admission gate per process, shared by
//! terrain work and all background workers.
mod core;

use core::{Gate, MAX_HOLD_S};
use pyo3::{exceptions::PyOverflowError, prelude::*};
use std::time::Duration;

#[pyclass(frozen)]
pub struct Urgency(Gate);

impl Urgency {
    pub fn from_env() -> Self {
        Self(Gate::new(
            std::env::var("BNE_URGENCY").as_deref() != Ok("off"),
        ))
    }
}

#[pymethods]
impl Urgency {
    #[getter(ON)]
    fn enabled(&self) -> bool {
        self.0.enabled
    }

    #[getter(MAX_HOLD_S)]
    fn cap(&self) -> f64 {
        MAX_HOLD_S
    }

    #[getter]
    fn held_s(&self) -> f64 {
        self.0.held_s()
    }

    fn busy(&self) -> bool {
        self.0.busy()
    }

    // All nesting state lives in the gate, so contexts can share the
    // same immutable Python object, including across threads.
    fn urgent(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf.0.enter();
        slf
    }

    fn __exit__(
        &self,
        _ty: &Bound<'_, PyAny>,
        _value: &Bound<'_, PyAny>,
        _tb: &Bound<'_, PyAny>,
    ) -> bool {
        self.0.leave();
        false
    }

    #[pyo3(signature = (max_s=MAX_HOLD_S))]
    fn wait_turn(&self, py: Python<'_>, max_s: f64) -> PyResult<f64> {
        if !self.0.enabled || !self.busy() {
            return Ok(0.);
        }
        let limit = Duration::try_from_secs_f64(max_s.max(0.))
            .map_err(|_| PyOverflowError::new_err("timeout out of range"))?;
        // Never hold the GIL while the photo worker needs it to exit.
        Ok(py.detach(|| self.0.wait_turn(limit)))
    }
}
