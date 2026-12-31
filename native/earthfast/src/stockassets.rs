//! Private stock decisions and detached local cache I/O. The host owns ZIPs and codecs.
mod recipe;
use pyo3::exit_guard::exiting;
mod core;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PySet},
};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
};

fn json<'py>(obj: &Bound<'py, PyDict>, sorted: bool) -> PyResult<Bound<'py, PyBytes>> {
    let py = obj.py();
    let options = PyDict::new(py);
    options.set_item("sort_keys", sorted)?;
    Ok(py
        .import("json")?
        .call_method("dumps", (obj,), Some(&options))?
        .call_method0("encode")?
        .cast_into::<PyBytes>()?)
}

fn cached(dir: &Path, identity: &Bound<PyDict>, expected: &[String]) -> PyResult<bool> {
    let py = identity.py();
    let Ok(text) = py.detach(|| core::stamp(dir)) else {
        return Ok(false);
    };
    let stamp = match py.import("json")?.call_method1("loads", (text,)) {
        Ok(s) => s,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(false),
        Err(e) => return Err(e),
    };
    let Ok(stamp) = stamp.cast::<PyDict>() else {
        return Ok(false);
    };
    if !stamp.call_method1("get", ("identity",))?.eq(identity)? {
        return Ok(false);
    }
    let outputs = stamp.call_method1("get", ("outputs",))?;
    let Ok(outputs) = outputs.cast::<PyDict>() else {
        return Ok(false);
    };
    if outputs.len() != expected.len() {
        return Ok(false);
    }
    let mut checks = Vec::with_capacity(expected.len());
    for name in expected {
        // Exact key set. Never treat a name from the stamp as a path.
        let Some(hash) = outputs
            .get_item(name)?
            .and_then(|v| v.extract::<String>().ok())
        else {
            return Ok(false);
        };
        checks.push((name.clone(), hash));
    }
    Ok(py.detach(|| core::valid(dir, &checks)))
}

fn publish(dir: &Path, identity: &Bound<PyDict>, outputs: &Bound<PyDict>) -> PyResult<()> {
    let py = identity.py();
    let files: Vec<_> = outputs
        .iter()
        .map(|(name, body)| Ok((name.extract::<String>()?, body.cast_into::<PyBytes>()?)))
        .collect::<PyResult<_>>()?;
    let refs: Vec<_> = files
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_bytes()))
        .collect();
    let hashes = PyDict::new(py);
    for &(name, data) in &refs {
        hashes.set_item(name, py.detach(|| core::output_digest(data))?)?;
    }
    let stamp = PyDict::new(py);
    stamp.set_item("identity", identity)?;
    stamp.set_item("outputs", hashes)?;
    let raw = json(&stamp, false)?;
    let bytes = raw.as_bytes();
    py.detach(|| core::publish(dir, &refs, bytes))?;
    Ok(())
}

#[pyfunction]
fn stock_cached(
    target: PathBuf,
    identity: &Bound<PyDict>,
    expected: Vec<String>,
) -> PyResult<bool> {
    cached(&target, identity, &expected)
}

#[pyfunction]
fn stock_publish(
    target: PathBuf,
    identity: &Bound<PyDict>,
    outputs: &Bound<PyDict>,
) -> PyResult<()> {
    publish(&target, identity, outputs)
}

#[pyfunction]
fn stock_models(
    levels: Vec<(String, Vec<String>)>,
) -> (&'static str, Vec<recipe::Level>, Vec<String>) {
    let (groups, outputs) = recipe::models(levels);
    (recipe::MODEL_RECIPE, groups, outputs)
}

#[pyfunction]
fn stock_index<'py>(
    identity: &Bound<'py, PyDict>,
    manifest: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyBytes>> {
    let index = PyDict::new(identity.py());
    let hash = core::digest(json(identity, true)?.as_bytes());
    index.set_item("cacheKey", &hash[..16])?;
    index.set_item("models", manifest)?;
    json(&index, true)
}

#[pyfunction]
fn stock_slots<'py>(
    py: Python<'py>,
    data: &[u8],
    names: &Bound<'py, PySet>,
    allowed: &Bound<'py, PySet>,
    compressed: bool,
) -> PyResult<Bound<'py, PyList>> {
    if names.is_empty() || !names.as_any().le(allowed)? || compressed {
        return Err(PyValueError::new_err(
            "unsupported compiled cliff model materials or compression",
        ));
    }
    let names: HashSet<String> = names.extract()?;
    let slots = py
        .detach(|| recipe::slots(data, &names))
        .map_err(crate::cdaereader::CdaeReadError::new_err)?;
    if !names
        .iter()
        .all(|name| slots.iter().any(|(_, s)| s == name))
    {
        return Err(PyValueError::new_err(
            "compiled cliff model material bindings missing",
        ));
    }
    let out = PyList::empty(py);
    for (offset, name) in slots {
        let item = PyList::empty(py);
        item.append(offset)?;
        item.append(name)?;
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
fn stock_maps(
    py: Python<'_>,
    ground: bool,
    contact: String,
    copies: Vec<(String, String)>,
) -> PyResult<Bound<'_, PyDict>> {
    let plan = recipe::maps(ground, contact, copies);
    let result = PyDict::new(py);
    let expected: Vec<_> = plan
        .copies
        .iter()
        .map(|(_, name)| name.as_str())
        .chain(plan.derived)
        .collect();
    result.set_item("expected", expected)?;
    result.set_item("method", plan.method)?;
    result.set_item("archive", recipe::TERRAIN)?;
    result.set_item("recipe", plan.recipe)?;
    result.set_item("copies", plan.copies)?;
    result.set_item("sources", plan.sources.to_vec())?;
    result.set_item("derived", plan.derived.to_vec())?;
    Ok(result)
}

#[pyfunction]
fn stock_check_dds(data: &[u8]) -> PyResult<()> {
    if !data.starts_with(b"DDS ") {
        return Err(PyValueError::new_err(
            "stock contact maps are not DDS textures",
        ));
    }
    Ok(())
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("STOCK_ASSETS_ABI", 2)?;
    m.add("STOCK_CHUNK", core::CHUNK)?;
    m.add_function(wrap_pyfunction!(stock_cached, m)?)?;
    m.add_function(wrap_pyfunction!(stock_publish, m)?)?;
    m.add_function(wrap_pyfunction!(stock_models, m)?)?;
    m.add_function(wrap_pyfunction!(stock_index, m)?)?;
    m.add_function(wrap_pyfunction!(stock_slots, m)?)?;
    m.add_function(wrap_pyfunction!(stock_maps, m)?)?;
    m.add_function(wrap_pyfunction!(stock_check_dds, m)?)?;
    Ok(())
}
