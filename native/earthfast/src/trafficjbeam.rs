//! Temporary bindings for already-decoded traffic configuration text.
use earth_launcher::jbeam;
use pyo3::{exceptions::PyValueError, prelude::*};
use pyo3::{pybacked::PyBackedStr, types::PyList};

#[pyfunction]
fn jbeam_sections(py: Python<'_>, text: &str, family: Option<&str>) -> Vec<(String, String)> {
    py.detach(|| jbeam::sections(text, family))
}

#[pyfunction]
fn jbeam_defaults<'a>(py: Python<'_>, body: &'a str, family: &str) -> Vec<(&'a str, &'a str)> {
    py.detach(|| jbeam::defaults(body, family))
}

#[pyfunction]
fn jbeam_slots(
    py: Python<'_>,
    names: Vec<PyBackedStr>,
    model: Option<&str>,
) -> Vec<(usize, Option<char>)> {
    let names: Vec<&str> = names.iter().map(|s| &**s).collect();
    py.detach(|| jbeam::slots(&names, model))
}

#[pyfunction]
fn jbeam_meshes<'py>(
    py: Python<'py>,
    sections: Vec<(Option<char>, PyBackedStr)>,
    family: Option<&str>,
    hubs: bool,
) -> PyResult<Bound<'py, PyList>> {
    let sections: Vec<_> = sections.iter().map(|(a, s)| (*a, &**s)).collect();
    let rows = py
        .detach(|| jbeam::meshes(&sections, family, hubs))
        .map_err(PyValueError::new_err)?;
    PyList::new(py, rows)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TRAFFIC_JBEAM_ABI", 1)?;
    m.add_function(wrap_pyfunction!(jbeam_sections, m)?)?;
    m.add_function(wrap_pyfunction!(jbeam_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(jbeam_slots, m)?)?;
    m.add_function(wrap_pyfunction!(jbeam_meshes, m)?)
}
