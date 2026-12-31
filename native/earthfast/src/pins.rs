//! Decisions for the shared dataset cache. The host owns synchronization,
//! JSON, filesystem access and retries. Never wait here for another writer.
mod core;
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn pin_folder(pid: &str, stamp: &str, attempt: u64) -> String {
    core::folder(pid, stamp, attempt)
}

#[pyfunction]
fn pin_expired(age: f64, keep: f64) -> bool {
    age > keep
}

#[pyfunction]
fn pin_lookup(cached: bool, shared: bool) -> &'static str {
    core::lookup(cached, shared)
}

// The planning environment audit tracks this exact in-memory read of
// SESSION_ENV. Path normalization belongs to the platform adapter.
#[pyfunction]
fn pin_session_dir<'py>(ctx: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    ctx.getattr(intern!(py, "os"))?
        .getattr(intern!(py, "environ"))?
        .call_method1(
            intern!(py, "get"),
            (ctx.getattr(intern!(py, "SESSION_ENV"))?,),
        )
}

#[pyfunction]
fn pin_record<'py>(value: &Obj<'py>, ident: &Obj<'py>) -> PyResult<(bool, Option<Obj<'py>>)> {
    if let Ok(row) = value.cast::<PyDict>() {
        if !row.call_method1("get", ("ident",))?.ne(ident)? {
            return Ok((true, record_body(row)?));
        }
    }
    Ok((false, None))
}

#[pyfunction]
fn pin_candidate(name: &Bound<'_, PyString>, marker: &Bound<'_, PyString>) -> PyResult<bool> {
    Ok(name.to_string_lossy().ends_with(".json") && !name.as_any().eq(marker)?)
}

#[pyfunction]
fn pin_seed_value(ident: &Obj<'_>, body: &Obj<'_>) -> PyResult<()> {
    if !body.is_none() && !body.is_instance_of::<PyString>() {
        let msg = intern!(ident.py(), "pin {}: not a manifest's text")
            .call_method1("format", (ident,))?;
        return Err(PyValueError::new_err(msg.unbind()));
    }
    Ok(())
}

#[pyfunction]
fn pin_seed_verified(ident: &Obj<'_>, matches: bool) -> PyResult<()> {
    if !matches {
        let msg = intern!(ident.py(), "pin {}: the session holds another decision")
            .call_method1("format", (ident,))?;
        return Err(PyRuntimeError::new_err(msg.unbind()));
    }
    Ok(())
}

#[pyfunction]
fn pin_publish_method(windows: bool) -> &'static str {
    if windows {
        "rename"
    } else {
        "link"
    }
}

#[pyfunction]
fn pin_entry(ident: &Obj<'_>) -> PyResult<String> {
    Ok(if let Ok(s) = ident.cast_exact::<PyString>() {
        let text = s.to_str()?;
        core::file_name(text, text.as_bytes())
    } else {
        let prefix = ident.call_method1("split", ("|", 1))?.get_item(0)?;
        let encoded = ident.call_method1("encode", ("utf-8",))?;
        core::file_name(prefix.cast::<PyString>()?.to_str()?, encoded.extract()?)
    })
}

fn record_body<'py>(row: &Bound<'py, PyDict>) -> PyResult<Option<Obj<'py>>> {
    Ok(row
        .get_item(intern!(row.py(), "body"))?
        .filter(|v| v.is_instance_of::<PyString>()))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SESSION_PINS_ABI", 2)?;
    m.add("PIN_RETRY", (core::POLLS, core::INTERVAL))?;
    m.add_function(wrap_pyfunction!(pin_folder, m)?)?;
    m.add_function(wrap_pyfunction!(pin_expired, m)?)?;
    m.add_function(wrap_pyfunction!(pin_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_dir, m)?)?;
    m.add_function(wrap_pyfunction!(pin_record, m)?)?;
    m.add_function(wrap_pyfunction!(pin_candidate, m)?)?;
    m.add_function(wrap_pyfunction!(pin_seed_value, m)?)?;
    m.add_function(wrap_pyfunction!(pin_seed_verified, m)?)?;
    m.add_function(wrap_pyfunction!(pin_publish_method, m)?)?;
    m.add_function(wrap_pyfunction!(pin_entry, m)?)?;
    Ok(())
}
