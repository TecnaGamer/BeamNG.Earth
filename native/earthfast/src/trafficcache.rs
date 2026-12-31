//! Temporary traffic cache adapter. Accept only values from the host.
use earth_launcher::fleet::{self, Directory, Source};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    pybacked::PyBackedStr,
    types::PyTuple,
};

#[pyclass]
struct TrafficDirectory(Option<Directory>);

fn finished() -> PyErr {
    PyRuntimeError::new_err("traffic directory already finished")
}

#[pymethods]
impl TrafficDirectory {
    #[new]
    fn new(agent: bool) -> Self {
        let source = if agent { Source::Agent } else { Source::Stock };
        Self(Some(Directory::new(source)))
    }

    fn extend(&mut self, py: Python<'_>, entries: Vec<(PyBackedStr, u64, u32)>) -> PyResult<()> {
        let directory = self.0.as_mut().ok_or_else(finished)?;
        py.detach(|| {
            for (name, n, crc) in &entries {
                directory.push(name, *n, *crc)?;
            }
            Ok::<(), &'static str>(())
        })
        .map_err(PyValueError::new_err)
    }

    fn sorted(&mut self, py: Python<'_>) -> PyResult<Vec<fleet::Entry>> {
        let directory = self.0.take().ok_or_else(finished)?;
        Ok(py.detach(move || directory.sorted()))
    }
}

#[pyfunction]
fn traffic_subset(allowed: Vec<String>, cached: Vec<String>) -> bool {
    fleet::usable_subset(&allowed, &cached)
}

#[pyfunction]
fn traffic_files(py: Python<'_>, keys: Vec<String>, actual: Vec<String>) -> Option<Vec<String>> {
    py.detach(|| fleet::expected(&keys, &actual))
}

type Layout<'py> = (u128, Vec<(String, Bound<'py, PyTuple>)>);
#[pyfunction]
fn traffic_outputs<'py>(py: Python<'py>, key: &str, lengths: Vec<usize>) -> PyResult<Layout<'py>> {
    let mut rows = Vec::new();
    for output in fleet::outputs(key) {
        rows.push((
            output.shape,
            PyTuple::new(py, output.cells.iter().copied())?,
        ));
    }
    Ok((fleet::source_triangles(&lengths), rows))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TRAFFIC_CACHE_ABI", 1)?;
    m.add("TRAFFIC_MARKER_MAX", fleet::MAX_MARKER)?;
    m.add("TRAFFIC_SHAPE_MAX", fleet::MAX_SHAPE)?;
    m.add_class::<TrafficDirectory>()?;
    m.add_function(wrap_pyfunction!(traffic_subset, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_files, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_outputs, m)?)
}
