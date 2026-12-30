//! Compatibility layer for the current ZIP and JSON codecs.
mod core;
use self::core::{Code, Layout};
use pyo3::{
    exceptions::PyException,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PyString},
};

#[pyfunction]
fn addon_check_zip(py: Python<'_>, archive: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    if archive.is_none() {
        return Ok(core::INVALID);
    }
    let names = archive.call_method0("namelist")?;
    match archive.call_method0("testzip") {
        Ok(first) if first.is_none() => (),
        Ok(_) => return Ok(core::DAMAGED),
        Err(e) if e.is_instance_of::<PyException>(py) => return Ok(core::DAMAGED),
        Err(e) => return Err(e),
    }
    let mut layout = Layout::default();
    for name in names.cast::<PyList>()?.iter() {
        layout.add(name.cast::<PyString>()?.to_str()?);
    }
    Ok(layout.reason())
}

#[pyfunction]
fn addon_manifest<'py>(
    archive: &Bound<'py, PyAny>,
    names: &Bound<'py, PyList>,
    loads: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    if !names.contains(core::MANIFEST)? {
        return Ok(None);
    }
    let read = || -> PyResult<_> {
        let data = archive.call_method1("read", (core::MANIFEST,))?;
        let raw = data.cast::<PyBytes>()?.as_bytes();
        if raw.len() > core::MANIFEST_LIMIT {
            return Ok(None);
        }
        let Ok(text) = std::str::from_utf8(raw) else {
            return Ok(None);
        };
        let obj = loads.call1((text,))?;
        Ok(obj.is_instance_of::<PyDict>().then_some(obj))
    };
    // A damaged optional manifest does not hide valid mod code.
    match read() {
        Err(e) if e.is_instance_of::<PyException>(archive.py()) => Ok(None),
        result => result,
    }
}

#[pyfunction]
fn addon_mod_code<'py>(
    py: Python<'py>,
    names: &Bound<'py, PyList>,
    manifest: &Bound<'py, PyAny>,
    lookup: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut code = Code::default();
    for name in names.iter() {
        code.add(name.cast::<PyString>()?.to_str()?, |path| {
            if lookup.is_none() {
                Ok(None)
            } else {
                lookup.call1((path,))?.extract::<Option<bool>>()
            }
        })?;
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
    m.add_function(wrap_pyfunction!(addon_check_zip, m)?)?;
    m.add_function(wrap_pyfunction!(addon_manifest, m)?)?;
    m.add_function(wrap_pyfunction!(addon_mod_code, m)?)?;
    Ok(())
}
