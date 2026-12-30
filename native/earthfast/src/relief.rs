//! Compute the survey statistic outside the interpreter lock.
#[path = "../../world-server/src/terrain/relief.rs"]
mod core;
use numpy::PyReadonlyArray2;
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn survey_relief(
    py: Python<'_>,
    heights: PyReadonlyArray2<'_, f64>,
    k: usize,
    percentile: f64,
) -> PyResult<f64> {
    let a = heights.as_array();
    let (h, w) = a.dim();
    py.detach(|| core::percentile(h, w, k, percentile, |y, x| a[[y, x]]))
        .map_err(PyValueError::new_err)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SURVEY_RELIEF_ABI", 1)?;
    m.add_function(wrap_pyfunction!(survey_relief, m)?)?;
    Ok(())
}
