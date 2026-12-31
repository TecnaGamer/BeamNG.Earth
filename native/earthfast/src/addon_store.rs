//! The file-name rule of companion programs, and the end of a run's log.
//! Python reads and writes the records and removes files.
mod core;

use pyo3::{
    prelude::*,
    types::{PyInt, PyList, PySlice, PyString},
};
use std::path::PathBuf;

#[pyfunction]
fn store_safe_file(name: &Bound<'_, PyString>) -> bool {
    name.to_str().is_ok_and(core::safe_file)
}

#[pyfunction]
fn store_log_tail<'py>(
    py: Python<'py>,
    path: PathBuf,
    n: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let Ok(bytes) = py.detach(move || core::log_window(&path)) else {
        return Ok(PyList::empty(py));
    };
    let text = String::from_utf8_lossy(&bytes);
    let start = n.neg()?;
    // The page normally requests 20 lines. Walk backwards only until we
    // have those lines and allocate Python strings only for the result.
    if start.is_exact_instance_of::<PyInt>() {
        if let Ok(index) = start.extract::<isize>() {
            if index < 0 {
                let last: Vec<_> = core::lines(&text)
                    .rev()
                    .take(index.unsigned_abs())
                    .collect();
                return PyList::new(py, last.into_iter().rev());
            }
        }
    }
    let lines = PyList::empty(py);
    for line in core::lines(&text) {
        lines.append(line)?;
    }
    // Preserve [-n:] for zero, negative and arbitrarily large Python indices.
    let slice = py.get_type::<PySlice>().call1((start, py.None()))?;
    Ok(lines.as_any().get_item(slice)?.cast_into::<PyList>()?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_STORE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(store_safe_file, m)?)?;
    m.add_function(wrap_pyfunction!(store_log_tail, m)?)
}
