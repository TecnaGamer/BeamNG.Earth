//! Only bounded bytes cross this boundary. File access stays on the
//! caller's thread, between calls, with no borrowed buffer kept by the plan.
mod core;
use pyo3::prelude::*;

#[pyclass]
struct StartPlace(core::Plan);

#[pymethods]
impl StartPlace {
    #[getter]
    fn input(&self) -> Option<&'static str> {
        self.0.input()
    }

    fn accept(&mut self, py: Python<'_>, data: &[u8]) {
        py.detach(|| self.0.accept(data));
    }

    #[getter]
    fn needs_default(&self) -> bool {
        matches!(self.0, core::Plan::Done(None))
    }

    #[pyo3(signature = (default=None))]
    fn result(&self, default: Option<(f64, f64)>) -> Option<core::Start> {
        self.0.result(default)
    }
}

#[pyfunction]
fn start_place(py: Python<'_>, game: &[u8]) -> StartPlace {
    StartPlace(py.detach(|| core::Plan::new(game)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("START_PLACE_ABI", 2)?;
    m.add_function(wrap_pyfunction!(start_place, m)?)?;
    Ok(())
}
