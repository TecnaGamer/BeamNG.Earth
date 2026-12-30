//! Rules for a mod archive's entry names. Python opens, tests and reads the
//! archive and asks the disk; only plain names and answers come here.
mod core;
use self::core::{code_path, Code, Layout};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList, PyString},
};
use std::collections::HashSet;

/// Why archives with these entry names are refused, "" when they are not.
#[pyfunction]
fn addon_check_names(names: &Bound<'_, PyList>) -> PyResult<&'static str> {
    let mut layout = Layout::default();
    for name in names.iter() {
        layout.add(&name.cast::<PyString>()?.to_string_lossy());
    }
    Ok(layout.reason())
}

/// The archive's GE Lua files: the names the caller looks up in the game's folder.
#[pyfunction]
fn addon_code_files(names: &Bound<'_, PyList>) -> PyResult<Vec<String>> {
    let mut files = Vec::new();
    for name in names.iter() {
        files.extend(code_path(name.cast::<PyString>()?.to_str()?));
    }
    Ok(files)
}

/// `game`: which of addon_code_files the game has itself; None when its folder is not known.
#[pyfunction]
fn addon_mod_code<'py>(
    py: Python<'py>,
    names: &Bound<'py, PyList>,
    game: Option<HashSet<String>>,
    manifest: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut code = Code::default();
    for name in names.iter() {
        code.add(name.cast::<PyString>()?.to_str()?, game.as_ref());
    }
    let result = PyDict::new(py);
    result.set_item("extensions", code.extensions)?;
    result.set_item("modules", code.modules)?;
    result.set_item("overrides", code.overrides)?;
    result.set_item("ui", code.ui)?;
    result.set_item("vehicle", code.vehicle)?;
    result.set_item("manifest", manifest)?;
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_ARCHIVE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(addon_check_names, m)?)?;
    m.add_function(wrap_pyfunction!(addon_code_files, m)?)?;
    m.add_function(wrap_pyfunction!(addon_mod_code, m)?)?;
    Ok(())
}
