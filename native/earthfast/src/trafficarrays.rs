//! Temporary boundary for the launcher's COLLADA arrays. The caller reads
//! the ZIP and resolves XML fields before entering these functions.
use earth_launcher::model_arrays::{self, InvalidNumber};
use numpy::{Element, IntoPyArray, PyArray1};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    prelude::*,
};

fn array<'py, T: Element + Send>(
    py: Python<'py>,
    text: Option<&str>,
    decode: fn(&str) -> Result<Vec<T>, InvalidNumber>,
) -> PyResult<Bound<'py, PyArray1<T>>> {
    let text = text
        .ok_or_else(|| PyTypeError::new_err("a bytes-like object is required, not 'NoneType'"))?;
    let values = py.detach(|| decode(text)).map_err(|_| {
        PyValueError::new_err("string or file could not be read to its end due to unmatched data")
    })?;
    Ok(values.into_pyarray(py))
}

#[pyfunction]
fn traffic_floats<'py>(py: Python<'py>, text: Option<&str>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    array(py, text, model_arrays::floats)
}
#[pyfunction]
fn traffic_indices<'py>(
    py: Python<'py>,
    text: Option<&str>,
) -> PyResult<Bound<'py, PyArray1<i32>>> {
    array(py, text, model_arrays::indices)
}
#[pyfunction]
fn traffic_sizes<'py>(py: Python<'py>, text: Option<&str>) -> PyResult<Bound<'py, PyArray1<i64>>> {
    array(py, text, model_arrays::sizes)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TRAFFIC_ARRAY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(traffic_floats, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_indices, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_sizes, m)?)
}
