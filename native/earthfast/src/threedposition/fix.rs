//! Model corrections resolved before requesting remote metadata.
//! Preserve the module-local mutable cache and the host's text / JSON codec.
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyTuple},
};

#[pyfunction]
pub(super) fn threed_position_override<'py>(
    host: &Bound<'py, PyAny>,
    model_id: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    super::entry(
        &host.get_item(intern!(host.py(), "POSITION_OVERRIDES"))?,
        model_id,
    )
}

pub(super) fn read_json<'py>(
    host: &Bound<'py, PyAny>,
    path: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = host.py();
    let globals = host.cast::<PyDict>()?;
    let name = intern!(py, "open");
    // (a module's globals keep the live builtins here)
    let builtin = || match globals.get_item(intern!(py, "__builtins__"))? {
        Some(b) if b.is_exact_instance_of::<PyDict>() => b.get_item(name),
        _ => py.import("builtins")?.getattr(name),
    };
    let open = match globals.get_item(name)? {
        Some(f) => f,
        None => builtin()?,
    };
    let context = open.call1((path,))?;
    let file = context.call_method0(intern!(py, "__enter__"))?;
    let result = host
        .get_item(intern!(py, "json"))
        .and_then(|codec| codec.call_method1(intern!(py, "load"), (file,)));
    match &result {
        Ok(_) => {
            context.call_method1(intern!(py, "__exit__"), (py.None(), py.None(), py.None()))?
        }
        Err(e) => {
            context.call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))?
        }
    };
    result
}

#[pyfunction]
fn threed_position_fixes<'py>(host: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let cached = host.get_item(intern!(host.py(), "_position_fixes_cache"))?;
    if !cached.is_none() {
        return Ok(cached);
    }
    let py = host.py();
    let table = PyDict::new(py);
    match read_json(
        host,
        &host.get_item(intern!(host.py(), "_POSITION_FIXES_PATH"))?,
    ) {
        // Only file and decoding failures select an empty table. A broken
        // coordinate must still fail without publishing a partially built cache.
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {}
        Err(e) => return Err(e),
        Ok(raw) => {
            let builtins = py.import("builtins")?;
            let int = builtins.getattr("int")?;
            let float = builtins.getattr("float")?;
            for item in raw.call_method0("items")?.try_iter()? {
                let (key, coords) = item?.extract::<(Bound<'py, PyAny>, Bound<'py, PyAny>)>()?;
                let id = int.call1((key,))?;
                let lat = float.call1((coords.get_item("lat")?,))?;
                let lon = float.call1((coords.get_item("lon")?,))?;
                table.set_item(id, (lat, lon))?;
            }
        }
    }
    host.set_item("_position_fixes_cache", &table)?;
    Ok(table.into_any())
}

#[pyfunction]
fn threed_position_fix<'py>(
    host: &Bound<'py, PyAny>,
    model_id: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    fixed(host, &super::stock(host)?, model_id)
}

pub(super) fn fixed<'py>(
    host: &Bound<'py, PyAny>,
    stock: &Bound<'py, PyTuple>,
    model_id: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let name = intern!(host.py(), "_position_fixes");
    let table = match super::replaced(host, stock, name, super::FIXES)? {
        Some(f) => f.call0()?,
        None => threed_position_fixes(host)?,
    };
    super::entry(&table, model_id)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(threed_position_override, m)?)?;
    m.add_function(wrap_pyfunction!(threed_position_fixes, m)?)?;
    m.add_function(wrap_pyfunction!(threed_position_fix, m)?)
}
