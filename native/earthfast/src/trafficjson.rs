//! Temporary adapter for the launcher's traffic cache writers. The host
//! retains ZIP handles, file I/O, hashing, publication and diagnostics.
use earth_launcher::fleet_json::{self, Car, Fleet};
use pyo3::{
    prelude::*,
    pybacked::PyBackedStr,
    types::{PyBytes, PyDict},
};
use std::collections::BTreeMap;

type Members = Vec<(PyBackedStr, u64, u32)>;

#[pyfunction]
fn traffic_stock_stamp(
    py: Python<'_>,
    recipe: u32,
    version: u32,
    word: u32,
    keys: Vec<String>,
    rows: Members,
) -> Bound<'_, PyBytes> {
    let bytes = py.detach(|| fleet_json::stamp(recipe, version, word, Fleet::Stock(&keys), &rows));
    PyBytes::new(py, &bytes)
}

#[pyfunction]
fn traffic_agent_stamp(
    py: Python<'_>,
    recipe: u32,
    stock_recipe: u32,
    version: u32,
    word: u32,
    groups: Vec<(String, Vec<String>)>,
    rows: Members,
) -> Bound<'_, PyBytes> {
    let bytes = py.detach(|| {
        fleet_json::stamp(
            recipe,
            version,
            word,
            Fleet::Agent {
                stock_recipe,
                groups: &groups,
            },
            &rows,
        )
    });
    PyBytes::new(py, &bytes)
}

#[pyfunction]
fn traffic_manifest<'py>(data: &Bound<'py, PyDict>, stock: bool) -> PyResult<Bound<'py, PyBytes>> {
    let py = data.py();
    let recipe = data.as_any().get_item("recipe")?.extract()?;
    let stamp: String = data.as_any().get_item("stamp")?.extract()?;
    let files = data.as_any().get_item("files")?.extract()?;
    let mut cars = BTreeMap::new();
    for (key, row) in data.as_any().get_item("cars")?.cast::<PyDict>()?.iter() {
        let info = row.cast::<PyDict>()?;
        cars.insert(
            key.extract()?,
            Car {
                front: row.get_item("F")?.extract()?,
                rear: row.get_item("R")?.extract()?,
                length: row.get_item("length")?.extract()?,
                width: row.get_item("width")?.extract()?,
                model: info.get_item("model")?.map(|v| v.extract()).transpose()?,
                source_triangles: row.get_item("sourceTriangles")?.extract()?,
                triangles: row.get_item("triangles")?.extract()?,
            },
        );
    }
    let bytes = py.detach(|| fleet_json::manifest(recipe, &stamp, &files, &cars, stock));
    Ok(PyBytes::new(py, &bytes))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TRAFFIC_JSON_ABI", 1)?;
    m.add_function(wrap_pyfunction!(traffic_stock_stamp, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_agent_stamp, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_manifest, m)?)
}
