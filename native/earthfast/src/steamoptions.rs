//! Steam options without building a Python object tree during a normal start.
mod core;
use pyo3::{exceptions::PyIndexError, prelude::*, types::PyDict};
use std::path::PathBuf;

fn unmatched(_: ()) -> PyErr {
    PyIndexError::new_err("pop from empty list")
}

fn object(py: Python<'_>, tree: core::Tree, id: usize) -> PyResult<Bound<'_, PyDict>> {
    let mut objects: Vec<Bound<'_, PyDict>> = Vec::with_capacity(id + 1);
    for fields in tree.0.into_iter().take(id + 1) {
        let d = PyDict::new(py);
        for (key, value) in fields {
            match value {
                core::Value::Text(text) => d.set_item(key, text)?,
                core::Value::Object(child) => d.set_item(key, &objects[child])?,
            }
        }
        objects.push(d);
    }
    Ok(objects.pop().expect("a VDF tree always has a root"))
}

#[pyfunction]
fn steam_vdf<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyDict>> {
    let tree = core::parse(text).map_err(unmatched)?;
    let root = tree.0.len() - 1;
    object(py, tree, root)
}

#[pyfunction]
fn steam_options(py: Python<'_>, roots: Vec<PathBuf>, appid: &str) -> PyResult<Option<String>> {
    let result = py
        .detach(|| core::lookup(&roots, appid))
        .map_err(unmatched)?;
    match result {
        None => Ok(None),
        Some(core::Setting::Line(s)) => Ok(Some(s)),
        Some(core::Setting::Object(tree, id)) => Ok(Some(object(py, tree, id)?.str()?.extract()?)),
    }
}

#[pyfunction]
fn steam_split<'py>(
    py: Python<'py>,
    line: &str,
) -> PyResult<(Bound<'py, PyDict>, Vec<String>, Vec<String>)> {
    let (env, wrapper, args) = core::split(line);
    let vars = PyDict::new(py);
    for (name, value) in env {
        vars.set_item(name, value)?;
    }
    Ok((vars, wrapper, args))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("STEAM_OPTIONS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(steam_vdf, m)?)?;
    m.add_function(wrap_pyfunction!(steam_options, m)?)?;
    m.add_function(wrap_pyfunction!(steam_split, m)?)?;
    Ok(())
}
